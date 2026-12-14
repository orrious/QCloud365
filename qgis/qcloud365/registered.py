"""One offline QGIS project per authorized registered layer."""
import hashlib
import io
import json
import tempfile
import uuid
import zipfile
from pathlib import Path
from qgis.core import (QgsDataCollectionItem, QgsErrorItem, QgsFeature, QgsGeometry,
                       QgsProjectItem, QgsVariantUtils)
from .outbox import Outbox


def project_name(spec):
    return 'QC-'+str(uuid.UUID(spec['id']))+'.qgs'


def registry(cache):
    return cache.parent / (cache.name+'-layers')


def choices(cache, token, fetch):
    root = registry(cache)
    items = {p.parent.name:json.loads(p.read_text()) for p in root.glob('*/layer.json')}
    if token:
        try:
            result = json.loads(fetch('/v2/layers',token))
            items = {spec['id']:spec for spec in result['layers']}
        except OSError as exc:
            if getattr(exc,'code',None) in (401,403):
                raise
    return list(items.values())


def checkout(cache, spec, token, fetch):
    name = project_name(spec)
    folder = registry(cache)/spec['id']
    if not (folder/name).exists():
        payload = fetch('/v2/layers/'+spec['id']+'/copy', token)
        folder.parent.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
            dest = Path(tmp)/'layer'
            dest.mkdir()
            with zipfile.ZipFile(io.BytesIO(payload)) as package:
                for member in (name,'features.gpkg','layer.json'):
                    (dest/member).write_bytes(package.read(member))
            if not folder.exists():
                dest.rename(folder)
    return folder/name


class LayerItem(QgsDataCollectionItem):
    def __init__(self,parent,provider,spec,fetch):
        title = spec['schema']+'.'+spec['table']
        super().__init__(parent,title,'qcloud365:/'+spec['id'],'qcloud365')
        self.spec,self.source,self.fetch = spec,provider,fetch
        self.setIconName('mIconDbSchema.svg')

    def createChildren(self):
        try:
            project = checkout(self.source.cache,self.spec,self.source.credential,self.fetch)
            return [QgsProjectItem(self,self.name(),str(project),'qcloud365')]
        except Exception as exc:
            return [QgsErrorItem(self,str(exc),self.path()+'/error')]


def active(cache, project):
    path = Path(project.fileName())
    if path.parent.parent != registry(cache) or not (path.parent/'layer.json').is_file():
        return None
    spec = json.loads((path.parent/'layer.json').read_text())
    if path.name != project_name(spec) or path.parent.name!=spec['id']:
        return None
    layer = project.mapLayer('qc_'+spec['id'].replace('-',''))
    if layer and layer.isValid() and Path(layer.source().split('|')[0])==path.parent/'features.gpkg':
        return spec,layer,path.parent


def attribute(field, value):
    if QgsVariantUtils.isNull(value):
        return None
    if field['type']=='jsonb':
        return json.loads(value)
    if field['type']=='bigint':
        return int(value)
    if field['type'].startswith('numeric'):
        return float(value)
    return value


def scan(layer,spec):
    if layer.subsetString():
        raise ValueError('Clear the layer filter to synchronize')
    rows = {}
    for f in layer.getFeatures():
        if QgsVariantUtils.isNull(f[spec.get('localKey','qc_key')]) or not str(f[spec.get('localKey','qc_key')]):
            raise ValueError('A feature key is required')
        k = str(f[spec.get('localKey','qc_key')])
        if k in rows:
            raise ValueError('Duplicate local feature key')
        row = {field['name']:attribute(field,f[field['local']]) for field in spec['fields']}
        row[spec['geometry']] = None if f.geometry().isNull() else json.loads(f.geometry().asJson(17))
        rows[k] = row
    return rows


def geometry(g):
    if g is None:
        return QgsGeometry()
    def text(coords):
        if isinstance(coords[0],list):
            return '('+','.join(text(v) for v in coords)+')'
        return ' '.join(map(str,coords))
    body = text(g['coordinates'])
    geo = QgsGeometry.fromWkt(g['type']+('('+body+')' if g['type']=='Point' else body))
    if geo.isNull():
        raise ValueError('Invalid geometry')
    return geo


def apply(layer,spec,changes):
    existing = {str(f[spec.get('localKey','qc_key')]):f for f in layer.getFeatures()}
    if layer.isEditable() or not layer.startEditing():
        raise RuntimeError('Working copy busy')
    try:
        for key, value in changes.items():
            f = existing.get(key)
            if value is None:
                ok = f is None or layer.deleteFeature(f.id())
            else:
                if f is None:
                    f = QgsFeature(layer.fields())
                    f[spec.get('localKey','qc_key')] = key
                for field in spec['fields']:
                    v = value[field['name']]
                    if v is not None and field['storage']=='TEXT':
                        v = json.dumps(v) if field['type']=='jsonb' else str(v)
                    f[field['local']] = v
                f.setGeometry(geometry(value[spec['geometry']]))
                ok = layer.updateFeature(f) if key in existing else layer.addFeature(f)
            if not ok:
                raise RuntimeError('Cannot apply registered layer update')
        if not layer.commitChanges():
            raise RuntimeError(str(layer.commitErrors()))
    except Exception:
        layer.rollBack()
        raise
    layer.triggerRepaint()


class LayerOutbox(Outbox):
    def __init__(self, folder, spec, layer):
        self.spec = spec
        revisions = {str(f[spec.get('localKey','qc_key')]):int(f['qc_rev'] or 0) for f in layer.getFeatures()}
        super().__init__(folder,revisions)

    def capture(self,before,after,deleted):
        edits = []
        writable = {f['name'] for f in self.spec['columns'] if f['writable']}
        for key in sorted(set(before)|set(after)):
            old, new = before.get(key),after.get(key)
            if old == new:
                continue
            edit = dict(id=str(uuid.uuid4()),uid=key,changes={})
            if new is None:
                if key not in deleted:
                    raise ValueError('Refusing implicit deletion')
                edit.update(kind='delete',expected=old)
            elif old is None:
                edit.update(kind='insert',changes={k:v for k,v in new.items() if k in writable and v is not None})
            else:
                patch = {k:v for k,v in new.items() if old[k]!=v and k in writable}
                if not patch:
                    continue
                edit.update(kind='update',changes=patch,expected={k:old[k] for k in patch})
            edits.append(edit)
        if edits:
            with self.transaction() as db:
                db.execute('INSERT INTO queue(command) VALUES(?)',(json.dumps(edits),))

    def local_rows(self,features):
        with self.transaction() as db:
            mapping = dict(db.execute('SELECT permanent,local FROM aliases'))
        return {mapping.get(key,key):row for key,row in features.items()}


def projects(cache):
    return cache.parent / (cache.name+'-projects')


def revision(meta):
    version = meta['version']
    if len(version)!=24 or any(c not in '0123456789abcdef' for c in version):
        raise ValueError('Invalid project version')
    return str(uuid.UUID(meta['id']))+'-'+version


def project_choices(cache,token,fetch):
    result = {}
    if token:
        try:
            for item in json.loads(fetch('/v2/projects',token))['projects']:
                result[revision(item)] = item
        except OSError:
            pass
    for path in projects(cache).glob('*/project.json'):
        item = json.loads(path.read_text())
        result.setdefault(revision(item),dict(item,cachedOnly=True))
    return result.values()


def definition_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pristine(path):
    baseline = path.parent/'baseline.sha256'
    return baseline.is_file() and baseline.read_text()==definition_hash(path)


def project_checkout(cache,meta,token,fetch):
    ref = revision(meta)
    folder = projects(cache)/ref
    name = 'QP-'+ref+'.qgs'
    if not (folder/name).exists():
        payload = fetch('/v2/projects/'+meta['id']+'/'+meta['version']+'/copy',token)
        folder.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
            dest = Path(tmp)/'project'
            dest.mkdir()
            with zipfile.ZipFile(io.BytesIO(payload)) as package:
                if json.loads(package.read('project.json'))!=meta:
                    raise ValueError('Project changed. Refresh Browser.')
                files = [str(uuid.UUID(s['id']))+'.gpkg' for s in meta['layers']]
                for member in [name,'project.json']+files:
                    (dest/member).write_bytes(package.read(member))
                (dest/'baseline.sha256').write_text(definition_hash(dest/name))
            if not folder.exists():
                dest.rename(folder)
    return folder/name


class SharedProject(QgsDataCollectionItem):
    def __init__(self,parent,provider,meta,fetch):
        suffix = ' · cached' if meta.get('cachedOnly') else ' · current'
        super().__init__(parent,meta['name']+' · '+meta['version'][:8]+suffix,
                         'qcloud365:/projects/'+revision(meta),'qcloud365')
        self.meta,self.source,self.fetch = meta,provider,fetch
        self.setIconName('mIconDbSchema.svg')

    def createChildren(self):
        try:
            path = project_checkout(self.source.cache,self.meta,self.source.credential,self.fetch)
            return [QgsProjectItem(self,self.name(),str(path),'qcloud365')]
        except Exception as exc:
            return [QgsErrorItem(self,str(exc),self.path()+'/error')]


def members(cache,project):
    path = Path(project.fileName())
    if path.parent.parent!=projects(cache):
        return []
    meta = json.loads((path.parent/'project.json').read_text())
    if path.name!='QP-'+revision(meta)+'.qgs' or path.parent.name!=revision(meta):
        raise ValueError('Project revision mismatch')
    result = []
    for spec in meta['layers']:
        key = str(uuid.UUID(spec['id']))
        layer = project.mapLayer(spec['mapId'])
        if not layer:
            raise ValueError('Project layer missing: '+spec['mapId'])
        if not layer.isValid():
            raise ValueError('Invalid project layer: '+spec['mapId'])
        if Path(layer.source().split('|')[0]).resolve()!=(path.parent/(key+'.gpkg')).resolve():
            raise ValueError('Unexpected project file: '+spec['mapId'])
        folder = path.parent/key
        folder.mkdir(exist_ok=True)
        result.append((spec,layer,folder))
    return result


def design_sections(cache,project):
    """Use the saved QGS so standard QGIS editors remain the source of XML."""
    import xml.etree.ElementTree as ET
    if not members(cache,project):
        raise ValueError('Open a shared QCloud365 project first')
    if project.isDirty():
        raise ValueError('Save your local project before publishing a section')
    path = Path(project.fileName())
    meta = json.loads((path.parent/'project.json').read_text())
    root = ET.parse(path).getroot()
    choices = []
    for mid,sections in meta['bases'].items():
        parent = root
        name = 'Project'
        if mid:
            parent = next((n for n in root.findall('projectlayers/maplayer') if n.findtext('id')==mid),None)
            if parent is None:
                continue
            name = parent.findtext('layername')+' ('+mid[-6:]+')'
        for key,base in sections.items():
            node = parent.find(key)
            if node is not None:
                choices.append((name+' · '+key,dict(layer=mid,section=key,base=base,
                                                    xml=ET.tostring(node,encoding='unicode'))))
    return meta,choices


def publish(cache,project,token,fetch,index):
    meta,choices = design_sections(cache,project)
    body = choices[index][1]
    reply = json.loads(fetch('/v2/projects/'+meta['id']+'/publish',token,body))
    meta['bases'][body['layer']][body['section']] = reply['base']
    path = Path(project.fileName()).parent/'project.json'
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(meta))
    temp.replace(path)
