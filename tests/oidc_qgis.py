"""Exercise the installed desktop plugin, substituting just the browser and input dialog."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.environ['TEST_PLUGIN'])
from qgis.core import QgsApplication
from qgis.PyQt.QtGui import QDesktopServices
from qgis.PyQt.QtWidgets import QInputDialog
from oneqgis.plugin import OneQGIS, OIDC, URL

assert OIDC
app = QgsApplication([], False)
app.initQgis()
plugin = OneQGIS(SimpleNamespace(mainWindow=lambda: None))
plugin.report = lambda message: None
with patch.object(QDesktopServices, 'openUrl') as browser, \
     patch.object(QInputDialog, 'getText', return_value=(sys.stdin.read(),True)):
    plugin.sign_in()
    assert browser.call_args.args[0].toString() == URL+'/signin'
assert plugin.provider.credential
layer, = plugin.choices()
assert layer['table'] == 'stops' and not layer['editable']
plugin.sign_out()
assert not plugin.provider.credential
del plugin
app.exitQgis()
print('PASS: QGIS OIDC code exchange, scoped catalog and sign-out')
