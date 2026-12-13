"""Exercise the optional worker against a disposable Compose database."""
import json
import time
import psycopg2
from admin_smoke import call

route = '/admin/plugins'
key = 'geojson/export'
output = route + '/' + key


def entry():
    return next(e for e in json.loads(call(route, 200))['plugins'] if e['key'] == key)


def control(action, code=200):
    call(route, code, dict(key=key, action=action))


def publication(previous, reason):
    for _ in range(60):
        current = entry()
        if current['job'] != previous and current['status'] != 'queued':
            assert current['reason'] == reason and current['status'] == 'done', current
            result = json.loads(call(output, 200))
            assert result['owner'] == 'survey-export' and result['job'] == current['job']
            assert result['data']['type'] == 'FeatureCollection'
            return result['job'], result['data']['features']
        time.sleep(.25)
    raise AssertionError(current)


call(route, 401, auth=False)
call(output, 401, auth=False)
call(route, 400, dict(key=key, action='enable'), origin='https://example.invalid')
assert not entry()['enabled']
control('run', 400)
previous = entry()['job']
control('enable')
try:
    control('run')
    previous, features = publication(previous, 'manual')
    assert len(features) == 2
    db = psycopg2.connect('')
    with db.cursor() as c:
        c.execute("DELETE FROM qcloud365.points WHERE uid='1'")
        db.rollback()
        assert entry()['job'] == previous
        with db:
            c.execute("UPDATE qcloud365.points SET status='Checked' WHERE uid='1'")
        previous, features = publication(previous, 'source.changed')
        assert features[0]['properties']['status'] == 'Checked'
        with db:
            c.execute('UPDATE qcloud365.project SET package=package')
        previous, _ = publication(previous, 'project.saved')
finally:
    control('disable')
with db, db.cursor() as c:
    c.execute("UPDATE qcloud365.points SET status='Open' WHERE uid='1'")
assert entry()['job'] == previous
db.close()
print('PASS: authenticated plugin controls, manual export, rollback, PostGIS, project save, disable')
