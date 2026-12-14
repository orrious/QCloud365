"""Create immutable download snapshots from the registered history, including local tracking."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import struct
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZipFile, ZIP_DEFLATED

TEMPLATE = Path(__file__).resolve().parents[1]/'seed'/'points.gpkg'


def describe(spec, editable):
    fields = []
    for n, field in enumerate(spec['columns']):
        name = field['name']
        if name in (spec['geometry'], spec['key']):
            continue
        typ = field['type']
        # Keep plain column names when safe. SQLite compares names case insensitively.
        local = 'attr_'+str(n)
        storage = {'smallint':'INTEGER','integer':'INTEGER','real':'REAL',
                   'double precision':'REAL','boolean':'BOOLEAN'}.get(typ,'TEXT')
        fields.append(dict(field,local=local,storage=storage))
    return dict(spec,fields=fields,editable=editable)


def project(spec, extent):
    layer = 'qc_'+spec['id'].replace('-','')
    title = spec['schema']+'.'+spec['table']
    shape = spec['shape']
    geom = shape.replace('Multi','').replace('LineString','Line')
    srid = spec['srid']
    crs = f'<spatialrefsys><authid>EPSG:{srid}</authid><srid>{srid}</srid></spatialrefsys>'
    xmin,ymin,xmax,ymax = extent
    pad = max((xmax-xmin)*0.1,(ymax-ymin)*0.1,0.001)
    bounds = f'<xmin>{xmin-pad}</xmin><ymin>{ymin-pad}</ymin><xmax>{xmax+pad}</xmax><ymax>{ymax+pad}</ymax>'
    hidden = ['fid','qc_rev'] + (['qc_key'] if spec['automatic'] else [])
    config = ''.join(f'<field name="{name}"><editWidget type="Hidden"/></field>' for name in hidden)
    aliases = ''.join(f'<alias field="{f["local"]}" name={quoteattr(f["name"])}/>' for f in spec['fields'])
    readonly = ''.join(f'<field name="{f["local"]}" editable="0"/>' for f in spec['fields'] if not f['writable'])
    return f"""<qgis version="3.40.6" projectname={quoteattr(title)}>
      <title>{escape(title)}</title><projectCrs>{crs}</projectCrs>
      <layer-tree-group><layer-tree-layer id="{layer}" name={quoteattr(title)} checked="Qt::Checked"
         source="./features.gpkg|layername=features" providerKey="ogr"/></layer-tree-group>
      <projectlayers>
        <maplayer type="vector" geometry="{geom}" wkbType="{shape}" readOnly="{int(not spec['editable'])}">
          <id>{layer}</id><datasource>./features.gpkg|layername=features</datasource>
          <layername>{escape(title)}</layername><provider encoding="UTF-8">ogr</provider>
          <srs>{crs}</srs><extent>{bounds}</extent>
          <fieldConfiguration>{config}</fieldConfiguration>
          <aliases><alias field="qc_key" name={quoteattr(spec['key'])}/>{aliases}</aliases>
          <editable>{readonly}</editable>
        </maplayer>
        <maplayer type="vector" geometry="{geom}" wkbType="{shape}" readOnly="1">
          <id>oneqgis_events</id><datasource>./features.gpkg|layername=oneqgis_events</datasource>
          <layername>oneQGIS local journal</layername><provider encoding="UTF-8">ogr</provider>
          <flags><Private>1</Private><Identifiable>0</Identifiable></flags>
        </maplayer>
      </projectlayers>
      <ProjectViewSettings><DefaultViewExtent><spatialrefsys><authid>EPSG:{srid}</authid></spatialrefsys>
          <extent>{bounds}</extent></DefaultViewExtent></ProjectViewSettings>
      <mapcanvas><extent>{bounds}</extent><destinationsrs>{crs}</destinationsrs></mapcanvas>
    </qgis>"""


def local_value(field, value):
    if value is None:
        return None
    if field['type']=='jsonb':
        return json.dumps(value,allow_nan=False)
    return str(value) if field['storage']=='TEXT' else value


def generate(c, spec, native=False, at=None):
    srid = spec['srid']
    c.execute('SELECT auth_name,auth_srid,srtext FROM public.spatial_ref_sys WHERE srid=%s',(srid,))
    crs = c.fetchone()
    if not crs or crs[:2]!=('EPSG',srid):
        raise ValueError('An EPSG coordinate system is required')
    c.execute("""WITH latest AS (
          SELECT DISTINCT ON(uid) uid,rev,value FROM oneqgis.feature_history
          WHERE layer=%s AND (%s::timestamptz IS NULL OR NOT EXISTS (SELECT FROM oneqgis.boundary b WHERE b.xid=transaction_id AND b.stamp>%s)) ORDER BY uid,rev DESC
        ), data AS (
          SELECT uid,rev,value,ST_GeomFromGeoJSON(NULLIF(value->%s,'null'::jsonb)) AS g
          FROM latest WHERE value IS NOT NULL
        ) SELECT uid,rev,value,ST_AsBinary(g,'NDR'),ST_XMin(g),ST_YMin(g),ST_XMax(g),ST_YMax(g)
          FROM data ORDER BY uid""",(spec["id"],at,at,spec["geometry"]))
    rows = c.fetchall()
    bounds = [r[4:] for r in rows if r[4] is not None]
    extent = [fn(b[i] for b in bounds) for i,fn in enumerate([min,min,max,max])] if bounds else [-1,-1,1,1]
    with closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(TEMPLATE.read_bytes())
        db.executescript("""
            DROP TABLE points;
            DROP TABLE rtree_points_geom;
            DELETE FROM gpkg_geometry_columns;
            DELETE FROM gpkg_ogr_contents;
            DELETE FROM gpkg_extensions;
            DELETE FROM gpkg_contents;
        """)
        db.execute('INSERT OR IGNORE INTO gpkg_spatial_ref_sys VALUES(?,?,?,?,?,NULL)',
                   (f'EPSG:{srid}',srid,*crs))
        fields = spec['fields']
        columns = ['geom','qc_key','qc_rev']+[f['local'] for f in fields]
        ddl = ['fid INTEGER PRIMARY KEY AUTOINCREMENT','geom '+spec['shape'].upper(),
               'qc_key TEXT','qc_rev INTEGER DEFAULT 0']+[f['local']+' '+f['storage'] for f in fields]
        for name in ('features','oneqgis_events'):
            extra = ['kind TEXT','changeid TEXT'] if name=='oneqgis_events' else ['UNIQUE(qc_key)']
            db.execute(f"CREATE TABLE {name} ({','.join(ddl+extra)})")
            db.execute("""INSERT INTO gpkg_contents(table_name,data_type,identifier,srs_id,min_x,min_y,max_x,max_y)
                        VALUES (?,'features',?,?,?,?,?,?)""",(name,name,srid,*extent))
            db.execute('INSERT INTO gpkg_geometry_columns VALUES(?,?,?,?,0,0)',(name,'geom',spec['shape'].upper(),srid))
        names = ','.join(columns)
        for key,rev,value,wkb,*_ in rows:
            blob = struct.pack('<2sBBi',b'GP',0,1,srid)+bytes(wkb) if wkb else None
            args = [blob,key,rev]+[local_value(f,value[f['name']]) for f in fields]
            db.execute(f"INSERT INTO features({names}) VALUES({','.join('?' for _ in args)})",args)
        db.execute(f"INSERT INTO oneqgis_events({names},kind) SELECT {names},'base' FROM features ORDER BY fid")
        uuid = """lower(hex(randomblob(4))||'-'||hex(randomblob(2))||'-4'||substr(hex(randomblob(2)),2)||
                  '-'||substr('89ab',(random() & 3)+1,1)||substr(hex(randomblob(2)),2)||'-'||hex(randomblob(6)))"""
        if spec['automatic']:
            db.execute(f"""CREATE TRIGGER qc_assign AFTER INSERT ON features WHEN NEW.qc_key IS NULL
                BEGIN UPDATE features SET qc_key={uuid} WHERE fid=NEW.fid; END""")
        db.execute("""CREATE TRIGGER qc_stable BEFORE UPDATE OF qc_key ON features
            WHEN OLD.qc_key IS NOT NULL AND NEW.qc_key IS NOT OLD.qc_key
            BEGIN SELECT RAISE(ABORT,'Feature keys are immutable'); END""")
        for action,ref in [('insert','NEW'),('update','NEW'),('delete','OLD')]:
            values = ','.join(ref+'.'+k for k in columns)
            db.execute(f"""CREATE TRIGGER qc_{action} AFTER {action} ON features WHEN {ref}.qc_key IS NOT NULL
                BEGIN INSERT INTO oneqgis_events({names},kind,changeid)
                VALUES({values},'{action}',{uuid}); END""")
        if native:
            # SQLite rewrites the trigger bodies too. Keep journal columns stable.
            names = [('fid','_qc_fid'),('qc_key',spec['key'])]+[(f['local'],f['name']) for f in fields]
            for i,(old,_) in enumerate(names):
                db.execute(f'ALTER TABLE features RENAME COLUMN "{old}" TO "_qc_tmp_{i}"')
            for i,(_,new) in enumerate(names):
                quoted = new.replace('"','""')
                db.execute(f'ALTER TABLE features RENAME COLUMN "_qc_tmp_{i}" TO "{quoted}"')
            db.commit()
            db.execute('VACUUM')
            return db.serialize()
        db.commit()
        db.execute('VACUUM')
        buf = BytesIO()
        with ZipFile(buf,'w',ZIP_DEFLATED) as z:
            z.writestr('QC-'+spec['id']+'.qgs',project(spec,extent))
            z.writestr('features.gpkg',db.serialize())
            z.writestr('layer.json',json.dumps(spec))
        return buf.getvalue()
