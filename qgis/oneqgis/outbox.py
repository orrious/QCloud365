"""Persistent per-project queue. Only the head may be sent or acknowledged."""
import json
import sqlite3
import uuid
from contextlib import closing, contextmanager


class Outbox:
    def __init__(self, folder, revisions=None):
        self.file = folder / 'sync.sqlite'
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS state(uid TEXT PRIMARY KEY, rev INTEGER, refresh INTEGER);
                CREATE TABLE IF NOT EXISTS queue(seq INTEGER PRIMARY KEY AUTOINCREMENT, command TEXT);
                CREATE TABLE IF NOT EXISTS receipts(local_id TEXT PRIMARY KEY, ephemeral_id TEXT UNIQUE,
                                                       held INTEGER, rev INTEGER);
                CREATE TABLE IF NOT EXISTS issues(id INTEGER PRIMARY KEY, issue TEXT);
            """)
            old = folder / 'revisions.json'
            db.execute('CREATE TABLE IF NOT EXISTS aliases(local TEXT PRIMARY KEY, permanent TEXT UNIQUE)')
            if revisions is None:
                revisions = json.loads(old.read_text()) if old.exists() else {'1':1,'2':1}
            db.executemany('INSERT OR IGNORE INTO state VALUES(?,?,0)',revisions.items())

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    def capture(self, before, after, deleted):
        with self.transaction() as db:
            edits = []
            for uid, value in after.items():
                prev = before[uid]
                if prev == value:
                    continue
                if value is None and uid not in deleted:
                    raise ValueError('Unexpected missing feature. Synchronization suspended.')
                if prev is None:
                    raise ValueError('New features are outside this demo')
                patch = {}
                if value is not None:
                    for name, i in [('owner',0),('status',1),('geometry',slice(2,4))]:
                        if prev[i] != value[i]:
                            patch[name] = value[i]
                original = dict(owner=prev[0],status=prev[1],geometry=prev[2:])
                expected = {k:original[k] for k in patch} if value is not None else original
                edits.append(dict(id=str(uuid.uuid4()),uid=uid,changes=patch,expected=expected,
                                  kind='delete' if value is None else 'update'))
            if edits:
                db.execute('INSERT INTO queue(command) VALUES(?)',(json.dumps(edits),))

    def request(self):
        with self.transaction() as db:
            head = db.execute('SELECT seq,command FROM queue ORDER BY seq LIMIT 1').fetchone()
            if head:
                edits = json.loads(head[1])
                if 'rev' not in edits[0]:
                    revisions = dict(db.execute('SELECT uid,rev FROM state'))
                    for edit in edits:
                        alias = db.execute('SELECT permanent FROM aliases WHERE local=?',(edit['uid'],)).fetchone()
                        if alias:
                            edit['uid'] = alias[0]
                        edit['rev'] = 0 if edit['kind']=='insert' else revisions[edit['uid']]
                    db.execute('UPDATE queue SET command=? WHERE seq=?',(json.dumps(edits),head[0]))
                return dict(client='QGIS',edits=edits)
            known = dict(db.execute('SELECT uid,CASE WHEN refresh THEN 0 ELSE rev END FROM state'))
            cursor = db.execute('SELECT coalesce(max(id),0) FROM issues').fetchone()[0]
            return dict(client='QGIS',known=known,conflict=cursor)

    def acknowledge(self, command, reply):
        if set(reply['ack']) != {edit['id'] for edit in command}:
            raise ValueError('Unexpected receipt')
        with self.transaction() as db:
            head = db.execute('SELECT seq,command FROM queue ORDER BY seq LIMIT 1').fetchone()
            if not head or json.loads(head[1]) != command:
                raise ValueError('Outbox changed')
            for edit in command:
                key = edit['uid']
                server_id = reply['ack'][edit['id']]
                if not isinstance(server_id,str) or not server_id.isdigit():
                    raise ValueError('Invalid oneQGIS ID')
                db.execute('INSERT INTO receipts VALUES(?,?,?,?)',
                           (edit['id'],server_id,reply['held'],reply['revisions'][key]))
                rev = edit['rev'] if reply['held'] else reply['revisions'][key]
                if edit['kind']=='insert':
                    if reply['held']:
                        continue
                    actual = reply['keys'][key]
                    db.execute('INSERT INTO aliases VALUES(?,?)',(key,actual))
                    db.execute('DELETE FROM state WHERE uid=? AND rev=0',(key,))
                    key = actual
                db.execute('INSERT OR REPLACE INTO state VALUES(?,?,1)',(key,rev))
            db.execute('DELETE FROM queue WHERE seq=?',(head[0],))

    def checkpoint(self, reply):
        with self.transaction() as db:
            for uid, row in reply['points'].items():
                if row.get('evict'):
                    db.execute('DELETE FROM state WHERE uid=?',(uid,))
                    db.execute('DELETE FROM aliases WHERE permanent=?',(uid,))
                    continue
                db.execute('INSERT OR REPLACE INTO state VALUES(?,?,0)',(uid,row['rev']))
            if reply.get('replaceConflicts'):
                db.execute('DELETE FROM issues')
            for issue in reply['conflicts']:
                db.execute('INSERT OR IGNORE INTO issues VALUES(?,?)',(issue['id'],json.dumps(issue)))
            return [json.loads(r[0]) for r in db.execute('SELECT issue FROM issues ORDER BY id')]
