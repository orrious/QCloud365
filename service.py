"""Local, synthetic-data experiment only. Never bind this server externally."""
import access
import engine
import journal
import layers.sync
import layers.copy
import layers.projects
import layers.design
import layers.events
import layers.pool
import layers.timeline
import admin
import integrations
from transport import Transport
from package import PLUGINS, PLUGIN_ALIASES, archive
import argparse
import os
import io
import json
import math
from layers import audit
import zipfile
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg2
from psycopg2.extras import Json

ROOT = Path(__file__).parent
# Diagnostic labels only. Database permissions must come from authenticated identity.
DEMO_CLIENTS = ('QGIS', 'QField')
KEYS = ('1', '2')
FIELDS = ('owner', 'status', 'geometry')


def install(template, *, reuse=False):
    package = io.BytesIO()
    with zipfile.ZipFile(package, 'w', zipfile.ZIP_DEFLATED) as z:
        for name in ('QCloud365.qgs', 'points.gpkg'):
            z.write(template / name, name)
    with closing(psycopg2.connect('')) as db, db, db.cursor() as c:
        c.execute("SELECT pg_advisory_xact_lock(365)")
        c.execute("SELECT to_regclass('qcloud365.project')")
        if reuse and c.fetchone()[0]:
            c.execute("ALTER TABLE qcloud365.project ADD COLUMN IF NOT EXISTS enabled boolean NOT NULL DEFAULT true")
        else:
            c.execute((ROOT / 'schema.sql').read_text())
            c.execute('INSERT INTO qcloud365.project (name, package) VALUES (%s,%s)', ('oneQGIS demo', package.getvalue()))
        entries = integrations.load(ROOT / 'extensions')
        access.install(c)
        engine.install(c)
        layers.install(c)
        layers.design.install(c)
        c.execute((ROOT/"layers/timeline.sql").read_text())
        integrations.install(c, entries)
        layers.events.install(c)
        return bool(entries)


def merge(base, local, remote):
    """Keep each point move atomic, even if only one ordinate changed."""
    if local == base or local == remote:
        return remote, []
    if remote == base:
        return local, []
    if None in (base, local, remote):
        return remote, ['deletion']
    result, conflicts = list(remote), []
    for name, key in zip(FIELDS, (0, 1, slice(2, 4))):
        if local[key] != base[key]:
            if remote[key] not in (base[key], local[key]):
                conflicts.append(name)
            else:
                result[key] = local[key]
    return result, conflicts


def validate(payload, *, client_labels=DEMO_CLIENTS):
    if not isinstance(payload, dict) or payload.get('client') not in client_labels:
        raise ValueError('invalid client')
    points = payload.get('points')
    if not isinstance(points, dict) or set(points) != set(KEYS):
        raise ValueError('expected two demo point slots')
    for item in points.values():
        if not isinstance(item, dict) or type(item.get('rev')) is not int or 'v' not in item:
            raise ValueError('expected revision and value')
        v = item['v']
        if v is None:
            continue
        if (not isinstance(v, list) or len(v) != 4
                or not all(isinstance(x, str) for x in v[:2])
                or not all(type(x) in (int,float) and math.isfinite(x) for x in v[2:])
                or abs(v[2]) > 180 or abs(v[3]) > 90):
            raise ValueError('invalid point')


def latest(c, uid):
    c.execute('SELECT rev,value FROM qcloud365.history WHERE uid=%s ORDER BY rev DESC LIMIT 1', (uid,))
    return c.fetchone()


def sync(c, payload, *, actor, editable, client_labels=DEMO_CLIENTS):
    validate(payload, client_labels=client_labels)
    client = payload['client']
    # Serializes these tiny demo exchanges with outside SQL writers.
    c.execute('LOCK TABLE qcloud365.points IN SHARE ROW EXCLUSIVE MODE')
    c.execute("SELECT set_config('qcloud365.client',%s,true)", (actor,))
    result = {}
    for uid in KEYS:
        item = payload['points'][uid]
        rev, remote = latest(c, uid)
        c.execute('SELECT value FROM qcloud365.history WHERE uid=%s AND rev=%s', (uid, item['rev']))
        original = c.fetchone()
        if original is None:
            raise ValueError('unknown base revision')
        if not editable and item['v'] != original[0]:
            raise access.Forbidden()
        value, fields = merge(original[0], item['v'], remote)
        if fields:
            c.execute('SELECT pg_advisory_xact_lock(365,2)')
            args = (uid, item['rev'], rev, Json(item['v']), fields, client, actor)
            c.execute('''INSERT INTO qcloud365.conflicts(uid,base_rev,server_rev,proposal,fields,client,actor)
                         SELECT %s,%s,%s,%s,%s,%s,%s WHERE NOT EXISTS (
                         SELECT FROM qcloud365.conflicts WHERE uid=%s AND base_rev=%s
                         AND server_rev=%s AND proposal=%s AND fields=%s AND client=%s AND actor=%s)''', args + args)
        if value != remote:
            if value is None:
                c.execute('DELETE FROM qcloud365.points WHERE uid=%s', (uid,))
            elif remote is None:
                raise ValueError('new features are outside this demo')
            else:
                c.execute('''UPDATE qcloud365.points SET owner=%s,status=%s,
                             geom=ST_SetSRID(ST_Point(%s,%s),4326) WHERE uid=%s''', (*value, uid))
            rev, value = latest(c, uid)
        result[uid] = dict(rev=rev, v=value)
    c.execute('SELECT id,uid,fields FROM qcloud365.conflicts ORDER BY id')
    return dict(points=result, conflicts=[dict(id=i, uid=k, fields=f) for i,k,f in c.fetchall()])


class Paused(Exception):
    pass


class RequestServer(ThreadingHTTPServer):
    # Let Nginx queue short bursts while workers accept connections.
    request_queue_size = 128

    def handle_error(self, request, client_address):
        audit.emit("request.error", warning=True)


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, format, *args):
        # BaseHTTPRequestHandler may include entire request lines in errors.
        audit.emit("http.protocol_error", warning=True)

    def log_request(self, code="-", size="-"):
        fields = getattr(self, "context", {})
        status = int(code) if str(code).isdigit() else 0
        event = {401:"auth.failed", 403:"access.denied"}.get(status, "http.request")
        audit.emit(event, status=status, warning=status>=400, **fields)

    def send(self, status, data):
        binary = isinstance(data, bytes) and not isinstance(data, layers.sync.Response)
        html = isinstance(data, str)
        body = data if isinstance(data, bytes) else (data if html else json.dumps(data, allow_nan=False)).encode()
        self.send_response(status)
        if status == 401:
            scheme = 'Basic' if self.path == '/' or self.path.startswith(('/admin/', '/plugins/')) else 'Bearer'
            self.send_header('WWW-Authenticate', scheme + ' realm="oneQGIS"')
        self.send_header('Content-Type', 'text/html; charset=utf-8' if html else ('application/zip' if binary else 'application/json'))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'")
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        audit.begin(self)
        if not self.server.transport.accepts(self.headers):
            return self.send(403, {})
        if self.command=='GET' and self.path=='/timeline':
            return self.send(200,(ROOT/'web/timeline.html').read_text())
        plugin = self.path.removeprefix('/plugins/') if self.path.startswith('/plugins/') else ''
        plugin = PLUGIN_ALIASES.get(plugin, plugin)
        management = self.path == '/' or self.path.startswith('/admin/') or plugin in PLUGINS
        if management and (len(self.headers.get_all("Authorization", [])) != 1 or
                           not admin.authorized(self.headers["Authorization"])):
            return self.send(401, {})
        if management:
            self.context.update(actor="admin", auth="basic")
            if self.path == "/":
                audit.emit("admin.authenticated", **self.context)
        if self.command=='GET' and self.path in ('/v2/events','/admin/events'):
            return layers.events.dashboard(self) if management else layers.events.websocket(self)
        if plugin in PLUGINS and self.command == 'GET':
            return self.send(200, archive(plugin, self.server.transport.origin))
        try:
            # Consume bounded sync uploads before competing for a database lease.
            if self.command=="POST" and self.path.startswith("/v2/layers/") and self.path.endswith("/sync"):
                size = int(self.headers.get("Content-Length","0"))
                if not 0 < size <= 65536:
                    raise ValueError("Invalid command size")
                self.sync_payload = self.rfile.read(size)
            with layers.pool.requests.borrow() as db, db, db.cursor() as c:
                c.execute("SET LOCAL statement_timeout = '10s'")
                c.execute("SET LOCAL lock_timeout = '3s'")
                if self.command == 'GET' and self.path == '/ready':
                    c.execute('SELECT 1 FROM qcloud365.project LIMIT 1')
                    return self.send(200 if c.fetchone() else 503, {})
                if management:
                    data = admin.handle(self, c)
                elif self.command == 'GET' and self.path.startswith('/download/'):
                    device, layer, project, editable = access.redeem(c, self.path)
                    self.context.update(device=device, auth="ticket")
                    if project:
                        data = layers.projects.get(c,device,editable,project)
                    elif layer:
                        data = layers.copy.generate(c,layers.copy.describe(layers.resolve(c,device,layer),editable))
                    else:
                        c.execute('SELECT package FROM qcloud365.project')
                        data = journal.augment(bytes(c.fetchone()[0]))
                else:
                    device, actor, editable = access.authenticate(c, self.headers)
                    self.context.update(device=device, actor=actor, auth="bearer")
                    data = self.client_request(c, device, actor, editable)
            audit.committed(self)
            if isinstance(data, dict) and isinstance(data.get("held"), bool):
                self.context["held"] = data["held"]
            if isinstance(data,integrations.TimelineAction):
                data = data.run()
        except layers.projects.Conflict:
            return self.send(409, dict(error='The change is stale or violates a constraint. Review the latest values.'))
        except engine.ReusedID:
            return self.send(409, dict(error='Change ID already in use'))
        except Paused:
            return self.send(503, dict(error='Synchronization paused'))
        except access.Unauthorized as exc:
            self.context["reason"] = str(exc) if str(exc) in ("expired","revoked") else "invalid"
            return self.send(401, {})
        except access.Forbidden:
            return self.send(403, {})
        except (ValueError, OverflowError) as e:
            return self.send(400, dict(error=str(e)))
        except layers.pool.Busy:
            return self.send(503, dict(error="Request capacity reached. Retry shortly."))
        except psycopg2.errors.InsufficientPrivilege:
            return self.send(403, {})
        except psycopg2.DataError:
            return self.send(400, dict(error='Invalid feature data'))
        except psycopg2.Error as exc:
            audit.emit("database.error", warning=True, sqlstate=exc.pgcode, **self.context)
            return self.send(503, dict(error='Database unavailable'))
        self.send(200, data)  # Only acknowledge committed transactions.

    def client_request(self, c, device, actor, editable):
        if self.command=='GET' and self.path=='/v2/projects':
            items = [m for m,_ in layers.projects.available(c,device,editable)]
            return dict(projects=items,pending={m['id']:layers.timeline.pending(c,m,actor) for m in items})
        if self.path.startswith('/v2/projects/'):
            ref,_,action = self.path[len('/v2/projects/'):].rpartition('/')
            if ref and self.command=='POST' and action in ('sync','publish','timeline','resolve'):
                size = int(self.headers.get('Content-Length','0'))
                if not 0<size<=65536:
                    raise ValueError('Invalid project section size')
                c.execute('SELECT enabled FROM qcloud365.project FOR SHARE')
                if not c.fetchone()[0]:
                    raise Paused()
                body = json.loads(self.rfile.read(size))
                if action in ('timeline','resolve'):
                    if not isinstance(body,dict):
                        raise ValueError('Expected an object')
                    method = layers.timeline.read if action=='timeline' else layers.timeline.decide
                    return method(c,device,actor,editable,ref,body)
                if action=='sync':
                    return layers.design.exchange(c,device,actor,editable,ref,body)
                return dict(base=layers.projects.publish(c,device,actor,editable,ref,body)['base'])
            if ref and (self.command,action) in [('GET','copy'),('POST','tickets')]:
                return layers.projects.get(c,device,editable,ref,action=='tickets')
        if self.command == 'GET' and self.path == '/v2/layers':
            return dict(layers=[layers.copy.describe(s,editable) for s in layers.catalog(c,device)])
        if self.path.startswith('/v2/layers/'):
            if self.command=='GET' and self.path.endswith('/copy'):
                spec = layers.resolve(c,device,self.path[len('/v2/layers/'):-len('/copy')])
                return layers.copy.generate(c,layers.copy.describe(spec,editable))
            if self.command=='POST' and self.path.endswith('/tickets'):
                spec = layers.resolve(c,device,self.path[len('/v2/layers/'):-len('/tickets')])
                return access.ticket(c,device,spec['id'])
        if self.command == "POST" and self.path.startswith("/v2/layers/") and self.path.endswith("/sync"):
            c.execute('SELECT enabled FROM qcloud365.project FOR SHARE')
            if not c.fetchone()[0]:
                raise Paused()
            spec = layers.resolve(c,device,self.path[len('/v2/layers/'):-len('/sync')])
            return layers.sync.exchange(c,spec,self.sync_payload,actor,editable)
        if self.command == 'POST' and self.path in ('/sync','/v2/sync'):
            n = int(self.headers.get('Content-Length','0'))
            if not 0 < n <= 65536 or self.headers.get('X-QCloud365') != 'demo':
                raise ValueError('Invalid sync request')
            c.execute('SELECT enabled FROM qcloud365.project FOR SHARE')
            if not c.fetchone()[0]:
                raise Paused()
            payload = json.loads(self.rfile.read(n))
            if self.path == '/v2/sync':
                return engine.exchange(c, payload, actor, editable, DEMO_CLIENTS, merge)
            return sync(c, payload, actor=actor, editable=editable)
        if self.command == 'POST' and self.path == '/tickets':
            return access.ticket(c, device)
        if self.command == 'GET' and self.path == '/projects':
            c.execute('SELECT name FROM qcloud365.project')
            return [dict(name=name, path='/QCloud365.zip') for name, in c.fetchall()]
        if self.command == 'GET' and self.path == '/QCloud365.zip':
            c.execute('SELECT package FROM qcloud365.project')
            return journal.augment(bytes(c.fetchone()[0]))
        raise ValueError('Unknown route')

    do_POST = do_GET = dispatch


if __name__ == '__main__':
    audit.configure()
    p = argparse.ArgumentParser()
    p.add_argument('--container', action='store_true', required=True)
    p.parse_args()
    if not os.environ.get('ADMIN_PASSWORD'):
        raise SystemExit('ADMIN_PASSWORD required')
    transport = Transport.environment()
    plugins = install(ROOT / 'seed', reuse=True)
    layers.events.start(integrations.start() if plugins else None)
    with RequestServer(('0.0.0.0',8765), Handler) as server:
        transport.configure(server)
        audit.emit("server.ready")
        server.serve_forever()
