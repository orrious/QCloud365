"""QGIS 3.40 Browser integration and synchronization for the demo working copy."""
import io
import json
from .outbox import Outbox
from pathlib import Path
import tempfile
import urllib.request
import zipfile

from qgis.core import (Qgis, QgsApplication, QgsDataCollectionItem, QgsDataItemProvider,
                       QgsErrorItem, QgsProjectItem, QgsFeature, QgsGeometry, QgsPointXY,
                       QgsProject, QgsNetworkAccessManager)
from qgis.PyQt.QtCore import QTimer, QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtWidgets import QAction, QInputDialog, QLineEdit

URL = 'http://127.0.0.1:8765'
LAYER_ID = 'qcloud365_demo_points'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(route, credential):
    if not credential:
        raise ValueError('Use Plugins → QCloud365 → Sign in, then refresh')
    request = urllib.request.Request(URL + route, headers={'Authorization':'Bearer ' + credential})
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=3) as r:
        return r.read()


def checkout(cache, credential):
    project = cache / 'QCloud365.qgs'
    if not project.exists():
        listing = json.loads(fetch('/projects', credential))
        if not listing or listing[0]['path'] != '/QCloud365.zip':
            raise ValueError('Missing demo')
        cache.parent.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
            dest = Path(tmp) / 'copy'
            dest.mkdir()
            with zipfile.ZipFile(io.BytesIO(fetch('/QCloud365.zip', credential))) as package:
                for name in ('QCloud365.qgs', 'points.gpkg'):
                    (dest / name).write_bytes(package.read(name))
            if not project.exists():
                dest.rename(cache)
    return project


class Projects(QgsDataCollectionItem):
    def __init__(self, provider):
        super().__init__(None, 'QCloud365', 'qcloud365:/', 'qcloud365')
        self.source = provider
        self.setIconName('mIconDbSchema.svg')

    def createChildren(self):
        try:
            path = checkout(self.source.cache, self.source.credential)
            return [QgsProjectItem(self, 'QCloud365 demo', str(path), 'qcloud365')]
        except Exception as e:
            return [QgsErrorItem(self, 'Check local service and refresh: '+str(e), 'qcloud365:/error')]


class Browser(QgsDataItemProvider):
    def __init__(self, cache):
        super().__init__()
        self.cache = cache
        self.credential = None

    def name(self):
        return 'QCloud365'

    def capabilities(self):
        return Qgis.DataItemProviderCapability.NetworkSources

    def createDataItem(self, path, parentItem):
        if not path and parentItem is None:
            return Projects(self)


def scan(layer):
    if layer.subsetString():
        raise ValueError('Clear the layer filter before synchronizing')
    rows = {'1': None, '2': None}
    for f in layer.getFeatures():
        uid = f['uid']
        if uid not in rows or rows[uid] is not None:
            raise ValueError('Only the two existing demo points are supported')
        if not all(isinstance(f[k], str) for k in ['owner', 'status']):
            raise ValueError('Fill in both text fields')
        if f.geometry().isEmpty():
            raise ValueError('Empty point')
        p = f.geometry().asPoint()
        rows[uid] = [f['owner'], f['status'], p.x(), p.y()]
    return rows


def apply_updates(layer, changes):
    existing = {f['uid']: f for f in layer.getFeatures()}
    if layer.isEditable() or not layer.startEditing():
        raise RuntimeError('Layer busy')
    try:
        for uid, v in changes.items():
            f = existing.get(uid)
            if v is None:
                ok = layer.deleteFeature(f.id())
            else:
                if f is None:
                    f = QgsFeature(layer.fields())
                    f['uid'] = uid
                f['owner'], f['status'] = v[:2]
                f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(*v[2:])))
                ok = layer.updateFeature(f) if uid in existing else layer.addFeature(f)
            if not ok:
                raise RuntimeError('Working copy update failed')
        if not layer.commitChanges():
            raise RuntimeError(str(layer.commitErrors()))
    except Exception:
        layer.rollBack()
        raise
    layer.triggerRepaint()


class QCloud365:
    def __init__(self, iface):
        self.iface = iface
        self.cache = Path(QgsApplication.qgisSettingsDirPath()) / 'qcloud365-demo'
        self.provider = Browser(self.cache)
        self.timer = QTimer()
        self.timer.timeout.connect(self.tick)
        self.reply = None
        self.message = ''
        self.generation = 0
        self.bound = None

    def sign_in(self):
        value, ok = QInputDialog.getText(self.iface.mainWindow(), 'QCloud365',
                                         'Device token for ' + URL, QLineEdit.Password)
        if ok:
            self.provider.credential = value.strip()
            self.report('Refresh QCloud365 in Browser')

    def initGui(self):
        if self.iface:
            self.login = QAction('Sign in', self.iface.mainWindow())
            self.login.triggered.connect(self.sign_in)
            self.iface.addPluginToMenu('QCloud365', self.login)
        QgsApplication.dataItemProviderRegistry().addProvider(self.provider)
        QgsProject.instance().readProject.connect(self.attach)
        self.timer.start(900)
        self.attach()

    def unload(self):
        self.provider.credential = None
        if self.iface:
            self.iface.removePluginMenu('QCloud365', self.login)
            self.login.deleteLater()
        self.timer.stop()
        self.generation += 1
        if self.reply is not None:
            self.reply.abort()
        self.disconnect()
        QgsProject.instance().readProject.disconnect(self.attach)
        QgsApplication.dataItemProviderRegistry().removeProvider(self.provider)

    def layer(self):
        p = QgsProject.instance()
        if Path(p.fileName()) == self.cache / 'QCloud365.qgs':
            layer = p.mapLayer(LAYER_ID)
            if layer and layer.isValid() and Path(layer.source().split('|')[0]) == self.cache / 'points.gpkg':
                return layer

    def signals(self):
        layer = self.bound
        return [(layer.editCommandEnded,self.changed),
                (layer.featureDeleted,self.deleted),
                (layer.undoStack().indexChanged,self.schedule),
                (layer.editingStopped,self.schedule),
                (layer.attributeValueChanged,self.schedule),
                (layer.geometryChanged,self.schedule)]

    def disconnect(self):
        if self.bound is not None:
            try:
                for signal,slot in self.signals():
                    signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
            self.bound = None

    def attach(self, *_):
        self.generation += 1
        self.disconnect()
        self.bound = self.layer()
        if self.bound is not None:
            self.outbox = Outbox(self.cache)
            self.applying = False
            self.removed = set()
            self.observe()
            for signal,slot in self.signals():
                signal.connect(slot)
            self.report('QCloud365 active. Completed edits synchronize immediately.')

    def observe(self):
        self.seen = scan(self.bound)
        self.fids = {f.id():f['uid'] for f in self.bound.getFeatures()}
        self.removed.clear()

    def deleted(self, fid):
        if not self.applying and fid in self.fids:
            self.removed.add(self.fids[fid])
            self.schedule()

    def schedule(self, *_):
        if not self.applying:
            token = self.generation
            QTimer.singleShot(0, lambda: self.changed() if token == self.generation else None)

    def changed(self, *_):
        layer = self.layer()
        if self.applying or not layer or layer is not self.bound or layer.isEditCommandActive():
            return
        try:
            now = scan(layer)
            if now != self.seen:
                self.outbox.capture(self.seen, now, self.removed)
                self.observe()
                self.tick()
        except Exception as exc:
            self.report(str(exc))

    def report(self, message):
        if message != self.message:
            self.message = message
            if self.iface:
                self.iface.messageBar().pushMessage('QCloud365', message, duration=5)
            else:
                print('QCloud365', message, flush=True)

    def tick(self):
        if not self.provider.credential:
            return
        layer = self.layer()
        if not layer or layer is not self.bound or self.reply is not None or layer.isEditCommandActive():
            return
        try:
            sent = self.outbox.request()
            if 'known' in sent and (layer.isModified() or scan(layer) != self.seen):
                return
        except Exception as e:
            self.report(str(e))
            return
        token = self.generation
        req = QNetworkRequest(QUrl(URL + '/v2/sync'))
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        req.setRawHeader(b'Authorization', ('Bearer '+self.provider.credential).encode())
        req.setRawHeader(b'Content-Type', b'application/json')
        req.setRawHeader(b'X-QCloud365', b'demo')
        req.setTransferTimeout(5000)
        data = json.dumps(sent).encode()
        reply = QgsNetworkAccessManager.instance().post(req, data)
        self.reply = reply

        def finished():
            self.reply = None
            reply.deleteLater()
            if token != self.generation or self.layer() is not layer:
                return
            if reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) in (401,403):
                self.provider.credential = None
                self.report('Access denied. Check device permissions and sign in again.')
                return
            if reply.error():
                self.report('Offline or rejected. Retrying.')
                return
            try:
                response = json.loads(bytes(reply.readAll()))
                if 'edits' in sent:
                    self.outbox.acknowledge(sent['edits'],response)
                    self.report('Change acknowledged')
                    QTimer.singleShot(0,self.tick)
                    return
                if layer.isModified() or layer.isEditCommandActive() or self.outbox.request() != sent:
                    return
                current = scan(layer)
                if current != self.seen:
                    return
                changes = {k:r['v'] for k,r in response['points'].items() if current[k] != r['v']}
                if changes:
                    if layer.isEditable():
                        self.report('Exit edit mode to apply incoming updates.')
                        return
                    self.applying = True
                    try:
                        apply_updates(layer, changes)
                        self.observe()
                    finally:
                        self.applying = False
                conflicts = self.outbox.checkpoint(response)
                issues = ['Point {} ({})'.format(c['uid'], ', '.join(c['fields'])) for c in conflicts]
                self.report('Conflicts: ' + ', '.join(issues) if issues else 'Synced')
            except Exception as e:
                self.report(str(e))
        reply.finished.connect(finished)
