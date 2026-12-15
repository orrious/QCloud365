"""Exercise the installed desktop plugin, substituting just the browser and input dialog."""
import os
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.environ['TEST_PLUGIN'])
from qgis.core import QgsApplication, QgsProject
import psycopg2
from contextlib import closing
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
first=plugin.provider.credential
assert first and plugin.renew_timer.isActive()
deadline=time.monotonic()+18
while first==plugin.provider.credential and time.monotonic()<deadline:
    app.processEvents()
    time.sleep(.02)
assert plugin.provider.credential and plugin.provider.credential!=first
layer, = plugin.choices()
assert layer['table'] == 'stops' and not layer['editable']
assert os.environ['PGDATABASE']=='oneqgis_identity_test'
copy=plugin.open_copy(layer)
assert QgsProject.instance().read(str(copy))
plugin.attach()
def wait_for(condition):
    deadline=time.monotonic()+9
    while not condition() and time.monotonic()<deadline:
        app.processEvents()
        time.sleep(.02)
    assert condition(),plugin.message
wait_for(lambda:plugin.synced)
with closing(psycopg2.connect('')) as db:
    with db,db.cursor() as c:
        c.execute('ALTER TABLE survey.stops ENABLE ROW LEVEL SECURITY')
    wait_for(lambda:plugin.bound.featureCount()==0)
    assert plugin.bound.readOnly()
    with db,db.cursor() as c:
        c.execute('ALTER TABLE survey.stops DISABLE ROW LEVEL SECURITY')
    wait_for(lambda:plugin.bound.featureCount()==1)
    with db,db.cursor() as c:
        c.execute('REVOKE SELECT ON survey.stops FROM oq_reader')
    wait_for(lambda:not (copy.parent/'features.gpkg').exists())
    assert not copy.exists() and not plugin.bound
    with db,db.cursor() as c:
        c.execute('GRANT SELECT ON survey.stops TO oq_reader')
QgsProject.instance().clear()
print('PASS: QGIS received external REVOKE and removed the local layer')
plugin.sign_out()
assert not plugin.provider.credential
del plugin
app.exitQgis()
print('PASS: QGIS OIDC code exchange, automatic renewal, scoped catalog and sign-out')
