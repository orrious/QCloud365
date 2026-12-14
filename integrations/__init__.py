"""Server plugin host. Only deployment files can authorize containers and data flow."""
import http.client
import json
import logging
import re
import threading
from contextlib import closing
from pathlib import Path

import psycopg2
from psycopg2.extras import Json

ROOT = Path(__file__).parent
NAME = re.compile(r'[a-z][a-z0-9-]{0,47}')
TRIGGERS = {'manual', 'source.changed', 'project.saved', 'timeline'}
MAX_BYTES = 1024 * 1024


def load(directory):
    """Each entry consumes one owner's snapshot and publishes a separate one."""
    entries = {}
    sources = {}
    for path in sorted(Path(directory).glob('*/manifest.json')):
        spec = json.loads(path.read_text())
        plugin = spec['id']
        if spec['api'] != 1 or not NAME.fullmatch(plugin) or path.parent.name != plugin:
            raise ValueError(f'Invalid plugin identity or API in {path}')
        if not spec['entries']:
            raise ValueError(f'No entry points in {path}')
        for item in spec['entries']:
            name, source, owner, fmt = (item[k] for k in ('id','source','owner','format'))
            key = plugin + '/' + name
            if not all(NAME.fullmatch(s) for s in (name,source,owner,fmt)):
                raise ValueError(f'Invalid identifier in {key}')
            if key in entries or owner in sources or owner == 'gis':
                raise ValueError(f'Duplicate entry or reserved output owner in {key}')
            triggers = item['triggers']
            if not isinstance(triggers,list) or not triggers or not set(triggers) <= TRIGGERS:
                raise ValueError(f'Invalid triggers in {key}')
            if 'timeline' in triggers and (source!='gis' or triggers!=['timeline']):
                raise ValueError('Timeline actions require an isolated GIS entry')
            sources[owner] = source
            entries[key] = dict(plugin=plugin, entry=name, source=source, owner=owner,
                                format=fmt, triggers=triggers)
    for owner in sources:
        seen = set()
        while owner != 'gis':
            if owner in seen or owner not in sources:
                raise ValueError(f'Cycle or unknown source at {owner}')
            seen.add(owner)
            owner = sources[owner]
    return entries


def install(c, entries):
    c.execute((ROOT/'schema.sql').read_text())
    c.execute('UPDATE qcloud365.extension SET installed=false')
    for key, spec in entries.items():
        c.execute('''INSERT INTO qcloud365.extension AS e (key,spec,installed)
                     VALUES (%s,%s,true)
                     ON CONFLICT (key) DO UPDATE SET installed=true
                     WHERE e.spec=EXCLUDED.spec''', (key, Json(spec)))
        if not c.rowcount:
            raise ValueError(f'Changed contract for {key}. Use a new entry ID and owner.')

    c.execute('UPDATE qcloud365.extension SET enabled=false WHERE NOT installed')
    c.execute("""UPDATE qcloud365.job SET status='cancelled' WHERE status='queued'
                 AND entry IN (SELECT key FROM qcloud365.extension WHERE NOT installed)""")


def catalog(c):
    c.execute('''SELECT e.key, e.spec, e.enabled, j.id, j.reason, j.status, j.error,
                        e.latest IS NOT NULL
                 FROM qcloud365.extension e LEFT JOIN LATERAL
                 (SELECT * FROM qcloud365.job WHERE entry=e.key ORDER BY id DESC LIMIT 1) j ON true
                 WHERE e.installed ORDER BY e.key''')
    return [dict(key=k, **spec, enabled=enabled, job=job, reason=reason, status=status,
                 error=error, result=ready)
            for k,spec,enabled,job,reason,status,error,ready in c.fetchall()]


def control(c, payload):
    if not isinstance(payload, dict) or not isinstance(payload.get('key'),str):
        raise ValueError('Expected entry key')
    key, action = payload['key'], payload.get('action')
    c.execute('SELECT enabled,spec FROM qcloud365.extension WHERE installed AND key=%s FOR UPDATE',(key,))
    row = c.fetchone()
    if not row:
        raise ValueError('Unknown entry')
    enabled, spec = row
    if action in ('enable','disable'):
        c.execute('UPDATE qcloud365.extension SET enabled=%s WHERE key=%s',(action=='enable',key))
        if action == 'disable':
            c.execute("UPDATE qcloud365.job SET status='cancelled' WHERE entry=%s AND status='queued'",(key,))
    elif action == 'run' and enabled and 'manual' in spec['triggers']:
        c.execute("INSERT INTO qcloud365.job(entry,reason) VALUES (%s,'manual')",(key,))
    else:
        raise ValueError('Entry disabled or action unsupported')
    return catalog(c)


def result(c, key):
    c.execute('''SELECT latest FROM qcloud365.extension
                 WHERE key=%s AND installed AND latest IS NOT NULL''',(key,))
    row = c.fetchone()
    if not row:
        raise ValueError('No publication available')
    return row[0]


def snapshot(c, source):
    if source != 'gis':
        c.execute("""SELECT latest FROM qcloud365.extension
                     WHERE spec->>'owner'=%s AND installed""",(source,))
        row = c.fetchone()
        if not row or row[0] is None:
            raise ValueError('Source has no publication')
        return row[0]
    c.execute('''SELECT DISTINCT ON (uid) uid, rev, value FROM qcloud365.history
                 ORDER BY uid, rev DESC''')
    return dict(owner='gis',format='survey-points',data=[
        dict(id=k, revision=r, deleted=v is None, value=v) for k,r,v in c.fetchall()])


def invoke(spec, request):
    # DNS target comes exclusively from the operator-installed manifest.
    body = json.dumps(request,allow_nan=False).encode()
    if len(body) > MAX_BYTES:
        raise ValueError('Input too large')
    with closing(http.client.HTTPConnection(spec['plugin'],8080,timeout=10)) as client:
        client.request('POST','/v1/run',body,{'Content-Type':'application/json'})
        reply = client.getresponse()
        raw = reply.read(MAX_BYTES+1)
        if reply.status != 200 or len(raw) > MAX_BYTES:
            raise ValueError('Invalid plugin response')
    output = json.loads(raw)
    if not isinstance(output,dict) or set(output) != {'data'} or not isinstance(output['data'],(dict,list)):
        raise ValueError('Expected only a JSON data object or array')
    json.dumps(output,allow_nan=False)
    return output['data']


def process(db, send=invoke):
    # One dispatcher for this prototype. The session lock survives transaction
    # boundaries, so the network call holds no database transaction or row lock.
    with db.cursor() as c:
        with db:
            c.execute('SELECT pg_try_advisory_lock(365,1)')
            if not c.fetchone()[0]:
                return False
        try:
            with db:
                c.execute("""SELECT j.id,e.key,e.spec,j.reason,p.name FROM qcloud365.job j
                    JOIN qcloud365.extension e ON e.key=j.entry CROSS JOIN qcloud365.project p
                    WHERE j.status='queued' AND e.installed AND e.enabled AND p.enabled
                    ORDER BY j.id LIMIT 1""")
                row = c.fetchone()
                if not row:
                    return False
                job, key, spec, reason, project = row
            try:
                with db:
                    source = snapshot(c,spec['source'])
                request = dict(api=1, job=job, entry=spec['entry'], trigger=reason,
                               project=project, source=source, owner=spec['owner'], format=spec['format'])
                data = send(spec,request)
                publication = dict(job=job,owner=spec['owner'],format=spec['format'],data=data)
                with db:
                    c.execute("""SELECT enabled FROM qcloud365.extension
                                 WHERE installed AND key=%s FOR UPDATE""",(key,))
                    if c.fetchone() != (True,):
                        return True
                    c.execute("UPDATE qcloud365.job SET status='done' WHERE id=%s AND status='queued'",(job,))
                    if c.rowcount:
                        c.execute('UPDATE qcloud365.extension SET latest=%s WHERE key=%s',(Json(publication),key))
            except Exception as exc:
                logging.warning('Plugin %s job %s failed (%s)',key,job,type(exc).__name__)
                with db:
                    c.execute("""UPDATE qcloud365.job SET status='failed',error=%s
                                 WHERE id=%s AND status='queued'""",(type(exc).__name__,job))
            return True
        finally:
            with db:
                c.execute('SELECT pg_advisory_unlock(365,1)')


def start():
    pending = threading.Event()
    def loop():
        from time import sleep
        while True:
            try:
                with closing(psycopg2.connect('')) as db:
                    while not db.closed:
                        if not process(db):
                            pending.wait()
                            pending.clear()
            except psycopg2.Error:
                logging.warning('Plugin dispatcher reconnecting')
                sleep(3)
    threading.Thread(target=loop,name='plugins',daemon=True).start()
    return pending.set


def timeline_entries(c):
    c.execute("""SELECT key,spec FROM qcloud365.extension
        WHERE installed AND enabled AND (spec->'triggers') ? 'timeline' ORDER BY key""")
    return dict(c.fetchall())


class TimelineAction:
    """Run after the authorization and snapshot transaction has closed."""
    def __init__(self,spec,pid,snapshot):
        self.spec = spec
        self.request = dict(api=1,entry=spec['entry'],trigger='timeline',project=pid,
            owner=spec['owner'],format=spec['format'],
            source=dict(owner='gis',format='project-snapshot',data=snapshot))

    def run(self):
        try:
            data = invoke(self.spec,self.request)
        except (OSError,http.client.HTTPException,ValueError,TypeError) as exc:
            raise ValueError('Timeline plugin unavailable or snapshot too large') from exc
        return dict(format=self.spec['format'],data=data)
