import json
import tempfile
import unittest
from pathlib import Path

from native_client import unit


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.export = dict(id='export', source='gis', owner='drawing', format='dxf',
                           triggers=['source.changed'])
        self.preview = dict(id='preview', source='drawing', owner='thumbnail', format='png',
                            triggers=['manual'])

    def load(self, *entries, api=1):
        spec = json.dumps(dict(api=api, id='cad', entries=entries))
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'cad'
            path.mkdir()
            (path/'manifest.json').write_text(spec)
            return unit('plugins',root=root)

    def test_multiple_entries(self):
        self.assertEqual(unit('plugins',root='/no-installed-plugins'), {})
        entries = self.load(self.preview, self.export)
        self.assertEqual(entries['cad/preview']['source'], entries['cad/export']['owner'])

    def test_invalid_contracts(self):
        for change in [dict(owner='gis'), dict(owner='drawing'), dict(id='export'),
                       dict(source='thumbnail'), dict(source='missing'), dict(format='../bad'),
                       dict(triggers=['unknown']), dict(triggers=[])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.load(self.export, self.preview | change)
        with self.assertRaises(ValueError):
            self.load(self.export, api=2)
