"""Exercise an unmodified Dex release over HTTPS in the disposable Ubuntu job."""
import base64
from contextlib import contextmanager
import hashlib
import html
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import bcrypt

assert os.environ['PGDATABASE'] == 'oneqgis_identity_test'
app = os.environ['PUBLIC_URL']
issuer = 'https://127.0.0.1:9452/dex'
callback = app+'/signin'
secret = secrets.token_urlsafe(32)
password = secrets.token_urlsafe(24)
email = 'test@example.invalid'


def request(url, data=None, headers=None):
    uri = urlsplit(url)
    assert uri.scheme == 'https' and uri.hostname == '127.0.0.1' and uri.port in (8765,9452)
    conn = HTTPSConnection(uri.hostname, uri.port, timeout=10)
    try:
        conn.request('GET' if data is None else 'POST',
                     uri.path+('?'+uri.query if uri.query else ''), data, headers or {})
        reply = conn.getresponse()
        return reply.status, reply.getheader('Location'), reply.read().decode()
    finally:
        conn.close()


def api(path, data=None, token=None, expected=200):
    headers = {'Content-Type':'application/json','X-oneQGIS':'signin','Origin':app}
    if token:
        headers['Authorization']='Bearer '+token
    status, _, body = request(app+path, None if data is None else json.dumps(data), headers)
    assert status == expected, (path,status)
    return json.loads(body)


def authorize(url):
    # Interact only with the disposable issuer's own login and consent forms.
    data = None
    for _ in range(12):
        assert url.startswith(issuer+'/')
        status, location, page = request(url, data, {'Content-Type':'application/x-www-form-urlencoded'})
        if status in (302,303):
            url = urljoin(url,location)
            if url.startswith(callback+'?'):
                values = parse_qs(urlsplit(url).query)
                assert 'code' in values
                return values
            data = None
        elif status == 200 and 'name="password"' in page:
            url = urljoin(url,html.unescape(re.search(r'<form method="post" action="([^"]+)"',page)[1]))
            data = urlencode(dict(login=email,password=password))
        elif status == 200 and 'name="approval"' in page:
            req = re.search(r'name="req" value="([^"]+)"',page)[1]
            data = urlencode(dict(req=html.unescape(req),approval='approve'))
        else:
            raise AssertionError(('Unexpected Dex response',status))
    raise AssertionError('No callback from Dex')


def provision_subject():
    # Obtain this fixture's provider-assigned subject before configuring the
    # allowlist. This bootstrap happens entirely outside the oneQGIS service.
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    params = dict(client_id='oneqgis', scope='openid', response_type='code', redirect_uri=callback,
                  state=secrets.token_urlsafe(), code_challenge=challenge, code_challenge_method='S256')
    code = authorize(issuer+'/auth?'+urlencode(params))
    assert code['state'] == [params['state']]
    basic = base64.b64encode(('oneqgis:'+secret).encode()).decode()
    data = urlencode(dict(code=code['code'][0],grant_type='authorization_code',
                          redirect_uri=callback,code_verifier=verifier))
    status, _, body = request(issuer+'/token', data, {
        'Content-Type':'application/x-www-form-urlencoded','Authorization':'Basic '+basic})
    assert status == 200
    status, _, userinfo = request(issuer+'/userinfo', headers={
        'Authorization':'Bearer '+json.loads(body)['access_token']})
    assert status == 200
    return json.loads(userinfo)['sub']


@contextmanager
def service(command,ready,env):
    with subprocess.Popen(command,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as proc:
        try:
            for _ in range(100):
                assert proc.poll() is None, command[0]+' exited during startup'
                try:
                    if request(ready)[0] == 200:
                        break
                except ConnectionRefusedError:
                    pass
                time.sleep(.1)
            else:
                raise AssertionError('Service readiness timeout')
            yield
        finally:
            proc.terminate()
            proc.wait(timeout=12)


with TemporaryDirectory() as directory:
    folder = Path(directory)
    config = folder/'config.yaml'
    config.write_text(json.dumps(dict(
        issuer=issuer,storage=dict(type='memory'),frontend=dict(dir='/tmp/web'),
        web=dict(https='127.0.0.1:9452',tlsCert=os.environ['TLS_CERT'],tlsKey=os.environ['TLS_KEY']),
        enablePasswordDB=True,
        staticPasswords=[dict(email=email,username='tester',userID='oidc-fixture',
                              hash=bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode())],
        staticClients=[dict(id='oneqgis',redirectURIs=[callback],name='oneQGIS',secret=secret)]
    )))
    roles = folder/'roles.json'
    secret_path = folder/'client-secret'
    secret_path.write_text(secret)
    env = dict(os.environ, NO_PROXY='127.0.0.1',no_proxy='127.0.0.1',ONEQGIS_SCHEMAS='survey',
               ONEQGIS_OIDC_ISSUER=issuer, ONEQGIS_OIDC_SCOPE='openid offline_access',
               ONEQGIS_OIDC_ROLES_FILE=str(roles), ONEQGIS_OIDC_SECRET_FILE=str(secret_path),
               ONEQGIS_OIDC_CA_FILE='/tmp/test-tls/ca.crt', ONEQGIS_OIDC_CLIENT_ID='oneqgis')
    with service(['/tmp/dex','serve',str(config)],issuer+'/.well-known/openid-configuration',env):
        roles.write_text(json.dumps({'users':{provision_subject():'oq_reader'}}))
        with service(['./oneqgis-server'],app+'/ready',env):
            start = api('/auth/start',{})
            code = authorize(start['url'])
            assert code['state']==[start['state']]
            handoff = api('/auth/complete',dict(code=code['code'][0],state=start['state'],verifier=start['verifier']))
            session = api('/auth/exchange',dict(code=handoff['code']))
            for _ in range(2):
                updated = api('/auth/refresh',dict(refresh=session['refresh']))
                assert updated['actor']==session['actor'] and updated['refresh']!=session['refresh']
                api('/auth/refresh',dict(refresh=session['refresh']),expected=401)
                api('/v2/layers',token=session['token'],expected=401)
                layer, = api('/v2/layers',token=updated['token'])['layers']
                assert layer['table']=='stops' and not layer['editable']
                session=updated
            api('/auth/logout',{},session['token'])
            api('/auth/refresh',dict(refresh=session['refresh']),expected=401)
            print('PASS: Dex HTTPS discovery, browser login, consent, PKCE, role mapping, two refreshes and logout')
