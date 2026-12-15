"""Run against the disposable Compose database."""
from types import SimpleNamespace
import _oneqgis
from layers.pool import Pool

leases = Pool(1)
with leases.borrow() as db,db,db.cursor() as c:
    pid = db.get_backend_pid()
    c.execute("""SELECT current_database(),current_user,n.nspname FROM pg_namespace n
                 WHERE n.oid='oneqgis'::regnamespace""")
    assert c.fetchone()==("oneqgis","oneqgis_app","oneqgis")
    c.execute("SET application_name='previous-device'")
    c.execute('CREATE TEMP TABLE previous_device (id integer)')
    c.execute('SELECT pg_advisory_lock(365,9876)')
with leases.borrow() as db,db,db.cursor() as c:
    assert db.get_backend_pid()==pid
    c.execute("""SELECT current_setting('application_name'),to_regclass('previous_device'),
        EXISTS (SELECT FROM pg_locks WHERE pid=pg_backend_pid() AND locktype='advisory')""")
    name,temp,locked = c.fetchone()
    assert name!='previous-device' and temp is None and not locked
with leases.borrow() as db:
    db.close()
with leases.borrow() as db:
    assert db.get_backend_pid()!=pid
    db.close()
print('PASS: bounded connection reuse clears prior session state and replaces closed sockets')

# Alternate native and cursor-based requests on exactly one backend. A
# rejected operation must roll back before a native request can reuse it.
with leases.borrow() as db,db,db.cursor() as c:
    pid = db.get_backend_pid()
    c.execute('SELECT name FROM oneqgis.project')
    original, = c.fetchone()


def reject(cursor):
    cursor.execute("SELECT pg_backend_pid(), current_setting('lock_timeout'), current_setting('statement_timeout')")
    assert cursor.fetchone()==(pid,'3s','10s')
    cursor.execute("UPDATE oneqgis.project SET name='rollback test'")
    cursor.execute('SELECT pg_advisory_lock(365,9877)')
    raise ValueError('rejected')


request = SimpleNamespace(route=_oneqgis.route('POST','/admin/settings',[]),on_management=reject)
try:
    leases.execute(request,[],[])
    raise AssertionError('Failed operation was acknowledged')
except ValueError as exc:
    assert str(exc)=='rejected'

request.route = _oneqgis.route('POST','/v2/layers/unknown/sync',[])
request.payload = b'{}'
try:
    leases.execute(request,[],[])
    raise AssertionError('Expected authentication failure')
except _oneqgis.Unauthorized:
    pass

request.route = _oneqgis.route('GET','/ready',[])
assert leases.execute(request,[],[])==b'{}' and request.status==200
with leases.borrow() as db,db,db.cursor() as c:
    assert db.get_backend_pid()==pid
    c.execute("""SELECT name,EXISTS (SELECT FROM pg_locks WHERE pid=pg_backend_pid()
                 AND locktype='advisory') FROM oneqgis.project""")
    assert c.fetchone()==(original,False)
print('PASS: failed callback and native authorization roll back on the same pooled backend')
