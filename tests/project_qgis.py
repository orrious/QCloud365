"""Publish via native PostgreSQL project storage, then edit the offline project."""
import os
from pathlib import Path
import sys
import time
import json

sys.path.insert(0,os.environ['TEST_PLUGIN'])
from qgis.core import (QgsApplication,QgsProject,QgsDataSourceUri,QgsVectorLayer,
                       QgsRelation,QgsEditorWidgetSetup)
from qgis.PyQt.QtGui import QColor
from oneqgis.plugin import OneQGIS,fetch,registered


def publish(p):
    db = os.environ['PGDATABASE']
    uri = QgsDataSourceUri()
    uri.setConnection('','',db,'','')
    for name,key,geometry in [('trails','code','path'),('stops','id','geom')]:
        uri.setDataSource('client_test',name,geometry,'',key)
        layer = QgsVectorLayer(uri.uri(False),name,'postgres')
        assert layer.isValid(),layer.error().message()
        p.addMapLayer(layer)
        layer.renderer().symbol().setColor(QColor('#125689'))
        layer.setEditorWidgetSetup(layer.fields().indexOf('name'),QgsEditorWidgetSetup('TextEdit',{'IsMultiline':True}))
    rel = QgsRelation()
    rel.setId('trail_stops')
    rel.setName('Trail stops')
    rel.setReferencedLayer(p.mapLayersByName('trails')[0].id())
    rel.setReferencingLayer(p.mapLayersByName('stops')[0].id())
    rel.addFieldPair('trail','code')
    assert rel.isValid()
    p.relationManager().addRelation(rel)
    p.writeEntry('Survey','/season','summer')
    assert p.write(f'postgresql:///?dbname={db}&schema=client_projects&project=Routes'),p.error()


def verify(p):
    from oneqgis.timeline import Timeline
    plugin = OneQGIS(None)
    plugin.provider.credential = os.environ['OFFICE_TOKEN']
    plugin.initGui()
    meta, = registered.project_choices(plugin.cache,plugin.provider.credential,fetch)
    timeline = json.loads(fetch("/v2/projects/"+meta["id"]+"/timeline",plugin.provider.credential,{"limit":200}))
    assert timeline["events"]
    historic = json.loads(fetch("/v2/projects/"+meta["id"]+"/timeline",plugin.provider.credential,{"at":timeline["now"]}))
    assert len(historic["layers"])==2 and "readOnly=\"1\"" in historic["xml"]
    path = registered.project_checkout(plugin.cache,meta,plugin.provider.credential,fetch)
    assert p.read(str(path)),p.error()
    if len(plugin.sessions)!=2:
        print(path,[(l.id(),l.isValid(),l.source()) for l in p.mapLayers().values()],flush=True)
    assert len(plugin.sessions)==2
    from types import SimpleNamespace
    from oneqgis.plugin import URL
    plugin.iface = SimpleNamespace(mainWindow=lambda:None)
    dock = Timeline(plugin,URL)
    plugin.iface = None
    dock.reload()
    for _ in range(300):
        app.processEvents()
        if dock.items.count():
            break
        time.sleep(.02)
    assert dock.items.count(),dock.status.text()
    dock.items.setCurrentRow(0)
    assert dock.at.text() and not dock.accept.isEnabled()
    assert dock.rows[0]['key']
    dock.toggle(dock.items.item(0))
    assert any(row.get('heading') for row in dock.rows)
    dock.download()
    for _ in range(350):
        app.processEvents()
        if dock.cached:
            break
        time.sleep(.02)
    assert dock.cached, dock.status.text()
    from oneqgis import offline
    from tempfile import TemporaryDirectory
    from contextlib import closing
    import sqlite3
    with TemporaryDirectory() as directory:
        end = offline.read(dock.cached)[1]
        offline.materialize(dock.cached,end,path.parent,Path(directory))
        copy = QgsProject()
        assert copy.read(str(Path(directory)/'History.qgs')),copy.error()
        assert copy.relationManager().relation('trail_stops').isValid()
        for layer in meta['layers']:
            historical = copy.mapLayer(layer['mapId'])
            assert historical.isValid() and historical.readOnly()
            assert historical.featureCount()==p.mapLayer(layer['mapId']).featureCount()
            assert historical.renderer().symbol().color().name()=='#125689'
            with closing(sqlite3.connect(Path(directory)/(layer['id']+'.gpkg'))) as db:
                assert db.execute('SELECT count(*) FROM oneqgis_events').fetchone()==(0,)
        copy.clear()
    print('PASS: QGIS grouped history, cache and offline project reconstruction')
    dock.deleteLater()
    assert p.relationManager().relation('trail_stops').isValid()
    assert p.readEntry('Survey','/season')[0]=='summer'
    for session in plugin.sessions:
        layer = session.bound
        assert layer.renderer().symbol().color().name()=='#125689'
        index = layer.fields().indexOf('name')
        assert layer.editorWidgetSetup(index).config()['IsMultiline']
        assert layer.startEditing()
        layer.beginEditCommand('Edit '+layer.name())
        assert layer.changeAttributeValue(next(layer.getFeatures()).id(),index,'Office '+layer.name())
        layer.endEditCommand()
        assert layer.commitChanges()
    for _ in range(600):
        app.processEvents()
        if all(s.message=='Synced' and 'edits' not in s.outbox.request() for s in plugin.sessions):
            break
        time.sleep(.02)
    else:
        raise TimeoutError('Project edits did not synchronize')
    trails = p.mapLayersByName('trails')[0]
    plugin.provider.credential = None
    plugin.subscribe()
    trails.renderer().symbol().setColor(QColor('#da3045'))
    p.writeEntry('Survey','/season','winter')
    for _ in range(180):
        app.processEvents()
        if plugin.design.blocked():
            break
        time.sleep(.02)
    first = plugin.design.next()
    assert first,plugin.message
    plugin.unload()
    p.clear()
    plugin = OneQGIS(None)
    plugin.initGui()
    assert p.read(str(path))
    assert plugin.design.next()==first
    queue = plugin.design
    plugin.provider.credential = os.environ['OFFICE_TOKEN']
    plugin.subscribe()
    for _ in range(600):
        app.processEvents()
        if not queue.blocked() and not plugin.checking:
            break
        time.sleep(.02)
    assert not queue.blocked(),(plugin.message,queue.next())
    with queue.transaction() as db:
        receipts = dict(db.execute('SELECT local_id,server_id FROM changes'))
        assert len(receipts)>=2 and all(n.isdigit() for n in receipts.values())
    route = '/v2/projects/'+meta['id']+'/sync'
    retry = json.loads(fetch(route,plugin.provider.credential,first))
    assert receipts[first['id']]==retry['ack'][first['id']]
    delta = json.loads(fetch(route,os.environ['FIELD_TOKEN'],dict(known=meta['bases'])))
    assert {'renderer-v2','properties'} <= {c['section'] for c in delta['changes']},delta
    print('PASS: automatic style and setting capture, offline restart, stable project receipts, incremental read')
    updated, = json.loads(fetch('/v2/projects',plugin.provider.credential))['projects']
    assert updated['version']!=meta['version']
    fresh = registered.project_checkout(plugin.cache,updated,plugin.provider.credential,fetch)
    assert fresh!=path and path.exists()
    assert p.read(str(fresh))
    assert p.readEntry('Survey','/season')[0]=='winter'
    assert p.mapLayersByName('trails')[0].renderer().symbol().color().name()=='#da3045'
    assert p.relationManager().relation('trail_stops').isValid()
    plugin.unload()
    db = os.environ['PGDATABASE']
    assert p.read(f'postgresql:///?dbname={db}&schema=client_projects&project=Routes'),p.error()
    assert len(p.mapLayers())==2
    assert all(l.isValid() and l.providerType()=='postgres' for l in p.mapLayers().values())
    assert p.readEntry('Survey','/season')[0]=='winter'
    assert p.mapLayersByName('trails')[0].renderer().symbol().color().name()=='#da3045'
    assert p.relationManager().relation('trail_stops').isValid()


def upgrade(p):
    plugin = OneQGIS(None)
    plugin.initGui()
    token = os.environ['OFFICE_TOKEN']
    meta, = json.loads(fetch('/v2/projects',token))['projects']
    path = registered.project_checkout(plugin.cache,meta,token,fetch)
    assert p.read(str(path))
    # Receive the field team's last online edits before working offline.
    plugin.provider.credential = token
    plugin.subscribe()
    for _ in range(500):
        app.processEvents()
        if all(s.synced for s in plugin.sessions):
            break
        time.sleep(.02)
    else:
        raise TimeoutError('Office could not establish a common baseline')
    plugin.provider.credential = None
    plugin.subscribe()
    trail = next(s for s in plugin.sessions if s.spec['table']=='trails')
    layer = trail.bound
    assert next(layer.getFeatures())['name']=='Field trails'
    assert layer.startEditing()
    layer.beginEditCommand('Offline trails')
    assert layer.changeAttributeValue(next(layer.getFeatures()).id(),layer.fields().indexOf('name'),'Replayed office')
    layer.endEditCommand()
    assert layer.commitChanges()
    assert 'edits' in trail.outbox.request()
    # A different author publishes a new project while both clients are offline.
    import xml.etree.ElementTree as ET
    properties = ET.parse(path).find('properties')
    properties.find('Survey/season').text = 'spring'
    fetch('/v2/projects/'+meta['id']+'/publish',token,dict(layer='',section='properties',
        base=meta['bases']['']['properties'],xml=ET.tostring(properties,encoding='unicode')))
    plugin.provider.credential = token
    plugin.subscribe()
    for _ in range(700):
        app.processEvents()
        if p.fileName()!=str(path):
            break
        time.sleep(.02)
    else:
        raise TimeoutError((plugin.message,trail.message,p.isDirty(),trail.outbox.request()))
    assert path.exists() and 'edits' not in trail.outbox.request()
    assert p.readEntry('Survey','/season')[0]=='spring'
    chosen, = registered.project_choices(plugin.cache,None,fetch)
    assert registered.revision(chosen)==Path(p.fileName()).parent.name
    assert next(p.mapLayersByName('trails')[0].getFeatures())['name']=='Replayed office'
    plugin.unload()
    print('PASS: QGIS replayed offline edits before automatic project update')


app = QgsApplication([],False)
app.initQgis()
p = QgsProject.instance()
{'publish':publish,'verify':verify,'upgrade':upgrade}[sys.argv[1]](p)
p.clear()
app.exitQgis()
