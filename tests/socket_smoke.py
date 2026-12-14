"""Exercise the real WebSocket with separate active scopes for the same grants."""
from contextlib import closing
import json
import socket
import time
import psycopg2
from wsproto import WSConnection, ConnectionType
from wsproto.events import Request, AcceptConnection, TextMessage, CloseConnection, Ping
from admin_smoke import call


class Peer:
    def __init__(self,token,**scope):
        self.sock = socket.create_connection(('127.0.0.1',8765),timeout=4)
        self.ws = WSConnection(ConnectionType.CLIENT)
        self.send(Request(host='127.0.0.1:8765',target='/v2/events'))
        self.events = self.read()
        assert isinstance(next(self.events),AcceptConnection)
        self.send(TextMessage(data=json.dumps(dict(scope,token=token))))

    def send(self,event):
        self.sock.sendall(self.ws.send(event))

    def read(self):
        while True:
            data = self.sock.recv(4096)
            assert data,'socket closed unexpectedly'
            self.ws.receive_data(data)
            for event in self.ws.events():
                if isinstance(event,Ping):
                    self.send(event.response())
                else:
                    yield event

    def expect(self,kind,**fields):
        event = next(self.events)
        assert isinstance(event,TextMessage),event
        assert json.loads(event.data)==dict(fields,type=kind),event

    def close(self):
        self.send(CloseConnection(code=1000))
        assert isinstance(next(self.events),CloseConnection)
        self.sock.close()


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
