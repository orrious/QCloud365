"""Registration by relation identity, restricted to operator-approved schemas."""
from contextlib import closing
import logging
import os
import threading
import time
import psycopg2
from pathlib import Path
from psycopg2 import sql
from psycopg2.extras import Json
import access

KEY_TYPES = {'int2','int4','int8','text','varchar','uuid'}
TYPES = KEY_TYPES | {'float4','float8','numeric','bool','date','timestamp','timestamptz','jsonb'}
SHAPES = {'POINT','LINESTRING','POLYGON','MULTIPOINT','MULTILINESTRING','MULTIPOLYGON'}


def discover(c):
    schemas = [s.strip() for s in os.getenv('QC365_SCHEMAS','').split(',')
               if s.strip() and s.strip() not in ('qcloud365','information_schema') and not s.strip().startswith('pg_')]
    if not schemas:
        return {}
    c.execute("""
        SELECT t.oid,n.nspname,t.relname,a.attname,ty.typname,format_type(a.atttypid,a.atttypmod),
               a.attnotnull,a.atthasdef,a.attidentity,a.attgenerated,
               a.attnum=i.indkey[0],public.postgis_typmod_type(a.atttypmod),
               public.postgis_typmod_srid(a.atttypmod),public.postgis_typmod_dims(a.atttypmod)
        FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
        JOIN pg_index i ON i.indrelid=t.oid AND i.indisprimary AND i.indnkeyatts=1
        JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum>0 AND NOT a.attisdropped
        JOIN pg_type ty ON ty.oid=a.atttypid
        WHERE n.nspname=ANY(%s) AND t.relkind='r' AND NOT t.relispartition
          AND NOT t.relrowsecurity
          AND NOT EXISTS (SELECT FROM pg_inherits WHERE t.oid IN (inhparent,inhrelid))
          AND NOT EXISTS (SELECT FROM pg_attribute b JOIN pg_type bt ON bt.oid=b.atttypid
                          WHERE b.attrelid=t.oid AND b.attnum>0 AND NOT b.attisdropped
                          AND bt.typnamespace<>'pg_catalog'::regnamespace AND bt.oid<>'public.geometry'::regtype)
          AND has_schema_privilege(n.oid,'USAGE') AND has_table_privilege(t.oid,'SELECT')
          AND has_table_privilege(t.oid,'TRIGGER')
        ORDER BY n.nspname,t.relname,a.attnum""",(schemas,))
    tables = {}
    invalid = set()
    for oid,schema,table,col,kind,typ,required,default,identity,generated,pk,shape,srid,dims in c.fetchall():
        spec = tables.setdefault(oid,dict(schema=schema,table=table,columns=[]))
        if pk:
            if kind not in KEY_TYPES or generated:
                invalid.add(oid)
            spec.update(key=col,automatic=bool(default or identity))
        elif kind == 'geometry':
            if 'geometry' in spec or dims != 2 or shape.upper() not in SHAPES or srid <= 0 or generated:
                invalid.add(oid)
            spec.update(geometry=col,shape=shape,srid=srid)
        elif kind not in TYPES:
            invalid.add(oid)
        spec['columns'].append(dict(name=col,type=typ,nullable=not required,
                                    default=bool(default or identity),writable=not (pk or identity or generated)))
    return {oid:s for oid,s in tables.items() if oid not in invalid and 'geometry' in s and 'key' in s}


def table(spec):
    return sql.Identifier(spec['schema'],spec['table'])


def register(c):
    c.execute('SELECT pg_advisory_xact_lock(365,3)')
    candidates = discover(c)
    c.execute('SELECT relation FROM qcloud365.layer')
    existing = {r[0] for r in c.fetchall()}
    for oid,spec in candidates.items():
        if oid in existing:
            continue
        c.execute('SAVEPOINT one_layer')
        try:
            register_table(c,oid,spec)
        except psycopg2.Error as exc:
            c.execute('ROLLBACK TO SAVEPOINT one_layer')
            logging.warning('Skipped layer OID %s (%s)',oid,exc.pgcode)
        c.execute('RELEASE SAVEPOINT one_layer')


def register_table(c,oid,spec):
    relation = table(spec)
    c.execute(sql.SQL('LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE').format(relation))
    if discover(c).get(oid) != spec:
        return
    c.execute('INSERT INTO qcloud365.layer(relation,definition) VALUES (%s,%s) RETURNING id',
              (oid,Json(spec)))
    identifier = c.fetchone()[0]
    for name,event in [('qc365_row','AFTER INSERT OR UPDATE OR DELETE'),
                       ('qc365_truncate','BEFORE TRUNCATE')]:
        c.execute(sql.SQL('CREATE TRIGGER {} {} ON {} FOR EACH {} EXECUTE FUNCTION qcloud365.track_layer({})')
                  .format(sql.Identifier(name),sql.SQL(event),relation,
                          sql.SQL('ROW' if name=='qc365_row' else 'STATEMENT'),sql.Literal(identifier)))
    c.execute(sql.SQL("""INSERT INTO qcloud365.feature_history(layer,uid,rev,value,operation,actor)
        SELECT %s,t.{}::text,1,(to_jsonb(t)-%s::text) ||
          jsonb_build_object(%s::text,public.ST_AsGeoJSON(t.{},17,0)::jsonb),'BASELINE',current_user
        FROM {} t""").format(sql.Identifier(spec['key']),sql.Identifier(spec['geometry']),relation),
              (identifier,spec['key'],spec['geometry']))


def install(c):
    c.execute(Path(__file__).with_name('schema.sql').read_text())
    c.execute("SET LOCAL lock_timeout = '3s'")
    register(c)


def start():
    if not os.getenv('QC365_SCHEMAS','').strip():
        return

    def poll():
        while True:
            time.sleep(30)
            try:
                with closing(psycopg2.connect('')) as db, db, db.cursor() as c:
                    c.execute("SET LOCAL lock_timeout = '3s'")
                    register(c)
            except psycopg2.Error as exc:
                logging.warning('Layer registration failed (%s)',exc.pgcode)

    threading.Thread(target=poll, name='layer-discovery', daemon=True).start()


def catalog(c, device=None):
    live = discover(c)
    c.execute("""SELECT l.id,l.relation,l.definition FROM qcloud365.layer l
        WHERE (%s::bigint IS NULL OR EXISTS (SELECT FROM qcloud365.layer_access a
                     WHERE a.layer=l.id AND a.device=%s))
        AND (SELECT count(*) FROM pg_trigger WHERE tgrelid=l.relation AND tgenabled IN ('O','A')
             AND tgname IN ('qc365_row','qc365_truncate')
             AND tgfoid='qcloud365.track_layer()'::regprocedure)=2 ORDER BY l.id""",(device,device))
    return [dict(id=i,**spec) for i,oid,spec in c.fetchall() if live.get(oid)==spec]


def grant(c, device, ids):
    if not isinstance(ids,list) or not all(isinstance(i,str) for i in ids):
        raise ValueError('Invalid layer list')
    if ids:
        if set(ids) - {s['id'] for s in catalog(c)}:
            raise ValueError('Unknown or unavailable layer')
        c.executemany('INSERT INTO qcloud365.layer_access VALUES (%s,%s)',[(device,i) for i in set(ids)])


def resolve(c, device, layer):
    for spec in catalog(c,device):
        if spec['id'] == layer:
            c.execute(sql.SQL('LOCK TABLE {} IN ACCESS SHARE MODE').format(table(spec)))
            if spec in catalog(c,device):
                return spec
    raise access.Forbidden()
