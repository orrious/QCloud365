"""QGIS 3.40 Browser integration and synchronization for the demo working copy."""
import io
import uuid
from . import registered, cache as cache_rules
import time
from .design import Design
import json
from .outbox import Outbox
from pathlib import Path
import tempfile
import urllib.request
import zipfile

from qgis.core import (Qgis, QgsApplication, QgsDataCollectionItem, QgsDataItemProvider,
                       QgsErrorItem, QgsProjectItem, QgsFeature, QgsGeometry, QgsPointXY,
                       QgsProject, QgsNetworkAccessManager)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QTimer, QUrl
from qgis.PyQt.QtNetwork import QNetworkRequest
try:
    from qgis.PyQt.QtWebSockets import QWebSocket
except ImportError:
    from PyQt5.QtWebSockets import QWebSocket
from qgis.PyQt.QtWidgets import QAction, QInputDialog, QLineEdit

URL = 'http://127.0.0.1:8765'
OIDC = False
LAYER_ID = 'oneqgis_demo_points'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(route, credential, body=None):
    if not credential:
        raise ValueError('Use Plugins → oneQGIS → Sign in, then refresh')
    request = urllib.request.Request(URL + route, data=json.dumps(body).encode() if body else None,
                                     headers={'Authorization':'Bearer ' + credential,'Content-Type':'application/json'})
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=3) as r:
        return r.read()


def checkout(cache, credential):
    project = cache / 'oneQGIS.qgs'
    if not project.exists():
        listing = json.loads(fetch('/projects', credential))
        if not listing:
            return None
        if listing[0]['path'] != '/oneQGIS.zip':
            raise ValueError('Missing demo')
        cache.parent.mkdir(exist_ok=True, parents=True)
        with tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
            dest = Path(tmp) / 'copy'
            dest.mkdir()
            with zipfile.ZipFile(io.BytesIO(fetch('/oneQGIS.zip', credential))) as package:
                for name in ('oneQGIS.qgs', 'points.gpkg'):
                    (dest / name).write_bytes(package.read(name))
            if not project.exists():
                dest.rename(cache)
    return project


class Projects(QgsDataCollectionItem):
    def __init__(self, provider):
        super().__init__(None, 'oneQGIS', 'oneqgis:/', 'oneqgis')
        self.source = provider
        self.setIconName('mIconDbSchema.svg')

    def createChildren(self):
        items = []
        try:
            if not OIDC:
                path = checkout(self.source.cache, self.source.credential)
                if path:
                    items.append(QgsProjectItem(self, 'oneQGIS demo', str(path), 'oneqgis'))
        except Exception as exc:
            items.append(QgsErrorItem(self,str(exc),'oneqgis:/demo-error'))
        try:
            self.source.groups = [g for g in self.source.groups if not sip.isdeleted(g)]
            for meta in registered.project_choices(self.source.cache,self.source.credential,fetch):
                group = registered.SharedProject(self,self.source,meta,fetch)
                self.source.groups.append(group)
                items.append(group)
            for spec in registered.choices(self.source.cache,self.source.credential,fetch):
                path = registered.registry(self.source.cache)/spec['id']/registered.project_name(spec)
                if path.exists():
                    items.append(QgsProjectItem(self,spec['schema']+'.'+spec['table'],str(path),'oneqgis'))
                else:
                    group = registered.LayerItem(self,self.source,spec,fetch)
                    self.source.groups.append(group)
                    items.append(group)
            return items
        except Exception as e:
            return items+[QgsErrorItem(self,str(e),'oneqgis:/error')]


class Browser(QgsDataItemProvider):
    def __init__(self, cache):
        super().__init__()
        self.cache = cache
        self.groups = []
        self.credential = None

    def name(self):
        return 'oneQGIS'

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


class OneQGIS:
    def __init__(self, iface):
        self.iface = iface
        self.timeline = None
        self.cache = Path(QgsApplication.qgisSettingsDirPath()).resolve() / 'oneqgis-demo'
        self.provider = Browser(self.cache)
        self.masked=False
        self.access_busy=self.access_again=False
        self.expiry_timer=QTimer()
        self.expiry_timer.setSingleShot(True)
        self.expiry_timer.timeout.connect(self.enforce_expiry)
        self.renewal = None
        self.renew_timer = QTimer()
        self.renew_timer.setSingleShot(True)
        self.renew_timer.timeout.connect(self.renew_session)
        self.timer = QTimer()
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.tick)
        self.pending = False
        self.stream = None
        self.parent_sync = None
        self.reconnect = QTimer()
        self.reconnect.setSingleShot(True)
        self.reconnect.timeout.connect(self.subscribe)
        self.design_timer = QTimer()
        self.design_timer.setSingleShot(True)
        self.design_timer.timeout.connect(self.sync_design)
        self.design_signals = []
        self.check_again = False
        self.reply = None
        self.message = ''
        self.generation = 0
        self.bound = None
        self.spec = None
        self.sessions = []
        self.member = None
        self.design = None
        self.synced = False
        self.checking = False
        self.update = None

    def offline_mode(self):
        if not OIDC:
            return 'edit'
        try:
            policy=json.loads(self.cache.with_suffix('.policy').read_text())
            if cache_rules.protected(policy,self.design.meta['id'] if self.design else ''):
                return 'locked'
            return cache_rules.mode(policy)
        except (OSError,ValueError,KeyError):
            return 'locked'

    def enforce_expiry(self):
        if not OIDC or self.parent_sync:
            return
        policy=self.cache.with_suffix('.policy')
        if policy.exists():
            data=json.loads(policy.read_text())
            delay=int((data['expires']+data['days']*86400-time.time())*1000)
            if delay>=0:
                self.expiry_timer.start(min(2000000000,delay+100))
                return
        mode=self.offline_mode()
        for worker in self.sessions or [self]:
            if worker.spec and worker.bound and mode!='edit':
                worker.bound.setReadOnly(True)
                if mode=='locked':
                    worker.bound.setSubsetString('0=1')
                    worker.masked=True
        if mode!='edit':
            if self.timeline:
                self.timeline.clear()
            self.report('Offline editing expired. Sign in to resume.')

    def check_access(self):
        if not OIDC or not self.provider.credential:
            return
        if self.parent_sync:
            self.parent_sync.check_access()
            return
        if self.access_busy:
            self.access_again=True
            return
        token=self.provider.credential
        ids={}
        for file in registered.registry(self.cache).glob('*/layer.json'):
            ids[file.parent.name]=[]
        for file in registered.projects(self.cache).glob('*/project.json'):
            for spec in json.loads(file.read_text())['layers']:
                ids[spec['id']]=[]
        for worker in self.sessions or [self]:
            if worker.spec and worker.bound:
                ids[worker.spec['id']]=[]
        body=json.dumps(dict(layers=ids)).encode()
        req=QNetworkRequest(QUrl(URL+'/v2/access'))
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,QNetworkRequest.ManualRedirectPolicy)
        req.setRawHeader(b'Content-Type',b'application/json')
        req.setRawHeader(b'Authorization',('Bearer '+token).encode())
        req.setTransferTimeout(8000)
        self.access_busy=True
        reply=QgsNetworkAccessManager.instance().post(req,body)

        def done():
            self.access_busy=False
            reply.deleteLater()
            if self.access_again:
                self.access_again=False
                QTimer.singleShot(0,self.check_access)
            if token!=self.provider.credential or reply.error():
                return
            try:
                data=json.loads(bytes(reply.readAll()))
                if data['actor']!=self.cache.with_suffix('.owner').read_text():
                    return
                policy={k:data[k] for k in ('days','requireLogin','encrypted')}
                policy['expires']=self.provider.expires
                file=self.cache.with_suffix('.policy')
                previous=json.loads(file.read_text()) if file.exists() else {}
                policy['scopes']={k:s['scope'] for k,s in data['layers'].items() if s.get('rls')}
                if previous.get('scopes',{})!=policy['scopes']:
                    cache_rules.forget_history(self.cache)
                    if self.timeline: self.timeline.clear()
                file.write_text(json.dumps(policy))
                self.reconcile(data['layers'],policy)
                self.enforce_expiry()
                cache_rules.submit(self.cache,token,fetch)
            except Exception as exc:
                self.report('Offline access check: '+str(exc))
        reply.finished.connect(done)

    def reconcile(self, access, policy):
        project=QgsProject.instance()
        removed={lid for lid,v in access.items() if v['state']=='revoked'}
        if removed:
            cache_rules.forget_history(self.cache)
            if self.timeline:
                self.timeline.clear()
        for worker in list(self.sessions) or [self]:
            if not worker.spec or not worker.bound:
                continue
            lid=worker.spec['id']
            current=access.get(lid)
            if not current:
                continue
            if lid in removed:
                worker.changed()
                cache_rules.isolate(self.cache,worker.outbox,worker.spec)
                worker.generation+=1
                layer=worker.bound
                worker.disconnect()
                if worker in self.sessions:
                    self.sessions.remove(worker)
                project.removeMapLayer(layer.id())
                project.removeMapLayer(worker.spec.get('journalId','oneqgis_events'))
                project.layerTreeRoot().addGroup('🔒 Authorization Required')
                self.report('🔒 Authorization Required')
            elif current['state']=='available':
                if worker.masked:
                    worker.bound.setSubsetString('')
                    worker.masked=False
                    worker.observe()
                worker.bound.setReadOnly(not current['editable'] or self.offline_mode()!='edit')
                if not current['editable'] and worker.spec.get('reviewProof'):
                    cache_rules.isolate(self.cache,worker.outbox,worker.spec)
                worker.tick()
        for file in list(registered.registry(self.cache).glob('*/layer.json'))+list(registered.projects(self.cache).glob('*/project.json')):
            root=file.parent
            if root.is_symlink() or file.is_symlink():
                continue
            meta=json.loads(file.read_text())
            multi=file.name=='project.json'
            stale=False
            for spec in (meta['layers'] if multi else [meta]):
                lid=str(uuid.UUID(spec['id']))
                if lid not in removed:
                    continue
                store=root/lid if multi else root
                if store.is_symlink():
                    continue
                if (store/'sync.sqlite').exists():
                    cache_rules.isolate(self.cache,Outbox(store,{}),spec)
                    cache_rules.erase_db(store/'sync.sqlite')
                cache_rules.erase_db(root/(lid+'.gpkg' if multi else 'features.gpkg'))
                stale=True
            if stale:
                # Do not reopen stale XML with protected source names.
                name='QP-'+registered.revision(meta)+'.qgs' if multi else registered.project_name(meta)
                for suffix in ('','~'):
                    (root/(name+suffix)).unlink(missing_ok=True)
                file.unlink(missing_ok=True)
                if multi and self.design and self.design.path.parent==root:
                    self.design=None
                    self.design_timer.stop()

    def sign_in(self):
        if OIDC:
            from qgis.PyQt.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(URL + '/signin'))
        label = 'Paste your single-use sign-in code from ' + URL + '/signin' if OIDC else 'Device token for ' + URL
        value, ok = QInputDialog.getText(self.iface.mainWindow(), 'oneQGIS', label, QLineEdit.Password)
        if ok:
            if OIDC:
                try:
                    req = urllib.request.Request(URL+'/auth/exchange',
                        data=json.dumps({'code':value.strip()}).encode(),
                        headers={'Content-Type':'application/json'})
                    with urllib.request.build_opener(NoRedirect()).open(req, timeout=8) as reply:
                        session = json.load(reply)
                    owner = self.cache.with_suffix('.owner')
                    if not owner.exists():
                        with owner.open('x', encoding='utf8') as out:
                            out.write(session['actor'])
                    if owner.read_text(encoding='utf8') != session['actor']:
                        self.report('Use a separate QGIS profile for this account to protect pending edits.')
                        fetch('/auth/logout', session['token'], {'logout':True})
                        return
                    self.schedule_renewal(session)
                    value = session['token']
                except (OSError, ValueError, KeyError):
                    self.report('Sign-in failed. Request a new sign-in code.')
                    return
            self.update = None
            for child in self.sessions:
                child.synced = False
            self.provider.credential = value.strip()
            self.check_access()
            self.subscribe()
            self.report('Refresh oneQGIS in Browser')

    def schedule_renewal(self, session):
        self.renew_timer.stop()
        if session:
            self.provider.expires=cache_rules.deadline(session)
        self.renewal = session.get('refresh')
        if self.renewal:
            self.renew_timer.start(session['refresh_in'] * 1000)

    def renew_session(self):
        secret = self.renewal
        if not secret:
            return
        req = QNetworkRequest(QUrl(URL+'/auth/refresh'))
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        req.setRawHeader(b'Content-Type', b'application/json')
        req.setTransferTimeout(20000)
        reply = QgsNetworkAccessManager.instance().post(req, json.dumps(dict(refresh=secret)).encode())

        def finished():
            reply.deleteLater()
            if self.renewal != secret:
                return
            status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            if not status or status >= 500 or status == 429:
                self.renew_timer.start(30000)
                return
            try:
                session = json.loads(bytes(reply.readAll()))
                if status != 200 or not session.get('token'):
                    raise ValueError()
                self.schedule_renewal(session)
                self.provider.credential = session['token']
                self.check_access()
                self.subscribe()
            except (ValueError, KeyError):
                self.schedule_renewal({})
                self.provider.credential = None
                self.subscribe()
                self.report('Session expired. Sign in again to resume synchronization.')
        reply.finished.connect(finished)

    def sign_out(self):
        self.schedule_renewal({})
        token, self.provider.credential = self.provider.credential, None
        self.subscribe()
        if token:
            try:
                fetch('/auth/logout', token, {'logout':True})
            except OSError:
                self.report('Signed out locally. Server revocation could not be confirmed.')
                return
        self.report('Signed out')

    def choices(self):
        return registered.choices(self.cache,self.provider.credential,fetch)

    def open_copy(self,spec):
        return registered.checkout(self.cache,spec,self.provider.credential,fetch)

    def choose_layer(self):
        try:
            specs = self.choices()
            if not specs:
                self.report('Sign in with a token that grants layer access.')
                return
            names = [item['schema']+'.'+item['table']+' · '+item['shape'] for item in specs]
            name,ok = QInputDialog.getItem(self.iface.mainWindow(),'oneQGIS','Registered layer',names,0,False)
            if ok:
                path = self.open_copy(specs[names.index(name)])
                self.iface.addProject(str(path))
        except Exception as exc:
            self.report(str(exc))

    def sync_design(self):
        design = self.design
        project = QgsProject.instance()
        if not design or Path(project.fileName())!=design.path:
            return
        try:
            design.capture(project)
            if design.sending or not self.provider.credential:
                return
            body = design.next()
            if not body:
                return
            req = QNetworkRequest(QUrl(URL+design.route))
            req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,QNetworkRequest.ManualRedirectPolicy)
            req.setRawHeader(b'Authorization',('Bearer '+self.provider.credential).encode())
            req.setRawHeader(b'Content-Type',b'application/json')
            req.setTransferTimeout(5000)
            reply = QgsNetworkAccessManager.instance().post(req,json.dumps(body).encode())
            design.sending = True
        except Exception as exc:
            self.report('Project changes pending: '+str(exc))
            return

        def finished():
            design.sending = False
            reply.deleteLater()
            if reply.error():
                if self.design is design:
                    self.design_timer.start(2000)
                    self.report('Project edit queued. Check connectivity and design permissions.')
                return
            try:
                result = json.loads(bytes(reply.readAll()))
                design.acknowledge(body,result)
                if self.design is design:
                    if design.next():
                        self.design_timer.start(0)
                    if result['held']:
                        self.report('Project conflict in '+body['section']+'. Local edit retained.')
                    elif not design.blocked():
                        self.check_version()
            except Exception as exc:
                self.report(str(exc))
        reply.finished.connect(finished)

    def initGui(self):
        if self.iface:
            from .timeline import Timeline
            from qgis.PyQt.QtCore import Qt
            self.timeline = Timeline(self,URL)
            self.iface.addDockWidget(Qt.LeftDockWidgetArea,self.timeline)
            self.iface.addPluginToMenu("oneQGIS",self.timeline.toggleViewAction())
            self.login = QAction('Sign in', self.iface.mainWindow())
            self.login.triggered.connect(self.sign_in)
            self.iface.addPluginToMenu('oneQGIS', self.login)
            if OIDC:
                self.logout = QAction('Sign out', self.iface.mainWindow())
                self.logout.triggered.connect(self.sign_out)
                self.iface.addPluginToMenu('oneQGIS', self.logout)
            self.choose = QAction('Open registered layer…',self.iface.mainWindow())
            self.choose.triggered.connect(self.choose_layer)
            self.iface.addPluginToMenu('oneQGIS',self.choose)
        QgsApplication.dataItemProviderRegistry().addProvider(self.provider)
        QgsProject.instance().readProject.connect(self.attach)
        QgsProject.instance().aboutToBeCleared.connect(self.disconnect)
        self.attach()

    def unload(self):
        self.expiry_timer.stop()
        self.schedule_renewal({})
        self.provider.credential = None
        if self.iface:
            self.iface.removePluginMenu("oneQGIS",self.timeline.toggleViewAction())
            self.iface.removeDockWidget(self.timeline)
            self.timeline.deleteLater()
            self.iface.removePluginMenu('oneQGIS', self.login)
            self.login.deleteLater()
            if OIDC:
                self.iface.removePluginMenu('oneQGIS', self.logout)
                self.logout.deleteLater()
            self.iface.removePluginMenu('oneQGIS',self.choose)
            self.choose.deleteLater()
        self.timer.stop()
        self.generation += 1
        if self.reply is not None:
            self.reply.abort()
        self.disconnect()
        QgsProject.instance().readProject.disconnect(self.attach)
        QgsProject.instance().aboutToBeCleared.disconnect(self.disconnect)
        QgsApplication.dataItemProviderRegistry().removeProvider(self.provider)

    def layer(self):
        p = QgsProject.instance()
        if self.member:
            if p.fileName()==self.member and p.mapLayer(self.spec['mapId']) is self.bound:
                return self.bound
            return None
        if self.spec:
            item = registered.active(self.cache,p)
            return item[1] if item and item[0]==self.spec else None
        if Path(p.fileName()) == self.cache / 'oneQGIS.qgs':
            layer = p.mapLayer(LAYER_ID)
            if layer and layer.isValid() and Path(layer.source().split('|')[0]) == self.cache / 'points.gpkg':
                return layer

    def scan(self, layer):
        return registered.scan(layer,self.spec) if self.spec else scan(layer)

    def added(self, fid):
        if self.applying or not self.spec:
            return
        layer = self.bound
        if self.spec['automatic']:
            layer.changeAttributeValue(fid,layer.fields().indexOf(self.spec.get('localKey','qc_key')),str(uuid.uuid4()))
        self.schedule()

    def signals(self):
        layer = self.bound
        design = self.parent_sync
        signals = [(layer.styleChanged,design.design_changed),
                   (layer.configChanged,design.design_changed)] if design else []
        return signals+[(layer.editCommandEnded,self.changed), (layer.featureAdded,self.added),
                (layer.featureDeleted,self.deleted),
                (layer.undoStack().indexChanged,self.schedule),
                (layer.editingStopped,self.schedule),(layer.editingStopped,self.resume),
                (layer.attributeValueChanged,self.schedule),
                (layer.geometryChanged,self.schedule)]

    def subscribe(self):
        self.reconnect.stop()
        if self.stream is not None:
            old,self.stream = self.stream,None
            old.close()
        if not self.provider.credential or not (self.sessions or self.bound):
            return
        scope = (dict(project=self.design.meta['id']) if self.design else
                 dict(layer=self.spec['id']) if self.spec else dict(demo=True))
        ws = QWebSocket()
        self.stream = ws

        def connected():
            if self.stream is ws:
                ws.sendTextMessage(json.dumps(dict(scope,token=self.provider.credential)))

        def incoming(text):
            if self.stream is ws:
                self.notified(json.loads(text))

        def closed(*_):
            if self.stream is not ws:
                return
            self.stream = None
            if ws.closeCode()==1008:
                if OIDC:
                    self.check_access()
                    return
                self.provider.credential = None
                self.report('Access denied. Sign in again.')
            elif self.provider.credential:
                self.report('Offline. Reconnecting to notifications.')
                self.reconnect.start(1500)
        ws.connected.connect(connected)
        ws.textMessageReceived.connect(incoming)
        ws.disconnected.connect(closed)
        ws.disconnected.connect(ws.deleteLater)
        ws.error.connect(closed)
        ws.open(QUrl('ws'+URL[4:]+'/v2/events'))

    def notified(self,event):
        if self.timeline:
            self.timeline.refresh()
        kind = event['type']
        if kind in ('ready','access'):
            self.check_access()
        if kind in ('ready','settings'):
            self.check_version()
            self.tick()
        elif kind in ('projects','catalog'):
            self.check_version()
        elif kind=='demo' and self.bound and not self.spec:
            self.tick()
        elif kind=='layer':
            for worker in self.sessions or [self]:
                if worker.spec and worker.spec['id']==event['layer']:
                    worker.tick()

    def design_changed(self,*_):
        if self.design:
            self.design_timer.start(100)

    def resume(self,*_):
        self.timer.start(0)
        if self.parent_sync:
            QTimer.singleShot(0,self.parent_sync.try_update)

    def check_version(self):
        if self.checking:
            self.check_again = True
            return
        if not self.sessions or not self.provider.credential:
            return
        path = Path(self.sessions[0].member)
        if path!=Path(QgsProject.instance().fileName()):
            return
        request = QNetworkRequest(QUrl(URL+'/v2/projects'))
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute,QNetworkRequest.ManualRedirectPolicy)
        request.setRawHeader(b'Authorization',('Bearer '+self.provider.credential).encode())
        request.setTransferTimeout(5000)
        token = self.generation
        self.checking = True
        reply = QgsNetworkAccessManager.instance().get(request)

        credential = self.provider.credential

        def finished():
            self.checking = False
            if self.check_again:
                self.check_again = False
                QTimer.singleShot(0,self.check_version)
            reply.deleteLater()
            if token!=self.generation or reply.error() or self.provider.credential!=credential:
                return
            try:
                payload = json.loads(bytes(reply.readAll()))
                current = payload['projects']
                if self.design and self.design.meta['id'] in payload.get('pending',{}):
                    self.design.reconcile(payload['pending'][self.design.meta['id']])
                self.update = next((p for p in current if path.parent.name.startswith(p['id']+'-')
                                    and registered.revision(p)!=path.parent.name),None)
                self.try_update()
            except (KeyError,ValueError):
                self.report('Could not read project catalog')
        reply.finished.connect(finished)

    def ready_for_update(self,path):
        project = QgsProject.instance()
        if (Path(project.fileName())!=path or project.isDirty() or
                any(getattr(layer,'isEditable',lambda:False)() for layer in project.mapLayers().values())):
            return False
        for child in self.sessions:
            layer = child.layer()
            if (not layer or child.reply is not None or not child.synced
                    or child.scan(layer)!=child.seen or 'edits' in child.outbox.request()):
                return False
        if not self.design or self.design.blocked():
            return False
        return (registered.pristine(path) and
                self.design.snapshot(project)==self.design.observed)

    def try_update(self):
        if not self.update or not self.provider.credential or not self.sessions:
            return
        path = Path(self.sessions[0].member)
        try:
            if not self.ready_for_update(path):
                self.report('Project update waiting for sync, closed edits and an unchanged project file.')
                return
            meta = self.update
            self.update = None
            target = registered.project_checkout(self.cache,meta,self.provider.credential,fetch)
            if not registered.pristine(target) or not self.ready_for_update(path):
                self.report('Local changes protected. Review the project in Browser.')
                return
            if self.iface:
                opened = self.iface.addProject(str(target))
            else:
                opened = QgsProject.instance().read(str(target))
            if not opened:
                self.report('Project update failed. Previous copy retained in Browser.')
            else:
                self.report('Opened updated project '+meta['name'])
        except Exception as exc:
            self.update = None
            self.report('Project update deferred: '+str(exc))

    def disconnect(self):
        if self.timeline:
            self.timeline.clear()
        self.design = None
        self.update = None
        self.reconnect.stop()
        self.timer.stop()
        self.design_timer.stop()
        self.pending = False
        for signal in self.design_signals:
            try:
                signal.disconnect(self.design_changed)
            except (RuntimeError,TypeError):
                pass
        self.design_signals.clear()
        if self.stream is not None:
            old,self.stream = self.stream,None
            old.close()
        for child in self.sessions:
            child.generation += 1
            child.disconnect()
            if child.reply is not None:
                child.reply.abort()
        self.sessions.clear()
        if self.bound is not None:
            try:
                for signal,slot in self.signals():
                    signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
            self.bound = None

    def attach(self, *_):
        if OIDC:
            QTimer.singleShot(0,self.enforce_expiry)
            QTimer.singleShot(0,self.check_access)
        self.generation += 1
        self.disconnect()
        project = QgsProject.instance()
        try:
            members = registered.members(self.cache,project)
            if members:
                self.spec = None
                for item in members:
                    child = OneQGIS(self.iface)
                    child.provider = self.provider
                    child.member = project.fileName()
                    child.parent_sync = self
                    self.sessions.append(child)
                    child.bind(item)
                self.design = Design(project)
                self.design_signals = [project.dirtySet,project.projectSaved,project.relationManager().changed]
                for signal in self.design_signals:
                    signal.connect(self.design_changed)
                self.subscribe()
                return
        except Exception as error:
            self.disconnect()
            self.report(str(error))
            return
        self.bind(registered.active(self.cache,project))
        self.subscribe()

    def bind(self,active):
        self.spec = active[0] if active else None
        self.bound = active[1] if active else self.layer()
        if self.bound is not None:
            self.outbox = registered.LayerOutbox(active[2],self.spec,self.bound) if active else Outbox(self.cache)
            self.applying = False
            self.removed = set()
            self.observe()
            for signal,slot in self.signals():
                signal.connect(slot)
            self.report('oneQGIS active. Completed edits synchronize immediately.')

    def observe(self):
        self.seen = self.scan(self.bound)
        self.fids = {f.id():str(f[self.spec.get('localKey','qc_key') if self.spec else 'uid']) for f in self.bound.getFeatures()}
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
            now = self.scan(layer)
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
                self.iface.messageBar().pushMessage('oneQGIS', message, duration=5)
            else:
                print('oneQGIS', message, flush=True)

    def tick(self):
        if self.sessions:
            self.sync_design()
            self.try_update()
            for child in self.sessions:
                child.tick()
            return
        if not self.provider.credential or self.masked:
            return
        layer = self.layer()
        if self.reply is not None:
            self.pending = True
            return
        if not layer or layer is not self.bound or layer.isEditCommandActive():
            return
        try:
            self.synced = False
            sent = self.outbox.request()
            if 'known' in sent and (layer.isModified() or self.scan(layer) != self.seen):
                return
        except Exception as e:
            self.report(str(e))
            return
        token = self.generation
        route = '/v2/layers/'+self.spec['id']+'/sync' if self.spec else '/v2/sync'
        req = QNetworkRequest(QUrl(URL + route))
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        active_token = self.provider.credential
        req.setRawHeader(b'Authorization', ('Bearer '+active_token).encode())
        req.setRawHeader(b'Content-Type', b'application/json')
        req.setRawHeader(b'X-oneQGIS', b'demo')
        req.setTransferTimeout(5000)
        data = json.dumps(sent).encode()
        reply = QgsNetworkAccessManager.instance().post(req, data)
        self.reply = reply
        self.pending = False

        def finished():
            self.reply = None
            reply.deleteLater()
            if token != self.generation or self.layer() is not layer:
                return
            if reply.attribute(QNetworkRequest.HttpStatusCodeAttribute) in (401,403):
                if active_token != self.provider.credential:
                    self.timer.start(100)
                    return
                if OIDC and reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)==403:
                    if 'edits' in sent and self.spec and self.spec.get('reviewProof'):
                        cache_rules.isolate(self.cache,self.outbox,self.spec)
                    self.check_access()
                    return
                self.provider.credential = None
                self.report('Access denied. Check device permissions and sign in again.')
                return
            if reply.error():
                self.timer.start(1500)
                self.report('Offline or rejected. Retrying.')
                return
            try:
                if self.pending:
                    self.timer.start(0)
                response = json.loads(bytes(reply.readAll()))
                if 'edits' in sent:
                    self.outbox.acknowledge(sent['edits'],response)
                    self.report('Change acknowledged')
                    self.timer.start(0)
                    return
                if layer.isModified() or layer.isEditCommandActive() or self.outbox.request() != sent:
                    return
                current = self.scan(layer)
                if current != self.seen:
                    return
                if self.spec:
                    response['points'] = response['features']
                    rows = self.outbox.local_rows(response['features'])
                else:
                    rows = response['points']
                changes = {k:r['v'] for k,r in rows.items() if current.get(k) != r['v']}
                if changes:
                    if layer.isEditable():
                        self.report('Exit edit mode to apply incoming updates.')
                        return
                    self.applying = True
                    try:
                        if self.spec:
                            readonly=layer.readOnly()
                            try:
                                if readonly: layer.setReadOnly(False)
                                registered.apply(layer,self.spec,changes)
                            finally:
                                if readonly: layer.setReadOnly(True)
                        else:
                            apply_updates(layer,changes)
                        self.observe()
                    finally:
                        self.applying = False
                evicted=[k for k,r in rows.items() if r.get('evict')]
                if evicted:
                    cache_rules.scrub(Path(layer.source().split('|')[0]),evicted)
                    cache_rules.forget_history(self.cache)
                    if self.parent_sync and self.parent_sync.timeline:
                        self.parent_sync.timeline.clear()
                conflicts = self.outbox.checkpoint(response)
                self.synced = not conflicts
                if self.parent_sync:
                    QTimer.singleShot(0,self.parent_sync.try_update)
                issues = ['Point {} ({})'.format(c['uid'], ', '.join(c['fields'])) for c in conflicts]
                self.report('Conflicts: ' + ', '.join(issues) if issues else 'Synced')
            except Exception as e:
                self.report(str(e))
        reply.finished.connect(finished)
