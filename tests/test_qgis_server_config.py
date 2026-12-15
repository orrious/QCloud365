"""Only a signed HTTPS QGIS Server Plugin connection can enable maps."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


class QgisServerPluginConfig(unittest.TestCase):
    def test_configuration(self):
        base = {k: v for k, v in os.environ.items() if not k.startswith('ONEQGIS_QGIS_SERVER_')}

        def accepted(url='', key='', ca=''):
            env = dict(base, ONEQGIS_QGIS_SERVER_URL=url, ONEQGIS_QGIS_SERVER_KEY_FILE=key,
                       ONEQGIS_QGIS_SERVER_CA_FILE=ca)
            result = subprocess.run(['./oneqgis-server', '--unit'], env=env, capture_output=True,
                                    input=b'{"op":"route","method":"GET","path":"/ready"}', timeout=10)
            return result.returncode == 0

        url = 'https://maps.internal/oneqgis/render'
        self.assertTrue(accepted())
        self.assertFalse(accepted(url))
        with TemporaryDirectory() as work:
            key = Path(work)/'plugin.key'
            key.write_text('short')
            self.assertFalse(accepted(url, str(key)))
            key.write_text('0a'*32+'\n')
            self.assertFalse(accepted(key=str(key)))
            self.assertTrue(accepted(url, str(key)))
            self.assertFalse(accepted(url, str(key), str(Path(work)/'missing.crt')))
            self.assertFalse(accepted(url.replace('https:', 'http:'), str(key)))
            self.assertFalse(accepted(url+'?SERVICE=WMS', str(key)))
            self.assertFalse(accepted('https://maps.internal/ows', str(key)))
