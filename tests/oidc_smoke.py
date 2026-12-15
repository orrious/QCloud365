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
from urllib.parse import parse_qs, urlsplit, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from uuid import uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
import psycopg2
from admin_smoke import setup_login, call as admin, test_secret

assert os.environ['PGDATABASE'] == 'oneqgis_identity_test'
origin = os.environ['PUBLIC_URL']
issuer = 'https://127.0.0.1:9451/tenant'
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
public = key.public_key().public_numbers()
codes = {}
grants = {}
next_claims = {}
browser_logins = []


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
        if self.path.startswith('/tenant/authorize?'):
            query=parse_qs(urlsplit(self.path).query)
            assert query['redirect_uri']==[origin+'/signin']
            code=secrets.token_urlsafe()
            now=int(time.time())
            browser_logins.append(True)
            codes[code]=(query['code_challenge'][0],dict(iss=issuer,aud='desktop',iat=now,
                exp=now+300,sub='person',nonce=query['nonce'][0],groups=['writers']),False)
            self.send_response(302)
            self.send_header('Location',origin+'/signin?'+urlencode(dict(code=code,state=query['state'][0])))
            self.end_headers()
        elif self.path == '/tenant/.well-known/openid-configuration':
            self.send(dict(issuer=issuer, authorization_endpoint=issuer+'/authorize',
                           token_endpoint=issuer+'/token', jwks_uri=issuer+'/keys'))
        else:
            assert self.path == '/tenant/keys'
            self.send(dict(keys=[dict(kid='key1', alg='RS256', kty='RSA', use='sig',
                                      n=b64(public.n.to_bytes(256)), e='AQAB')]))

    def do_POST(self):
        assert self.path == '/tenant/token'
        p = parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())
        assert p['client_id'] == ['desktop']
        if p['grant_type'] == ['refresh_token']:
            claims = grants.pop(p['refresh_token'][0])
            claims.pop('nonce', None)
            claims.update(iat=int(time.time()), exp=int(time.time())+300)
            claims.update(next_claims)
            next_claims.clear()
            invalid = False
        else:
            challenge, claims, invalid = codes.pop(p['code'][0])
            assert p['grant_type'] == ['authorization_code']
            assert p['redirect_uri'] == [origin+'/signin']
            assert b64(hashlib.sha256(p['code_verifier'][0].encode()).digest()) == challenge
        message = encode(dict(kid='key1', alg='RS256')) + '.' + encode(claims)
        sig = key.sign(message.encode(), padding.PKCS1v15(), hashes.SHA256())
        reply = dict(id_token=message+'.'+b64(sig[::-1] if invalid else sig))
        if claims.get('renewable', True):
            reply['refresh_token'] = 'provider.'+secrets.token_urlsafe(32)
            grants[reply['refresh_token']] = claims
        self.send(reply)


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


def clients(db):
    from replay import field
    with TemporaryDirectory() as tmp:
        home = Path(tmp)
        with ZipFile(BytesIO(admin('/plugins/oneQGIS-QGIS.zip',200))) as archive:
            archive.extractall(home/'qgis')
        subprocess.run([sys.executable, 'tests/oidc_qgis.py'], check=True, timeout=30,
                       input=login(code_only=True, exp=int(time.time())+12), text=True,
                       env=dict(os.environ, HOME=tmp, QT_QPA_PLATFORM='offscreen',
                                TEST_PLUGIN=str(home/'qgis')))
        revoked=hidden=False
        def revoke(trace):
            nonlocal revoked,hidden
            if not hidden and b'CHECK external RLS' in trace:
                with db,db.cursor() as c:
                    c.execute("ALTER TABLE survey.stops ENABLE ROW LEVEL SECURITY")
                hidden=True
            if not revoked and b'CHECK external revoke' in trace:
                with db,db.cursor() as c:
                    c.execute('REVOKE SELECT ON survey.stops FROM oq_reader')
                revoked=True
        field(home, [
            ('!!root.actions', 'root.signIn('+json.dumps(login(code_only=True, exp=int(time.time())+12))+')'),
            ('!!root.credential && root.layerChoices.length===1',
             'root.initialAccess = root.credential'),
            ('!!root.credential && root.initialAccess!==root.credential',
             'console.log("CHECK OIDC QField",root.layerChoices[0].table);root.openLayer(root.layerChoices[0])'),
            ('root.layerSpec && root.status==="Synced" && !root.checkingAccess',
             'console.log("CHECK external RLS",root.pointsLayer.readOnly)'),
            ('root.pointsLayer && !primary.snapshot()["1"] && !primary.state().rev["1"] && primary.journalEnd()===0',
             'console.log("CHECK external revoke")'),
            ('!root.pointsLayer && !QfFileUtils.fileExists(QfFileUtils.absolutePath(qgisProject.fileName)+"/features.gpkg")',
             'console.log("CHECK removed");root.signOut(root.credential)'),
            ('!root.credential','console.log("CHECK signed out")')
        ], ['CHECK OIDC QField stops','CHECK external RLS true','CHECK removed','CHECK signed out'],on_trace=revoke,
            archive=admin('/plugins/oneQGIS-QField.zip',200))
        with db,db.cursor() as c:
            c.execute('GRANT SELECT ON survey.stops TO oq_reader; ALTER TABLE survey.stops DISABLE ROW LEVEL SECURITY')


def browser(token):
    headers = {'Origin':origin, 'X-oneQGIS':'signin', 'Authorization':'Bearer '+token}
    req = Request(origin+'/auth/browser',data=b'{}',headers=headers)
    with urlopen(req) as res:
        cookie = res.headers['Set-Cookie']
        assert cookie.startswith('__Host-oneQGIS=')
        assert all(v in cookie for v in ('Secure','HttpOnly','SameSite=Lax','Path=/'))
        return cookie.split(';')[0]


def policies(db, token, other, layer):
    import sqlite3
    lid = layer['id']
    route = '/v2/layers/'+lid
    pull = dict(client='field',known={},conflict=0)
    def sql(command, args=None):
        with db,db.cursor() as c:
            c.execute(command,args)
    def inventory():
        return call('/v2/access',dict(layers={lid:['1','2']}),token)['layers'][lid]
    project = BytesIO()
    with ZipFile(project,'w') as archive:
        archive.writestr('plan.qgs',f"""<qgis><projectlayers><maplayer><id>stops</id>
            <layername>Stop locations</layername><provider>postgres</provider>
            <datasource>dbname='{os.environ['PGDATABASE']}' table="survey"."stops" (geom) sql=</datasource>
            </maplayer></projectlayers></qgis>""")
    sql("INSERT INTO survey.qgis_projects VALUES ('Plan','{}',%s)",(project.getvalue(),))
    sql("""INSERT INTO survey.stops VALUES (2,'Hidden',NULL,ST_SetSRID(ST_Point(10,20),3857));
        ALTER TABLE survey.stops ENABLE ROW LEVEL SECURITY;
        ALTER TABLE survey.stops FORCE ROW LEVEL SECURITY;
        CREATE POLICY by_role ON survey.stops USING (current_user='oq_combined' AND id=1)
        WITH CHECK (name<>'Rejected')""")
    spec, = call('/v2/layers',token=token)['layers']
    assert spec['rls']
    assert inventory()['remove']==['2']
    assert set(call(route+'/sync',pull,token)['features'])=={'1'}
    assert call(route+'/sync',pull,login()['token'])['features']=={}
    path = '/v2/projects/'
    meta, = call('/v2/projects',token=token)['projects']
    timeline = path+meta['id']+'/timeline'
    calendar = call(timeline,dict(calendar=True),token)
    assert all(e.get('ref')!='2' for e in calendar['events'])
    at=calendar['now']
    if os.getenv('ONEQGIS_QGIS_SERVER_URL'):
        page = '/maps/'+meta['id']
        query = dict(REQUEST='GetMap',LAYERS='stops',CRS='EPSG:3857',WIDTH=256,HEIGHT=256,BBOX='0,0,25,25')
        cookie = browser(token)
        def image(url, status=200, auth=None):
            try:
                response = urlopen(Request(origin+page+url,headers=auth or {'Cookie':cookie}),timeout=20)
            except HTTPError as e:
                response = e
            with response:
                assert response.status == status, (url,status,response.status)
                if status == 401:
                    assert response.headers['WWW-Authenticate'].startswith('Bearer')
                if status == 200:
                    assert response.headers['Content-Type']=='image/png'
                return response.read()
        def wms(status=200):
            return [image('/wms?'+urlencode(params),status,{'Authorization':'Bearer '+token})
                    for params in (query,dict(query,AT=at))]
        image('/wms?'+urlencode(query),401)  # Browser cookies never authorize direct WMS.
        image('/image',401,{'Cookie':'unrelated=x'})
        image('/image',auth={'Cookie':cookie,'Authorization':'Basic YWRtaW46ZmFrZQ=='})
        image('/image?'+urlencode({'at':at}))
        image('/image')
        if os.getenv('ONEQGIS_TEST_BROWSER'):
            subprocess.run([sys.executable,'tests/browser_smoke.py',origin+page+'?'+urlencode(dict(at=at))],
                           env=dict(os.environ,QTWEBENGINE_DISABLE_SANDBOX='1'),check=True,timeout=25)
            assert len(browser_logins)==1
            print('PASS: historical URL resumes after browser PKCE, reload reuses the active session')
        first = wms()
        assert first[0]==first[1]
        admin('/auth/browser',403,{},origin='https://other.invalid',bearer=token)
    snapshot=call(timeline,dict(at=at),token)
    assert set(snapshot['layers'][0]['features'])=={'1'}
    assert {e['uid'] for e in call(timeline,dict(window={}),token)['layers'][0]['events']}=={'1'}
    req=Request(origin+route+'/copy',headers={'Authorization':'Bearer '+token})
    with urlopen(req) as res, ZipFile(BytesIO(res.read())) as z, closing(sqlite3.connect(':memory:')) as local:
        local.deserialize(z.read('features.gpkg'))
        assert local.execute('SELECT name FROM pragma_table_info("features")').fetchall()
        assert local.execute('SELECT qc_key FROM features').fetchall()==[('1',)]
        assert local.execute('SELECT qc_key FROM oneqgis_events').fetchall()==[('1',)]
    edit = dict(id=str(uuid4()),kind='update',rev=2,uid='1',changes=dict(name='Rejected'))
    def command(item):
        return dict(client='field',edits=[item])
    call(route+'/sync',command(edit),token,403)
    call(route+'/sync',command(dict(edit,uid='2',rev=1)),token,403)
    sql('ALTER POLICY by_role ON survey.stops USING (id=2)')
    if os.getenv('ONEQGIS_QGIS_SERVER_URL'):
        second = wms()
        assert second[0]==second[1] and first[0]!=second[0]
    assert inventory()['remove']==['1']
    delta=call(route+'/sync',dict(pull,known={'1':2}),token)
    assert delta['features']['1']==dict(v=None,rev=0,evict=True)
    assert delta['features']['2']['v']['name']=='Hidden'
    assert set(call(timeline,dict(at=at),token)['layers'][0]['features'])=={'2'}
    sql('REVOKE SELECT ON survey.stops FROM oq_reader')
    if os.getenv('ONEQGIS_QGIS_SERVER_URL'):
        wms(403)
    assert inventory()==dict(state='revoked')
    call(route+'/sync',pull,token,403)
    masked, = call('/v2/projects',token=token)['projects']
    assert masked['restricted']==1 and not masked['layers'] and 'stops' not in json.dumps(masked)
    assert call(timeline,dict(at=at),token)['layers']==[]
    submission = dict(command(dict(edit,changes=dict(name='Reviewed'))), proof=spec['reviewProof'])
    call(route+'/review',submission,other,403)
    result=call(route+'/review',submission,token)
    assert result['held'] and call(route+'/review',submission,token)==result
    sql('GRANT SELECT ON survey.stops TO oq_reader')
    assert not call(timeline,dict(calendar=True),token)['conflicts']
    sql('ALTER POLICY by_role ON survey.stops USING (id=1)')
    issue, = call(timeline,dict(calendar=True),token)['conflicts']
    assert issue['rows'][0]['current']['name']=='Edited'
    call(path+meta['id']+'/resolve',dict(id=str(uuid4()),proposal=issue['id'],
        choice='proposal',version=issue['version']),token)
    assert call(route+'/sync',pull,token)['features']['1']['v']['name']=='Reviewed'
    for i in range(6):
        sql('UPDATE survey.stops SET name=%s WHERE id=1',(str(i)+'X'*1024,))
    full = call(timeline,dict(window=dict(days=7)),token)
    short = call(timeline,dict(window=dict(days=7,maxBytes=5000)),token)
    assert full['start'] < short['start'] and len(json.dumps(short,separators=(',',':')).encode())<=5000
    assert short['layers'][0]['events'][-1]['value']==full['layers'][0]['events'][-1]['value']
    call(timeline,dict(window=dict(maxBytes=512)),token,400)
    sql("DELETE FROM survey.stops WHERE id=1")
    assert not call(timeline,dict(at=at),token)['layers'][0]['features']
    sql("INSERT INTO survey.stops(id,name) VALUES (1,'New occupant')")
    assert not call(timeline,dict(at=at),token)['layers'][0]['features']
    assert len(call(timeline,dict(window={}),token)['layers'][0]['events'])==1
    assert len([e for e in call(timeline,dict(calendar=True),token)['events'] if e.get('ref')=='1'])==1
    sql("ALTER TABLE survey.stops DISABLE ROW LEVEL SECURITY")
    sql("ALTER TABLE survey.qgis_projects ENABLE ROW LEVEL SECURITY")
    if os.getenv('ONEQGIS_QGIS_SERVER_URL'):
        wms(403)
        image('/image',403)
    assert call('/v2/projects',token=token)['projects']==[]
    call(timeline,dict(at=at),token,403)
    sql("CREATE POLICY view_plan ON survey.qgis_projects USING (name='Plan')")
    assert len(call('/v2/projects',token=token)['projects'])==1
    if os.getenv('ONEQGIS_QGIS_SERVER_URL'):
        logout = browser(login()['token'])
        req=Request(origin+'/auth/logout',data=b'{}',headers={'Cookie':logout,'X-oneQGIS':'signin','Origin':origin})
        with urlopen(req) as res:
            assert 'Max-Age=0' in res.headers['Set-Cookie']
        image('/image',401,{'Cookie':logout})
        print('PASS: cookie session, direct WMS challenge, live and historical RLS and revocation')
    print('PASS: current role RLS, external policy and ACL changes, sync, cache, snapshots and review')


def check(db, setup):
    admin('/admin/setup',200,dict(password=test_secret),auth=False,cookie=setup_login(setup))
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
    route='/admin/users'
    def user(body):
        return next(u for u in json.loads(admin(route,200,body)) if u['subject']=='managed')
    new=dict(action='create',subject='managed',role='oq_reader',label='Mapped reader',enabled=True)
    admin(route,403,dict(new,role='postgres'))
    item=user(new)
    assert item['login'] and item['enabled']
    admin(route,403,dict(item,action='login',login=False))
    with db,db.cursor() as c:
        c.execute('GRANT oq_reader TO CURRENT_USER WITH ADMIN OPTION')
    item=user(dict(item,action='login',login=False))
    assert not item['login']
    item=user(dict(item,action='login',login=True))
    assert item['login']
    active=login('managed')['token']
    item=user(dict(item,action='edit',role='oq_updates'))
    call('/v2/layers',token=active,status=401)
    assert not item['login']
    item=user(dict(item,action='edit',enabled=False))
    login('managed',groups=['writers'],status=403)
    admin(route,200,dict(item,action='delete'))
    login('managed',status=403)
    print('PASS: managed OpenID accounts, safe role selection, inherited login state and revocation')
    login('unsafe', status=403)
    clients(db)
    assert 'refresh' not in login(renewable=False)
    sample = login(groups=['writers'])
    assert 0 < sample['refresh_in'] < 300
    with db,db.cursor() as c:
        c.execute('SELECT sealed,key_hash FROM oneqgis.renewal')
        for sealed, key_hash in c.fetchall():
            assert 'provider.' not in sealed and sample['refresh'] not in (sealed,key_hash)
    def renew(session, status=200):
        return call('/auth/refresh',dict(refresh=session['refresh']),status=status)
    next_claims['groups'] = []
    updated = renew(sample)
    assert updated['actor']==sample['actor'] and updated['refresh']!=sample['refresh']
    assert updated['token']!=sample['token']
    renew(sample,401)
    call('/v2/layers',token=sample['token'],status=401)
    assert not call('/v2/layers',token=updated['token'])['layers'][0]['editable']
    next_claims['sub'] = 'other-user'
    renew(updated,401)
    call('/v2/layers',token=updated['token'],status=401)
    print('PASS: automatic refresh, credential rotation, replay denial, updated groups and subject binding')
    expiring = login()
    with db, db.cursor() as c:
        c.execute("UPDATE oneqgis.device SET expires_at=now()-interval '1 second' "
                  "WHERE digest=%s RETURNING id", (hashlib.sha256(expiring['token'].encode()).digest(),))
        sid, = c.fetchone()
    assert any(item['id']==sid and item['renewable_until'] for item in json.loads(admin('/admin/settings',200))['devices'])
    admin('/admin/devices',200,dict(action='revoke',id=sid))
    renew(expiring,401)
    with db, db.cursor() as c:
        c.execute('SELECT 1 FROM oneqgis.renewal WHERE session_id=%s',(sid,))
        assert not c.fetchall()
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
    policies(db,token,group['token'],layer)
    with db, db.cursor() as c:
        c.execute('REVOKE oq_updates FROM oq_combined')
    call('/v2/layers',token=token,status=403)
    call('/auth/logout',{},reader)
    renew(user,401)
    call('/v2/layers',token=reader,status=401)
    print('PASS: OIDC signature, issuer, audience, nonce, PKCE, single use, role union, SQL actor, revocation')


with TemporaryDirectory() as folder, closing(psycopg2.connect('')) as db:
    with db, db.cursor() as c:
        c.execute(Path('ci/ddl.sql').read_text())
        c.execute('''CREATE ROLE oq_reader LOGIN;
            CREATE ROLE oq_updates NOLOGIN;
            CREATE ROLE oq_combined NOLOGIN;
            GRANT oq_reader,oq_updates TO oq_combined;
            CREATE SCHEMA survey;
            CREATE TABLE survey.qgis_projects (name text PRIMARY KEY,metadata jsonb,content bytea);
            GRANT SELECT ON survey.qgis_projects TO oq_reader;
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
                   ONEQGIS_SCHEMAS='survey', ONEQGIS_PROJECT_SCHEMAS='survey', ONEQGIS_OIDC_ISSUER=issuer,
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
            assert not any('provider.' in line or 'refresh_token' in line or 'id_token' in line or 'oq1.' in line or 'code_verifier' in line for line in audit)
