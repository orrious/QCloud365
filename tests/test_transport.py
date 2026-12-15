import io
import unittest
from zipfile import ZipFile

from native_client import unit
PLUGINS = ('oneQGIS-QGIS.zip','oneQGIS-QField.zip')


class TransportTest(unittest.TestCase):
    def test_invalid_config(self):
        for url in ('http://gis.example', 'https://example/path', 'https://example?x',
                    'https://user@example', 'https://example:99999', 'https://example:0'):
            with self.assertRaises(ValueError):
                unit('archive',raw=True,name=PLUGINS[0],public_url=url)

    def test_both_clients_match_config(self):
        for name in PLUGINS:
            with ZipFile(io.BytesIO(unit('archive',raw=True,name=name,public_url='https://gis.example:8443'))) as z:
                data = b''.join(z.read(f) for f in z.namelist())
                self.assertIn(b'https://gis.example:8443', data)
                self.assertNotIn(b'http://127.0.0.1', data)
