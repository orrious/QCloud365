"""First-run wizard. Only use inside the disposable Ubuntu container."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread

import psycopg2
from admin_smoke import setup_login, call, test_secret

assert os.environ['PGDATABASE'] == 'postgres'
assert os.environ['PGHOST'].startswith('/tmp/') and os.environ['PGHOST']==os.environ['REPLAY_DIR']
assert os.environ['PUBLIC_URL']=='https://127.0.0.1:8765'
admin_secret = secrets.token_urlsafe(22)
fallback_secret = secrets.token_urlsafe(22)
with psycopg2.connect('') as conn, conn.cursor() as c:
    c.execute("CREATE ROLE wizard_admin LOGIN SUPERUSER PASSWORD %s",(admin_secret,))
    c.execute("CREATE ROLE wizard_password LOGIN PASSWORD %s",(fallback_secret,))
    c.execute("CREATE ROLE wizard_trust LOGIN")


@contextmanager
def server(path, cert='wizard_app'):
    env = dict(os.environ,ONEQGIS_DATABASE_FILE=str(path),PGSSLROOTCERT='/tmp/test-tls/ca.crt',
               PGSSLCERT=f'/tmp/test-tls/{cert}.crt', PGSSLKEY=f'/tmp/test-tls/{cert}.key',
               PGPASSWORD=fallback_secret)
    with subprocess.Popen(['./oneqgis-server'],env=env,stdout=subprocess.PIPE,text=True) as proc:
        records=[]
        try:
            for line in proc.stdout:
                item=json.loads(line)
                records.append(item)
                if item['event']=='server.ready':
                    break
            else:
                raise AssertionError('Service failed during database setup')
            reader=Thread(target=lambda:records.extend(json.loads(line) for line in proc.stdout),daemon=True)
            reader.start()
            yield records
        finally:
            proc.terminate()
            proc.wait(timeout=12)
            reader.join()
        assert not any(admin_secret in str(r) or fallback_secret in str(r) for r in records)


def password(records, event):
    item, = [r for r in records if r['event']==event+'.setup_required']
    return item['setup_password']


with TemporaryDirectory() as work:
    path=Path(work)/'connection.json'
    config=dict(host='127.0.0.1',port='5432',database='oneqgis_wizard',user='wizard_app')
    url='/admin/database'
    with server(path) as records:
        page = call('/',200,auth=False)
        assert b'Welcome to oneQGIS' in page and b'Connect PostGIS' not in page and b'setupUser' not in page
        initial=password(records,'database')
        assert initial.encode() not in page
        call('/admin/setup/login',400,dict(initial=initial),auth=False,origin='https://other.invalid')
        call('/admin/setup/login',403,dict(initial='wrong'),auth=False)
        call('/admin/setup',403,dict(password=test_secret),auth=False)
        call('/v2/projects',503,auth=False)
        body=dict(config,provision=True,setupUser='wizard_admin',
                  setupPassword=admin_secret,createDatabase=True,createRole=True,events=True,maintenance='postgres')
        call(url,403,dict(body,initial=initial),auth=False)
        call(url,400,body,auth=False,origin='https://other.invalid')
        assert not path.exists()
        subprocess.run(['xvfb-run','-a','python3','tests/browser_smoke.py',os.environ['PUBLIC_URL']+'/'],
                       input=json.dumps(dict(body,initial=initial,newAdmin=test_secret)),text=True,check=True,timeout=25,
                       env=dict(os.environ,QTWEBENGINE_DISABLE_SANDBOX='1'))
        assert json.loads(path.read_text())==config and path.stat().st_mode & 0o777 == 0o600
        call(url,403,body,auth=False)
        assert not any(r['event']=='admin.setup_required' for r in records)
        call('/admin/setup/login',403,dict(initial=initial),auth=False)
        assert json.loads(call('/admin/settings',200))['catalog']['projects']==[]
    with server(path) as records:
        call('/admin/settings',200)
        assert not any(r['event'].endswith('.setup_required') for r in records)
    with psycopg2.connect('') as conn,conn.cursor() as c:
        c.execute("SELECT rolpassword IS NULL FROM pg_authid WHERE rolname='wizard_app'")
        assert c.fetchone()==(True,)
        c.execute("GRANT CREATE ON DATABASE oneqgis_wizard TO wizard_password, wizard_trust")
    for invalid in ('missing','wrong_identity'):
        with server(Path(work)/(invalid+'.json'),invalid) as records:
            cookie=setup_login(password(records,'database'))
            call(url,400,dict(config,provision=False),auth=False,cookie=cookie)
    with server(Path(work)/'existing.json') as records:
        initial=password(records,'database')
        cookie=setup_login(initial)
        call('/admin/setup/login',403,dict(initial=initial),auth=False)
        existing=dict(config,provision=False)
        page=call('/',200,auth=False,cookie=cookie)
        assert b'Connect PostGIS' in page and b'Mutual TLS' in page and b'id="initial"' not in page
        assert b'Welcome to oneQGIS' in call('/',200,auth=False)
        call(url,403,existing,auth=False,cookie=cookie+'x')
        call(url,403,existing,auth=False,cookie=cookie+'; '+cookie)
        call(url,400,dict(existing,provision=True,setupUser='wizard_admin',setupPassword='bad',
                          createDatabase=False,createRole=False,events=False),auth=False,cookie=cookie)
        # A matching PGPASSWORD and even a server-side trust rule must fail closed.
        for user in ('wizard_password','wizard_trust','wizard_admin'):
            call(url,400,dict(existing,user=user),auth=False,cookie=cookie)
        call(url,400,dict(existing,password='wrong'),auth=False,cookie=cookie)
        assert not json.loads(call(url,200,existing,auth=False,cookie=cookie))['adminSetup']
        call('/',401,auth=False,cookie=cookie)
        call('/admin/setup',403,dict(password='must-never-be-used'),auth=False,cookie=cookie)
        call('/admin/settings',200)
    with psycopg2.connect(dbname=config['database']) as conn,conn.cursor() as c:
        c.execute("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='oneqgis'")
        assert c.fetchone()==('wizard_app',)
        c.execute("SELECT evtname FROM pg_event_trigger WHERE evtname='oneqgis_schema_change'")
        assert c.fetchone()
print('PASS: welcome login, session enforcement, mTLS wizard, passwordless role, restart, wrong or missing certificate, password and trust rejection')
