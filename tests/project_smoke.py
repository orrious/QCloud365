"""Run after layer_smoke in the disposable Compose database."""
from contextlib import closing
from io import BytesIO
import json
import os
import sqlite3
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import psycopg2
from admin_smoke import call


def project(label='Route',subset=''):
    data = BytesIO()
    with ZipFile(data,'w') as archive:
        rows = []
        for i,table in enumerate(('Road network','parcels')):
            uri = f"""dbname='{os.environ['PGDATABASE']}' password='sensitive' table="survey_test"."{table}" (shape) sql={subset}"""
            rows.append(f'''<maplayer><id>layer{i}</id><layername>{label}</layername>
                <provider>postgres</provider><datasource>{uri}</datasource>
                <renderer-v2 type="singleSymbol"/></maplayer>''')
        archive.writestr('test.qgs','<qgis><projectlayers>'+''.join(rows)+'</projectlayers></qgis>')
    return data.getvalue()


def token(ids,actor='inspector'):
    payload = dict(action='issue',actor=actor,editable=True,layers=ids)
    return json.loads(call('/admin/devices',200,payload))['token']


with closing(psycopg2.connect('')) as db:
    with db,db.cursor() as c:
        c.execute("""CREATE TABLE survey_test.qgis_projects (name text PRIMARY KEY,metadata jsonb,content bytea);
            INSERT INTO survey_test.qgis_projects VALUES ('Plan','{}',%s),('Filtered','{}',%s)""",
                  (project(),project(subset='false')))
    ids = [s['id'] for s in json.loads(call('/admin/layers',200,dict(action='scan')))['layers']]
    assert len(ids)==2
    full,partial = token(ids),token(ids[:1])
    assert not json.loads(call('/v2/projects',200,bearer=partial))['projects']
    meta, = json.loads(call('/v2/projects',200,bearer=full))['projects']
    assert meta['name']=='Plan'
    path = '/v2/projects/'+meta['id']+'/'+meta['version']
    call(path+'/copy',403,bearer=partial)
    call('/v2/projects/'+meta['id']+'/publish',403,{},bearer=full)
    ticket = json.loads(call(path+'/tickets',200,{},bearer=full))['path']
    with ZipFile(BytesIO(call(ticket,200,auth=False))) as z:
        qgs, = [n for n in z.namelist() if n.endswith('.qgs')]
        assert b'sensitive' not in z.read(qgs)
        for spec in meta['layers']:
            with closing(sqlite3.connect(':memory:')) as local:
                local.deserialize(z.read(spec['id']+'.gpkg'))
                local.execute('INSERT INTO features("'+spec['key']+'",name) VALUES (?,?)',('code','New'))
                assert local.execute("SELECT qc_key FROM qc365_events WHERE kind='insert'").fetchone()==('code',)
    call(ticket,401,auth=False)
    with db,db.cursor() as c:
        c.execute("UPDATE survey_test.qgis_projects SET content=%s WHERE name='Plan'",(project('New'),))
    call(path+'/copy',403,bearer=full)
    updated, = json.loads(call('/v2/projects',200,bearer=full))['projects']
    assert updated['id']==meta['id'] and updated['version']!=meta['version']
    # Three independent clients use only the documented HTTP exchange.
    office,integrator = token(ids,'office'),token(ids,'integration')
    route = '/v2/projects/'+meta['id']+'/sync'
    def exchange(who,body):
        return json.loads(call(route,200,body,bearer=who))
    known = dict(known=updated['bases'])
    call(route,403,known,bearer=partial)
    assert exchange(full,known)['changes']==[]
    style = next(item for item in exchange(office,dict(known={}))['changes']
                 if item['layer']=='layer0' and item['section']=='renderer-v2')
    def change(name,value):
        node = ET.fromstring(style['xml'])
        node.set(name,value)
        return dict(style,id=str(uuid4()),before=style['xml'],xml=ET.tostring(node,encoding='unicode'))
    first = change('color','green')
    call(route,403,first,bearer=full)
    original = exchange(office,first)
    assert not original['held']
    assert not exchange(integrator,change('width','2'))['held']
    assert exchange(office,first)==original
    call(route,409,dict(first,xml='<renderer-v2/>'),bearer=office)
    conflict = change('color','red')
    held = exchange(integrator,conflict)
    assert held['held'] and held==exchange(integrator,conflict)
    for client in (full,office,integrator):
        delta, = exchange(client,known)['changes']
        node = ET.fromstring(delta['xml'])
        assert node.get('color')=='green' and node.get('width')=='2'
    with db.cursor() as c:
        c.execute('SELECT count(*),count(*) FILTER (WHERE held) FROM qcloud365.project_history WHERE project=%s',(meta['id'],))
        assert c.fetchone()==(3,1)
    print('PASS: office, integration and viewer converge with one held collision and stable receipts')
print('PASS: project grants, source filtering, ticket replay, credentials, journals and stale revisions')
