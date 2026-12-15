import unittest
from native_client import unit


def merge(*values):
    return tuple(unit('merge',values=values))


def validate(body,client_labels=('QGIS','QField')):
    return unit('validate',body=body,clients=client_labels)


class TestMerge(unittest.TestCase):
    base = ['Alex', 'Open', 1, 1]

    def test_different_fields(self):
        self.assertEqual(merge(self.base, ['Sam','Open',1,1], ['Alex','Closed',1,1]),
                         (['Sam','Closed',1,1], []))

    def test_move_and_attribute(self):
        self.assertEqual(merge(self.base, ['Sam','Open',1,1], ['Alex','Open',2,2]),
                         (['Sam','Open',2,2], []))

    def test_never_splice_two_moves(self):
        self.assertEqual(merge(self.base, ['Alex','Open',1,2], ['Alex','Open',2,1]),
                         (['Alex','Open',2,1], ['geometry']))

    def test_conflict_and_independent_update(self):
        self.assertEqual(merge(self.base, ['Sam','Active',1,1], ['Kim','Open',1,1]),
                         (['Kim','Active',1,1], ['owner']))

    def test_delete_and_move_both_orders(self):
        moved = ['Alex','Open',2,1]
        self.assertEqual(merge(self.base, moved, None), (None,['deletion']))
        self.assertEqual(merge(self.base, None, moved), (moved,['deletion']))

    def test_duplicate(self):
        for local in [None, ['Sam','Open',2,1]]:
            self.assertEqual(merge(self.base, local, local), (local, []))

    def test_reject_partial_snapshot(self):
        with self.assertRaises(ValueError):
            validate(dict(client='QField',points={'1':dict(rev=1,v=None)}))

    def test_nonfinite_coordinate(self):
        with self.assertRaises(ValueError):
            validate(dict(client='QGIS',points={'1':dict(rev=1,v=['Alex','Open',float('nan'),1]),
                                                '2':dict(rev=1,v=None)}))

    def test_third_client_requires_explicit_opt_in(self):
        payload = dict(client='ExampleAdapter', points={
            k: dict(rev=1, v=self.base) for k in ['1','2']
        })
        with self.assertRaisesRegex(ValueError, 'invalid client'):
            validate(payload)
        validate(payload, client_labels=('ExampleAdapter',))
        del payload['points']['2']
        with self.assertRaisesRegex(ValueError, 'expected two'):
            validate(payload, client_labels=('ExampleAdapter',))
