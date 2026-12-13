"""Exercise the real PyQGIS registry, Browser model, project, edit and network APIs."""
from pathlib import Path
import json
import sys
import os
import time
sys.path.insert(0, os.environ.get('TEST_PLUGIN',str(Path(__file__).resolve().parents[1] / 'qgis')))
from qgis.core import QgsApplication, QgsBrowserModel, QgsProject, QgsFeature, QgsGeometry
from qcloud365.plugin import QCloud365, scan

app = QgsApplication([], False)
app.initQgis()
plugin = QCloud365(None)
plugin.cache = Path(sys.argv[1]).resolve()
plugin.provider.cache = plugin.cache
plugin.provider.credential = os.environ['OFFICE_TOKEN']
plugin.initGui()
registered = sys.argv[2].startswith('registered-')
if registered:
    selected, = plugin.choices()
    assert selected['table']=='trails'
    if sys.argv[2]!='registered-write':
        assert plugin.open_copy(selected).is_file()
model = QgsBrowserModel()
model.initialize()
index = next(model.index(i,0) for i in range(model.rowCount()) if model.index(i,0).data() == 'QCloud365')
root = model.dataItem(index)
print('Browser:', root.name(),root.path(),flush=True)
root.populate(True)
label = 'client_test.trails' if registered else 'QCloud365 demo'
children = [model.index(i,0,index) for i in range(model.rowCount(index))]
print('Catalog:',[i.data() for i in children],flush=True)
child_index = next(i for i in children if i.data()==label)
child = model.dataItem(child_index)
if sys.argv[2]=='registered-write':
    child.populate(True)
    child = model.dataItem(model.index(0,0,child_index))
print('Project:',child.name(),child.path(),flush=True)
p = QgsProject.instance()
assert p.read(child.path())
layer = plugin.layer()
assert layer and layer is plugin.bound

def wait_for(check):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        app.processEvents()
        if check():
            return
        time.sleep(.02)
    raise TimeoutError(f'QGIS synchronization stalled: {plugin.message}, {plugin.scan(layer)}')


if registered:
    assert layer.crs().authid()=='EPSG:3857'
    wait_for(lambda: plugin.message=='Synced')
    if sys.argv[2]=='registered-insert':
        assert layer.startEditing()
        layer.beginEditCommand('Add trail')
        f = QgsFeature(layer.fields())
        f['attr_1'] = 'Added'
        f.setGeometry(QgsGeometry.fromWkt('LINESTRING(1 1,2 2)'))
        assert layer.addFeature(f)
        layer.endEditCommand()
        wait_for(lambda: 'edits' not in plugin.outbox.request())
        with plugin.outbox.transaction() as db:
            local, permanent = db.execute('SELECT local,permanent FROM aliases').fetchone()
            assert local!=permanent and permanent=='1'
        assert layer.commitChanges()
    elif sys.argv[2]=='registered-deleted':
        assert list(plugin.scan(layer))==['17']
    elif sys.argv[2]=='registered-write':
        assert plugin.scan(layer)['17']['name']=='Creek'
        f = next(layer.getFeatures())
        assert layer.startEditing()
        layer.beginEditCommand('Change trail')
        assert layer.changeAttributeValue(f.id(),layer.fields().indexOf('attr_1'),'Office')
        layer.endEditCommand()
        wait_for(lambda: 'edits' not in plugin.outbox.request())
        assert layer.commitChanges()
    else:
        rows = plugin.scan(layer)
        assert rows['17']['name']=='Field' and rows['17']['path']['coordinates']==[[1,2],[5,8]], rows
    print('CHECK QGIS registered',flush=True)
elif sys.argv[2] == 'offline-test':
    assert layer.startEditing()
    for status in ('First offline', 'Second offline'):
        layer.beginEditCommand('Offline change')
        assert layer.changeAttributeValue(1,layer.fields().indexOf('status'),status)
        layer.endEditCommand()
    with plugin.outbox.transaction() as db:
        assert db.execute('SELECT count(*) FROM queue').fetchone() == (2,)
    assert layer.isModified()
    assert layer.commitChanges()
else:
    wait_for(lambda: plugin.message == 'Synced' or plugin.message.startswith('Conflicts:'))
    print('Before',plugin.scan(layer),flush=True)
    if len(sys.argv)>2 and sys.argv[2] != '-':
        assert layer.startEditing()
        layer.beginEditCommand('Edit status')
        assert layer.changeAttributeValue(1,layer.fields().indexOf('status'),sys.argv[2])
        layer.endEditCommand()
        wait_for(lambda: 'edits' not in plugin.outbox.request())
        with plugin.outbox.transaction() as db:
            local, server = db.execute('SELECT local_id, ephemeral_id FROM receipts').fetchone()
            assert len(local)==36 and server.isdigit()
        assert layer.isModified(), 'Sync must not force a QGIS save'
        assert layer.commitChanges()
print('After',plugin.scan(layer),plugin.message,flush=True)
plugin.unload()
p.clear()
del child,layer,root,model,plugin
app.exitQgis()
