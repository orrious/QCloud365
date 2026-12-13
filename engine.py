"""Incremental exchange for the registered points layer."""
import math
from uuid import UUID

from psycopg2.extras import Json
import access


class ReusedID(Exception):
    pass


def install(c):
    c.execute("""
        CREATE SEQUENCE IF NOT EXISTS qcloud365.change_number;
        ALTER TABLE qcloud365.history ADD COLUMN IF NOT EXISTS ephemeral_id bigint
            NOT NULL DEFAULT nextval('qcloud365.change_number');
        CREATE UNIQUE INDEX IF NOT EXISTS history_number ON qcloud365.history(ephemeral_id);
        ALTER TABLE qcloud365.conflicts ADD COLUMN IF NOT EXISTS ephemeral_id bigint
            NOT NULL DEFAULT nextval('qcloud365.change_number');
        CREATE TABLE IF NOT EXISTS qcloud365.receipt (
            change_id uuid PRIMARY KEY,
            ephemeral_id bigint UNIQUE NOT NULL,
            actor text NOT NULL,
            request jsonb NOT NULL,
            result jsonb NOT NULL,
            recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
        );
    """)


def check_revision(value):
    if type(value) is not int or not 0 <= value <= 2147483647:
        raise ValueError('Invalid revision')


def proposal(base, edit):
    if edit['kind'] == 'delete' and edit['changes'] == {}:
        return None
    patch = edit['changes']
    if (edit['kind'] != 'update' or not isinstance(patch, dict) or not patch or
            set(patch) - {'owner','status','geometry'} or base is None):
        raise ValueError('Invalid patch')
    owner = patch.get('owner', base[0])
    status = patch.get('status', base[1])
    xy = patch.get('geometry', base[2:])
    if (not isinstance(owner,str) or not isinstance(status,str) or
            not isinstance(xy,list) or len(xy) != 2 or
            not all(type(n) in (float,int) and math.isfinite(n) for n in xy) or
            abs(xy[0]) > 180 or abs(xy[1]) > 90):
        raise ValueError('Invalid point')
    return [owner,status,*xy]


def replay(c, ids, actor, request):
    # Serialize concurrent retries, including retries of multi-feature commands.
    for key in sorted(ids):
        c.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s, 365))', (key,))
    c.execute("""SELECT actor,request,result FROM qcloud365.receipt
                 WHERE change_id=ANY(%s::uuid[])""", (ids,))
    prior = c.fetchall()
    if prior:
        if len(prior) != len(ids) or any(a != actor or r != request for a,r,_ in prior):
            raise ReusedID()
        return prior[0][2]


def record(c, ids, actor, request, result):
    for key in ids:
        c.execute('INSERT INTO qcloud365.receipt(change_id,ephemeral_id,actor,request,result) VALUES (%s,%s,%s,%s,%s)',
                  (key,result['ack'][key],actor,Json(request),Json(result)))


def apply(c, edits, client, actor, merge):
    ids = []
    keys = []
    for edit in edits:
        if not isinstance(edit,dict) or set(edit) - {'expected'} != {'id','uid','rev','kind','changes'}:
            raise ValueError('Malformed change')
        if not isinstance(edit['id'],str) or str(UUID(edit['id'])) != edit['id']:
            raise ValueError('Expected a canonical UUID')
        check_revision(edit['rev'])
        if not isinstance(edit['uid'],str) or edit['uid'] in keys or edit['id'] in ids:
            raise ValueError('Duplicate change or feature')
        ids.append(edit['id'])
        keys.append(edit['uid'])

    request = dict(client=client, edits=edits)
    prior = replay(c,ids,actor,request)
    if prior is not None:
        return prior

    # Lock only affected rows, in a consistent order with other commands.
    c.execute('SELECT uid FROM qcloud365.points WHERE uid=ANY(%s) ORDER BY uid FOR UPDATE', (keys,))
    staged = []
    for edit in edits:
        uid = edit['uid']
        c.execute('SELECT value FROM qcloud365.history WHERE uid=%s AND rev=%s', (uid,edit['rev']))
        base = c.fetchone()
        if not base:
            raise ValueError('Unknown base revision')
        local = proposal(base[0],edit)
        c.execute('SELECT rev,value FROM qcloud365.history WHERE uid=%s ORDER BY rev DESC LIMIT 1',(uid,))
        rev, remote = c.fetchone()
        # A previous queued edit can merge remote fields the user has never
        # seen. A subsequent edit must compare those fields to its local base.
        observed = base[0]
        if 'expected' in edit:
            expected = edit['expected']
            keys_needed = set(edit['changes']) if local is not None else {'owner','status','geometry'}
            if not isinstance(expected,dict) or set(expected) != keys_needed:
                raise ValueError('Expected values must match the edited fields')
            observed = proposal(observed,dict(kind='update',changes=expected))
        value, fields = merge(observed,local,remote)
        staged.append((edit, rev, remote, local, value, fields))

    held = any(item[-1] for item in staged)
    if held:
        # Conflict IDs are a pull cursor. Allocate them in commit order.
        c.execute('SELECT pg_advisory_xact_lock(365,2)')
    result = dict(ack={}, held=held, revisions={})
    c.execute("SELECT set_config('qcloud365.client',%s,true)", (actor,))
    for edit, rev, remote, local, value, fields in staged:
        uid = edit['uid']
        if held:
            c.execute("""INSERT INTO qcloud365.conflicts
                (uid,base_rev,server_rev,proposal,fields,client,actor)
                VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING ephemeral_id""",
                (uid,edit['rev'],rev,Json(local),fields or ['group'],client,actor))
        elif value != remote:
            if value is None:
                c.execute('DELETE FROM qcloud365.points WHERE uid=%s',(uid,))
            else:
                c.execute("""UPDATE qcloud365.points SET owner=%s,status=%s,
                           geom=ST_SetSRID(ST_Point(%s,%s),4326) WHERE uid=%s""", (*value,uid))
            if c.rowcount != 1:
                raise ValueError('Feature unavailable')
            rev += 1
            c.execute('SELECT ephemeral_id FROM qcloud365.history WHERE uid=%s AND rev=%s',(uid,rev))
        else:
            # A valid no-op still gets its own receipt, without a fake revision.
            c.execute("SELECT nextval('qcloud365.change_number')")
        result['ack'][edit['id']] = str(c.fetchone()[0])
        result['revisions'][uid] = rev
    record(c,ids,actor,request,result)
    return result


def exchange(c, payload, actor, editable, clients, merge):
    if not isinstance(payload,dict) or payload.get('client') not in clients:
        raise ValueError('Invalid client')
    if set(payload) == {'client','edits'}:
        if not editable:
            raise access.Forbidden()
        edits = payload['edits']
        if not isinstance(edits,list) or not 1 <= len(edits) <= 64:
            raise ValueError('Expected a command')
        return apply(c, edits, payload['client'], actor, merge)
    if set(payload) != {'client','known','conflict'} or not isinstance(payload['known'],dict):
        raise ValueError('Expected a revision map')
    for rev in payload['known'].values():
        check_revision(rev)
    check_revision(payload['conflict'])
    c.execute("""SELECT uid,rev,value,ephemeral_id FROM (
                    SELECT DISTINCT ON (uid) uid,rev,value,ephemeral_id FROM qcloud365.history
                    ORDER BY uid,rev DESC
                 ) h WHERE rev > coalesce((%s::jsonb->>uid)::integer,0)""",(Json(payload['known']),))
    points = {k:dict(rev=r,v=v,ephemeral_id=str(i)) for k,r,v,i in c.fetchall()}
    c.execute("""SELECT id,uid,fields,ephemeral_id FROM qcloud365.conflicts
                 WHERE id>%s ORDER BY id""",(payload['conflict'],))
    return dict(points=points,conflicts=[dict(id=i,uid=k,fields=f,ephemeral_id=str(t)) for i,k,f,t in c.fetchall()])
