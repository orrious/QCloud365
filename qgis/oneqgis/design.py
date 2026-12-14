"""Durable project changes for one managed QGIS working copy."""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import uuid
from xml.etree import ElementTree as ET

from qgis.core import QgsReadWriteContext
from qgis.PyQt.QtXml import QDomDocument
from . import registered


def serialize(node):
    if node is None:
        return ''
    for elem in node.iter():
        elem.tail = None
        if len(elem) and not (elem.text or '').strip():
            elem.text = None
        attrs = sorted(elem.attrib.items())
        elem.attrib.clear()
        elem.attrib.update(attrs)
    return ET.tostring(node,encoding='unicode')


class Design:
    def __init__(self,project):
        self.path = Path(project.fileName())
        self.meta = json.loads((self.path.parent/'project.json').read_text())
        self.route = '/v2/projects/'+self.meta['id']+'/sync'
        (self.path.parent/'last-opened').touch()
        self.file = self.path.parent/'design.sqlite'
        self.sending = False
        self.observed = self.snapshot(project)
        self.fingerprint = registered.definition_hash(self.path)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS changes (
                    seq INTEGER PRIMARY KEY, local_id TEXT UNIQUE, layer TEXT, section TEXT,
                    previous TEXT, xml TEXT, base TEXT, server_id TEXT, held INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS baseline (
                    layer TEXT, section TEXT, digest TEXT, PRIMARY KEY(layer,section));
            """)
            for mid,sections in self.meta['bases'].items():
                db.executemany('INSERT OR IGNORE INTO baseline VALUES(?,?,?)',
                               [(mid,k,v) for k,v in sections.items()])

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.file)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    def snapshot(self,project):
        # Read live style and form state even if QGIS never marked the project dirty.
        values = {}
        for mid,keys in self.meta['bases'].items():
            if mid:
                layer = project.mapLayer(mid)
                if not layer:
                    raise ValueError('Project structure changed')
                doc = QDomDocument()
                element = doc.createElement('maplayer')
                doc.appendChild(element)
                if not layer.writeLayerXml(element,doc,QgsReadWriteContext()):
                    raise ValueError('Could not serialize project layer')
                parent = ET.fromstring(doc.toString())
            else:
                parent = ET.parse(self.path).getroot()
            for key in keys:
                values[mid,key] = serialize(parent.find(key))
        return values

    def capture(self,project):
        if Path(project.fileName())!=self.path:
            return
        values = self.snapshot(project)
        if project.isDirty() or values!=self.observed:
            # QGIS exposes some project-wide properties only in its serialized XML.
            # Only the isolated managed QGS is written, never the feature buffers.
            if not project.write():
                raise ValueError(project.error())
            values = self.snapshot(project)
        fingerprint = registered.definition_hash(self.path)
        if self.observed==values and fingerprint==self.fingerprint:
            return
        with self.transaction() as db:
            for (mid,key),xml in values.items():
                previous = self.observed[mid,key]
                if xml!=previous:
                    db.execute("""INSERT INTO changes(local_id,layer,section,previous,xml)
                                  VALUES(?,?,?,?,?)""",(str(uuid.uuid4()),mid,key,previous,xml))
        self.observed = values
        self.fingerprint = fingerprint
        (self.path.parent/'baseline.sha256').write_text(fingerprint)

    def next(self):
        with self.transaction() as db:
            row = db.execute("""SELECT local_id,layer,section,previous,xml,base FROM changes c
                WHERE server_id IS NULL
                ORDER BY seq LIMIT 1""").fetchone()
            if not row:
                return None
            uid,mid,key,previous,xml,base = row
            if base is None:
                base, = db.execute('SELECT digest FROM baseline WHERE layer=? AND section=?',(mid,key)).fetchone()
                db.execute('UPDATE changes SET base=? WHERE local_id=?',(base,uid))
            return dict(id=uid,layer=mid,section=key,before=previous,xml=xml,base=base)

    def reconcile(self, pending):
        with self.transaction() as db:
            for uid, in db.execute("SELECT local_id FROM changes WHERE held").fetchall():
                if uid not in pending:
                    db.execute("UPDATE changes SET held=0 WHERE local_id=?", (uid,))

    def blocked(self):
        with self.transaction() as db:
            return bool(db.execute('SELECT 1 FROM changes WHERE server_id IS NULL OR held LIMIT 1').fetchone())

    def acknowledge(self,body,result):
        number = result['ack'][body['id']]
        if not isinstance(number,str) or not number.isdigit():
            raise ValueError('Invalid project receipt')
        with self.transaction() as db:
            db.execute('UPDATE changes SET server_id=?,held=? WHERE local_id=?',
                       (number,result['held'],body['id']))
            if not result['held']:
                db.execute('UPDATE baseline SET digest=? WHERE layer=? AND section=?',
                           # After a merge our on-screen XML can still lack another author's
                           # edits. Keep three-way comparison enabled until the reload.
                           ('' if result.get('merged') else result['base'],body['layer'],body['section']))
