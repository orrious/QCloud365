"""Request admission and WebSocket batching without wall-clock sleeps."""
import unittest
from types import SimpleNamespace
import _oneqgis
from unittest.mock import Mock, patch
import psycopg2
from layers import events, pool


class PoolTests(unittest.TestCase):
    def test_native_and_websocket_leases_share_capacity(self):
        app = SimpleNamespace(route=_oneqgis.route('GET','/ready',[]))
        leases = pool.Pool(1,timeout=0)
        with patch('layers.pool.psycopg2.connect',return_value=Mock(closed=False)) as connect:
            with leases.borrow():
                with self.assertRaises(pool.Busy):
                    leases.execute(app,[],[])
            connect.assert_called_once()

    def test_invalid_size_rejected(self):
        for size in (0,257):
            with self.assertRaises(ValueError):
                pool.Pool(size)

    @patch('layers.pool.psycopg2.connect')
    def test_limit_and_reuse_after_error(self, connect):
        db = connect.return_value
        db.closed = False
        leases = pool.Pool(1,timeout=0)
        with self.assertRaises(ValueError):
            with leases.borrow() as first:
                with self.assertRaises(pool.Busy):
                    with leases.borrow():
                        self.fail('exceeded limit')
                raise ValueError('request rejected')
        db.reset.assert_called_once()
        with leases.borrow() as second:
            self.assertIs(first,second)
        connect.assert_called_once()

    @patch('layers.pool.psycopg2.connect')
    def test_connection_and_reset_failures_return_capacity(self, connect):
        bad,good = Mock(closed=False),Mock(closed=False)
        bad.reset.side_effect = psycopg2.OperationalError()
        bad.close.side_effect = lambda:setattr(bad,'closed',True)
        connect.side_effect = [psycopg2.OperationalError(),bad,good]
        leases = pool.Pool(1,timeout=0)
        with self.assertRaises(psycopg2.OperationalError):
            with leases.borrow():
                self.fail()
        with leases.borrow() as first:
            self.assertIs(first,bad)
        with leases.borrow() as second:
            self.assertIs(second,good)


class BatchTests(unittest.TestCase):
    def test_deadline_is_fixed_and_grants_are_immediate(self):
        sub = events.Subscription()
        self.addCleanup(sub.close)
        sub.topics = {'layer:a','layer:b','device:1','settings'}
        sub.push('layer:other')
        self.assertIsNone(sub.flush_at)
        sub.push('layer:a')
        deadline = sub.flush_at
        self.assertEqual(sub.take(),{'batch'})
        for _ in range(50):
            sub.push('layer:a')
            sub.push('layer:b')
        self.assertEqual(deadline,sub.flush_at)
        sub.push('device:1')
        sub.push('settings')
        self.assertEqual(sub.take(),{'device:1','settings'})
        self.assertFalse(sub.due(deadline-.001))
        self.assertEqual(sub.due(deadline),['layer:a','layer:b'])
        self.assertFalse(sub.due(deadline+8))
        self.assertIsNone(sub.flush_at)
        sub.push('layer:b')
        sub.topics.remove('layer:b')
        self.assertFalse(sub.due(sub.flush_at))
