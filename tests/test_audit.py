import json
import logging
from types import SimpleNamespace
import unittest
import _oneqgis
from layers import audit


class AuditTest(unittest.TestCase):
    def test_sensitive_data_never_enters_event(self):
        for path, expected in [('/download/secret/file.zip?token=secret', '/download/*'),
                               ('/v2/projects/secret/sync', '/v2/projects/*/sync'),
                               ('/admin/settings?password=secret', '/admin/settings'),
                               ('/secret', 'unknown')]:
            handler = SimpleNamespace(path=path, command='GET')
            handler.route = _oneqgis.route(handler.command, handler.path, [])
            audit.begin(handler)
            with self.assertLogs('oneqgis', logging.INFO) as captured:
                audit.emit('http.request', **handler.context, password='secret',
                           token='secret', body='secret', authorization='secret')
            line = audit.JsonLog().format(captured.records[0])
            self.assertNotIn('secret', line)
            self.assertEqual(json.loads(line)['route'], expected)

    def test_emit_committed_change_only_once(self):
        handler = SimpleNamespace(path='/admin/devices', command='POST')
        handler.route = _oneqgis.route(handler.command, handler.path, [])
        audit.begin(handler)
        handler.change = ('credential.revoked', dict(target_device=7))
        with self.assertLogs('oneqgis', logging.INFO) as captured:
            audit.committed(handler)
            audit.committed(handler)
        self.assertEqual(len(captured.records), 1)
        entry = json.loads(audit.JsonLog().format(captured.records[0]))
        self.assertEqual(entry['target_device'], 7)
        self.assertEqual(entry['event'], 'credential.revoked')
