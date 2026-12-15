"""Real TLS, PKCE, signed ID tokens and PostgreSQL roles in an isolated CI cluster."""
import base64
from contextlib import closing
from io import BytesIO
from zipfile import ZipFile
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import ssl
import sys
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from uuid import uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
import psycopg2
from admin_smoke import call as admin, test_secret

assert os.environ['PGDATABASE'] == 'oneqgis_identity_test'
origin = os.environ['PUBLIC_URL']
issuer = 'https://127.0.0.1:9451/tenant'
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
public = key.public_key().public_numbers()
codes = {}


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip('=')


def encode(obj):
    return b64(json.dumps(obj).encode())


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, obj):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        payload = json.dumps(obj).encode()
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == '/tenant/.well-known/openid-configuration':
            self.send(dict(issuer=issuer, authorization_endpoint=issuer+'/authorize',
                           token_endpoint=issuer+'/token', jwks_uri=issuer+'/keys'))
        else:
            assert self.path == '/tenant/keys'
            self.send(dict(keys=[dict(kid='key1', alg='RS256', kty='RSA', use='sig',
                                      n=b64(public.n.to_bytes(256)), e='AQAB')]))

    def do_POST(self):
        assert self.path == '/tenant/token'
        p = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
        challenge, claims, invalid = codes.pop(p['code'][0])
        assert p['grant_type'] == ['authorization_code'] and p['client_id'] == ['desktop']
        assert p['redirect_uri'] == [origin+'/signin']
        assert b64(hashlib.sha256(p['code_verifier'][0].encode()).digest()) == challenge
        message = encode(dict(kid='key1', alg='RS256')) + '.' + encode(claims)
        sig = key.sign(message.encode(), padding.PKCS1v15(), hashes.SHA256())
        self.send(dict(id_token=message+'.'+b64(sig[::-1] if invalid else sig)))


def call(route, data=None, token=None, status=200):
    headers = {'Origin':origin, 'X-oneQGIS':'signin', 'Content-Type':'application/json'}
    if token:
        headers['Authorization'] = 'Bearer '+token
    req = Request(origin+route, headers=headers, data=json.dumps(data).encode() if data is not None else None)
    try:
        response = urlopen(req, timeout=8)
    except HTTPError as e:
        response = e
    with response:
        assert response.status == status, (route, response.status, status)
        return json.load(response)


def login(sub='person', groups=(), invalid=False, status=200, code_only=False, **overrides):
    start = call('/auth/start', {})
    query = parse_qs(urlsplit(start['url']).query)
    assert query['code_challenge_method'] == ['S256'] and query['scope'] == ['openid']
    assert query['state'] == [start['state']] and query['redirect_uri'] == [origin+'/signin']
    code = secrets.token_urlsafe()
    body = dict(code=code, state=start['state'], verifier=start['verifier'])
    now = int(time.time())
    claims = dict(iss=issuer, aud='desktop', iat=now, exp=now+300, sub=sub,
                  nonce=query['nonce'][0], groups=groups)
    codes[code] = (query['code_challenge'][0], dict(claims, **overrides), invalid)
    call('/auth/complete', dict(body, verifier='z'*43), status=401)
    result = call('/auth/complete', body, status=status)
    call('/auth/complete', body, status=401)
    if status != 200:
        return
    handoff = {'code':result['code']}
    call('/v2/layers', token=handoff['code'][4:], status=401)
    if code_only:
        return handoff['code']
    session = call('/auth/exchange', handoff)
    call('/auth/exchange', handoff, status=401)
    assert session['actor'] == result['actor'] and session['actor'].startswith('oidc:')
    return session


def clients():
    from replay import field
    with TemporaryDirectory() as tmp:
        home = Path(tmp)
        with ZipFile(BytesIO(admin('/plugins/oneQGIS-QGIS.zip',200))) as archive:
            archive.extractall(home/'qgis')
        subprocess.run([sys.executable, 'tests/oidc_qgis.py'], check=True, timeout=30,
                       input=login(code_only=True), text=True,
                       env=dict(os.environ, HOME=tmp, QT_QPA_PLATFORM='offscreen',
                                TEST_PLUGIN=str(home/'qgis')))
        field(home, [
            ('!!root.actions', 'root.signIn('+json.dumps(login(code_only=True))+')'),
            ('!!root.credential && root.layerChoices.length===1',
             'console.log("CHECK OIDC QField",root.layerChoices[0].table);root.signOut(root.credential)'),
            ('!root.credential','console.log("CHECK signed out")')
        ], ['CHECK OIDC QField stops','CHECK signed out'],
            archive=admin('/plugins/oneQGIS-QField.zip',200))


def check(db, setup):
    admin('/admin/setup',200,dict(initial=setup,password=test_secret),auth=False)
    admin('/admin/devices',403,dict(action='issue',actor='fake',editable=True))
    for client, name, marker in [('QGIS','plugin.py',b'OIDC = True'),
                                 ('QField','main.qml',b'bool oidc: true')]:
        with ZipFile(BytesIO(admin('/plugins/oneQGIS-'+client+'.zip',200))) as archive:
            script = archive.read('oneqgis/'+name)
            assert marker in script and origin.encode() in script and b'-oidc' in script
    with urlopen(origin+'/signin?code=not-a-real-code&state=example') as res:
        assert b'Continue to sign in' in res.read()
    for bad in [dict(exp=1), dict(iss='https://wrong'), dict(nonce='another'),
                dict(aud='another'), dict(invalid=True), dict(azp='someone')]:
        login(status=401, **bad)
    login('missing', status=403)
    login('unsafe', status=403)
    clients()
    user = login()
    reader = user['token']
    assert call('/projects', token=reader) == []
    layer, = call('/v2/layers', token=reader)['layers']
    assert not layer['editable']
    path = '/v2/layers/'+layer['id']+'/sync'
    change = dict(client='office', edits=[dict(id=str(uuid4()), kind='update', rev=1,
                  uid='1', changes=dict(name='Edited'))])
    call(path,change,reader,403)
    group = login('another', ['writers'])
    assert group['actor'] != user['actor']
    assert call('/v2/layers', token=group['token'])['layers'] == []
    writer = login(groups=['writers'])
    assert writer['actor'] == user['actor']
    token = writer['token']
    assert call('/v2/layers', token=token)['layers'][0]['editable']
    delete = dict(change, edits=[dict(change['edits'][0],kind='delete',changes={})])
    call(path,delete,token,403)
    receipt = call(path,change,token)
    sessions = json.loads(admin('/admin/settings',200))
    assert sessions['oidc'] and any(item['role']=='oq_reader' and item['pg_login'] for item in sessions['devices'])
    assert call(path,change,token) == receipt
    with db, db.cursor() as c:
        c.execute('SELECT name,edited_by FROM survey.stops')
        assert c.fetchone() == ('Edited','oq_combined')
        c.execute('SELECT actor FROM oneqgis.feature_history WHERE rev=2')
        assert c.fetchone()[0] == user['actor']
        c.execute("SELECT rolcanlogin FROM pg_roles WHERE rolname='oq_reader'")
        assert c.fetchone()[0]
        c.execute('REVOKE oq_updates FROM oq_combined')
    call('/v2/layers',token=token,status=403)
    call('/auth/logout',{},reader)
    call('/v2/layers',token=reader,status=401)
    print('PASS: OIDC signature, issuer, audience, nonce, PKCE, single use, role union, SQL actor, revocation')


with TemporaryDirectory() as folder, closing(psycopg2.connect('')) as db:
    with db, db.cursor() as c:
        c.execute('''CREATE ROLE oq_reader LOGIN;
            CREATE ROLE oq_updates NOLOGIN;
            CREATE ROLE oq_combined NOLOGIN;
            GRANT oq_reader,oq_updates TO oq_combined;
            CREATE SCHEMA survey;
            CREATE TABLE survey.stops (id integer PRIMARY KEY,name text, edited_by text,geom geometry(Point,3857));
            INSERT INTO survey.stops VALUES (1,'Start',NULL,ST_SetSRID(ST_Point(1,2),3857));
            CREATE FUNCTION survey.stamp() RETURNS trigger LANGUAGE plpgsql AS
                $$BEGIN NEW.edited_by:=current_user; RETURN NEW; END$$;
            CREATE TRIGGER stamp BEFORE UPDATE ON survey.stops FOR EACH ROW EXECUTE FUNCTION survey.stamp();
            GRANT USAGE ON SCHEMA survey TO oq_reader;
            GRANT SELECT ON survey.stops TO oq_reader;
            GRANT UPDATE ON survey.stops TO oq_updates;''')
    roles = Path(folder,'roles.json')
    roles.write_text(json.dumps(dict(users={'person':'oq_reader','unsafe':os.environ.get('USER','ubuntu')},
        groups={'writers':'oq_updates'}, combined=[dict(members=['oq_updates','oq_reader'],role='oq_combined')])))
    with HTTPServer(('127.0.0.1',9451), Provider) as httpd:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(os.environ['TLS_CERT'], os.environ['TLS_KEY'])
        httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
        Thread(target=httpd.serve_forever,daemon=True).start()
        env = dict(os.environ, NO_PROXY='127.0.0.1', no_proxy='127.0.0.1',
                   ONEQGIS_SCHEMAS='survey', ONEQGIS_OIDC_ISSUER=issuer,
                   ONEQGIS_OIDC_CA_FILE='/tmp/test-tls/ca.crt',
                   ONEQGIS_OIDC_CLIENT_ID='desktop', ONEQGIS_OIDC_ROLES_FILE=str(roles))
        with subprocess.Popen(['./oneqgis-server'], env=env, stdout=subprocess.PIPE, text=True) as proc:
            try:
                for line in proc.stdout:
                    record = json.loads(line)
                    event = record['event']
                    if event == 'admin.setup_required':
                        setup = record['setup_password']
                    assert event not in ('startup.failed','startup.database_error'), event
                    if event == 'server.ready':
                        break
                else:
                    raise RuntimeError('Server not ready')
                audit = []
                drain = Thread(target=lambda: audit.extend(proc.stdout), daemon=True)
                drain.start()
                check(db, setup)
            finally:
                proc.terminate()
                proc.wait(timeout=12)
                httpd.shutdown()
            drain.join()
            assert any(json.loads(line)['event'] == 'oidc.authenticated' for line in audit)
            assert not any('id_token' in line or 'oq1.' in line or 'code_verifier' in line for line in audit)
