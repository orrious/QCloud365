"""PostgreSQL 18 disposable restart, recovery and staged HBA integration tests."""
from pathlib import Path
import json
import os
import subprocess
import socketserver
import threading
from http.server import BaseHTTPRequestHandler
from unittest.mock import patch
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import psycopg2


def exercise(work,server,password,change_admin,secret,login,admin_secret,other_secret,manual=False):
    root=Path(work)/('manual' if manual else 'automated')
    assert root.is_relative_to('/tmp') and os.environ['REPLAY_DIR'].startswith('/tmp/')
    root.mkdir()
    data=root/'cluster'
    port='55439'
    log=root/'server.log'
    tls=Path('/tmp/test-tls')
    params=dict(port=port,host=str(root),dbname='postgres')
    def db():
        conn=psycopg2.connect(**params)
        conn.autocommit=True
        return conn
    def control(command,ok=True):
        result=subprocess.run(['pg_ctl','-D',str(data),'-w','-t','15','-l',str(log),command],
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if (result.returncode==0)!=ok:
            raise AssertionError('Unexpected pg_ctl result for '+command)
    subprocess.run(['initdb','-D',str(data),'--auth-local=peer','--auth-host=reject','--locale=C.UTF-8'],
                   stdout=subprocess.DEVNULL,check=True)
    hba=data/('custom access.conf' if manual else 'pg_hba.conf')
    hba.write_text('local all all peer\nhostssl all wizard_admin,wizard_other 127.0.0.1/32 scram-sha-256\nhost all all all reject\n')
    original=hba.read_bytes()
    original_tls=(tls/'server.crt').read_bytes()
    with (data/'postgresql.conf').open('a') as config:
        config.write(f"""
port={port}
unix_socket_directories='{root}'
listen_addresses='127.0.0.1'
ssl=on
ssl_cert_file='{tls}/server.crt'
ssl_key_file='{tls}/server.key'
""")
    overrides=data/'postgresql.auto.conf'
    if manual:
        with overrides.open('a') as auto:
            auto.write(f"hba_file = '{hba}'\nssl_ca_file = ''\n")
    backup=root/'original.conf'
    backup.write_bytes(overrides.read_bytes())
    (root/'original.hba').write_bytes(original)
    # A relative path must never be emitted. Exercise a failed start and restore
    # the stopped disposable cluster without any SQL access.
    # The relative file exists under PGDATA but the launching directory differs.
    (data/'relative-hba.conf').write_bytes(original)
    overrides.write_bytes(backup.read_bytes()+b"hba_file = 'relative-hba.conf'\n")
    with log.open('wb') as out:
        failed=subprocess.run(['postgres','-D',str(data)],cwd=root,stdout=out,stderr=out,timeout=10)
    assert failed.returncode!=0 and 'relative-hba.conf' in log.read_text()
    (root/'failed.conf').write_bytes(overrides.read_bytes())
    overrides.write_bytes(backup.read_bytes())
    control('start')
    try:
        conn=db()
        with conn.cursor() as c:
            c.execute("CREATE ROLE wizard_admin LOGIN SUPERUSER PASSWORD %s",(admin_secret,))
            c.execute("CREATE ROLE wizard_other LOGIN PASSWORD %s",(other_secret,))
            c.execute('CREATE TABLE marker AS SELECT 43 AS id')
            c.execute('GRANT SELECT ON marker TO wizard_other')
            c.execute('SELECT current_setting(\'hba_file\')')
            assert c.fetchone()[0]==str(hba)
        conn.close()
        def compatibility():
            with psycopg2.connect(dbname='postgres',host='127.0.0.1',port=port,user='wizard_other',
                                  password=other_secret,sslmode='verify-full',sslrootcert=str(tls/'ca.crt')) as other:
                with other.cursor() as cur:
                    cur.execute('SELECT id FROM marker')
                    assert cur.fetchone()==(43,)
        compatibility()
        path=root/'app.json'
        request=dict(auth='restart',host='127.0.0.1',port=port,database='stage_db',user='stage_client',
                     maintenance='postgres',setupUser='wizard_admin',setupPassword=admin_secret,
                     platform='docker',instance='example-18',backup=str(backup))
        def ask(action='check',expect=200,**more):
            payload=dict(request,action=action,confirmed=True) | more
            req=Request(os.environ['PUBLIC_URL']+'/admin/database',data=json.dumps(payload).encode(),
                        headers={'Origin':os.environ['PUBLIC_URL'],'Content-Type':'application/json',
                                 'Cookie':cookie,'X-oneQGIS':'admin'})
            try:
                response=urlopen(req,timeout=12)
            except HTTPError as error:
                response=error
            with response:
                result=json.load(response)
                assert all(value not in str(result) for value in [secret,admin_secret,other_secret,'PRIVATE KEY'])
                assert response.status==expect,(action,response.status,result.get('error'))
            return result.get('staged',result)
        def stage(view,action='perform',expect=200,**kwargs):
            return ask(action,expect,token=view['token'],**kwargs)
        def runsql(script):
            subprocess.run(['psql','-X','-q','-w','-h',str(root),'-p',port,'-d','postgres','-v','ON_ERROR_STOP=1'],
                           input=script,text=True,check=True,stdout=subprocess.DEVNULL)
        with server(path,'missing') as records:
            cookie=change_admin(password(records,'database'))
            ask(expect=400,instance='container;id')
            ask(expect=400,platform='restricted')
            ask(expect=400,cidr='10.0.0.0/8')
            ask(expect=400,user='replication')
            ask(expect=400,backup='relative')
            ask(expect=400,setupUser='wizard_other',setupPassword=other_secret)
            if not manual:
                control('stop')
                subprocess.run(['pg_ctl','-D',str(data),'-o',f'-c hba_file={hba}','-l',str(log),'start'],
                               check=True,stdout=subprocess.DEVNULL)
                assert 'external startup override' in ask(expect=400)['error']
                control('stop')
                control('start')
                runsql("ALTER SYSTEM SET ssl_ca_file='/tmp/test-tls/ca.crt';")
                assert 'Existing client CA' in ask(expect=400)['error']
                runsql('ALTER SYSTEM RESET ssl_ca_file;')
                backup.write_bytes(overrides.read_bytes())
            first=ask()
            assert first['step']==1 and not list(root.glob('app.json.*.staged.json'))
            assert ask()==first
            stage(first,expect=400,confirmed=False)
            identity=stage(first,'verify' if manual else 'perform')
            stage(first,expect=400)
            assert identity['step']==2 and not path.exists()
        if manual:
            def openssl(*args):
                subprocess.run(['openssl',*args],cwd=root,check=True,stderr=subprocess.DEVNULL)
            openssl('req','-x509','-newkey','rsa:2048','-nodes','-days','2','-subj','/CN=Stage-CA',
                    '-keyout','ca.key','-out','client-ca.crt','-addext','basicConstraints=critical,CA:TRUE')
            openssl('req','-newkey','rsa:2048','-nodes','-subj','/CN=stage_client','-keyout','client.key','-out','req')
            (root/'eku').write_text('extendedKeyUsage=clientAuth\n')
            openssl('x509','-req','-in','req','-CA','client-ca.crt','-CAkey','ca.key','-CAcreateserial',
                    '-days','1','-extfile','eku','-out','client.crt')
        # A fake supervisor accepts only a scoped JSON request. It does not have
        # permission to manage processes. The fixture controls its own restart.
        sock=str(root/'manager.sock')
        cluster=db()
        with cluster.cursor() as c:
            c.execute('SELECT system_identifier::text FROM pg_control_system()')
            identifier=c.fetchone()[0]
        cluster.close()
        management={'ONEQGIS_RECOVERY_SOCKET':sock,'ONEQGIS_RECOVERY_CLUSTER':identifier}
        with patch.dict(os.environ,management),server(path,'missing',import_dir=root if manual else None) as records:
            cookie=login(secret)
            assert ask()==identity
            hba.write_bytes(original+b'# Concurrent change\n')
            stage(identity,expect=400)
            hba.write_bytes(original)
            if manual:
                runsql(identity['commands'].split('SQL with the setup login\n')[1])
                public=root/'client-ca.crt'
                clean=public.read_bytes()
                public.write_bytes(clean+(root/'ca.key').read_bytes())
                stage(identity,'verify',400)
                public.write_bytes(clean)
            files=stage(identity,'verify' if manual else 'perform')
            assert files['step']==3 and str(data) in files['summary']
            config,=root.glob('app.json.*.staged.json')
            plan=json.loads(config.read_text())
            paths=plan['paths']
            assert all(Path(x).is_absolute() for x in paths.values())
            collision=Path(paths['rules'])
            collision.write_text('unrelated')
            stage(files,expect=400)
            assert collision.read_text()=='unrelated'
            collision.unlink()
            if manual:
                runsql(files['commands'])
            switch=stage(files,'verify' if manual else 'perform')
            assert switch['step']==4 and str(hba) in switch['sheet']
            assert all(p in switch['sheet'] for p in paths.values())
            assert all('PRIVATE KEY' not in Path(p).read_text() for p in paths.values())
            stage(switch,expect=400)
            ca=Path(paths['ca'])
            cert=ca.read_bytes()
            ca.write_text('bad')
            stage(switch,expect=400,recoverySaved=True)
            assert overrides.read_bytes()==backup.read_bytes()
            ca.write_bytes(cert)
            if manual:
                runsql(switch['commands'])
                time.sleep(.25)
            waiting=stage(switch,'verify' if manual else 'perform',recoverySaved=True)
            assert waiting['step']==5 and waiting['blocked'] and 'docker restart example-18' in waiting['commands']
            stage(waiting,expect=400)
            stage(waiting,'verify',400)
            recovery=ask('recovery')
            assert recovery['step']==7 and not recovery['manager']
            stage(recovery,'rescue',400)
            restored=stage(recovery,'restore')
            if restored['phase']=='restore_restart_required':
                control('restart')
                restored=stage(restored,'recovered')
            assert restored['phase']=='restored'
            conn=db()
            with conn.cursor() as c:
                c.execute("SELECT name,setting FROM pg_file_settings WHERE name IN ('hba_file','ssl_ca_file')")
                assert dict(c.fetchall())==plan['original']['prior']
            conn.close()
            waiting=stage(restored,recoverySaved=True)
            assert waiting['step']==5
            if manual:
                messages=[]
                class Handler(BaseHTTPRequestHandler):
                    def log_message(self,*args):
                        pass
                    def do_POST(self):
                        messages.append((self.path,self.rfile.read(int(self.headers['Content-Length']))))
                        self.send_response(202)
                        self.end_headers()
                with socketserver.UnixStreamServer(sock,Handler) as supervisor:
                    thread=threading.Thread(target=supervisor.serve_forever,daemon=True)
                    thread.start()
                    try:
                        assert ask()['manager']
                        waiting=stage(waiting)
                        assert waiting['phase']=='restart_requested'
                        stage(waiting,expect=400)
                    finally:
                        supervisor.shutdown()
                        thread.join()
                (endpoint,message),=messages
                assert endpoint=='/v1/postgresql' and not any(x.encode() in message for x in (secret,other_secret,admin_secret))
                assert json.loads(message)['cluster']==identifier and json.loads(message)['operation']=='restart'
            control('stop')
            # Simulate an invalid wrapper. Prove the saved recovery sheet is
            # still accessible and recover the prior startup settings offline.
            if not manual:
                wrapper=Path(paths['wrapper'])
                saved=wrapper.read_bytes()
                wrapper.write_text('invalid rule\n')
                control('start',False)
                assert ask('recovery')['sheet']==recovery['sheet']
                (root/'failed-wrapper.conf').write_bytes(overrides.read_bytes())
                overrides.write_bytes(backup.read_bytes())
                wrapper.write_bytes(saved)
                control('start')
                compatibility()
                restored=stage(ask('recovery'),'recovered')
                waiting=stage(restored,recoverySaved=True)
                control('stop')
            control('start')
            compatibility()
            verify=stage(waiting,'verify')
            assert verify['step']==6
            assert hba.read_bytes()==original and (tls/'server.crt').read_bytes()==original_tls
            if manual:
                runsql('ALTER ROLE stage_client LOGIN; GRANT CONNECT ON DATABASE stage_db TO stage_client;')
            complete=stage(verify,'verify' if manual else 'perform')
            assert complete['adminSetup'] is False
            assert json.loads(path.read_text())['auth']=='restart'
            for params2 in [dict(sslmode='disable'),dict(sslmode='verify-full',sslcertmode='disable'),
                            dict(sslmode='verify-full',sslcert=str(tls/'wrong_identity.crt'),sslkey=str(tls/'wrong_identity.key'))]:
                try:
                    psycopg2.connect(host='127.0.0.1',port=port,dbname='stage_db',user='stage_client',
                                     sslrootcert=str(tls/'ca.crt'),**params2).close()
                except psycopg2.OperationalError:
                    continue
                raise AssertionError('Unexpected runtime authentication')
        with server(path,'missing'):
            compatibility()
        print('PASS: staged HBA, prior overrides, recovery, compatibility, restart and fresh mTLS', 'manual' if manual else 'automatic')
    finally:
        if (data/'postmaster.pid').exists():
            control('stop')
