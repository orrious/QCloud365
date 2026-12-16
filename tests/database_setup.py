"""First-run wizard. Only use inside the disposable Ubuntu container."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import time
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import psycopg2

# Use literal shell-like text in both passwords for the real browser flow.
# The generated portion keeps each disposable test run independent.
os.environ['TEST_ADMIN_SECRET'] = secrets.token_hex(20) + '$USER${HOME}$$'
from admin_smoke import setup_login, call, test_secret

assert os.environ['PGDATABASE'] == 'postgres'
assert os.environ['PGHOST'].startswith('/tmp/') and os.environ['PGHOST']==os.environ['REPLAY_DIR']
assert os.environ['PUBLIC_URL']=='https://127.0.0.1:8765'
admin_secret = '$PGUSER${NAME}$$' + secrets.token_urlsafe(22) + '$'
fallback_secret = secrets.token_urlsafe(22) + "$Runtime$$"
with psycopg2.connect('') as conn, conn.cursor() as c:
    c.execute("CREATE ROLE wizard_admin LOGIN SUPERUSER PASSWORD %s",(admin_secret,))
    c.execute("CREATE ROLE wizard_password LOGIN PASSWORD %s",(fallback_secret,))
    c.execute("CREATE ROLE wizard_trust LOGIN")


@contextmanager
def server(path, cert='wizard_app', key=None, import_dir=None):
    env = dict(os.environ,ONEQGIS_DATABASE_FILE=str(path),PGSSLROOTCERT='/tmp/test-tls/ca.crt',
               PGSSLCERT=f'/tmp/test-tls/{cert}.crt', PGSSLKEY=str(Path('/tmp/test-tls') / f'{key or cert}.key'),
               PGPASSWORD=fallback_secret)
    if import_dir:
        env.update(PGSSLCERT=str(import_dir/'client.crt'),PGSSLKEY=str(import_dir/'client.key'))
    with subprocess.Popen(['./oneqgis-server'],env=env,stdout=subprocess.PIPE,text=True) as proc:
        records=[]
        reader=None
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
            if reader:
                reader.join()
        assert not any(secret in str(r) for r in records for secret in (admin_secret, fallback_secret, test_secret))


def password(records, event):
    item, = [r for r in records if r['event']==event+'.setup_required']
    return item['setup_password']


with TemporaryDirectory() as work:
    path=Path(work)/'connection.json'
    config=dict(host='127.0.0.1',port='5432',database='oneqgis_wizard',user='wizard_app')
    url='/admin/database'
    body=dict(config,setupUser='wizard_admin',setupPassword=admin_secret)
    existing=dict(body,action='check')

    def inspect(params, cookie):
        return json.loads(call(url,200,params,auth=False,cookie=cookie))

    def initialize(params, plan):
        return dict(params,action='initialize',plan=plan)

    def change_admin(initial, permanent=test_secret):
        cookie=setup_login(initial)
        form=call('/',200,auth=False,cookie=cookie)
        assert b'Set the admin password' in form and b'Connect PostGIS' not in form
        for params in (existing,dict(existing,action='initialize')):
            call(url,403,params,auth=False,cookie=cookie)
        for invalid in (initial,'short'):
            call('/admin/setup',400,dict(password=invalid),auth=False,cookie=cookie)
        req=Request(os.environ['PUBLIC_URL']+'/admin/setup',data=json.dumps(dict(password=permanent)).encode(),
                    headers={'Origin':os.environ['PUBLIC_URL'],'X-oneQGIS':'admin',
                             'Content-Type':'application/json','Cookie':cookie})
        with urlopen(req,timeout=5) as response:
            new=response.headers['Set-Cookie'].split(';')[0]
            assert new!=cookie and json.load(response)=={'databaseSetup':True}
        call(url,403,existing,auth=False,cookie=cookie)
        call('/admin/setup',403,dict(password='another-password'),auth=False,cookie=new)
        call('/admin/setup/login',403,dict(initial=initial),auth=False)
        return new

    # Read-only discovery works even before the certificate mount is ready.
    blocked=Path(work)/'blocked.key'
    blocked.touch(mode=0)
    for cert,key,message in [('missing','wizard_app','missing.crt'),('wizard_app','missing','missing.key'),
                             ('wizard_app',str(blocked.with_suffix('')),'Cannot read'),
                             ('wrong_identity','wizard_app','do not match')]:
        rejected=Path(work)/(cert+'-'+Path(key).name+'.config')
        with server(rejected,cert,key) as records:
            cookie=change_admin(password(records,'database'))
            checked=inspect(existing,cookie)
            assert not any(checked['plan'].values())
            assert len(checked['issues'])==1 and message in checked['issues'][0]
            if cert=='missing' or key=='missing':
                assert 'ONEQGIS_POSTGIS_CERT_DIR' in checked['issues'][0]
            call(url,400,initialize(existing,checked['plan']),auth=False,cookie=cookie)
            assert not rejected.exists()
    with psycopg2.connect('') as conn,conn.cursor() as c:
        c.execute("SELECT 1 FROM pg_database WHERE datname='oneqgis_wizard'")
        assert not c.fetchone()
        c.execute("SELECT 1 FROM pg_roles WHERE rolname='wizard_app'")
        assert not c.fetchone()
    limited_path=Path(work)/'limited.json'
    with server(limited_path) as records:
        cookie=change_admin(password(records,'database'))
        limited=dict(existing,setupUser='wizard_password',setupPassword=fallback_secret)
        checked=inspect(limited,cookie)
        for right in ('CREATEDB','CREATEROLE','superuser'):
            assert any(right in issue for issue in checked['issues'])
        call(url,400,initialize(limited,checked['plan']),auth=False,cookie=cookie)
        assert not limited_path.exists()
        # Trigger a real PostgreSQL 42501 in the disposable maintenance database.
        with psycopg2.connect('') as conn,conn.cursor() as c:
            c.execute('REVOKE SELECT ON pg_catalog.pg_database FROM PUBLIC')
        try:
            denied=json.loads(call(url,403,limited,auth=False,cookie=cookie))
            assert denied['reason']=='postgres_permission'
            assert '42501' in denied['error'] and 'setup login' in denied['error']
            assert all(secret not in str(denied) for secret in (admin_secret,fallback_secret,test_secret))
        finally:
            with psycopg2.connect('') as conn,conn.cursor() as c:
                c.execute('GRANT SELECT ON pg_catalog.pg_database TO PUBLIC')
        assert inspect(limited,cookie)==checked
    assert any(r.get('request_id')==denied['request_id'] and r.get('reason')=='postgres_permission'
               and r.get('sqlstate')=='42501' and r.get('setup_step') for r in records)
    with server(path) as records:
        page = call('/',200,auth=False)
        assert b'Welcome to oneQGIS' in page and b'Connect PostGIS' not in page and b'setupUser' not in page
        initial=password(records,'database')
        assert initial.encode() not in page
        call('/admin/setup/login',400,dict(initial=initial),auth=False,origin='https://other.invalid')
        call('/admin/setup/login',403,dict(initial='wrong'),auth=False)
        call('/admin/setup',403,dict(password=test_secret),auth=False)
        call('/v2/projects',503,auth=False)
        # Use the form's default maintenance database without injecting its value.
        call(url,403,dict(body,initial=initial),auth=False)
        call(url,400,body,auth=False,origin='https://other.invalid')
        assert not path.exists()
        subprocess.run(['xvfb-run','-a','python3','tests/browser_smoke.py',os.environ['PUBLIC_URL']+'/'],
                       input=json.dumps(dict(body,initial=initial,newAdmin=test_secret)),text=True,check=True,timeout=25,
                       env=dict(os.environ,QTWEBENGINE_DISABLE_SANDBOX='1'))
        assert not Path(str(path)+'.admin-pending').exists()
        assert json.loads(path.read_text())==config and path.stat().st_mode & 0o777 == 0o600
        call(url,403,body,auth=False)
        assert not any(r['event']=='admin.setup_required' for r in records)
        call('/admin/setup/login',403,dict(initial=initial),auth=False)
        assert json.loads(call('/admin/settings',200))['catalog']['projects']==[]
    with server(path) as records:
        call('/admin/settings',200)
        assert not any(r['event'].endswith('.setup_required') for r in records)
    with psycopg2.connect('') as conn,conn.cursor() as c:
        c.execute("SELECT to_regnamespace('oneqgis') IS NULL")
        assert c.fetchone()==(True,)
        c.execute("SELECT rolcanlogin AND rolpassword IS NULL FROM pg_authid WHERE rolname='wizard_app'")
        assert c.fetchone()==(True,)
        c.execute("GRANT CREATE ON DATABASE oneqgis_wizard TO wizard_password, wizard_trust")
    for invalid in ('missing','wrong_identity'):
        with server(Path(work)/(invalid+'.json'),invalid) as records:
            cookie=change_admin(password(records,'database'))
            checked=inspect(existing,cookie)
            assert all(checked['plan'].values())
            call(url,400,initialize(existing,checked['plan']),auth=False,cookie=cookie)
    with server(Path(work)/'existing.json') as records:
        initial=password(records,'database')
        cookie=change_admin(initial, fallback_secret)
        page=call('/',200,auth=False,cookie=cookie)
        assert b'Connect PostGIS' in page and b'Mutual TLS' in page and b'id="initial"' not in page
        assert b'Welcome to oneQGIS' in call('/',200,auth=False)
        invalid_session=json.loads(call(url,403,existing,auth=False,cookie=cookie+'x'))
        assert invalid_session['reason']=='setup_session' and 'PostgreSQL' not in invalid_session['error']
        wrong_host=Request(os.environ['PUBLIC_URL']+url,data=b'{}',headers={'Host':'wrong.invalid'})
        try:
            urlopen(wrong_host,timeout=5)
            raise AssertionError('Unexpected host accepted')
        except HTTPError as response:
            assert response.code==403 and json.load(response)['reason']=='request_origin'
        call(url,403,existing,auth=False,cookie=cookie+'; '+cookie)
        # Even a correctly configured runtime login cannot skip the setup account.
        for invalid in (dict(config,action='check'), dict(config,provision=False), dict(existing,setupUser=''),
                        dict(existing,user='wizard_admin'), dict(existing,setupUser=config['user']), dict(existing,setupPassword=''),
                        dict(existing,password='wrong'),dict(existing,action='initialize')):
            call(url,400,invalid,auth=False,cookie=cookie)
        for fields,hint in [(dict(setupPassword='bad'),b'Setup password'),
                            (dict(maintenance='no_such_database'),b'Maintenance database')]:
            failure=call(url,400,dict(existing,**fields),auth=False,cookie=cookie)
            assert hint in failure and b'Advanced connection settings' not in failure
        # A matching PGPASSWORD and even a server-side trust rule must fail closed.
        for user in ('wizard_password','wizard_trust'):
            params=dict(existing,user=user)
            checked=inspect(params,cookie)
            call(url,400,initialize(params,checked['plan']),auth=False,cookie=cookie)
        checked=inspect(existing,cookie)
        assert all(checked['plan'].values()) and not checked['issues']
        assert inspect(initialize(existing,checked['plan']),cookie)['existingAdmin']
        call('/',401,auth=False,cookie=cookie)
        call('/admin/setup',403,dict(password='must-never-be-used'),auth=False,cookie=cookie)
        call('/admin/settings',200)
    # An accessible database other than postgres can also be the starting point.
    alternate=Path(work)/'alternate.json'
    pending=Path(str(alternate)+'.admin-pending')
    with server(alternate) as records:
        initial=password(records,'database')
        old=change_admin(initial)
        assert pending.stat().st_mode & 0o777 == 0o600
        assert set(json.loads(pending.read_text()))=={'salt','verifier'}
        assert test_secret not in pending.read_text()
    with server(alternate) as records:
        assert not any('setup_password' in r for r in records)
        assert any(r['event']=='database.setup_resume' for r in records)
        assert json.loads(call(url,403,existing,auth=False,cookie=old))['reason']=='setup_session'
        call('/admin/setup/login',403,dict(initial=initial),auth=False)
        cookie=setup_login(test_secret)
        assert b'Connect PostGIS' in call('/',200,auth=False,cookie=cookie)
        create=dict(existing,database='oneqgis_second',maintenance=config['database'])
        checked=inspect(create,cookie)
        assert checked['plan']['roleExists'] and not checked['plan']['databaseExists']
        assert not checked['issues']
        call(url,400,initialize(create,dict(checked['plan'],databaseExists=True)),auth=False,cookie=cookie)
        assert inspect(create,cookie)==checked
        assert not inspect(initialize(create,checked['plan']),cookie)['existingAdmin']
        assert not pending.exists()
        call('/admin/settings',200)
        assert json.loads((Path(work)/'alternate.json').read_text())==dict(config,database='oneqgis_second')
    with psycopg2.connect(dbname=config['database']) as conn,conn.cursor() as c:
        c.execute("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='oneqgis'")
        assert c.fetchone()==('wizard_app',)
        c.execute("SELECT evtname FROM pg_event_trigger WHERE evtname='oneqgis_schema_change'")
        assert c.fetchone()
    # Password authentication must work with no client certificate on disk.
    with psycopg2.connect('') as conn,conn.cursor() as c:
        c.execute("SELECT rolpassword FROM pg_authid WHERE rolname='wizard_password'")
        original=c.fetchone()
    for mode,user in [('existing','wizard_password'),('create','wizard_new')]:
        path=Path(work)/('password-'+mode+'.json')
        params=dict(existing,auth=mode,user=user,database='login_'+mode)
        with server(path,'missing') as records:
            cookie=change_admin(password(records,'database'))
            if mode=='existing':
                call(url,400,params,auth=False,cookie=cookie)
                params['runtimePassword']=fallback_secret
                assert inspect(dict(params,user='no_such_role'),cookie)['issues']
                call(url,400,dict(params,database=config['database'],runtimePassword='wrong'),auth=False,cookie=cookie)
                call(url,400,dict(params,database=config['database'],user='wizard_trust'),auth=False,cookie=cookie)
            else:
                assert inspect(dict(params,user='wizard_password'),cookie)['issues']
                call(url,400,dict(params,runtimePassword='wrong'),auth=False,cookie=cookie)
            result=inspect(params,cookie)
            assert not result['issues'] and result['plan']['auth']==mode
            assert not path.exists() and not list(Path(work).glob(path.name+'.*.secret'))
            call(url,400,initialize(params,dict(result['plan'],auth='mounted')),auth=False,cookie=cookie)
            response=inspect(initialize(params,result['plan']),cookie)
            assert not response['existingAdmin']
            credential,=Path(work).glob(path.name+'.*.secret')
            assert credential.stat().st_mode & 0o777==0o600
            value=credential.read_text()
            assert (value==fallback_secret if mode=='existing' else len(value)==64)
            assert all(value not in str(r) for r in records)
            assert value not in path.read_text() and admin_secret not in path.read_text()
            assert value not in str(response) and value not in str(result)
            call('/admin/settings',200)
        with server(path,'missing') as records:
            call('/admin/settings',200)
    with psycopg2.connect('') as conn,conn.cursor() as c:
        c.execute("SELECT rolpassword FROM pg_authid WHERE rolname='wizard_password'")
        assert c.fetchone()==original
        c.execute("SELECT rolpassword LIKE 'SCRAM-SHA-256$%' AND NOT rolsuper AND NOT rolcreatedb "
                  "AND NOT rolcreaterole FROM pg_authid WHERE rolname='wizard_new'")
        assert c.fetchone()==(True,)
    print('PASS: existing and generated SCRAM logins, password preservation, secret isolation and restart')

    # All server file work below is confined to the throwaway CI cluster.
    data=Path(os.environ['REPLAY_DIR'])/'db'
    hba=data/'pg_hba.conf'
    old_hba=hba.read_bytes()
    local=psycopg2.connect('')
    local.autocommit=True
    def change_ca(value):
        with local.cursor() as c:
            c.execute('SHOW data_directory')
            assert Path(c.fetchone()[0])==data and str(data).startswith('/tmp/')
            if value:
                c.execute("ALTER SYSTEM SET ssl_ca_file = %s",(value,))
            else:
                c.execute("ALTER SYSTEM RESET ssl_ca_file")
            c.execute("SELECT pg_reload_conf()")
            for _ in range(60):
                time.sleep(.05)
                c.execute("SHOW ssl_ca_file")
                if c.fetchone()==(value,):
                    return
            raise AssertionError('CA reload failed')
    generated=Path(work)/'managed.json'
    params=dict(existing,auth='managed',database='certificate_test',user='wizard_generated')
    with server(generated,'missing') as records:
        cookie=change_admin(password(records,'database'))
        assert any('already has a client CA' in i for i in inspect(params,cookie)['issues'])
        change_ca('')
        assert inspect(dict(params,user='wizard_password'),cookie)['issues']
        assert inspect(dict(params,user='bad role'),cookie)['issues']
        checked=inspect(params,cookie)
        assert not checked['issues'] and not list(data.glob('oneqgis-*'))
        apply=initialize(params,checked['plan'])
        step=inspect(apply,cookie)
        assert not generated.exists() and hba.read_bytes()==old_hba and 'command' in step
        assert inspect(apply,cookie)==step
        assert len(list(data.glob('oneqgis-*.crt')))==1
        creds,=(item for item in Path(work).glob('managed.json.*') if item.is_dir())
        assert creds.is_dir() and creds.stat().st_mode & 0o777==0o700
        assert (creds/'client.key').stat().st_mode & 0o777==0o600
        assert all(b'PRIVATE KEY' not in f.read_bytes() for f in data.glob('oneqgis-*'))
        assert not any('PRIVATE KEY' in str(r) for r in records)
    with server(generated,'missing') as records:
        cookie=setup_login(test_secret)
        assert inspect(apply,cookie)==step
        lines=step['command'].splitlines()
        assert lines[0]=="docker exec -i -u postgres postgis sh -se <<'ONEQGIS_HBA'" and lines[-1]=='ONEQGIS_HBA'
        assert lines[1]=="file='"+str(hba)+"'"
        # Run the exact command body as the disposable PostgreSQL OS user.
        for _ in range(2):
            subprocess.run(['sh','-se'],input='\n'.join(lines[1:-1])+'\n',text=True,check=True)
        assert hba.read_bytes().split(b'\n',1)[1]==old_hba
        assert Path(step['backup']).read_bytes()==old_hba
        rules,=data.glob('oneqgis-*.conf')
        pristine=rules.read_bytes()
        rules.write_bytes(pristine+b'# Unexpected administrator change\n')
        call(url,400,apply,auth=False,cookie=cookie)
        assert rules.read_bytes()!=pristine
        with local.cursor() as c:
            c.execute('SHOW ssl_ca_file')
            assert c.fetchone()==('',)
        rules.write_bytes(pristine)
        assert inspect(apply,cookie)['adminSetup'] is False
        call('/admin/settings',200)
        with local.cursor() as c:
            c.execute("SELECT rolpassword IS NULL FROM pg_authid WHERE rolname='wizard_generated'")
            assert c.fetchone()==(True,)
    with server(generated,'missing') as records:
        call('/admin/settings',200)
    def certificate_login(**kwargs):
        return psycopg2.connect(host=params['host'],port=params['port'],user=params['user'],
                                dbname=params['database'],connect_timeout=3,
                                sslrootcert='/tmp/test-tls/ca.crt',**kwargs)
    with certificate_login(sslmode='verify-full',sslcert=str(creds/'client.crt'),
                           sslkey=str(creds/'client.key')) as verified,verified.cursor() as c:
        c.execute("SELECT system_user LIKE 'cert:%'")
        assert c.fetchone()==(True,)
    for invalid in [dict(sslmode='disable'),dict(sslmode='verify-full',sslcertmode='disable'),
                    dict(sslmode='verify-full',sslcert='/tmp/test-tls/wrong_identity.crt',
                         sslkey='/tmp/test-tls/wrong_identity.key')]:
        try:
            certificate_login(**invalid).close()
        except psycopg2.OperationalError:
            continue
        raise AssertionError('Expected PostgreSQL to reject invalid client authentication')
    hba.write_bytes(old_hba)
    change_ca('/tmp/test-tls/ca.crt')
    local.close()
    from staged_hba import exercise
    for manual in (False,True):
        exercise(work,server,password,change_admin,test_secret,setup_login,admin_secret,fallback_secret,manual)
    print('PASS: generated mTLS, staged include, admin command, retry, activation and restart')
print('PASS: literal dollar signs in admin and setup passwords, password before PostGIS, session rotation, restart, existing admin preservation, browser review and mTLS diagnostics')
