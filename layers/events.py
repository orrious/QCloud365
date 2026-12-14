"""One PostgreSQL listener per server, scoped WebSocket delivery."""
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
import queue
import os
import _oneqgis
from email.message import Message
from wsproto import WSConnection, ConnectionType
from wsproto.events import Request, AcceptConnection, TextMessage, Ping, Pong, CloseConnection
from wsproto.utilities import ProtocolError
import select
import threading
import time

import psycopg2
from psycopg2 import sql
import access
from . import audit, pool, projects, register, resolve

_lock = threading.Lock()
_streams = set()
_listening = threading.Event()


def install(c):
    c.execute("""
        CREATE OR REPLACE FUNCTION oneqgis.signal() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE topic text := TG_ARGV[0];
        BEGIN
            IF topic='projects' THEN
                IF TG_OP<>'INSERT' THEN
                    PERFORM pg_notify('oneqgis','project:'||md5(TG_TABLE_SCHEMA)||md5(OLD.name));
                END IF;
                IF TG_OP<>'DELETE' THEN
                    PERFORM pg_notify('oneqgis','project:'||md5(TG_TABLE_SCHEMA)||md5(NEW.name));
                END IF;
                RETURN NULL;
            ELSIF topic='settings' THEN
                IF OLD.enabled IS NOT DISTINCT FROM NEW.enabled THEN
                    topic := 'demo';
                END IF;
            ELSIF topic='layer' THEN topic := 'layer:'||NEW.layer::text;
            ELSIF topic='device' THEN topic := 'device:'||COALESCE(NEW.id,OLD.id)::text;
            ELSIF topic='grant' THEN topic := 'device:'||COALESCE(NEW.device,OLD.device)::text;
            END IF;
            PERFORM pg_notify('oneqgis',topic);
            RETURN NULL;
        END $$;
    """)
    for table,topic,op in [('history','demo','INSERT'),('conflicts','demo','INSERT'),
            ('feature_history','layer','INSERT'),('feature_conflict','layer','INSERT'),
            ('project','settings','UPDATE'),('device','device','INSERT OR UPDATE OR DELETE'),
            ('layer_access','grant','INSERT OR UPDATE OR DELETE'),('job','jobs','INSERT OR UPDATE'),
            ('extension','admin','UPDATE'),('layer','catalog','INSERT OR UPDATE OR DELETE')]:
        c.execute(sql.SQL("""CREATE OR REPLACE TRIGGER oneqgis_signal AFTER {} ON oneqgis.{}
            FOR EACH ROW EXECUTE FUNCTION oneqgis.signal({})""").format(
                sql.SQL(op),sql.Identifier(table),sql.Literal(topic)))
    watch_projects(c)


def watch_projects(c):
    c.execute("SELECT pg_advisory_xact_lock(365,3)")
    for schema in sorted(projects.configured('ONEQGIS_PROJECT_SCHEMAS')):
        table = sql.Identifier(schema,'qgis_projects')
        c.execute("""SELECT t.oid,has_table_privilege(t.oid,'TRIGGER') FROM pg_class t
            WHERE t.oid=to_regclass(%s) AND t.relkind='r' AND NOT EXISTS (
            SELECT FROM pg_trigger WHERE tgrelid=t.oid AND tgname='oneqgis_project_history')""",
            (table.as_string(c),))
        row = c.fetchone()
        if not row:
            continue
        if not row[1]:
            logging.warning('Grant TRIGGER on %s.qgis_projects for native project notifications',schema)
            continue
        c.execute(sql.SQL("""CREATE OR REPLACE TRIGGER oneqgis_project_signal AFTER INSERT OR UPDATE OR DELETE
            ON {} FOR EACH ROW EXECUTE FUNCTION oneqgis.signal('projects')""").format(table))


        c.execute(sql.SQL("""CREATE OR REPLACE TRIGGER oneqgis_project_history AFTER INSERT OR UPDATE OR DELETE
            ON {} FOR EACH ROW EXECUTE FUNCTION oneqgis.capture_event()""").format(table))
        c.execute(sql.SQL("""INSERT INTO oneqgis.timeline(topic,kind,actor,ref,content)
            SELECT 'project:'||md5(%s)||md5(name),'project',current_user,'',content FROM {}""").format(table),(schema,))

def broadcast(topic):
    with _lock:
        for mailbox in _streams:
            if isinstance(mailbox,Subscription):
                mailbox.push(topic)
                continue
            try:
                mailbox.put_nowait(topic)
            except queue.Full:
                # Never delay other clients. A reconnect performs authoritative catch-up.
                mailbox.overflow = True


def scan():
    with closing(psycopg2.connect('')) as db,db,db.cursor() as c:
        c.execute("SET LOCAL lock_timeout='3s'")
        register(c)
        watch_projects(c)


def listen(wake_jobs):
    while True:
        try:
            with closing(psycopg2.connect('',keepalives_idle=30,keepalives_interval=10,keepalives_count=3)) as db:
                db.autocommit = True
                with db.cursor() as c:
                    c.execute('LISTEN oneqgis')
                scan()
                _listening.set()
                if wake_jobs:
                    wake_jobs()
                while True:
                    select.select([db],[],[])
                    db.poll()
                    topics = {n.payload for n in db.notifies}
                    db.notifies.clear()
                    if 'ddl' in topics:
                        scan()
                        topics.add('catalog')
                    for topic in topics:
                        if wake_jobs and topic in ('jobs','settings'):
                            wake_jobs()
                        broadcast(topic)
        except (psycopg2.Error,OSError,ValueError) as exc:
            _listening.clear()
            broadcast('disconnect')
            logging.warning('Notification listener reconnecting (%s)',type(exc).__name__)
            time.sleep(2)


def start(wake_jobs=None):
    threading.Thread(target=listen,args=(wake_jobs,),daemon=True,name='oneqgis-listener').start()
    if not _listening.wait(10):
        raise RuntimeError('Could not establish PostgreSQL LISTEN')


def connected():
    with _lock:
        return [dict(device=s.device,project=s.project,name=s.name,
                     layers=sorted(t[6:] for t in s.topics if t.startswith('layer:')))
                for s in _streams if isinstance(s,Subscription)]


def dashboard(handler):
    mailbox = queue.Queue(maxsize=64)
    mailbox.overflow = False
    with _lock:
        _streams.add(mailbox)
    try:
        handler.log_request(200)
        handler.connection.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n'
                                 b'Cache-Control: no-store\r\nX-Accel-Buffering: no\r\nConnection: close\r\n\r\n')
        while not mailbox.overflow:
            handler.connection.write(b'data: refresh\n\n')
            while True:
                try:
                    if mailbox.get(timeout=8)=='disconnect':
                        return
                    break
                except queue.Empty:
                    handler.connection.write(b': keepalive\n\n')
    except OSError:
        pass
    finally:
        with _lock:
            _streams.discard(mailbox)


class Subscription:
    """A single active workspace on one authenticated connection."""
    def __init__(self):
        self.stream = _oneqgis.Stream()
        self.topics = set()
        self.project = None
        self.name = None

    def close(self):
        with _lock:
            registered = self in _streams
            _streams.discard(self)
        if registered:
            broadcast('admin')
        self.stream.close()

    def authorize(self,request):
        if not isinstance(request,dict) or not isinstance(request.get('token'),str):
            raise access.Unauthorized()
        headers = Message()
        headers['Authorization'] = 'Bearer '+request['token']
        with pool.requests.borrow() as db,db,db.cursor() as c:
            self.device,self.actor,self.editable = access.authenticate(c,headers)
            c.execute('SELECT expires_at FROM oneqgis.device WHERE id=%s',(self.device,))
            self.expires = c.fetchone()[0]
            self.revoked = 'device:'+str(self.device)
            self.topics = {'disconnect',self.revoked,'settings'}
            # Install the subscription before the client starts its ready catch-up.
            if set(request)=={'token','project'} and isinstance(request['project'],str):
                self.project = request['project']
                self.refresh(c)
            elif set(request)=={'token','layer'} and isinstance(request['layer'],str):
                spec = resolve(c,self.device,request['layer'])
                self.name = spec['schema']+'.'+spec['table']
                self.topics.add('layer:'+spec['id'])
            elif set(request)=={'token','demo'} and request['demo'] is True:
                self.name = 'oneQGIS demo'
                self.topics.add('demo')
            else:
                raise access.Forbidden()
            with _lock:
                _streams.add(self)
        broadcast('admin')

    def refresh(self,c):
        for meta,_,topic in projects.available(c,self.device,self.editable,subscription=self.project):
            self.name = meta['name']
            self.version = meta['version']
            self.project_topic = topic
            with _lock:
                self.topics = {'disconnect',self.revoked,'settings',topic,'catalog','review:'+self.project} | {
                    'layer:'+s['id'] for s in meta['layers']}
            return
        raise access.Forbidden()

    @property
    def flush_at(self):
        return self.stream.flush_at

    def push(self, topic):
        if topic in self.topics:
            self.stream.push(topic)

    def take(self):
        return self.stream.take()

    def due(self, now):
        return self.stream.due(now, self.topics)

    listening = staticmethod(_listening.is_set)

    def send_hint(self, kind, layer=None):
        message = dict(type=kind)
        if layer is not None:
            message['layer'] = layer
        if kind == 'projects':
            message['project'] = self.project
        self.handler.connection.write(self.ws.send(TextMessage(data=json.dumps(message))))

    def heartbeat(self):
        if self.ping:
            return False
        self.ping = os.urandom(8)
        self.handler.connection.write(self.ws.send(Ping(payload=self.ping)))
        return True

    def buffered(self):
        return self.handler.connection.pending()

    def receive(self):
        data = self.handler.connection.read1(4096)
        if not data:
            return False
        self.ws.receive_data(data)
        for event in self.ws.events():
            if isinstance(event,Pong) and event.payload==self.ping:
                self.ping = None
            elif isinstance(event,(Ping,CloseConnection)):
                self.handler.connection.write(self.ws.send(event.response()))
                if isinstance(event,CloseConnection):
                    return False
            else:
                return False
        return True

    def dispatch(self, topics):
        if 'disconnect' in topics or self.revoked in topics:
            return False
        if self.project and ('catalog' in topics or self.project_topic in topics):
            previous = self.version
            with pool.requests.borrow() as db,db,db.cursor() as c:
                self.refresh(c)
            if previous!=self.version:
                self.send_hint('projects')
        for topic in topics & self.topics:
            if topic.startswith('review:'):
                self.send_hint('projects')
            elif topic in ('demo','settings'):
                self.send_hint(topic)
        return True

    def run(self, handler, ws):
        self.handler, self.ws, self.ping = handler, ws, None
        handler.context.update(device=self.device, actor=self.actor, auth="bearer")
        audit.emit("session.opened", **handler.context)
        lifetime = (self.expires - datetime.now(timezone.utc)).total_seconds()
        self.stream.run(handler.connection.fileno(), lifetime, self)


def websocket(handler):
    if not _listening.is_set():
        return handler.send(503,{})
    if handler.headers.get('Upgrade','').lower()!='websocket':
        return handler.send(426,{})
    if handler.headers.get('Origin') not in (None,'',handler.transport.origin):
        return handler.send(403,{})
    sub = Subscription()
    ws = WSConnection(ConnectionType.SERVER)
    try:
        headers = [(k.encode('ascii'),v.encode('latin1')) for k,v in handler.headers.items()]
        ws.initiate_upgrade_connection(headers,handler.path)
        if not isinstance(next(ws.events()),Request):
            return
        handler.connection.write(ws.send(AcceptConnection()))
        handler.connection.settimeout(8)
        message = ''
        while True:
            data = handler.connection.read1(4096)
            if not data:
                return
            ws.receive_data(data)
            for event in ws.events():
                if not isinstance(event,TextMessage) or len(message)+len(event.data)>1024:
                    return
                message += event.data
                if event.message_finished:
                    sub.authorize(json.loads(message))
                    sub.run(handler,ws)
                    return
    except (access.Unauthorized,access.Forbidden) as exc:
        event = "auth.failed" if isinstance(exc,access.Unauthorized) else "access.denied"
        reason = str(exc) if str(exc) in ("expired","revoked") else "invalid"
        audit.emit(event, warning=True, reason=reason, **handler.context)
        try:
            handler.connection.write(ws.send(CloseConnection(code=1008,reason='Access denied')))
        except (OSError,ProtocolError):
            pass
    except (OSError,ProtocolError,ValueError,StopIteration,psycopg2.Error):
        pass
    finally:
        sub.close()
        if hasattr(sub,"handler"):
            reason = "expired" if datetime.now(timezone.utc)>=sub.expires else "disconnected"
            audit.emit("session.closed", reason=reason, **handler.context)
