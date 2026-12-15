"""Read the initial container log privately. Never echo either credential."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
import sys
import psycopg2
from admin_smoke import setup_login, call

def basic(value):
    return base64.b64encode(('admin:'+value).encode()).decode()

records = [json.loads(line) for line in sys.stdin if line.strip()]
setup, = [r for r in records if r['event']=='admin.setup_required']
initial = setup['setup_password']
password = os.environ['TEST_ADMIN_SECRET']
assert setup['expires_in_seconds']==900 and len(initial)==32 and password!=initial
page = call('/',200,auth=False)
assert b'Welcome to oneQGIS' in page and b'Set the admin password' not in page and initial.encode() not in page
for route in ('/admin/settings','/admin/events','/plugins/oneQGIS-QGIS.zip'):
    call(route,401,auth=basic(initial))
    call(route,401,auth=True)
route = '/admin/setup'
body = dict(password=password)
call('/admin/setup/login',403,dict(initial='incorrect'),auth=False)
call(route,403,dict(body,initial=initial),auth=False)
cookie=setup_login(initial)
call('/admin/setup/login',403,dict(initial=initial),auth=False)
assert b'Set the admin password' in call('/',200,auth=False,cookie=cookie)
assert b'Welcome to oneQGIS' in call('/',200,auth=False)
call(route,400,body,auth=False,origin='https://unrelated.example')
call(route,403,dict(body,initial='incorrect'),auth=False)
call(route,400,dict(body,password=initial),auth=False,cookie=cookie)
call(route,400,dict(body,password='short'),auth=False,cookie=cookie)

# A retry or racing browser cannot overwrite a password once claimed.
def submit(i):
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError
    from admin_smoke import base
    req = Request(base+route, data=json.dumps(body).encode(), headers={
        'Origin':base,'X-oneQGIS':'admin','Content-Type':'application/json','Cookie':cookie})
    try:
        with urlopen(req,timeout=10) as response:
            return response.status
    except HTTPError as exc:
        return exc.code

with ThreadPoolExecutor(max_workers=2) as pool:
    assert sorted(pool.map(submit,range(2)))==[200,403]
call(route,403,dict(body,password='must-never-be-used'),auth=False,cookie=cookie)
call('/',401,auth=basic(initial))
call('/',401,auth=False)
assert b'Create project' in call('/',200)
with psycopg2.connect('') as db,db.cursor() as c:
    c.execute('SELECT octet_length(salt),octet_length(verifier) FROM oneqgis.admin_password')
    assert c.fetchall()==[(16,32)]
print('PASS: first login enforcement, protected routes, validation, concurrent setup and single use')
