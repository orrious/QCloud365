"""Run only against the disposable optional QGIS Server Compose stack."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import ZipFile

import psycopg2
from admin_smoke import call, base as origin


def project(color, tables=('stops','stations')):
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        rows = []
        for table in tables:
            uri = f"""dbname='{os.environ['PGDATABASE']}' table="survey_test"."{table}" (geom) sql="""
            rows.append(f'''<maplayer type="vector" geometry="Point" wkbType="Point">
              <id>{table}</id><layername>{table}</layername>
              <datasource>{uri}</datasource><provider>postgres</provider>
              <renderer-v2 type="singleSymbol"><symbols><symbol type="marker" name="0" alpha="1">
              <layer class="SimpleMarker" enabled="1"><Option type="Map">
                <Option name="name" type="QString" value="circle"/>
                <Option name="size" type="QString" value="6"/>
                <Option name="color" type="QString" value="{color}"/>
              </Option></layer></symbol></symbols></renderer-v2></maplayer>''')
        archive.writestr('demo.qgs', '<qgis version="3.40.15"><projectlayers>'
                         + ''.join(rows) + '</projectlayers></qgis>')
    return stream.getvalue()


def issue(actor, layers):
    return json.loads(call('/admin/devices', 200, dict(
        action='issue', actor=actor, editable=False, layers=layers)))


db = psycopg2.connect('')
with db, db.cursor() as c:
    c.execute('''CREATE SCHEMA survey_test;
        CREATE TABLE survey_test.stops (id integer PRIMARY KEY, geom geometry(Point,3857));
        CREATE TABLE survey_test.stations (id integer PRIMARY KEY, geom geometry(Point,3857));
        INSERT INTO survey_test.stops VALUES (1, ST_SetSRID(ST_Point(2,3),3857));
        INSERT INTO survey_test.stations VALUES (1, ST_SetSRID(ST_Point(8,7),3857));
        CREATE TABLE survey_test.qgis_projects (name text PRIMARY KEY,metadata jsonb,content bytea);
        INSERT INTO survey_test.qgis_projects VALUES ('Plan','{}',%s)''', (project('255,0,0,255'),))
layers = json.loads(call('/admin/layers', 200, dict(action='scan')))['layers']
ids = [s['id'] for s in layers]
assert len(ids) == 2
full, partial = issue('viewer', ids), issue('limited', ids[:1])
meta, = json.loads(call('/v2/projects', 200, bearer=full['token']))['projects']
page = origin + '/maps/' + meta['id']
base = page + '/wms'
assert b'Project map' in call('/maps/'+meta['id'],200,auth=False)
assert json.loads(call('/admin/settings',200))['maps']
assert json.loads(call("/admin/settings",200))["rendererMode"] == os.getenv("ONEQGIS_RENDERER_MODE", "bundled")
params = dict(REQUEST='GetMap', LAYERS='stops,stations', CRS='EPSG:3857',
              BBOX='0,0,10,10', WIDTH=256, HEIGHT=256)
legend = dict(REQUEST='GetLegendGraphic', LAYER='stops')


def render(query=params, token=full['token'], status=200, method='GET', suffix='', url=base):
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    req = Request(url + '?' + urlencode(query) + suffix, headers=headers, method=method)
    try:
        response = urlopen(req, timeout=25)
    except HTTPError as error:
        response = error
    with response:
        assert response.status == status, (response.status, status, query)
        assert 'no-store' in response.headers['Cache-Control']
        data = response.read()
        if status == 200:
            if query.get('REQUEST')=='GetCapabilities':
                assert response.headers['Content-Type']=='application/xml'
                return data
            assert response.headers['Content-Type'] == 'image/png' and data.startswith(b'\x89PNG')
            if query.get('REQUEST') == 'GetMap':
                assert data[16:24] == bytes.fromhex('0000010000000100')
        else:
            assert data.startswith(b'{') and b'PK' not in data
        return data


render(token=None, status=401)
render(token='invalid', status=401)
render(token=partial['token'], status=403)
render(legend, partial['token'], 403)
render(status=405, method='POST')
render(token=None,status=401,url=page)
render(dict(REQUEST='Preview'),status=403)
render(dict(REQUEST='Transaction'), status=403)
render(dict(params, MAP='/tmp/other.qgs'), status=400)
render(dict(params, SLD='external'), status=400)
render(dict(params, WIDTH=50000), status=400)
render(dict(params, LAYERS='qc_events_private'), status=403)
render(status=400, suffix='&layers=other')
render(status=403, url=page.rsplit('/', 1)[0] + '/00000000-0000-0000-0000-000000000000/wms')
render(status=400, suffix='&AT=now')
render(status=400, suffix='&AT=2025-01-01T00:00:00Z&at=2025-01-01T00:00:00Z')
render(token=None,status=401,query={},url=page+'/image')
caps = render(dict(REQUEST='GetCapabilities',SERVICE='WMS'))
assert b'<Name>stops</Name>' in caps and b'<Name>stations</Name>' in caps
assert base.encode() in caps and b'localhost' not in caps and b'qc_events' not in caps
auto = render({},url=page+'/image')
assert auto[16:24] == bytes.fromhex('0000050000000320')
print('PASS: map request limits, partial grants, project selection and write rejection')
first = render()
key = render(legend)
assert first != render(dict(params, LAYERS='stops'))
at = json.loads(call('/v2/projects/' + meta['id'] + '/timeline', 200, {}, bearer=full['token']))['now']
history = dict(params, AT=at)
assert render(history) == first
assert b'AT=' in render(dict(REQUEST='GetCapabilities',AT=at))
assert render(dict(at=at),url=page+'/image')==auto
with db, db.cursor() as c:
    c.execute('UPDATE survey_test.stops SET geom=ST_SetSRID(ST_Point(5,5),3857)')
moved = render()
assert moved != first
with db, db.cursor() as c:
    c.execute('UPDATE survey_test.qgis_projects SET content=%s', (project('0,0,255,255'),))
styled = render()
assert styled != moved and render(legend) != key
assert render({},url=page+'/image')!=auto
assert render(dict(at=at),url=page+'/image')==auto
with ThreadPoolExecutor(max_workers=4) as pool:
    assert list(pool.map(render, [history, params] * 3)) == [first, styled] * 3
render(history, partial['token'], 403)
with db, db.cursor() as c:
    c.execute('UPDATE survey_test.qgis_projects SET content=%s', (project('0,0,255,255',('stops',)),))
render(status=403)
assert b'<Name>stations</Name>' not in render(dict(REQUEST='GetCapabilities'))
assert b'<Name>stations</Name>' in render(dict(REQUEST='GetCapabilities',AT=at))
assert render(history)==first
call('/admin/devices', 200, dict(action='revoke', id=full['id']))
render(status=401)
render(history, status=401)
db.close()
print('PASS: live PNG, legend, SQL and style changes, isolated history, revocation')
