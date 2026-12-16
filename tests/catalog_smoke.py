"""Exercise native storage after project_smoke registers real tables."""
import json
import os
from io import BytesIO
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from zipfile import ZipFile
from xml.etree import ElementTree
from admin_smoke import base, call, token as admin_token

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

# File upload is binary with a short JSON line, so large project files do not
# require larger JSON limits on unrelated routes.
def upload(name,fmt,raw,status=200,authenticated=True):
    header=dict(name=name,action='import',format=fmt,schema='survey_test')
    headers={'Origin':base,'X-oneQGIS':'admin','Content-Type':'application/octet-stream'}
    if authenticated:
        headers['Authorization']='Basic '+admin_token
    req=Request(base+route+'/import',data=json.dumps(header).encode()+b'\n'+raw,headers=headers)
    try:
        res=urlopen(req,timeout=12)
    except HTTPError as error:
        res=error
    with res:
        assert res.status==status,(name,res.status,status)
        if status==200:
            assert json.load(res)['imported']

def stored():
    return {item['name']:item for item in json.loads(call('/admin/settings',200))['catalog']['projects']}

raw=b'<qgis><title>Imported map</title><projectMetadata><abstract>Survey</abstract></projectMetadata><projectlayers/></qgis>'
upload('Denied','qgs',raw,401,False)
upload('Invalid','qgs',b'<invalid/>',400)
upload('Invalid','qgz',b'bad zip',400)
upload('Invalid','qgs',raw.replace(b'<projectlayers/>',b'<projectlayers><maplayer><provider>ogr</provider><id>a</id></maplayer></projectlayers>'),400)
upload('Invalid','qgs',raw.replace(b'Survey',b'password=example'),400)
assert 'Invalid' not in stored() and 'Denied' not in stored()
upload('From XML','qgs',raw.replace(b'<projectlayers/>',b' '*70000+b'<projectlayers/>'))
upload('From XML','qgs',raw,409)
source=stored()['From XML']
assert source['title']=='Imported map' and source['description']=='Survey'
copy=dict(action='import',schema='survey_test',name='From database',source=source)
call(route,409,dict(copy,source=dict(source,revision='0')))
call(route,403,dict(copy,source=dict(source,schema='public')))
clone=save(copy)
assert clone['id']!=source['id'] and clone['title']==source['title'] and stored()['From XML']==source
call(route,409,copy)

def package(xml,filename='original.qgs'):
    data=BytesIO()
    with ZipFile(data,'w') as archive:
        archive.writestr(filename,xml)
    return data.getvalue()

xml=f"""<qgis><title>Roads</title><layer-tree-group><layer-tree-layer id="road"/></layer-tree-group>
<projectlayers><maplayer type="vector"><id>road</id><layername>Roads</layername><provider>postgres</provider>
<datasource>dbname='{os.environ['PGDATABASE']}' table="survey_test"."Road network" (shape) sql=</datasource>
<renderer-v2 type="singleSymbol"/><fieldConfiguration/><editforminitcode>removed()</editforminitcode>
</maplayer></projectlayers><relations/><projectCrs/><properties/></qgis>"""
upload('Invalid','qgz',package(xml,'../bad.qgs'),400)
upload('Invalid','qgz',package(xml.replace('Road network','unknown')),400)
upload('From archive','qgz',package(xml))
projects=json.loads(call('/v2/projects',200,bearer=token))['projects']
archived=next(p for p in projects if p['name']=='From archive')
assert len(archived['layers'])==1
with ZipFile(BytesIO(call('/v2/projects/'+archived['id']+'/'+archived['version']+'/copy',200,bearer=token))) as archive:
    document=ElementTree.fromstring(archive.read(next(n for n in archive.namelist() if n.endswith('.qgs'))))
    assert document.findtext('title')=='Roads'
    assert document.find('projectlayers/maplayer/renderer-v2').get('type')=='singleSymbol'
    assert document.find('projectlayers/maplayer/fieldConfiguration') is not None
    assert document.find('relations') is not None and document.find('projectCrs') is not None
for name in ('From XML','From database','From archive'):
    assert not save(dict(stored()[name],action='delete'))
print('PASS: QGS, QGZ and PostGIS imports, original preservation, validation, conflicts and synced styles')
