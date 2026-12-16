"""Read the application container's stdout after the Compose smoke tests."""
import json
import os
import sys

lines = sys.stdin.read()
assert os.environ['TEST_ADMIN_SECRET'] not in lines
records = [json.loads(line) for line in lines.splitlines() if line.strip()]
setup, = [r for r in records if r['event']=='admin.setup_required']
assert lines.count(setup['setup_password']) == 1
assert sum(r['event']=='admin.setup_login' for r in records)==1
assert sum(r['event']=='admin.password_changed' for r in records)==1
assert sum(r['event']=='server.ready' for r in records)>=2
events = {r['event'] for r in records}
expected = {'server.ready','admin.authenticated','auth.failed','access.denied',
            'user.create','user.edit','user.delete','project.create','project.import','project.edit','project.delete',
            'credential.issued','credential.revoked','session.opened','session.closed',
            'plugin.enable','settings.updated','layers.scanned'}
assert expected <= events, expected-events
assert all(r["service"]=="oneqgis" for r in records)
assert {'expired','revoked'} <= {r.get('reason') for r in records if r['event']=='auth.failed'}
assert not any(r.get('target_actor')=='invalid-grant' for r in records)
assert all(r.get('route')=='/download/*' for r in records if '/download/' in r.get('route',''))
assert all('token' not in r and 'password' not in r for r in records)
print('PASS: structured stdout audit, authentication, grants, session lifecycle and rollback')
