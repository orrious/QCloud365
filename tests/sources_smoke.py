"""Browse a read-only public project and opt in to tracking independent layers."""
import json
import sys
from contextlib import closing
import psycopg2
from admin_smoke import call

def settings():
    return json.loads(call('/admin/settings',200))

def layers(action,**kwargs):
    return json.loads(call('/admin/layers',200,dict(action=action,**kwargs)))

def public(items):
    return {item['table'] for item in items if item['schema']=='public' and 'database' not in item}

if 'prepare' in sys.argv:
    call('/admin/projects',200,dict(action='create',schema='survey_test',name='Source fixture',
                                   title='Original',description='',layers=[]))
    sys.exit()
if 'restart' in sys.argv:
    assert public(settings()['layers'])=={'sites'}
    assert any(item['schema']=='not_approved' for item in settings()['layers'])
    print('PASS: selected layers and approved schemas survive restart')
    sys.exit()

route='/admin/projects/sources'
call(route,401,{},auth=False)
assert 'public' in json.loads(call(route,200,{}))['schemas']
source,=json.loads(call(route,200,dict(schema='public')))['projects']
assert source['name']=='Survey' and source['schema']=='public'
call(route,403,dict(schema='oneqgis'))
assert 'public' not in settings()['catalog']['schemas']
copy=dict(action='import',schema='survey_test',name='Survey copy',source=source)
call('/admin/projects',403,dict(copy,schema='public'))
call('/admin/projects',409,dict(copy,source=dict(source,revision='0')))
projects=json.loads(call('/admin/projects',200,copy))['projects']
assert all(p['schema']!='public' for p in projects)
assert next(p for p in projects if p['name']=='Survey copy')['title']=='Original'
assert json.loads(call(route,200,dict(schema='public')))['projects']==[source]
print('PASS: public project can be imported without managing or writing its source schema')

assert 'public' in {s['name'] for s in settings()['layerSources']['schemas']}
call('/admin/layers',401,dict(action='browse',schema='public'),auth=False)
tables={t['table']:t for t in layers('browse',schema='public')['tables']}
assert 'TRIGGER' in tables['restricted']['reason'] and not tables['sites']['reason']
assert not public(settings()['layers'])
add=dict(action='add',schema='public',automatic=False,tables=[tables['sites']])
call('/admin/layers',401,add,auth=False)
call('/admin/layers',400,dict(add,tables=[tables['restricted']]))
call('/admin/layers',400,dict(add,tables=[dict(tables['sites'],table='unselected')]))
call('/admin/layers',403,dict(add,schema='oneqgis',automatic=True,tables=[]))
result=layers(**add)
assert public(result['layers'])=={'sites'},result['skipped']
assert any('no_key' in msg and 'primary key' in msg for msg in result['skipped'])
assert public(layers('scan')['layers'])=={'sites'}
with closing(psycopg2.connect('')) as db,db,db.cursor() as cur:
    cur.execute("SELECT count(*) FROM oneqgis.feature_history h JOIN oneqgis.layer l ON l.id=h.layer WHERE l.relation='public.sites'::regclass")
    assert cur.fetchone()==(1,)
assert any(s['schema']=='not_approved' for s in layers('add',schema='not_approved',automatic=True,tables=[])['layers'])
print('PASS: read-only preview, selected table tracking with SELECT and TRIGGER, diagnostics and schema opt-in')
