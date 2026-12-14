"""Layer-scoped commands using the same retry ledger as the original clients."""
import json
from uuid import UUID
import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json
import access
import engine
from . import table


def pull(c, layer, body):
    known = body['known']
    if not isinstance(known,dict):
        raise ValueError('Invalid revision map')
    for r in known.values():
        engine.check_revision(r)
    engine.check_revision(body['conflict'])
    # Revisions only increase per key. Discard known rows before sorting.
    c.execute("""SELECT DISTINCT ON (uid) uid,rev,value,ephemeral_id
             FROM qcloud365.feature_history
             WHERE layer=%s AND rev>coalesce((%s::jsonb->>uid)::integer,0)
             ORDER BY uid,rev DESC""",(layer,Json(known)))
    features = {k:dict(rev=r,v=v,ephemeral_id=str(n)) for k,r,v,n in c.fetchall()}
    c.execute("""SELECT id,uid,fields,ephemeral_id FROM qcloud365.feature_conflict
                 WHERE layer=%s AND NOT EXISTS (SELECT FROM qcloud365.decision d WHERE d.proposal=(feature_conflict.proposal->>'id')::uuid) ORDER BY id""",(layer,))
    return dict(features=features,replaceConflicts=True,conflicts=[dict(id=i,uid=k,fields=f,ephemeral_id=str(n))
                                            for i,k,f,n in c.fetchall()])


def validate(spec, edits):
    writable = {f['name'] for f in spec['columns'] if f['writable']}
    keys, ids = set(), []
    if not isinstance(edits,list) or not 1 <= len(edits) <= 64:
        raise ValueError('Expected one command')
    for edit in edits:
        if not isinstance(edit,dict) or set(edit)-{'expected'} != {'id','uid','kind','changes','rev'}:
            raise ValueError('Invalid edit')
        i,k,op,patch = (edit[name] for name in ('id','uid','kind','changes'))
        if not isinstance(i,str) or str(UUID(i))!=i or i in ids:
            raise ValueError('Expected a unique local UUID')
        if not isinstance(k,str) or not k or k in keys:
            raise ValueError('Duplicate or missing feature key')
        engine.check_revision(edit['rev'])
        if op not in ('insert','update','delete') or (edit['rev']==0)!=(op=='insert'):
            raise ValueError('Inserts require revision zero. Updates and deletes require a base revision.')
        if not isinstance(patch,dict) or set(patch)-writable or (op=='delete' and patch) or (op=='update' and not patch):
            raise ValueError('Invalid fields')
        if 'expected' in edit and (op=='insert' or not isinstance(edit['expected'],dict)):
            raise ValueError('Invalid local base')
        if spec['geometry'] in patch and patch[spec['geometry']] is not None:
            g = patch[spec['geometry']]
            if not isinstance(g,dict) or set(g)!={'type','coordinates'} or g['type']!=spec['shape']:
                raise ValueError('Expected layer-native GeoJSON geometry')
        keys.add(k)
        ids.append(i)
    return ids


def stage(c, spec, edit):
    uid,rev,op,patch = (edit[n] for n in ('uid','rev','kind','changes'))
    if op=='insert' and spec['automatic']:
        return 0,patch,[]
    c.execute("""SELECT rev,value FROM qcloud365.feature_history
                 WHERE layer=%s AND uid=%s ORDER BY rev DESC LIMIT 1""",(spec['id'],uid))
    current,remote = c.fetchone() or (0,None)
    if op=='insert':
        return current,patch,['duplicate'] if current else []
    c.execute('SELECT value FROM qcloud365.feature_history WHERE layer=%s AND uid=%s AND rev=%s',
              (spec['id'],uid,rev))
    row = c.fetchone()
    if not row or row[0] is None:
        raise ValueError('Unknown or deleted base')
    base = row[0]
    if 'expected' in edit:
        if set(edit['expected']) != set(base if op=='delete' else patch):
            raise ValueError('Invalid expected fields')
        base.update(edit['expected'])
    if op=='delete':
        # None marks a delete already committed by another writer.
        return current,None if remote is None else {},[] if remote in (None,base) else ['deletion']
    if remote is None:
        return current,patch,['deletion']
    conflicts = [f for f,v in patch.items() if remote[f]!=base[f] and remote[f]!=v]
    return current,{f:v for f,v in patch.items() if remote[f]!=v},conflicts


def mutate(c,spec,edit,staged):
    rev,patch,_ = staged
    uid,op = edit['uid'],edit['kind']
    relation,pk = table(spec),sql.Identifier(spec['key'])
    if (op=='update' and not patch) or (op=='delete' and patch is None):
        c.execute("SELECT nextval('qcloud365.change_number')")
        return uid,rev,c.fetchone()[0]
    if op=='delete':
        statement = sql.SQL('DELETE FROM {} WHERE {}=%s').format(relation,pk)
        args = [uid]
    else:
        values = dict(patch)
        if op=='insert' and not spec['automatic']:
            values[spec['key']] = uid
        names,expressions,args = [],[],[]
        for field,val in values.items():
            col = sql.Identifier(field)
            names.append(col)
            if field==spec['geometry'] and val is not None:
                expressions.append(sql.SQL('public.ST_SetSRID(public.ST_GeomFromGeoJSON(%s::jsonb),%s)'))
                args.extend([Json(val),spec['srid']])
            else:
                expressions.append(sql.SQL('(jsonb_populate_record(NULL::{},%s::jsonb)).{}').format(relation,col))
                args.append(Json({field:val}))
        comma = sql.SQL(',')
        if op=='insert':
            statement = (sql.SQL('INSERT INTO {} ({}) OVERRIDING SYSTEM VALUE VALUES ({})').format(
                relation,comma.join(names),comma.join(expressions)) if names else
                sql.SQL('INSERT INTO {} DEFAULT VALUES').format(relation))
        else:
            clauses = [sql.SQL('{}={}').format(n,v) for n,v in zip(names,expressions)]
            statement = sql.SQL('UPDATE {} SET {} WHERE {}=%s').format(relation,comma.join(clauses),pk)
            args.append(uid)
    c.execute(statement+sql.SQL(' RETURNING {}::text').format(pk),args)
    if c.rowcount!=1:
        raise ValueError('Feature unavailable')
    actual = c.fetchone()[0]
    c.execute("""SELECT rev,ephemeral_id FROM qcloud365.feature_history
                 WHERE layer=%s AND uid=%s AND transaction_id=pg_current_xact_id()
                 ORDER BY rev DESC LIMIT 1""",(spec['id'],actual))
    row = c.fetchone()
    if not row:
        raise ValueError('Missing change history')
    return actual,*row


def disputed(c,spec,edits,staged):
    """Further proposals for contested fields must not bypass review."""
    c.execute("""SELECT f.uid,f.proposal FROM qcloud365.feature_conflict f
        WHERE f.layer=%s AND f.uid=ANY(%s) AND NOT EXISTS (
            SELECT FROM qcloud365.decision d WHERE d.proposal=(f.proposal->>'id')::uuid)""",
        (spec['id'],[e['uid'] for e in edits]))
    by_key = {e['uid']:(e,s) for e,s in zip(edits,staged)}
    for uid,proposal in c.fetchall():
        edit,(_,patch,reasons) = by_key[uid]
        if reasons or patch is None:
            continue
        if edit['kind']!='update' or proposal['kind']!='update':
            reasons.append('deletion' if 'delete' in (edit['kind'],proposal['kind']) else 'duplicate')
        else:
            reasons.extend(sorted(set(patch).intersection(proposal['changes'])))


def push(c,spec,body,actor):
    edits = body['edits']
    ids = validate(spec,edits)
    request = dict(layer=spec['id'],**body)
    prior = engine.replay(c,ids,actor,request)
    if prior is not None:
        return prior
    c.execute("SELECT set_config('qcloud365.client',%s,true)",(actor,))
    for edit in sorted(edits,key=lambda e:e['uid']):
        if edit['kind']!='insert' or not spec['automatic']:
            c.execute(sql.SQL('SELECT 1 FROM {} WHERE {}=%s FOR UPDATE').format(
                table(spec),sql.Identifier(spec['key'])),(edit['uid'],))
    staged = [stage(c,spec,e) for e in edits]
    disputed(c,spec,edits,staged)
    held = any(s[2] for s in staged)
    rows = []
    if not held:
        c.execute('SAVEPOINT layer_command')
        try:
            for index,(e,s) in enumerate(zip(edits,staged)):
                rows.append(mutate(c,spec,e,s))
        except (psycopg2.IntegrityError,psycopg2.DataError):
            c.execute('ROLLBACK TO SAVEPOINT layer_command')
            staged[index][2].append('constraint')
            held = True
        c.execute('RELEASE SAVEPOINT layer_command')
    if held:
        rows = []
        c.execute('SELECT pg_advisory_xact_lock(365,2)')
        for e,(rev,_,fields) in zip(edits,staged):
            c.execute("""INSERT INTO qcloud365.feature_conflict
                (layer,uid,base_rev,server_rev,proposal,fields,actor)
                VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING ephemeral_id""",
                (spec['id'],e['uid'],e['rev'],rev,Json(e),fields or ['group'],actor))
            rows.append((e['uid'],rev,c.fetchone()[0]))
    result = dict(ack={},held=held,revisions={},keys={})
    for edit,(actual,rev,number) in zip(edits,rows):
        result['ack'][edit['id']] = str(number)
        result['revisions'][edit['uid']] = rev
        if not held and edit['kind']=='insert':
            result['keys'][edit['uid']] = actual
    engine.record(c,ids,actor,request,result)
    return result


def exchange(c,spec,body,actor,editable):
    if not isinstance(body,dict) or not isinstance(body.get('client'),str) or not 1<=len(body['client'])<=64:
        raise ValueError('Expected client label')
    json.dumps(body,allow_nan=False)
    if set(body)=={'client','known','conflict'}:
        return pull(c,spec['id'],body)
    if set(body)!={'client','edits'}:
        raise ValueError('Invalid exchange')
    if not editable:
        raise access.Forbidden()
    return push(c,spec,body,actor)
