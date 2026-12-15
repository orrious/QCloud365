"""Fail closed before starting when a renderer overlay is misconfigured."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


class RendererConfig(unittest.TestCase):
    def test_modes(self):
        base = {k:v for k,v in os.environ.items() if not k.startswith('ONEQGIS_RENDERER_')}
        def accepted(mode, url='', key=''):
            env = dict(base, ONEQGIS_RENDERER_MODE=mode, ONEQGIS_RENDERER_URL=url,
                       ONEQGIS_RENDERER_KEY_FILE=key)
            result = subprocess.run(['./oneqgis-server','--unit'], env=env, capture_output=True,
                                    input=b'{"op":"route","method":"GET","path":"/ready"}',timeout=10)
            return result.returncode == 0

        local = 'http://qgis-server:8767'
        url = 'https://maps.internal/oneqgis/render'
        self.assertTrue(accepted('disabled'))
        self.assertTrue(accepted('bundled', local))
        self.assertFalse(accepted('disabled',local))
        self.assertFalse(accepted('bundled',url))
        self.assertFalse(accepted('invalid'))
        self.assertFalse(accepted('existing',url))
        with TemporaryDirectory() as work:
            key = Path(work)/'renderer.key'
            key.write_text('short')
            self.assertFalse(accepted('existing',url,str(key)))
            key.write_text('0a'*32+'\n')
            self.assertTrue(accepted('existing',url,str(key)))
            self.assertFalse(accepted('existing',url.replace('https:', 'http:'),str(key)))
            self.assertFalse(accepted('existing',url+'?SERVICE=WMS',str(key)))
            self.assertFalse(accepted('existing','https://maps.internal/ows',str(key)))
