"""Verify crash recovery and UUID association independently of the GIS process."""
from pathlib import Path
import unittest
from unittest.mock import patch
import sqlite3
from uuid import UUID

import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "qgis"))
from qcloud365.outbox import Outbox


class TestOutbox(unittest.TestCase):
    def setUp(self):
        # Compose containers are read-only. Keep a named DB alive across independent connections.
        uri = 'file:outbox?mode=memory&cache=shared'
        connect = sqlite3.connect
        keeper = connect(uri,uri=True)
        self.addCleanup(keeper.close)
        mock = patch('sqlite3.connect',side_effect=lambda path: connect(uri,uri=True))
        mock.start()
        self.addCleanup(mock.stop)
        self.before = {'1':['Alex','Open',1,1], '2':['Alex','Open',2,1]}
        self.after = {'1':['Alex','Done',1,1], '2':None}

    def test_reopen_atomic_ack_and_rebase(self):
        folder = Path('/fixture')
        box = Outbox(folder)
        box.capture(self.before,self.after,{'2'})
        box.capture(self.after,{'1':['Alex','Done',2,3], '2':None},set())
        request = box.request()
        edits = request['edits']
        ids = [e['id'] for e in edits]
        self.assertEqual(len(set(ids)),2)
        self.assertTrue(all(UUID(i).version == 4 for i in ids))
        self.assertEqual(edits[0]['changes'],{'status':'Done'})
        self.assertEqual(edits[1]['kind'],'delete')
        box = Outbox(folder)
        self.assertEqual(box.request(),request)
        receipt = dict(ack=dict(zip(ids,['42','wrong'])),held=False,revisions={'1':3,'2':2})
        with self.assertRaises(ValueError):
            box.acknowledge(edits,receipt)
        self.assertEqual(box.request(),request)
        with box.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM receipts').fetchone(),(0,))
        receipt['ack'][ids[1]] = '9007199254740993'
        box.acknowledge(edits,receipt)
        box = Outbox(folder)
        with box.transaction() as db:
            self.assertEqual(dict(db.execute('SELECT local_id,ephemeral_id FROM receipts')),receipt['ack'])
        second, = box.request()['edits']
        self.assertEqual(second['changes'],{'geometry':[2,3]})
        self.assertEqual(second['rev'],3)
        self.assertNotIn(second['id'],ids)

    def test_generated_key_survives_restart(self):
        folder = Path('/fixture')
        box = Outbox(folder,{})
        with box.transaction() as db:
            for kind in ('insert','update'):
                db.execute('INSERT INTO queue(command) VALUES(?)',
                           ('[{"id":"'+kind+'","uid":"temp","kind":"'+kind+'","changes":{"name":"X"}}]',))
        insert = box.request()['edits']
        self.assertEqual(insert[0]['rev'],0)
        box.acknowledge(insert,dict(ack={'insert':'911'},keys={'temp':'738'},held=False,revisions={'temp':1}))
        edit, = Outbox(folder,{}).request()['edits']
        self.assertEqual((edit['uid'],edit['rev']),('738',1))

    def test_missing_feature_is_not_a_delete(self):
        box = Outbox(Path('/fixture'))
        with self.assertRaises(ValueError):
            box.capture(self.before,self.after,set())
        self.assertNotIn('edits',box.request())
