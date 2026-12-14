"""Run against the disposable Compose database."""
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
