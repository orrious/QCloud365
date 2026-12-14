"""Serve versioned working copies of trusted native QGIS PostgreSQL projects."""
from hashlib import sha256, md5
from io import BytesIO
import json
import logging
import os
import re
import uuid
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED, BadZipFile
from psycopg2 import sql

import access
from . import catalog, copy, resolve


def configured(key):
    return {s.strip() for s in os.getenv(key,'').split(',') if s.strip()}


def document(content):
    with ZipFile(BytesIO(content)) as z:
        files = [f for f in z.infolist() if f.filename.endswith('.qgs')]
        if len(files)!=1 or files[0].file_size > 32*1024*1024:
            raise ValueError('Expected one QGIS project')
        xml = z.read(files[0])
    if b'<!ENTITY' in xml or b'\x00' in xml:
        raise ValueError('Unsupported XML')
    root = ET.fromstring(xml)
    if root.tag!='qgis' or root.find('projectlayers') is None:
        raise ValueError('Invalid project')
    return root


def source(uri, database):
    # Support direct, unfiltered PostgreSQL tables only. Never execute URI SQL.
    match = re.search(r'\btable="([^"]+)"\."([^"]+)"\s+\(([^)]+)\)\s*(?:sql=\s*)?$',uri)
    params = dict(re.findall(r"(?:^|\s)(\w+)=(?:'([^']*)')",uri))
    for key,value in re.findall(r"(?:^|\s)(\w+)=([^'\s]\S*)",uri):
        params[key] = value
    if (not match or params.get('dbname')!=database or 'service' in params or
            (params.get('host') and params['host'] not in configured('QC365_PROJECT_HOSTS'))):
        raise ValueError('Unsupported database or table reference')
    return match.groups()


def prepare(root, allowed, database):
    # Native PostgreSQL projects normally store absolute paths. Downloaded
    # GeoPackages must resolve relative to the extracted project on each device.
    for absolute in root.findall('properties/Paths/Absolute'):
        absolute.text = 'false'
    specs = []
    used = set()
    tree = root.find('projectlayers')
    for node in tree.findall('maplayer'):
        mid = node.findtext('id')
        if node.findtext('provider')!='postgres' or not mid or mid in used:
            raise ValueError('Unsupported map layer')
        used.add(mid)
        key = source(node.findtext('datasource',''),database)
        if key not in allowed:
            raise access.Forbidden()
        spec = allowed[key]
        if any(s['id']==spec['id'] for s in specs):
            raise ValueError('Repeated source')
        journal = 'qc_events_'+spec['id'].replace('-','')
        spec = dict(spec,mapId=mid,journalId=journal,localKey=spec['key'])
        spec['fields'] = [dict(f,journalLocal=f['local'],local=f['name']) for f in spec['fields']]
        names = [spec['key']]+[f['name'] for f in spec['fields']]
        if any(s.lower().startswith('_qc_tmp_') for s in names):
            raise ValueError('Reserved working copy prefix')
        if len({s.lower() for s in names+['_qc_fid','geom','qc_rev']})!=len(names)+3:
            raise ValueError('Reserved working copy field')
        specs.append(spec)
        path = './'+spec['id']+'.gpkg|layername='
        original = node.findtext('datasource')
        # QGIS may duplicate the provider URI in joins, tree and reference metadata.
        for ref in root.iter():
            for attr,value in ref.attrib.items():
                if value==original:
                    ref.set(attr,path+'features')
                    for name,v in ref.attrib.items():
                        if v=='postgres':
                            ref.set(name,'ogr')
        node.find('datasource').text = path+'features'
        node.find('provider').text = 'ogr'
        if not spec['editable']:
            node.set('readOnly','1')
        config = node.find('fieldConfiguration')
        if config is None:
            config = ET.SubElement(node,'fieldConfiguration')
        for field in ('_qc_fid','qc_rev'):
            ET.SubElement(ET.SubElement(config,'field',name=field),'editWidget',type='Hidden')
        for leaf in root.iter('layer-tree-layer'):
            if leaf.get('id')==mid:
                leaf.attrib.update(source=path+'features',providerKey='ogr')
        event = ET.fromstring(copy.project(dict(spec,fields=[]),[0,0,1,1])).findall('projectlayers/maplayer')[1]
        event.find('id').text = journal
        event.find('datasource').text = path+'qc365_events'
        tree.append(event)
    if not specs or used.intersection(s['journalId'] for s in specs):
        raise ValueError('Invalid layer identifiers')
    for node in root.iter():
        if node.tag in ('Macros','editforminitcode','editforminit','editforminitfilepath'):
            node.clear()
    xml = ET.tostring(root,encoding='utf-8')
    if re.search(rb'(?:dbname|password|authcfg)\s*=',xml,re.I):
        raise ValueError('Embedded connection details')
    return specs,xml


def project_topic(schema,name):
    # Match the opaque PostgreSQL trigger payload. This is a routing key only.
    return 'project:'+md5(schema.encode()).hexdigest()+md5(name.encode()).hexdigest()


def available(c, device, editable, wanted=None, editing=None, subscription=None):
    schemas = configured('QC365_PROJECT_SCHEMAS')
    if not schemas:
        return
    allowed = {(s['schema'],s['table'],s['geometry']):copy.describe(s,editable)
               for s in catalog(c,device)}
    c.execute('SELECT current_database()')
    database = c.fetchone()[0]
    for schema in sorted(schemas):
        table = sql.Identifier(schema,'qgis_projects')
        c.execute('SELECT to_regclass(%s)',(table.as_string(c),))
        if not c.fetchone()[0]:
            continue
        c.execute(sql.SQL('SELECT name,content FROM {} WHERE octet_length(content)<=33554432 ORDER BY name').format(table))
        for name,blob in c.fetchall():
            pid = str(uuid.uuid5(uuid.NAMESPACE_URL,json.dumps([database,schema,name])))
            if subscription is not None and pid!=subscription:
                continue
            if editing:
                if pid!=editing:
                    continue
                c.execute(sql.SQL('SELECT content FROM {} WHERE name=%s FOR UPDATE').format(table),(name,))
                row = c.fetchone()
                if not row:
                    raise Conflict()
                blob = row[0]
            if wanted and not wanted.startswith(pid+'/'):
                continue
            try:
                root = document(bytes(blob))
                bases = sections(root)
                specs,xml = prepare(root,allowed,database)
            except access.Forbidden:
                continue
            except (ValueError,ET.ParseError,BadZipFile,RuntimeError) as exc:
                logging.warning('Unsupported QGIS project %s (%s)',pid,exc if isinstance(exc,ValueError) else type(exc).__name__)
                continue
            version = sha256(bytes(blob)+json.dumps(specs,sort_keys=True).encode()).hexdigest()[:24]
            if not wanted or wanted==pid+'/'+version:
                meta = dict(id=pid,name=name,version=version,layers=specs,bases=bases)
                if subscription is not None:
                    yield meta,xml,project_topic(schema,name)
                elif editing:
                    yield meta,xml,table,bytes(blob)
                else:
                    yield meta,xml


def get(c, device, editable, wanted, ticket=False):
    for meta,xml in available(c,device,editable,wanted):
        if ticket:
            return access.ticket(c,device,project=wanted)
        out = BytesIO()
        with ZipFile(out,'w',ZIP_DEFLATED) as z:
            z.writestr(access.package_name(None,wanted)+'.qgs',xml)
            z.writestr('project.json',json.dumps(meta))
            for item in meta['layers']:
                spec = copy.describe(resolve(c,device,item['id']),editable)
                z.writestr(item['id']+'.gpkg',copy.generate(c,spec,native=True))
        return out.getvalue()
    raise access.Forbidden()

# Only shared design sections are writable. Personal view state stays on the client.
LAYER_SECTIONS = ('renderer-v2','labeling','fieldConfiguration','aliases','defaults',
                  'attributeEditorForm','editorlayout','constraints','constraintExpressions')
PROJECT_SECTIONS = ('relations','projectCrs','projectColors','Variables','properties')


def digest(node):
    return sha256(ET.tostring(node) if node is not None else b'').hexdigest()


def sections(root):
    return {'':{key:digest(root.find(key)) for key in PROJECT_SECTIONS},
            **{layer.findtext('id'):{key:digest(layer.find(key)) for key in LAYER_SECTIONS}
               for layer in root.findall('projectlayers/maplayer')}}


class Conflict(Exception):
    pass


def parse_section(key,value):
    if not isinstance(value,str) or '<!' in value or '\x00' in value:
        raise ValueError('Unsupported XML')
    if not value:
        return None
    try:
        node = ET.fromstring(value)
    except ET.ParseError:
        raise ValueError('Invalid section XML') from None
    if node.tag!=key:
        raise ValueError('Invalid project section')
    if key=='properties':
        for child in list(node):
            if child.tag in ('Paths','Macros'):
                node.remove(child)
    if any(n.tag in ('Macros','editforminitcode','datasource') for n in node.iter()):
        raise ValueError('Unsupported project content')
    if re.search(rb'(?:dbname|password|authcfg)\s*=',ET.tostring(node),re.I):
        raise ValueError('Embedded connection details')
    if key in ('fieldConfiguration','aliases','defaults','constraints','constraintExpressions'):
        for child in list(node):
            if child.get('name' if key=='fieldConfiguration' else 'field') in ('_qc_fid','qc_rev'):
                node.remove(child)
    return node


def native_refs(root,key,section,current):
    if section is None:
        return
    if key=='properties' and current is not None:
        for n in current:
            if n.tag in ('Macros','Paths'):
                section.append(n)
    if key=='relations':
        sources = {n.findtext('id'):n.findtext('datasource') for n in root.findall('projectlayers/maplayer')}
        for rel in section.findall('relation'):
            if not all(rel.get(k) in sources for k in ('referencedLayer','referencingLayer')):
                raise ValueError('Unknown relationship layer')
            if rel.get('layerId') in sources:
                rel.attrib.update(dataSource=sources[rel.get('layerId')],providerKey='postgres')


def publish(c,device,actor,editable,pid,body,locked=None,prefer=False):
    from . import design
    if not editable or actor not in configured('QC365_PROJECT_EDITORS'):
        raise access.Forbidden()
    if not isinstance(body,dict) or not all(isinstance(body.get(k),str) for k in ('layer','section','base','xml')):
        raise ValueError('Missing project section')
    mid,key = body['layer'],body['section']
    if key not in (LAYER_SECTIONS if mid else PROJECT_SECTIONS):
        raise ValueError('Unsupported project section')
    replacement = parse_section(key,body['xml'])
    if replacement is None and (key in ('properties','projectCrs','renderer-v2') or 'before' not in body):
        raise ValueError('Required project section')
    if locked is None:
        locked = next(available(c,device,editable,editing=pid),None)
    if not locked:
        raise access.Forbidden()
    meta,_,table,blob = locked
    root = document(blob)
    target = design.lookup(root,mid)
    current = target.find(key)
    native_refs(root,key,replacement,current)
    if digest(current)!=body['base'] and digest(current)!=digest(replacement):
        if 'before' not in body:
            raise Conflict()
        previous = parse_section(key,body['before'])
        native_refs(root,key,previous,current)
        replacement = design.merge(previous,replacement,current,prefer)
    if digest(current)==digest(replacement):
        return dict(base=digest(current))
    if current is not None:
        target.remove(current)
    if replacement is not None:
        target.append(replacement)
    xml = ET.tostring(root,encoding='utf-8')
    out = BytesIO()
    with ZipFile(BytesIO(blob)) as src,ZipFile(out,'w',ZIP_DEFLATED) as dst:
        if sum(f.file_size for f in src.infolist())>33554432:
            raise ValueError('Project too large')
        for f in src.infolist():
            dst.writestr(f.filename,xml if f.filename.endswith('.qgs') else src.read(f))
    if len(out.getvalue())>33554432 or len(xml)>33554432:
        raise ValueError('Project too large')
    c.execute("SELECT set_config('qcloud365.client',%s,true)",(actor,))
    c.execute(sql.SQL("""UPDATE {} SET content=%s,
        metadata=metadata || jsonb_build_object('last_modified_time',now(),'last_modified_user',%s::text)
        WHERE name=%s""").format(table),(out.getvalue(),actor,meta['name']))
    c.execute("SELECT pg_notify('qc365',%s)",(project_topic(table.strings[0],meta['name']),))
    return dict(base=digest(replacement))
