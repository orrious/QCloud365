"""Publish via native PostgreSQL project storage, then edit the offline project."""
import os
from pathlib import Path
import sys
import time
import json
from urllib.error import HTTPError

sys.path.insert(0,os.environ['TEST_PLUGIN'])
from qgis.core import (QgsApplication,QgsProject,QgsDataSourceUri,QgsVectorLayer,
                       QgsRelation,QgsEditorWidgetSetup)
from qgis.PyQt.QtGui import QColor
from qcloud365.plugin import QCloud365,fetch,registered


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
    plugin = QCloud365(None)
    plugin.provider.credential = os.environ['OFFICE_TOKEN']
    plugin.initGui()
    meta, = registered.project_choices(plugin.cache,plugin.provider.credential,fetch)
    path = registered.project_checkout(plugin.cache,meta,plugin.provider.credential,fetch)
    assert p.read(str(path)),p.error()
    if len(plugin.sessions)!=2:
        print(path,[(l.id(),l.isValid(),l.source()) for l in p.mapLayers().values()],flush=True)
    assert len(plugin.sessions)==2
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
    trails.renderer().symbol().setColor(QColor('#da3045'))
    assert p.write(),p.error()
    _,choices = registered.design_sections(plugin.cache,p)
    index = next(i for i,(_,b) in enumerate(choices) if b['layer']==trails.id() and b['section']=='renderer-v2')
    registered.publish(plugin.cache,p,plugin.provider.credential,fetch,index)
    route = '/v2/projects/'+meta['id']+'/publish'
    stale = dict(choices[index][1],xml='<renderer-v2 type="wrong"/>')
    try:
        fetch(route,plugin.provider.credential,stale)
    except HTTPError as exc:
        assert exc.code==409
    else:
        raise AssertionError('A stale style overwrote a newer style')
    p.writeEntry('Survey','/season','winter')
    assert p.write()
    _,choices = registered.design_sections(plugin.cache,p)
    index = next(i for i,(_,b) in enumerate(choices) if b['section']=='properties')
    registered.publish(plugin.cache,p,plugin.provider.credential,fetch,index)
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


app = QgsApplication([],False)
app.initQgis()
p = QgsProject.instance()
(publish if sys.argv[1]=='publish' else verify)(p)
p.clear()
app.exitQgis()
