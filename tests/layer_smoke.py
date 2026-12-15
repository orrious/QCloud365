"""Run only against the disposable Compose CI database."""
import json
import time
import io
import sqlite3
from zipfile import ZipFile
from uuid import uuid4
from contextlib import closing
import psycopg2
from admin_smoke import call


def issue(ids, editable=True):
    return json.loads(call('/admin/devices',200,dict(action='issue',actor='inspector',
                                                      editable=editable,layers=ids)))['token']


def scan():
    return json.loads(call('/admin/layers',200,dict(action='scan')))['layers']


def change(key, kind, rev, **values):
    return dict(id=str(uuid4()),uid=key,kind=kind,rev=rev,changes=values)


def post(spec, data, token, code=200):
    return json.loads(call('/v2/layers/'+spec['id']+'/sync',code,dict(client='test',**data),bearer=token))


def run(db):
    with db, db.cursor() as c:
        c.execute("""
            CREATE SCHEMA survey_test;
            CREATE TABLE survey_test.stations (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                name text NOT NULL, priority integer DEFAULT 0 CHECK(priority>=0),
                shape geometry(Point,4326) NOT NULL);
            INSERT INTO survey_test.stations(name,shape) VALUES ('initial',ST_SetSRID(ST_Point(1,2),4326));
            CREATE TABLE survey_test."Road network" (
                code text PRIMARY KEY, name text, shape geometry(LineString,3857));
            CREATE TABLE survey_test.parcels (
                gid uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text, shape geometry(Polygon,4326));
            CREATE TABLE survey_test.no_key (shape geometry(Point,4326));
            CREATE TABLE survey_test.secret (id int PRIMARY KEY, shape geometry(Point,4326));
            ALTER TABLE survey_test.secret ENABLE ROW LEVEL SECURITY;
            CREATE SCHEMA not_approved;
            CREATE TABLE not_approved.private (id int PRIMARY KEY, shape geometry(Point,4326));
        """)
    call('/admin/layers',401,dict(action='scan'),auth=False)
    # No scan request or restart. New eligible tables must appear automatically.
    deadline = time.monotonic()+50
    while True:
        layers = json.loads(call('/admin/settings',200))['layers']
        if len(layers)==3 or time.monotonic()>deadline:
            break
        time.sleep(1)
    assert scan()==layers
    restricted = [dict(schema='survey_test',table='secret',forced=False,policies=0)]
    assert json.loads(call('/admin/settings',200))['rowSecuredLayers']==restricted
    assert json.loads(call('/admin/layers',200,dict(action='scan')))['rowSecuredLayers']==restricted
    tables = {s['table']:s for s in layers}
    assert set(tables)=={'stations','Road network','parcels'}, layers
    point = tables['stations']
    editor = issue([s['id'] for s in layers])
    reader = issue([point['id']], False)
    listed, = json.loads(call('/v2/layers',200,bearer=reader))['layers']
    assert listed['id']==point['id'] and not listed['editable']
    pull = dict(known={},conflict=0)
    post(point,pull,issue([]),403)
    post(dict(point,id="0"*36),pull,editor,403)
    post(dict(point,id="00000000-0000-0000-0000-000000000000"),pull,editor,403)
    post(point,dict(edits=[change('1','delete',1)]),reader,403)
    baseline = post(point,pull,reader)['features']
    assert baseline['1']['rev']==1 and baseline['1']['v']['name']=='initial'
    with db, db.cursor() as c:
        c.execute("UPDATE survey_test.stations SET name='SQL' WHERE id=1")
    with db.cursor() as c:
        c.execute('DELETE FROM survey_test.stations')
        db.rollback()
    independent = change('1','update',1,priority=4)
    result = post(point,dict(edits=[independent]),editor)
    assert not result['held'] and result['revisions']['1']==3
    row = post(point,pull,reader)['features']['1']
    assert row['v']['name']=='SQL' and row['v']['priority']==4
    assert post(point,dict(known={'1':3},conflict=0),reader)['features']=={}
    conflict = dict(edits=[change('1','update',1,name='stale')])
    held = post(point,conflict,editor)
    assert held['held'] and post(point,conflict,editor)==held
    assert len(post(point,pull,reader)['conflicts'])==1
    assert post(point,dict(edits=[change('1','update',3,priority=-1)]),editor)['held']
    assert post(point,pull,reader)['features']['1']==row
    # The second write fails. The first write, its trigger and its generated
    # key must all be absent from the held command's committed state.
    pending = change('offline','insert',0,name='transient',shape=dict(type='Point',coordinates=[0,0]))
    grouped = dict(edits=[pending,change('1','update',3,priority=-2)])
    failed = post(point,grouped,editor)
    assert failed['held'] and failed['keys']=={} and post(point,grouped,editor)==failed
    assert post(point,pull,reader)['features']=={'1':row}
    assert any(point['id'] in d['layers'] for d in json.loads(call('/admin/settings',200))['devices'])
    for name,coords,moved in [
        ('stations',[2,3],[4,5]),
        ('Road network',[[0,0],[10,20]],[[0,0],[11,21]]),
        ('parcels',[[[0,0],[2,0],[2,2],[0,0]]],[[[0,0],[4,0],[4,2],[0,0]]])
    ]:
        spec = tables[name]
        base = '/v2/layers/'+spec['id']
        call(base+'/copy',403,bearer=issue([]))
        ticket = json.loads(call(base+'/tickets',200,{},bearer=editor))['path']
        with ZipFile(io.BytesIO(call(ticket,200,auth=False))) as z:
            assert json.loads(z.read('layer.json'))['id']==spec['id']
            with closing(sqlite3.connect(':memory:')) as local:
                local.deserialize(z.read('features.gpkg'))
                assert local.execute("SELECT geometry_type_name,srs_id FROM gpkg_geometry_columns WHERE table_name='features'").fetchone()==(spec['shape'].upper(),spec['srid'])
                assert local.execute('SELECT count(*) FROM features').fetchone()[0]==int(name=='stations')
        call(ticket,401,auth=False)
        temp = str(uuid4())
        shape = dict(type=spec['shape'],coordinates=coords)
        edit = change(temp,'insert',0,name='new',shape=shape)
        insert = dict(edits=[edit])
        reply = post(spec,insert,editor)
        assert not reply['held'] and post(spec,insert,editor)==reply, reply
        key = reply['keys'][temp]
        assert (key!=temp) == spec['automatic']
        features = post(spec,pull,editor)['features']
        assert len(features)==(2 if name=='stations' else 1)
        assert features[key]['v']['shape']==shape and features[key]['ephemeral_id']==reply['ack'][edit['id']]
        update = dict(edits=[change(key,'update',1,shape=dict(type=spec['shape'],coordinates=moved))])
        assert post(spec,update,editor)['revisions'][key]==2
        assert post(spec,pull,editor)['features'][key]['v']['shape']['coordinates']==moved
        delete = dict(edits=[change(key,'delete',2)])
        assert post(spec,delete,editor)==post(spec,delete,editor)
        assert post(spec,pull,editor)['features'][key]['v'] is None
        post(spec,dict(edits=[dict(edit,changes={'name':'reused'})]),editor,409)
    # Malformed native requests must not poison a pooled connection.
    for bad in (True, -1, 2147483648, '1', None):
        post(point,dict(known={'1':bad},conflict=0),editor,400)
    post(point,dict(edits=[dict(independent,expected=[])]),editor,400)
    post(point,dict(edits=[independent,independent]),editor,400)
    assert post(point,pull,reader)['features']['1']==row

    # Two clients retry a single logical insert concurrently. The quoted text
    # key must round-trip in the JSON property name as well as in the receipt.
    from concurrent.futures import ThreadPoolExecutor
    road = tables['Road network']
    quoted = 'bridge "north" \\ 田'
    insert = dict(edits=[change(quoted,'insert',0,name='same')])
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: post(road,insert,editor),range(2)))
    assert replies[0]==replies[1] and not replies[0]['held']
    saved = post(road,pull,reader,403)
    assert not saved
    item = post(road,pull,editor)['features'][quoted]
    assert item['rev']==1 and item['ephemeral_id']==replies[0]['ack'][insert['edits'][0]['id']]
    no_op = dict(edits=[change(quoted,'update',1,name='same')])
    assert post(road,no_op,editor)['revisions'][quoted]==1
    assert not post(road,dict(edits=[change(quoted,'delete',1)]),editor)['held']
    with db, db.cursor() as c:
        c.execute("SELECT actor FROM oneqgis.feature_history WHERE layer=%s AND uid='1' ORDER BY rev",(point['id'],))
        assert [a for a, in c.fetchall()]==['oneqgis_app','oneqgis_app','inspector']
        c.execute("ALTER TABLE survey_test.stations ENABLE ROW LEVEL SECURITY")
        c.execute("ALTER TABLE survey_test.stations FORCE ROW LEVEL SECURITY")
        c.execute("CREATE POLICY station_visibility ON survey_test.stations USING (false)")
    post(point,pull,editor,403)
    report = json.loads(call('/admin/settings',200))
    assert report['rowSecuredLayers']==restricted+[dict(schema='survey_test',table='stations',forced=True,policies=1)]
    assert all(row['table']!='stations' for row in report['layers'])
    assert json.loads(call('/v2/layers',200,bearer=reader))=={'layers':[]}
    print('PASS: administrator-only RLS inventory and exclusion from sync')
    print('PASS: registered layers, grants, baseline, rollback, direct SQL, conflicts, generated keys, CRUD and retries')


with closing(psycopg2.connect('')) as db:
    run(db)
