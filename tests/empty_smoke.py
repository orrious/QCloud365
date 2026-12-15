"""Exercise a fresh installation before adding the replay data."""
import json
import psycopg2
from admin_smoke import call

dashboard = json.loads(call('/admin/settings',200))
assert dashboard['name']=='oneQGIS' and dashboard['enabled']
assert not dashboard["maps"] and dashboard["rendererMode"]=="disabled"
call("/maps/00000000-0000-0000-0000-000000000000",404,auth=False)
assert dashboard['catalog']['projects']==dashboard['users']==dashboard['layers']==[]
assert dashboard['history']==dashboard['conflicts']==[]
assert dashboard['points']==dashboard['revisions']==dashboard['total']==0
for path in ('/','/timeline'):
    page = call(path,200)
    assert b'demo' not in page.lower() and b'#4caf50' in page and b'/* THEME */' not in page
for path in ('/admin/users','/admin/projects'):
    call(path,401,auth=False)
    call(path,400,{},origin='https://example.invalid')
    call(path,400,dict(action='bad'))
with psycopg2.connect('') as db,db.cursor() as c:
    c.execute('SELECT count(*) FROM oneqgis.project')
    assert c.fetchone()==(0,)
    c.execute('SELECT count(*) FROM oneqgis.timeline')
    assert c.fetchone()==(0,)
users='/admin/users'
account=dict(subject='field-test',role='',label='Field test',enabled=True)
item,=json.loads(call(users,200,dict(action='create',**account)))
call(users,409,dict(action='create',**account))
issue=dict(action='issue',actor=item['subject'],editable=True)
token=json.loads(call('/admin/devices',200,issue))['token']
assert json.loads(call('/projects',200,bearer=token))==[]
assert json.loads(call('/v2/projects',200,bearer=token))['projects']==[]
call('/oneQGIS.zip',403,bearer=token)
call('/tickets',403,{},bearer=token)
call('/sync',403,{},bearer=token)
disabled=dict(item,action='edit',enabled=False)
item,=json.loads(call(users,200,disabled))
call(users,409,disabled)
call('/projects',401,bearer=token)
call('/admin/devices',403,issue)
assert not json.loads(call(users,200,dict(item,action='delete')))
print('PASS: empty catalog after restart, protected management, no sample endpoints, user revocation')
