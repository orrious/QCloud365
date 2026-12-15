import unittest
from native_client import unit


class AuditTest(unittest.TestCase):
    def test_sensitive_data_never_enters_event(self):
        for path, expected in [('/download/secret/file.zip?token=secret', '/download/*'),
                               ('/v2/projects/secret/sync', '/v2/projects/*/sync'),
                               ('/admin/settings?password=secret', '/admin/settings'),
                               ('/secret', 'unknown')]:
            label=unit('route',method='GET',path=path)['label']
            self.assertNotIn('secret',label)
            self.assertEqual(label,expected)
