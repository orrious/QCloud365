"""Exercise native storage after project_smoke registers real tables."""
import json
from io import BytesIO
from zipfile import ZipFile
from xml.etree import ElementTree
from admin_smoke import call

route='/admin/projects'
def save(body):
    rows=json.loads(call(route,200,body))['projects']
    return next((p for p in rows if p['name']==body['name']),None)

layers=[s['id'] for s in json.loads(call('/admin/settings',200))['layers']]
assert len(layers)==2
token=json.loads(call('/admin/devices',200,dict(actor='author',action='issue',layers=layers,editable=True)))['token']
def current():
    items=json.loads(call('/v2/projects',200,bearer=token))['projects']
    return next((p for p in items if p['name']==create['name']),None)

create=dict(action='create',schema='survey_test',name='New & empty',title='New map',description='A < B',layers=[])
call(route,403,dict(create,schema='public'))
call(route,400,dict(create,layers=['unknown']))
p=save(create)
assert p and not p['layers']
first=current()
assert first and not first['layers']
call(route,409,create)
edit=dict(p,action='edit',title='Edited map',layers=layers)
updated=save(edit)
call(route,409,edit)
call(route,409,dict(p,action='delete'))
meta=current()
assert meta['id']==first['id'] and meta['version']!=first['version'] and len(meta['layers'])==2
with ZipFile(BytesIO(call('/v2/projects/'+meta['id']+'/'+meta['version']+'/copy',200,bearer=token))) as package:
    xml=ElementTree.fromstring(package.read(next(n for n in package.namelist() if n.endswith('.qgs'))))
    assert xml.findtext('title')=='Edited map' and xml.findtext('projectMetadata/abstract')=='A < B'
    assert len(xml.findall('layer-tree-group/layer-tree-layer'))==2
updated=save(dict(updated,action='edit',layers=layers[:1]))
assert len(current()['layers'])==1
assert not save(dict(updated,action='delete'))
assert current() is None
call(route,409,create)
assert len(json.loads(call('/v2/layers',200,bearer=token))['layers'])==2
print('PASS: native project create, update, layer changes, stale writes and delete without dropping sources')
