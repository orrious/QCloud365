"""Exercise the real WebSocket with separate active scopes for the same grants."""
from contextlib import closing
import json
import time
import psycopg2
from admin_smoke import call

from socket_peer import Peer

def issue(layers):
    payload = dict(action='issue',actor='observer',editable=False,layers=layers)
    return json.loads(call('/admin/devices',200,payload))


def online():
    return json.loads(call('/admin/settings',200))['connected']


ids = [s['id'] for s in json.loads(call('/admin/layers',200,dict(action='scan')))['layers']]
device = issue(ids)
token = device['token']
meta, = json.loads(call('/v2/projects',200,bearer=token))['projects']
project = Peer(token,project=meta['id'])
project.expect('ready')
road = next(s['id'] for s in meta['layers'] if s['table']=='Road network')
parcel = next(s['id'] for s in meta['layers'] if s['table']=='parcels')
standalone = Peer(token,layer=road)
standalone.expect('ready')
assert len(online())==2 and any(row['project']==meta['id'] for row in online())
denied = Peer(issue([road])['token'],project=meta['id'])
assert next(denied.events).code==1008
denied.sock.close()
with closing(psycopg2.connect('')) as db,db.cursor() as c:
    c.execute('INSERT INTO survey_test.parcels(name) VALUES (%s)',('discard',))
    db.rollback()
    with db:
        c.execute('INSERT INTO survey_test.parcels(name) VALUES (%s)',('commit',))
    project.expect('layer',layer=parcel)
    with db:
        c.execute("""INSERT INTO survey_test.qgis_projects SELECT 'Other',metadata,content
                     FROM survey_test.qgis_projects WHERE name='Plan'""")
    with db:
        c.execute("""INSERT INTO survey_test."Road network"(code,name) VALUES ('notify','test')""")
    for _ in range(5):
        with db:
            c.execute("""UPDATE survey_test."Road network" SET name=name WHERE code='notify'""")
    # The road is the next frame for both. No rollback, unrelated project or
    # unrelated feature notification should be queued ahead of it.
    project.expect('layer',layer=road)
    standalone.expect('layer',layer=road)
    with db:
        c.execute("""UPDATE survey_test.qgis_projects SET content=content||decode('00','hex')
                     WHERE name='Plan'""")
    project.expect('projects',project=meta['id'])
project.close()
deadline = time.monotonic()+3
while len(online())!=1 and time.monotonic()<deadline:
    time.sleep(.05)
assert online()[0]['layers']==[road] and len(online())==1
call('/admin/devices',200,dict(action='revoke',id=device['id']))
assert standalone.sock.recv(1024)==b''
standalone.sock.close()
print('PASS: scoped delivery, rollback, shared layer, grant checks, disconnect and revocation')
