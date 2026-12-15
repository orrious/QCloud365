"""Local authorization decisions and durable hand-off of offline edits."""
import json
import sqlite3
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from uuid import uuid4
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'qgis'))
from oneqgis import cache
from oneqgis.outbox import Outbox


class CacheTests(unittest.TestCase):
    def test_deadlines(self):
        policy=dict(days=30,expires=100,requireLogin=False,encrypted=['restricted'])
        self.assertEqual(cache.mode(policy,101),'edit')
        self.assertEqual(cache.mode(policy,101+30*86400),'read')
        self.assertEqual(cache.mode(dict(policy,requireLogin=True),101+30*86400),'locked')
        self.assertTrue(cache.protected(policy,'restricted'))
        self.assertFalse(cache.protected(policy,'public'))

    def test_preserve_review_until_acknowledged(self):
        with TemporaryDirectory() as folder:
            base=Path(folder)
            box=Outbox(base,{'key':5})
            spec=dict(id=str(uuid4()),reviewProof='proof')
            edit=dict(id=str(uuid4()),uid='key',kind='delete',changes={})
            with box.transaction() as db:
                db.execute('INSERT INTO queue(command) VALUES (?)',(json.dumps([edit]),))
            cache.isolate(base/'profile',box,spec)
            self.assertEqual(box.request()['known'],{'key':0})
            calls=[]
            def send(route,token,body):
                calls.append(body)
                if len(calls)==1:
                    raise OSError('interrupted')
                return json.dumps(dict(ack={edit['id']:'17'},held=True,revisions={'key':5}))
            with self.assertRaises(OSError):
                cache.submit(base/'profile','token',send)
            cache.submit(base/'profile','token',send)
            cache.submit(base/'profile','token',send)
            self.assertEqual(len(calls),2)
            self.assertEqual(calls[0],calls[1])
            self.assertEqual(calls[0]['edits'],[dict(edit,rev=5)])
            with Outbox(base/'profile-review',{}).transaction() as db:
                self.assertEqual(db.execute('SELECT local_id,ephemeral_id FROM receipts').fetchone(),(edit['id'],'17'))

    def test_row_eviction(self):
        with TemporaryDirectory() as folder:
            base=Path(folder)
            box=Outbox(base,{'1':1,'2':1})
            box.checkpoint(dict(points={'1':dict(v=None,rev=0,evict=True)},conflicts=[]))
            self.assertEqual(box.request()['known'],{'2':1})
            with sqlite3.connect(base/'features.gpkg') as db:
                db.executescript("""CREATE TABLE oneqgis_events(qc_key TEXT);
                    CREATE TABLE gpkg_contents(min_x,min_y,max_x,max_y);
                    INSERT INTO oneqgis_events VALUES ('1'),('2');""")
                cache.scrub(base/'features.gpkg',['1'])
                self.assertEqual(db.execute('SELECT * FROM oneqgis_events').fetchall(),[('2',)])
