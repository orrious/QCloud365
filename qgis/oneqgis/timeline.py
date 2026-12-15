"""A dock which never opens a historical package in the synchronizing project."""
import io
from . import offline
import json
from pathlib import Path
import tempfile
import uuid
import zipfile

from qgis.core import QgsNetworkAccessManager, QgsProject
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import Qt, QUrl, QTimer, QSettings
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtWidgets import (QWidget, QHBoxLayout, QSpinBox, QCheckBox, QDockWidget, QVBoxLayout, QPushButton,
    QLineEdit, QListWidget, QPlainTextEdit, QLabel, QDialog, QDialogButtonBox, QComboBox)


class Timeline(QDockWidget):
    def __init__(self, owner, url):
        super().__init__('oneQGIS Timeline',owner.iface.mainWindow())
        self.setObjectName('oneQGISTimeline')
        self.owner,self.url = owner,url
        self.epoch = 0
        self.setWidget(QWidget())
        layout = QVBoxLayout(self.widget())
        self.status = QLabel('Open a managed project')
        self.status.setWordWrap(True)
        self.at = QLineEdit()
        self.at.setPlaceholderText('YYYY-MM-DDTHH:MM:SSZ')
        self.items = QListWidget()
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.keep = QPushButton('Keep current')
        self.accept = QPushButton('Apply entire proposal')
        self.view = QPushButton('View read-only map')
        self.plugins = QComboBox()
        self.plugins.activated.connect(self.invoke)
        self.more = QPushButton('Older events')
        self.latest = QPushButton('Latest events')
        self.items.itemClicked.connect(self.toggle)
        self.items.itemActivated.connect(self.toggle)
        self.cacheButton = QPushButton('Cache history')
        self.keepAll = QCheckBox('Keep downloaded history')
        settings = QSettings()
        self.keepAll.setChecked(settings.value('oneqgis/history/all',False,type=bool))
        self.keepAll.toggled.connect(lambda v:QSettings().setValue('oneqgis/history/all',v))
        self.days,self.limit = QSpinBox(),QSpinBox()
        row = QHBoxLayout()
        for control,key,default,maximum,suffix in [(self.days,'days',30,36500,' days'),(self.limit,'size',16,16,' MiB')]:
            control.setRange(1,maximum)
            control.setSuffix(suffix)
            control.setValue(settings.value('oneqgis/history/'+key,default,type=int))
            control.valueChanged.connect(lambda v,k=key:QSettings().setValue('oneqgis/history/'+k,v))
            row.addWidget(control)
        layout.addWidget(self.keepAll)
        layout.addLayout(row)
        self.cacheButton.clicked.connect(self.download)
        self.local = QPushButton('Cached history')
        self.local.clicked.connect(self.use_local)
        self.restyle = QCheckBox('Use latest cached project style')
        for buttons in [(self.latest,self.more),(self.cacheButton,self.local)]:
            row = QHBoxLayout()
            for button in buttons:
                row.addWidget(button)
            layout.addLayout(row)
        for widget in (self.status,self.items,self.at,self.restyle,self.view,self.plugins,
                       self.details,self.keep,self.accept):
            layout.addWidget(widget)
        self.items.currentRowChanged.connect(self.select)
        self.keep.clicked.connect(lambda:self.decide('current'))
        self.accept.clicked.connect(lambda:self.decide('proposal'))
        self.view.clicked.connect(self.preview)
        self.latest.clicked.connect(lambda:self.reload())
        self.more.clicked.connect(lambda:self.reload(self.before))
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.reload)
        self.visibilityChanged.connect(lambda visible:self.refresh() if visible else None)
        self.clear()

    def clear(self):
        self.before = None
        self.epoch += 1
        self.timer.stop()
        self.events = []
        self.conflicts = []
        self.expanded = set()
        self.cached = None
        self.restyle.hide()
        self.rows = []
        self.items.clear()
        self.at.clear()
        self.plugins.clear()
        self.plugins.hide()
        self.select(-1)
        self.status.setText('Open a managed project')
        self.more.setEnabled(False)

    def refresh(self):
        if not self.cached and self.isVisible() and not self.timer.isActive():
            self.timer.start(200)

    def post(self,action,data,done):
        owner = self.owner
        if not owner.design or not owner.provider.credential:
            self.clear()
            return
        epoch = self.epoch
        auth = owner.provider.credential
        req = QNetworkRequest(QUrl(self.url+'/v2/projects/'+owner.design.meta['id']+'/'+action))
        req.setRawHeader(b'Authorization',('Bearer '+auth).encode())
        req.setRawHeader(b'Content-Type',b'application/json')
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,QNetworkRequest.ManualRedirectPolicy)
        req.setTransferTimeout(20000)
        reply = QgsNetworkAccessManager.instance().post(req,json.dumps(data).encode())
        def finished():
            reply.deleteLater()
            if epoch!=self.epoch or auth!=owner.provider.credential:
                return
            try:
                if reply.error() and action=='timeline' and data=={'calendar':True} and not reply.attribute(QNetworkRequest.HttpStatusCodeAttribute):
                    self.use_local()
                    return
                if reply.error():
                    raise ValueError('Request failed or stale. Reload latest events.')
                done(bytes(reply.readAll()))
            except Exception as error:
                self.status.setText(str(error))
        reply.finished.connect(finished)

    def location(self):
        owner=self.owner.cache.with_suffix('.owner')
        identity=owner.read_text() if owner.is_file() else self.owner.provider.credential
        return offline.path(self.owner.cache,self.owner.design.meta['id'],identity)

    def download(self):
        self.status.setText('Downloading history…')
        def loaded(raw):
            offline.save(self.location(),self.owner.design.meta['id'],json.loads(raw))
            self.use_local()
        options=dict(days=self.days.value(),maxBytes=self.limit.value()*1024*1024)
        if self.keepAll.isChecked() and self.owner.design and self.location().is_file():
            options['start']=offline.read(self.location())[0]
        self.post('timeline',dict(window=options),loaded)

    def use_local(self):
        if not self.owner.design or self.owner.offline_mode()=='locked':
            self.clear()
            return
        self.clear()
        try:
            start,end,self.events = offline.read(self.location())
            self.cached = self.location()
            self.restyle.show()
            self.status.setText('Cached · '+start[:10]+' – '+end[:16].replace('T',' ')+' UTC')
            self.redraw()
        except Exception as error:
            self.status.setText(str(error))

    def toggle(self,item):
        index = self.items.row(item)
        marker = self.rows[index].get('load')
        if marker:
            def loaded(raw):
                if marker not in self.events:
                    return
                pos = self.events.index(marker)
                part = [e for e in json.loads(raw)['events'] if marker['from']<=e['at']<marker['before']]
                if not part:
                    return
                if len(part)<marker['count']:
                    part.append(dict(marker,at=marker['from'],before=part[-1]['at'],count=marker['count']-len(part)))
                self.events[pos:pos+1] = part
                self.redraw()
            self.post('timeline',dict(before=marker['before']),loaded)
            return
        key = self.rows[index].get('key')
        if key:
            self.expanded.symmetric_difference_update([key])
            self.redraw()
            self.items.setCurrentRow(index)

    def redraw(self):
        if not self.owner.design:
            return
        scroll = self.items.verticalScrollBar()
        pos = scroll.value()
        self.items.clear()
        self.rows = self.conflicts+list(offline.grouped(self.events,self.owner.design.meta['layers'],self.expanded))
        for row in self.rows:
            label = row.get('label') or '⚠ '+row.get('name',row.get('section',''))+' · '+row['actor']
            self.items.addItem(label)
            item = self.items.item(self.items.count()-1)
            item.setToolTip(row['at'])
            if row.get('key') or row.get('heading'):
                font = item.font()
                font.setBold(True)
                item.setFont(font)
        scroll.setValue(pos)

    def reload(self,before=None):
        self.epoch += 1
        def loaded(raw):
            data = json.loads(raw)
            self.cached = None
            self.restyle.hide()
            self.plugins.clear()
            self.plugins.addItems(["Snapshot actions…"]+data["actions"])
            self.plugins.setVisible(bool(data["actions"]))
            self.conflicts = data['conflicts']
            self.events = (self.events if before else []) + data['events']
            self.redraw()
            self.status.setText(str(len(data['conflicts']))+' open conflicts · UTC')
            self.before = data.get('before','')
            self.more.setEnabled(bool(self.before))
        self.post('timeline',dict(before=before,calendar=True) if before else dict(calendar=True),loaded)

    def select(self,index):
        row = self.rows[index] if 0<=index<len(self.rows) else {}
        self.issue = row
        self.details.setPlainText(json.dumps(row,indent=2,ensure_ascii=False) if row else '')
        self.keep.setEnabled(bool(row.get('editable')))
        self.accept.setEnabled(bool(row.get('editable')))
        self.at.setText(row.get('at',''))

    def decide(self,choice):
        r = self.issue
        self.post('resolve',dict(id=str(uuid.uuid4()),proposal=r['id'],version=r['version'],
                                 choice=choice),lambda _:self.reload())

    def invoke(self,index):
        if index>0:
            self.post("timeline",dict(at=self.at.text(),entry=self.plugins.itemText(index)),
                      lambda raw:self.details.setPlainText(json.dumps(json.loads(raw)["data"],indent=2)))
            self.plugins.setCurrentIndex(0)

    def preview(self):
        stamp = self.at.text()
        def show(raw):
            with tempfile.TemporaryDirectory() as folder:
                if raw is None:
                    offline.materialize(self.cached,stamp,self.owner.design.path.parent,Path(folder),self.restyle.isChecked())
                else:
                    with zipfile.ZipFile(io.BytesIO(raw)) as z:
                        z.extractall(folder)
                project = QgsProject()
                if not project.read(str(Path(folder)/'History.qgs')):
                    raise ValueError('Snapshot unavailable')
                dialog = QDialog(self)
                dialog.setWindowTitle('Read only · '+stamp)
                layout = QVBoxLayout(dialog)
                canvas = QgsMapCanvas(dialog)
                canvas.setDestinationCrs(project.crs())
                canvas.setLayers(project.layerTreeRoot().layerOrder())
                canvas.zoomToFullExtent()
                layout.addWidget(canvas)
                close = QDialogButtonBox(QDialogButtonBox.Close)
                close.rejected.connect(dialog.reject)
                layout.addWidget(close)
                dialog.resize(800,600)
                dialog.exec()
                canvas.setLayers([])
                project.clear()
                dialog.deleteLater()
        if self.cached:
            try:
                if self.owner.offline_mode()=='locked' or self.location()!=self.cached:
                    self.clear()
                    return
                show(None)
            except Exception as error:
                self.status.setText(str(error))
            return
        self.post('timeline',dict(at=stamp,download=True),show)
