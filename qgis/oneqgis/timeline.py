"""A dock which never opens a historical package in the synchronizing project."""
import io
import json
from pathlib import Path
import tempfile
import uuid
import zipfile

from qgis.core import QgsNetworkAccessManager, QgsProject
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import Qt, QUrl, QTimer
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.PyQt.QtWidgets import (QWidget, QDockWidget, QVBoxLayout, QPushButton,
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
        for widget in (self.status,self.at,self.view,self.plugins,self.items,self.more,self.latest,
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
        self.rows = []
        self.items.clear()
        self.at.clear()
        self.plugins.clear()
        self.plugins.hide()
        self.select(-1)
        self.status.setText('Open a managed project')
        self.more.setEnabled(False)

    def refresh(self):
        if self.isVisible() and not self.timer.isActive():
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
                if reply.error():
                    raise ValueError('Request failed or stale. Reload latest events.')
                done(bytes(reply.readAll()))
            except Exception as error:
                self.status.setText(str(error))
        reply.finished.connect(finished)

    def reload(self,before=None):
        self.epoch += 1
        def loaded(raw):
            data = json.loads(raw)
            self.items.clear()
            self.plugins.clear()
            self.plugins.addItems(["Snapshot actions…"]+data["actions"])
            self.plugins.setVisible(bool(data["actions"]))
            self.rows = data['conflicts']+data['events']
            for row in self.rows:
                label = '⚠ '+row.get('name',row.get('section','')) if 'version' in row else row['kind']
                self.items.addItem(row['at'][:19].replace('T',' ')+' UTC · '+label+' · '+row['actor'])
            self.status.setText(str(len(data['conflicts']))+' open conflicts')
            self.before = self.rows[-1]['at'] if self.rows else ''
            self.more.setEnabled(len(data['events'])>=200)
        self.post('timeline',dict(before=before) if before else {},loaded)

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
        self.post('timeline',dict(at=stamp,download=True),show)
