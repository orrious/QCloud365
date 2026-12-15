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
                assert local.execute("SELECT qc_key FROM oneqgis_events WHERE kind='insert'").fetchone()==('code',)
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
        c.execute('SELECT count(*),count(*) FILTER (WHERE held) FROM oneqgis.project_history WHERE project=%s',(meta['id'],))
        assert c.fetchone()==(3,1)
    print('PASS: office, integration and viewer converge with one held collision and stable receipts')
print('PASS: project grants, source filtering, ticket replay, credentials, journals and stale revisions')

assert b'Timeline' in call('/timeline',200,auth=False)
endpoint = '/v2/projects/'+meta['id']
def timeline(body=None,who=office):
    return json.loads(call(endpoint+'/timeline',200,body or {},bearer=who))

def decide(issue,choice='proposal'):
    return dict(proposal=issue['id'],version=issue['version'],choice=choice,id=str(uuid4()))

call(endpoint+'/timeline',403,{},bearer=partial)
initial = timeline()
issue, = initial['conflicts']
assert issue['id']==conflict['id']
assert json.loads(call("/v2/projects",200,bearer=integrator))["pending"][meta["id"]]==[conflict["id"]]
assert not json.loads(call("/v2/projects",200,bearer=office))["pending"][meta["id"]]
decision = decide(issue,'proposal')
call(endpoint+'/resolve',403,decision,bearer=full)
receipt = call(endpoint+'/resolve',200,decision,bearer=office)
assert receipt==call(endpoint+'/resolve',200,decision,bearer=office)
call(endpoint+'/resolve',409,decide(issue),bearer=office)
assert not timeline()['conflicts']
style_now, = exchange(office,known)['changes']
assert ET.fromstring(style_now['xml']).get('width')=='2'
assert ET.fromstring(style_now['xml']).get('color')=='red'
road = next(s for s in meta['layers'] if s['table']=='Road network')
with closing(psycopg2.connect('')) as db,db.cursor() as c:
    with db:
        c.execute("""INSERT INTO survey_test."Road network"(code,name) VALUES ('test','old');
            INSERT INTO survey_test.parcels(name) VALUES ('second')""")
    point = timeline()['events'][0]['at']
    snap = timeline(dict(at=point))
    assert all(event["at"] < point for event in timeline(dict(before=point))["events"])
    assert all(s['features'] for s in snap['layers'])
    assert 'sensitive' not in snap['xml']
    with db:
        c.execute("""DELETE FROM survey_test."Road network" WHERE code='test'""")
    deleted = timeline()['events'][0]['at']
    edit = dict(id=str(uuid4()),uid='test',kind='update',changes=dict(name='restore'),rev=1)
    held = json.loads(call('/v2/layers/'+road['id']+'/sync',200,dict(client='offline',edits=[edit]),bearer=full))
    assert held['held']
    issue, = timeline()['conflicts']
    assert issue['rows'][0]['current'] is None
    call(endpoint+'/resolve',409,dict(decide(issue),version=[1]),bearer=office)
    call(endpoint+'/resolve',200,decide(issue),bearer=office)
    c.execute("""SELECT name FROM survey_test."Road network" WHERE code='test'""")
    assert c.fetchone()==('restore',)
    assert not timeline()['conflicts']
    for at,expected in [(point,[('old',)]),(deleted,[])]:
        data = call(endpoint+'/timeline',200,dict(at=at,download=True),bearer=office)
        with ZipFile(BytesIO(data)) as z,closing(sqlite3.connect(':memory:')) as local:
            assert b'readOnly="1"' in z.read('History.qgs')
            local.deserialize(z.read(road['id']+'.gpkg'))
            assert local.execute("SELECT name FROM features WHERE code='test'").fetchall()==expected
print('PASS: timeline boundaries, project and feature review, retry, restoration and historical packages')

action = dict(entry='geojson/snapshot',at=point)
call(endpoint+'/timeline',403,action,bearer=full)
call('/admin/plugins',200,dict(action='enable',key=action['entry']))
try:
    assert action['entry'] in timeline()['actions']
    assert timeline(action)['data']['counts'][road['id']]==1
    assert timeline(dict(action,at=deleted))['data']['counts'][road['id']]==0
    call(endpoint+'/timeline',403,action,bearer=partial)
finally:
    call('/admin/plugins',200,dict(action='disable',key=action['entry']))
print('PASS: opt-in timeline plugin uses the selected authorized snapshot')

# Conflicting proposals stay held, even when another editor has the latest revision.
def submit(name,rev):
    proposal = dict(edit,id=str(uuid4()),changes=dict(name=name),rev=rev)
    return json.loads(call('/v2/layers/'+road['id']+'/sync',200,
                      dict(client='office',edits=[proposal]),bearer=office))

assert submit('stale',1)['held']
assert submit('another',3)['held']
pending = timeline()['conflicts']
assert len(pending)==2
for item in pending:
    call(endpoint+'/resolve',200,decide(item,'current'),bearer=integrator)
pull = dict(client='other',known={},conflict=0)
state = json.loads(call('/v2/layers/'+road['id']+'/sync',200,pull,bearer=full))
assert state['features']['test']['v']['name']=='restore'
assert state['replaceConflicts'] and not state['conflicts']
print('PASS: subsequent proposals held, committed value preserved and badges cleared')

# A grouped proposal preserves command order even when keys lock in reverse.
with closing(psycopg2.connect('')) as db,db.cursor() as c:
    with db:
        c.execute("""INSERT INTO survey_test."Road network"(code,name) VALUES ('aaa','first')""")
    edits = [dict(edit,id=str(uuid4()),changes=dict(name='grouped')),
             dict(edit,id=str(uuid4()),uid='aaa',changes=dict(name='second'))]
    command = dict(client='offline',edits=edits)
    assert json.loads(call('/v2/layers/'+road['id']+'/sync',200,command,bearer=office))['held']
    issue, = timeline()['conflicts']
    assert issue['version']==[3,1]
    assert [row['base']['name'] for row in issue['rows']]==['old','first']
    assert [row['current']['name'] for row in issue['rows']]==['restore','first']
    resolution = decide(issue)
    with db:
        c.execute("""UPDATE survey_test."Road network" SET name='concurrent' WHERE code='aaa'""")
    call(endpoint+'/resolve',409,resolution,bearer=office)
    issue, = timeline()['conflicts']
    assert issue['version']==[3,2]
    resolution = decide(issue)
    receipt = call(endpoint+'/resolve',200,resolution,bearer=office)
    assert json.loads(receipt)['resolved']==[e['id'] for e in edits]
    assert receipt==call(endpoint+'/resolve',200,resolution,bearer=office)
    call(endpoint+'/resolve',409,resolution,bearer=integrator)
    call(endpoint+'/resolve',409,dict(resolution,choice='current'),bearer=office)
    assert not timeline()['conflicts']
    latest = timeline()["events"][0]["at"]
    assert len([e for e in timeline()["events"] if e["at"]==latest])>=3
    c.execute("""SELECT name FROM survey_test."Road network" ORDER BY code""")
    assert c.fetchall()==[('second',),('grouped',)]
print('PASS: grouped review preserves order, rejects stale versions and replays once')

# The same window provides baseline/current state, edits, leaves and tombstones.
call(endpoint+'/timeline',403,{'window':{}},bearer=partial)
for invalid in ({'bbox':[40,0,10,2]}, {'start':deleted,'end':point}):
    call(endpoint+'/timeline',400,{'window':invalid},bearer=office)
def road_events(data):
    return next(layer['events'] for layer in data['layers'] if layer['id']==road['id'])
window = timeline({'window':{'start':point,'end':deleted}})
assert (window['start'],window['end'])==(point,deleted)
assert all('sensitive' not in d['xml'] and 'readOnly="1"' in d['xml'] for d in window['designs'])
events = [e for e in road_events(window) if e['uid']=='test']
assert [e['kind'] for e in events]==['insert','delete']
assert json.loads(events[0]['value'])['name']=='old' and events[1]['value'] is None
with closing(psycopg2.connect('')) as db,db.cursor() as c:
    with db:
        c.execute("""INSERT INTO survey_test."Road network"(code,name,shape)
            VALUES('tile','inside',ST_GeomFromText('LINESTRING(-2000 0,2000 0)',3857))""")
    start=timeline()['events'][0]['at']
    with db:
        c.execute("""UPDATE survey_test."Road network" SET shape=ST_Translate(shape,50000,0),
            name='outside' WHERE code='tile'""")
    with db:
        c.execute("""UPDATE survey_test."Road network" SET shape=ST_Translate(shape,-50000,0),
            name='returned' WHERE code='tile'""")
    with db:
        c.execute("""DELETE FROM survey_test."Road network" WHERE code='tile'""")
area = timeline({'window':{'start':start,'bbox':[-.01,-.01,.01,.01]}})
events = [e for e in road_events(area) if e['uid']=='tile']
assert [e['kind'] for e in events]==['insert','leave','update','delete'],events
assert events[1]['value'] is None and events[3]['value'] is None
assert json.loads(events[0]['value'])['shape']['coordinates'][0][0]==-2000
print('PASS: authorized history windows, complete geometry, exits, reentry and deletion')

# One direct SQL transaction should yield one marker, even across the API page size.
with closing(psycopg2.connect('')) as db,db,db.cursor() as c:
    c.execute("""INSERT INTO survey_test."Road network"(code,name)
                 SELECT 'busy-'||i,'bulk' FROM generate_series(1,250) i""")
calendar = timeline({'calendar':True})
marker = calendar['events'][0]
assert marker['count']>=250 and 'ref' not in marker
details = timeline({'before':marker['before']})['events']
assert len([e for e in details if e['ref'].startswith('busy-')])==250
assert marker['at']==details[0]['at']
call(endpoint+'/timeline',403,{'calendar':True},bearer=partial)
print('PASS: calendar groups dense intervals and expands a complete 250-feature transaction')
