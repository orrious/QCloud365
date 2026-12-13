"""Disposable Compose stack only. Exercise the real HTTP and PostgreSQL boundary."""
import json
import uuid
import psycopg2
from concurrent.futures import ThreadPoolExecutor
from admin_smoke import call

endpoint = '/v2/sync'
device = json.loads(call('/admin/devices',200,dict(action='issue',actor='sync-test',editable=True)))
def post(body, code=200):
    return json.loads(call(endpoint,code,dict(client='QField',**body),bearer=device['token']))

def change(uid, rev, **patch):
    return dict(id=str(uuid.uuid4()),uid=uid,rev=rev,kind='update' if patch else 'delete',changes=patch)

try:
    poll = dict(known={},conflict=0)
    points = post(poll)['points']
    known = {k:v['rev'] for k,v in points.items()}
    assert post(dict(known=known,conflict=0))['points'] == {}
    a = change('1',known['1'],owner='Office')
    command = dict(edits=[a])
    post(command)  # The caller never saved this acknowledgment.
    with psycopg2.connect('') as db, db.cursor() as c:
        c.execute("UPDATE qcloud365.points SET status='Direct' WHERE uid='1'")
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(post, [command]*4))
    assert all(x == replies[0] and x['ack'][a['id']].isdigit() for x in replies)
    assert replies[0]['revisions']['1']==known['1']+1
    post(dict(edits=[dict(a,changes={'status':'Different'})]),409)
    delta = post(dict(known=known,conflict=0))['points']
    assert list(delta)==['1'] and delta['1']['v'][:2]==['Office','Direct']
    assert delta['1']['rev']==known['1']+2 and delta['1']['ephemeral_id']!=replies[0]['ack'][a['id']]
    # A second queued patch must not overwrite a field merged from another
    # editor just because the first acknowledgment advanced the revision.
    stale = change('1',delta['1']['rev'],status='Stale')
    stale['expected'] = dict(status='Open')
    assert post(dict(edits=[stale]))['held']
    assert post(poll)['points']['1'] == delta['1']
    group = dict(edits=[change('1',known['1'],owner='Stale'),change('2',known['2'])])
    assert post(group)['held'] and post(group)['held']
    assert post(poll)['points']['2']==points['2']
    deletion = dict(edits=[change('2',known['2'])])
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(post,[deletion]*4))
    assert all(x==results[0] for x in results)
    deleted = post(poll)['points']['2']
    assert deleted['v'] is None and deleted['ephemeral_id']==results[0]['ack'][deletion['edits'][0]['id']]
    with db, db.cursor() as c:
        c.execute("SELECT count(*) FROM qcloud365.conflicts WHERE actor='sync-test'")
        assert c.fetchone()==(3,)
        c.execute("SELECT actor FROM qcloud365.history WHERE ephemeral_id=%s",(replies[0]['ack'][a['id']],))
        assert c.fetchall()==[('sync-test',)]
    db.close()
    print('PASS: deltas, concurrent retries, lost acknowledgment, atomic conflict, tombstone and IDs')
finally:
    call('/admin/devices',200,dict(action='revoke',id=device['id']))
