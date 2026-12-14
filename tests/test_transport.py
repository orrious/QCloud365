import io
import unittest
from zipfile import ZipFile

from package import archive, PLUGINS
from transport import Transport, origin


class TransportTest(unittest.TestCase):
    def test_invalid_config(self):
        for url in ('http://gis.example', 'https://example/path', 'https://example?x',
                    'https://user@example', 'https://example:99999', 'https://example:0'):
            with self.assertRaises(ValueError):
                origin(url)
        with self.assertRaises(ValueError):
            Transport('https://example', 'cert', '')
        with self.assertRaises(ValueError):
            Transport(cert='cert', key='key')

    def test_both_clients_match_config(self):
        for name in PLUGINS:
            with ZipFile(io.BytesIO(archive(name, 'https://gis.example:8443'))) as z:
                data = b''.join(z.read(f) for f in z.namelist())
                self.assertIn(b'https://gis.example:8443', data)
                self.assertNotIn(b'http://127.0.0.1', data)
