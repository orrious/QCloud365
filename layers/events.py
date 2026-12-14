"""One PostgreSQL listener per server, bounded fan-out over authenticated SSE."""
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
import queue
import select
import threading
import time

import psycopg2
from psycopg2 import sql
import access
from . import projects, register

_lock = threading.Lock()
_streams = set()
_listening = threading.Event()


def install(c):
    c.execute("""
        CREATE OR REPLACE FUNCTION qcloud365.signal() RETURNS trigger
        LANGUAGE plpgsql SET search_path=pg_catalog AS $$
        DECLARE topic text := TG_ARGV[0];
        BEGIN
            IF topic='layer' THEN topic := 'layer:'||NEW.layer::text;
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
    for schema in sorted(projects.configured('QC365_PROJECT_SCHEMAS')):
        table = sql.Identifier(schema,'qgis_projects')
        c.execute("""SELECT t.oid,has_table_privilege(t.oid,'TRIGGER') FROM pg_class t
            WHERE t.oid=to_regclass(%s) AND t.relkind='r' AND NOT EXISTS (
            SELECT FROM pg_trigger WHERE tgrelid=t.oid AND tgname='qc365_project_signal')""",
            (table.as_string(c),))
        row = c.fetchone()
        if not row:
            continue
        if not row[1]:
            logging.warning('Grant TRIGGER on %s.qgis_projects for native project notifications',schema)
            continue
        c.execute(sql.SQL("""CREATE TRIGGER qc365_project_signal AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE
            ON {} FOR EACH STATEMENT EXECUTE FUNCTION qcloud365.signal('projects')""").format(table))


def broadcast(topic):
    with _lock:
        for mailbox in _streams:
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


def stream(handler,admin=False):
    mailbox = queue.Queue(maxsize=128)
    mailbox.overflow = False
    with _lock:
        _streams.add(mailbox)
    try:
        if not _listening.is_set():
            return handler.send(503,{})
        if not admin:
            with closing(psycopg2.connect('')) as db,db,db.cursor() as c:
                device,_,_ = access.authenticate(c,handler.headers)
                c.execute('SELECT expires_at FROM qcloud365.device WHERE id=%s',(device,))
                expires = c.fetchone()[0]
                c.execute('SELECT layer FROM qcloud365.layer_access WHERE device=%s',(device,))
                granted = {row[0] for row in c.fetchall()}
        handler.send_response(200)
        handler.send_header('Content-Type','text/event-stream; charset=utf-8')
        handler.send_header('Cache-Control','no-store, no-transform')
        handler.send_header('X-Accel-Buffering','no')
        handler.end_headers()
        def emit(kind,layer=None):
            data = dict(type=kind)
            if layer:
                data['layer'] = layer
            handler.wfile.write(b'data: '+json.dumps(data).encode()+b'\n\n')
            handler.wfile.flush()
        emit('ready')
        heartbeat = time.monotonic()+8
        while not mailbox.overflow:
            remaining = heartbeat-time.monotonic()
            if remaining<=0:
                handler.wfile.write(b': keepalive\n\n')
                handler.wfile.flush()
                heartbeat = time.monotonic()+8
                continue
            try:
                topic = mailbox.get(timeout=remaining)
            except queue.Empty:
                continue
            if topic=='disconnect':
                return
            if admin:
                emit('refresh')
            elif datetime.now(timezone.utc)>=expires or topic=='device:'+str(device):
                return
            elif topic.startswith('layer:') and topic[6:] in granted:
                emit('layer',topic[6:])
            elif topic in ('demo','settings') or (granted and topic in ('projects','catalog')):
                emit(topic)
    except access.Unauthorized:
        handler.send(401,{})
    except (OSError,ConnectionError):
        pass
    finally:
        with _lock:
            _streams.discard(mailbox)
