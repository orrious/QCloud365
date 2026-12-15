"""Check admin authentication and settings against the disposable demo stack."""
import base64
from io import BytesIO
from zipfile import ZipFile
import json
import os
import secrets
from urllib.error import HTTPError
from urllib.request import Request, urlopen

base = os.getenv('PUBLIC_URL', 'http://127.0.0.1:8765').rstrip('/')
test_secret = os.environ.get('TEST_ADMIN_SECRET') or secrets.token_hex(24)
token = base64.b64encode(('admin:' + test_secret).encode()).decode()


def setup_login(initial):
    req=Request(base+'/admin/setup/login',data=json.dumps(dict(initial=initial)).encode(),
                headers={'Origin':base,'X-oneQGIS':'admin','Content-Type':'application/json'})
    with urlopen(req,timeout=5) as response:
        cookie=response.headers['Set-Cookie']
        assert 'HttpOnly' in cookie and 'SameSite=Strict' in cookie and 'Max-Age=900' in cookie
        assert initial not in cookie and not json.load(response)
        if base.startswith('https:'):
            assert 'Secure' in cookie and cookie.startswith('__Host-')
        return cookie.split(';')[0]


def call(path, code, body=None, auth=True, origin=base, bearer=None, cookie=None):
    headers = {'X-oneQGIS':'admin', 'Origin':origin, 'Content-Type':'application/json'}
    if cookie:
        headers["Cookie"]=cookie
    if auth:
        headers['Authorization'] = 'Basic ' + (token if auth is True else auth)
    if bearer:
        headers['Authorization'] = 'Bearer ' + bearer
    if path in ('/sync','/v2/sync'):
        headers['X-oneQGIS'] = 'demo'
    req = Request(base+path, headers=headers, data=None if body is None else json.dumps(body).encode())
    try:
        response = urlopen(req, timeout=5)
    except HTTPError as e:
        response = e
    with response:
        assert response.status == code, (path,response.status,code)
        return response.read()


if __name__ == '__main__':
    path = '/admin/settings'
    call('/',401,auth=False)
    call(path,401,auth=False)
    page = call("/",200)
    assert b"Create project" in page and b"oneQGIS" in page
    assert b"oneQGIS" in call("/timeline",200)
    server_zip = '/plugins/oneqgis_server.zip'
    assert server_zip.encode() in page and b'QGIS Server Plugin' in page
    call(server_zip,401,auth=False)
    with ZipFile(BytesIO(call(server_zip,200))) as z:
        assert b'server=True' in z.read('oneqgis_server/metadata.txt')
        assert 'oneqgis_server/api.py' in z.namelist()
        assert all(name.startswith('oneqgis_server/') and not name.endswith('.key') for name in z.namelist())
    for plugin in ('QField','QGIS'):
        assert f"/plugins/oneQGIS-{plugin}.zip".encode() in page
        route = '/plugins/oneQGIS-' + plugin + '.zip'
        call(route,401,auth=False)
        with ZipFile(BytesIO(call(route,200))) as z:
            assert base.encode() in b''.join(z.read(f) for f in z.namelist())
            assert b'name=oneQGIS' in z.read('oneqgis/metadata.txt')
    for route in ('/projects', '/oneQGIS.zip'):
        call(route,401,auth=False)
        call(route,401)
    call('/sync',401,{},auth=False)
    call('/tickets',401,{},auth=False)
    device = '/admin/devices'
    issue = dict(action='issue', actor='reader', editable=False)
    call(device,401,issue,auth=False)
    call(device,400,issue,origin='https://example.invalid')
    import psycopg2
    from contextlib import closing
    # A token issued by the previous implementation must survive the upgrade.
    import hashlib
    import secrets
    previous = secrets.token_urlsafe(32)
    with closing(psycopg2.connect('')) as db, db, db.cursor() as cursor:
        cursor.execute("""INSERT INTO oneqgis.device(digest,actor,editable,expires_at)
                          VALUES (%s,'previous',false,now()+interval '1 hour') RETURNING id""",
                       (hashlib.sha256(previous.encode()).digest(),))
        previous_id, = cursor.fetchone()
    call('/projects',200,bearer=previous)
    call(device,200,dict(action='revoke',id=previous_id))
    call('/projects',401,bearer=previous)
    call(device,400,dict(issue,editable=1))
    call(device,400,dict(issue,layers=["not-registered"],actor="invalid-grant"))
    assert all(d["actor"]!="invalid-grant" for d in json.loads(call(path,200))["devices"])
    expired = json.loads(call(device,200,issue))
    with closing(psycopg2.connect('')) as db, db, db.cursor() as cursor:
        cursor.execute("UPDATE oneqgis.device SET expires_at=now()-interval '1 second' WHERE id=%s",
                       (expired['id'],))
    call('/projects',401,bearer=expired['token'])
    call('/sync',401,{},bearer=expired['token'])
    reader = json.loads(call(device,200,issue))
    key = reader['token']
    call(path,401,bearer=key)
    assert key.encode() not in call(path,200)
    ticket = json.loads(call('/tickets',200,{},bearer=key))['path']
    call(ticket.replace("oneQGIS.zip","QC-"+"0"*36+".zip"),401,auth=False)
    assert call(ticket,200,auth=False).startswith(b'PK')
    call('/oneQGIS.zip',200,bearer=key)
    call(ticket,401,auth=False)
    ticket = json.loads(call('/tickets',200,{},bearer=key))['path']
    sample = dict(client='QGIS',points={str(i):dict(rev=1,v=['Alex','Open',i,1]) for i in (1,2)})
    call('/sync',200,sample,bearer=key)
    sample['points']['1']['v'] = None
    call('/sync',403,sample,bearer=key)
    old = json.loads(call(path,200))
    pause = dict(name='Temporary catalog',enabled=False)
    call(path,400,pause,origin='https://example.invalid')
    call(path,400,dict(name=' ',enabled=True))
    call(path,400,dict(name="a"*65, enabled=True))
    call(path,400,dict(name="Valid", enabled=1))
    assert isinstance(old["history"], list) and isinstance(old["conflicts"], list)
    assert old["revisions"] >= len(old["history"])
    assert old["total"] >= len(old["conflicts"])
    try:
        unicode_name = "水"*64
        changed = json.loads(call(path,200,dict(name="  "+unicode_name+"  ",enabled=True)))
        assert changed["name"] == unicode_name
        call(path,200,pause)
        assert not json.loads(call(path,200))['enabled']
        assert json.loads(call('/projects',200,bearer=key))[0]['name']==pause['name']
        call('/sync',503,{},bearer=key)
    finally:
        call(path,200,dict(name=old['name'],enabled=old['enabled']))
    call(device,200,dict(action='revoke',id=reader['id']))
    call(ticket,401,auth=False)
    call('/projects',401,bearer=key)
    call('/sync',401,sample,bearer=key)
    assert json.loads(call(path,200))['enabled']==old['enabled']
    print('PASS: admin login, settings, origin checks, pause, device access, read-only sync, single-use downloads and revocation')
