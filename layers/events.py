"""One PostgreSQL listener per server, scoped WebSocket delivery."""
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
import queue
import os
import random
import socket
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
from . import pool, projects, register, resolve

_lock = threading.Lock()
_streams = set()
_listening = threading.Event()


def install(c):
    c.execute("""
        CREATE OR REPLACE FUNCTION qcloud365.signal() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE topic text := TG_ARGV[0];
        BEGIN
            IF topic='projects' THEN
                IF TG_OP<>'INSERT' THEN
                    PERFORM pg_notify('qc365','project:'||md5(TG_TABLE_SCHEMA)||md5(OLD.name));
                END IF;
                IF TG_OP<>'DELETE' THEN
                    PERFORM pg_notify('qc365','project:'||md5(TG_TABLE_SCHEMA)||md5(NEW.name));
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
            PERFORM pg_notify('qc365',topic);
            RETURN NULL;
        END $$;
    """)
    for table,topic,op in [('history','demo','INSERT'),('conflicts','demo','INSERT'),
            ('feature_history','layer','INSERT'),('feature_conflict','layer','INSERT'),
            ('project','settings','UPDATE'),('device','device','INSERT OR UPDATE OR DELETE'),
            ('layer_access','grant','INSERT OR UPDATE OR DELETE'),('job','jobs','INSERT OR UPDATE'),
            ('extension','admin','UPDATE'),('layer','catalog','INSERT OR UPDATE OR DELETE')]:
        c.execute(sql.SQL("""CREATE OR REPLACE TRIGGER qc365_signal AFTER {} ON qcloud365.{}
            FOR EACH ROW EXECUTE FUNCTION qcloud365.signal({})""").format(
                sql.SQL(op),sql.Identifier(table),sql.Literal(topic)))
    watch_projects(c)


def watch_projects(c):
    c.execute("SELECT pg_advisory_xact_lock(365,3)")
    for schema in sorted(projects.configured('QC365_PROJECT_SCHEMAS')):
        table = sql.Identifier(schema,'qgis_projects')
        c.execute("""SELECT t.oid,has_table_privilege(t.oid,'TRIGGER') FROM pg_class t
            WHERE t.oid=to_regclass(%s) AND t.relkind='r' AND NOT EXISTS (
            SELECT FROM pg_trigger WHERE tgrelid=t.oid AND tgname='qc365_project_history')""",
            (table.as_string(c),))
        row = c.fetchone()
        if not row:
            continue
        if not row[1]:
            logging.warning('Grant TRIGGER on %s.qgis_projects for native project notifications',schema)
            continue
        c.execute(sql.SQL("""CREATE OR REPLACE TRIGGER qc365_project_signal AFTER INSERT OR UPDATE OR DELETE
            ON {} FOR EACH ROW EXECUTE FUNCTION qcloud365.signal('projects')""").format(table))


        c.execute(sql.SQL("""CREATE OR REPLACE TRIGGER qc365_project_history AFTER INSERT OR UPDATE OR DELETE
            ON {} FOR EACH ROW EXECUTE FUNCTION qcloud365.capture_event()""").format(table))
        c.execute(sql.SQL("""INSERT INTO qcloud365.timeline(topic,kind,actor,ref,content)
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
                    c.execute('LISTEN qc365')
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
    threading.Thread(target=listen,args=(wake_jobs,),daemon=True,name='qc365-listener').start()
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
        handler.send_response(200)
        handler.send_header('Content-Type','text/event-stream')
        handler.send_header('Cache-Control','no-store')
        handler.send_header('X-Accel-Buffering','no')
        handler.end_headers()
        while not mailbox.overflow:
            handler.wfile.write(b'data: refresh\n\n')
            while True:
                try:
                    if mailbox.get(timeout=8)=='disconnect':
                        return
                    break
                except queue.Empty:
                    handler.wfile.write(b': keepalive\n\n')
    except OSError:
        pass
    finally:
        with _lock:
            _streams.discard(mailbox)


class Subscription:
    """A single active workspace on one authenticated connection."""
    def __init__(self):
        self.reader,self.writer = socket.socketpair()
        self.writer.setblocking(False)
        self.pending = set()
        self.delayed = set()
        self.flush_at = None
        self.topics = set()
        self.project = None
        self.name = None

    def close(self):
        with _lock:
            registered = self in _streams
            _streams.discard(self)
        if registered:
            broadcast('admin')
        self.reader.close()
        self.writer.close()

    def authorize(self,request):
        if not isinstance(request,dict) or not isinstance(request.get('token'),str):
            raise access.Unauthorized()
        headers = Message()
        headers['Authorization'] = 'Bearer '+request['token']
        with pool.requests.borrow() as db,db,db.cursor() as c:
            self.device,_,self.editable = access.authenticate(c,headers)
            c.execute('SELECT expires_at FROM qcloud365.device WHERE id=%s',(self.device,))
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
                self.name = 'QCloud365 demo'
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

    def push(self,topic):
        # Called under _lock. Duplicate pending topics collapse into a single hint.
        if topic in self.topics:
            if topic.startswith("layer:"):
                # Wake once per window. Subsequent hints cannot delay the flush.
                self.delayed.add(topic)
                if self.flush_at is not None:
                    return
                self.flush_at = time.monotonic() + random.uniform(0.75, 1.25)
            if not self.pending:
                self.writer.send(b'x')
            self.pending.add("batch" if topic.startswith("layer:") else topic)

    def take(self):
        self.reader.recv(1)
        with _lock:
            topics,self.pending = self.pending,set()
        return topics

    def due(self,now):
        with _lock:
            if self.flush_at is None or now < self.flush_at:
                return ()
            self.flush_at = None
            ready = self.delayed & self.topics
            self.delayed.clear()
            return sorted(ready)

    def run(self,handler,ws):
        sock = handler.connection
        deadline = time.monotonic()+8
        ping = None
        def send(kind,**fields):
            handler.wfile.write(ws.send(TextMessage(data=json.dumps(dict(type=kind,**fields)))))
        send('ready')
        while _listening.is_set() and datetime.now(timezone.utc)<self.expires:
            remaining = deadline-time.monotonic()
            if remaining<=0:
                if ping:
                    return
                ping = os.urandom(8)
                handler.wfile.write(ws.send(Ping(payload=ping)))
                deadline = time.monotonic()+8
                continue
            flush_at = self.flush_at
            if flush_at is not None:
                remaining = min(remaining,max(0,flush_at-time.monotonic()))
            ready,_,_ = select.select([sock,self.reader],[],[],remaining)
            if sock in ready:
                data = handler.rfile.read1(4096)
                if not data:
                    return
                ws.receive_data(data)
                for event in ws.events():
                    if isinstance(event,Pong) and event.payload==ping:
                        ping = None
                    elif isinstance(event,(Ping,CloseConnection)):
                        handler.wfile.write(ws.send(event.response()))
                        if isinstance(event,CloseConnection):
                            return
                    else:
                        return
            if self.reader in ready:
                topics = self.take()
                if 'disconnect' in topics or self.revoked in topics:
                    return
                if self.project and ('catalog' in topics or self.project_topic in topics):
                    previous = self.version
                    with pool.requests.borrow() as db,db,db.cursor() as c:
                        self.refresh(c)
                    if previous!=self.version:
                        send('projects',project=self.project)
                for topic in topics & self.topics:
                    if topic.startswith('review:'):
                        send('projects',project=self.project)
                    elif topic in ("demo","settings"):
                        send(topic)
            for topic in self.due(time.monotonic()):
                send("layer",layer=topic[6:])


def websocket(handler):
    if not _listening.is_set():
        return handler.send(503,{})
    if handler.headers.get('Upgrade','').lower()!='websocket':
        return handler.send(426,{})
    if handler.headers.get('Origin') not in (None,'',handler.server.transport.origin):
        return handler.send(403,{})
    handler.close_connection = True
    sub = Subscription()
    ws = WSConnection(ConnectionType.SERVER)
    try:
        headers = [(k.encode('ascii'),v.encode('latin1')) for k,v in handler.headers.items()]
        ws.initiate_upgrade_connection(headers,handler.path)
        if not isinstance(next(ws.events()),Request):
            return
        handler.wfile.write(ws.send(AcceptConnection()))
        handler.connection.settimeout(8)
        message = ''
        while True:
            data = handler.rfile.read1(4096)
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
    except (access.Unauthorized,access.Forbidden):
        try:
            handler.wfile.write(ws.send(CloseConnection(code=1008,reason='Access denied')))
        except (OSError,ProtocolError):
            pass
    except (OSError,ProtocolError,ValueError,StopIteration,psycopg2.Error):
        pass
    finally:
        sub.close()
