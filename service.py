"""Local, synthetic-data experiment only. Never bind this server externally."""
import _oneqgis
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
from package import PLUGINS, archive
import argparse
import os
import io
import json
import math
from layers import audit
import zipfile
from contextlib import closing
from email.message import Message
from functools import partial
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
        for name in ('oneQGIS.qgs', 'points.gpkg'):
            z.write(template / name, name)
    with closing(psycopg2.connect('')) as db, db, db.cursor() as c:
        c.execute("SELECT pg_advisory_xact_lock(365)")
        c.execute("SELECT to_regclass('oneqgis.project')")
        if reuse and c.fetchone()[0]:
            c.execute("ALTER TABLE oneqgis.project ADD COLUMN IF NOT EXISTS enabled boolean NOT NULL DEFAULT true")
        else:
            c.execute((ROOT / 'schema.sql').read_text())
            c.execute('INSERT INTO oneqgis.project (name, package) VALUES (%s,%s)', ('oneQGIS demo', package.getvalue()))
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
    c.execute('SELECT rev,value FROM oneqgis.history WHERE uid=%s ORDER BY rev DESC LIMIT 1', (uid,))
    return c.fetchone()


def sync(c, payload, *, actor, editable, client_labels=DEMO_CLIENTS):
    validate(payload, client_labels=client_labels)
    client = payload['client']
    # Serializes these tiny demo exchanges with outside SQL writers.
    c.execute('LOCK TABLE oneqgis.points IN SHARE ROW EXCLUSIVE MODE')
    c.execute("SELECT set_config('oneqgis.client',%s,true)", (actor,))
    result = {}
    for uid in KEYS:
        item = payload['points'][uid]
        rev, remote = latest(c, uid)
        c.execute('SELECT value FROM oneqgis.history WHERE uid=%s AND rev=%s', (uid, item['rev']))
        original = c.fetchone()
        if original is None:
            raise ValueError('unknown base revision')
        if not editable and item['v'] != original[0]:
            raise access.Forbidden()
        value, fields = merge(original[0], item['v'], remote)
        if fields:
            c.execute('SELECT pg_advisory_xact_lock(365,2)')
            args = (uid, item['rev'], rev, Json(item['v']), fields, client, actor)
            c.execute('''INSERT INTO oneqgis.conflicts(uid,base_rev,server_rev,proposal,fields,client,actor)
                         SELECT %s,%s,%s,%s,%s,%s,%s WHERE NOT EXISTS (
                         SELECT FROM oneqgis.conflicts WHERE uid=%s AND base_rev=%s
                         AND server_rev=%s AND proposal=%s AND fields=%s AND client=%s AND actor=%s)''', args + args)
        if value != remote:
            if value is None:
                c.execute('DELETE FROM oneqgis.points WHERE uid=%s', (uid,))
            elif remote is None:
                raise ValueError('new features are outside this demo')
            else:
                c.execute('''UPDATE oneqgis.points SET owner=%s,status=%s,
                             geom=ST_SetSRID(ST_Point(%s,%s),4326) WHERE uid=%s''', (*value, uid))
            rev, value = latest(c, uid)
        result[uid] = dict(rev=rev, v=value)
    c.execute('SELECT id,uid,fields FROM oneqgis.conflicts ORDER BY id')
    return dict(points=result, conflicts=[dict(id=i, uid=k, fields=f) for i,k,f in c.fetchall()])


class Paused(Exception):
    pass


class Handler:
    """Per-request callbacks for the native listener."""

    def __init__(self, transport, channel, method, path, fields, route):
        self.transport = transport
        self.connection = channel
        self.command, self.path, self.route = method, path, route
        self.headers = Message()
        for name, value in fields:
            self.headers[name] = value
        self.status = 200
        audit.begin(self)

    def admin_authenticated(self):
        self.context.update(actor="admin",auth="basic")
        if self.route.endpoint == 'home':
            audit.emit("admin.authenticated", **self.context)

    def log_request(self, code="-", size="-"):
        fields = getattr(self, "context", {})
        status = int(code) if str(code).isdigit() else 0
        event = {401:"auth.failed", 403:"access.denied"}.get(status, "http.request")
        audit.emit(event, status=status, warning=status>=400, **fields)

    def send(self, status, data):
        binary = isinstance(data, bytes) and not isinstance(data, layers.sync.Response)
        html = isinstance(data, str)
        body = data if isinstance(data, bytes) else (data if html else json.dumps(data, allow_nan=False)).encode()
        self.log_request(status)
        kind = 'html' if html else 'zip' if binary else 'json'
        self.connection.respond(status,self.route,kind,body)

    def on_timeline_page(self):
        self.send(200,(ROOT/'web/timeline.html').read_text())

    def on_dashboard_events(self):
        layers.events.dashboard(self)

    def on_client_events(self):
        layers.events.websocket(self)

    def on_archive(self):
        self.send(200,archive(self.route.ref,self.transport.origin))

    def transaction(self, operation):
        try:
            with layers.pool.requests.borrow() as db, db, db.cursor() as c:
                c.execute("SET LOCAL statement_timeout = '10s'")
                c.execute("SET LOCAL lock_timeout = '3s'")
                if not self.route.management and self.route.endpoint not in ('ready','download'):
                    self.device,self.actor,self.editable = access.authenticate(c,self.headers)
                    self.context.update(device=self.device,actor=self.actor,auth="bearer")
                if self.route.guarded:
                    c.execute('SELECT enabled FROM oneqgis.project FOR SHARE')
                    if not c.fetchone()[0]:
                        raise Paused()
                data = operation(c)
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
        self.send(self.status,data)

    def on_ready(self,c):
        c.execute('SELECT 1 FROM oneqgis.project LIMIT 1')
        self.status = 200 if c.fetchone() else 503
        return {}

    def on_management(self,c):
        return admin.handle(self,c)

    def on_download(self,c):
        device,layer,project,editable = access.redeem(c,self.route.ref)
        self.context.update(device=device,auth="ticket")
        if project:
            return layers.projects.get(c,device,editable,project)
        if layer:
            spec = layers.resolve(c,device,layer)
            return layers.copy.generate(c,layers.copy.describe(spec,editable))
        return self.on_demo_copy(c)

    def on_projects(self,c):
        items = [m for m,_ in layers.projects.available(c,self.device,self.editable)]
        return dict(projects=items,pending=layers.timeline.pending(c,items,self.actor))

    def on_project_copy(self,c):
        return layers.projects.get(c,self.device,self.editable,self.route.ref)

    def on_project_tickets(self,c):
        return layers.projects.get(c,self.device,self.editable,self.route.ref,True)

    def project_body(self):
        body = json.loads(self.payload)
        if not isinstance(body,dict):
            raise ValueError('Expected an object')
        return body

    def on_project_sync(self,c):
        return layers.design.exchange(c,self.device,self.actor,self.editable,self.route.ref,self.project_body())

    def on_project_publish(self,c):
        result = layers.projects.publish(c,self.device,self.actor,self.editable,self.route.ref,self.project_body())
        return dict(base=result['base'])

    def on_project_timeline(self,c):
        return layers.timeline.read(c,self.device,self.actor,self.editable,self.route.ref,self.project_body())

    def on_project_resolve(self,c):
        return layers.timeline.decide(c,self.device,self.actor,self.editable,self.route.ref,self.project_body())

    def on_layers(self,c):
        return dict(layers=[layers.copy.describe(s,self.editable) for s in layers.catalog(c,self.device)])

    def on_layer_copy(self,c):
        spec = layers.resolve(c,self.device,self.route.ref)
        return layers.copy.generate(c,layers.copy.describe(spec,self.editable))

    def on_layer_tickets(self,c):
        spec = layers.resolve(c,self.device,self.route.ref)
        return access.ticket(c,self.device,spec['id'])

    def on_layer_sync(self,c):
        return layers.sync.exchange(c,self.device,self.route.ref,self.payload,self.actor,self.editable)

    def on_demo_sync(self,c):
        return sync(c,json.loads(self.payload),actor=self.actor,editable=self.editable)

    def on_demo_exchange(self,c):
        return engine.exchange(c,json.loads(self.payload),self.actor,self.editable,DEMO_CLIENTS,merge)

    def on_demo_ticket(self,c):
        return access.ticket(c,self.device)

    def on_demo_projects(self,c):
        c.execute('SELECT name FROM oneqgis.project')
        return [dict(name=name,path='/oneQGIS.zip') for name, in c.fetchall()]

    def on_demo_copy(self,c):
        c.execute('SELECT package FROM oneqgis.project')
        return journal.augment(bytes(c.fetchone()[0]))

    def on_unknown(self,c):
        raise ValueError('Unknown route')


def listener(address,port,transport,handler=Handler):
    return _oneqgis.Server(address,port,transport,os.environ.get('ADMIN_PASSWORD',''),
                           tuple(PLUGINS),partial(handler,transport),audit.emit)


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
    server = listener('0.0.0.0',8765,transport)
    audit.emit("server.ready")
    server.serve_forever()
