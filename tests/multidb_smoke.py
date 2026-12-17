"""Two mTLS databases with identical schema/table/key names and one shared project."""
from contextlib import closing
from io import BytesIO
import json
import sys
from uuid import uuid4
from zipfile import ZipFile
import psycopg2
from admin_smoke import call
from socket_peer import Peer

names=['Fellsmere','Appenine']
def settings():
    return json.loads(call('/admin/settings',200))
def layers():
    return {s['database']:s['id'] for s in settings()['layers'] if 'database' in s}
def admin(action,database,**kw):
    return json.loads(call('/admin/layers',200,dict(action=action,database=database,**kw)))
def issue(ids):
    return json.loads(call('/admin/devices',200,dict(action='issue',actor='mapper',editable=True,layers=ids)))['token']

if 'restart' in sys.argv:
    ids=layers()
    assert set(ids)==set(names) and len(set(ids.values()))==2
    token=issue(list(ids.values()))
    for name,expected in zip(names,['SQL','App edit']):
        row=json.loads(call('/v2/layers/'+ids[name]+'/sync',200,
                            dict(client='test',known={},conflict=0),bearer=token))['features']['1']
        assert row['v']['name']==expected and row['rev']==2
    print('PASS: linked databases and table identities survive service restart')
    sys.exit()
assert set(names)<=set(settings()['databases']['names'])
call('/admin/layers',403,dict(action='schemas',database='unlisted'),auth=True)
call('/admin/layers',401,dict(action='schemas',database=names[0]),auth=False)
for name in names:
    assert 'public' in [s['name'] for s in admin('schemas',name)['schemas']]
    items=admin('browse',name,schema='public')['tables']
    item=next(s for s in items if s['table']=='roads')
    assert not item['reason'],item
    with closing(psycopg2.connect(dbname=name)) as db, db.cursor() as cur:
        cur.execute("SELECT to_regclass('oneqgis.layer')")
        assert cur.fetchone()==(None,)
    assert admin('add',name,schema='public',tables=[item],automatic=False)['added']==1
    assert admin('add',name,schema='public',tables=[item],automatic=False)['added']==1
ids=layers()
assert set(ids)==set(names) and len(set(ids.values()))==2
with closing(psycopg2.connect('')) as db,db.cursor() as cur:
    cur.execute("SELECT to_regclass('public.roads')")
    assert cur.fetchone()==(None,)
print('PASS: mTLS discovery and idempotent registration of two independent public.roads tables')
project=dict(action='create',name='Two databases',title='Mixed map',description='',schema='survey_test',layers=list(ids.values()))
call('/admin/projects',200,project)
token=issue(list(ids.values()))
meta=next(p for p in json.loads(call('/v2/projects',200,bearer=token))['projects'] if p['name']==project['name'])
assert {s['database'] for s in meta['layers']}==set(names)
base='/v2/projects/'+meta['id']
with ZipFile(BytesIO(call(base+'/'+meta['version']+'/copy',200,bearer=token))) as package:
    assert all(key+'.gpkg' in package.namelist() for key in ids.values())
with closing(psycopg2.connect('')) as db,db.cursor() as cur:
    cur.execute("SELECT content FROM survey_test.qgis_projects WHERE name=%s",(project['name'],))
    archive=bytes(cur.fetchone()[0])
with closing(psycopg2.connect(dbname=names[0])) as db,db,db.cursor() as cur:
    cur.execute("INSERT INTO public.qgis_projects VALUES ('Shared','{}',%s)",(archive,))
source,=json.loads(call('/admin/projects/sources',200,dict(database=names[0],schema='public')))['projects']
call('/admin/projects',200,dict(action='import',schema='survey_test',name='From Fellsmere',source=dict(source,database=names[0])))
print('PASS: mixed-database project creation, both packaged layers and importing a project from Fellsmere')

def sync(name,**kw):
    return json.loads(call('/v2/layers/'+ids[name]+'/sync',200,dict(client='test',**kw),bearer=token))
def pull(name):
    return sync(name,known={},conflict=0)['features']['1']['v']['name']
assert [pull(name) for name in names]==names
call('/v2/layers/'+ids[names[1]]+'/sync',403,dict(client='test',known={},conflict=0),bearer=issue([ids[names[0]]]))
peer=Peer(token,project=meta['id'])
peer.expect('ready')
with closing(psycopg2.connect(dbname=names[0])) as db,db,db.cursor() as cur:
    cur.execute("UPDATE public.roads SET name='SQL' WHERE id=1")
peer.expect('layer',layer=ids[names[0]])
peer.close()
assert pull(names[0])=='SQL' and pull(names[1])==names[1]
edit=dict(id=str(uuid4()),uid='1',kind='update',rev=1,changes={'name':'App edit'})
result=sync(names[1],edits=[edit])
assert not result['held'] and sync(names[1],edits=[edit])==result
with closing(psycopg2.connect(dbname=names[1])) as db,db.cursor() as cur:
    cur.execute("SELECT name FROM public.roads WHERE id=1")
    assert cur.fetchone()==('App edit',)
history=json.loads(call(base+'/timeline',200,{},bearer=token))
assert {'layer:'+key for key in ids.values()}<={item['topic'] for item in history['events']}
print('PASS: mixed project grants, external SQL push, original database writes, durable retries and history')
