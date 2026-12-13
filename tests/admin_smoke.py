"""Check admin authentication and settings against the disposable demo stack."""
import base64
from io import BytesIO
from zipfile import ZipFile
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

base = os.getenv('PUBLIC_URL', 'http://127.0.0.1:8765').rstrip('/')
token = base64.b64encode(('admin:' + os.environ['ADMIN_PASSWORD']).encode()).decode()


def call(path, code, body=None, auth=True, origin=base):
    headers = {'X-QCloud365':'admin', 'Origin':origin, 'Content-Type':'application/json'}
    if auth:
        headers['Authorization'] = 'Basic ' + token
    if path == '/sync':
        headers['X-QCloud365'] = 'demo'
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
    assert b'Project settings' in call('/',200)
    for plugin in ('QField','QGIS'):
        route = '/plugins/QCloud365-' + plugin + '.zip'
        call(route,401,auth=False)
        with ZipFile(BytesIO(call(route,200))) as z:
            assert base.encode() in b''.join(z.read(f) for f in z.namelist())
    old = json.loads(call(path,200))
    pause = dict(name='Temporary catalog',enabled=False)
    call(path,400,pause,origin='https://example.invalid')
    call(path,400,dict(name=' ',enabled=True))
    try:
        call(path,200,pause)
        assert not json.loads(call(path,200))['enabled']
        assert json.loads(call('/projects',200))[0]['name']==pause['name']
        call('/sync',503,{})
    finally:
        call(path,200,dict(name=old['name'],enabled=old['enabled']))
    assert json.loads(call(path,200))['enabled']==old['enabled']
    print('PASS: admin login, settings, origin checks, pause and restore')
