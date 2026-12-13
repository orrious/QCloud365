"""Serve versioned working copies of trusted native QGIS PostgreSQL projects."""
from hashlib import sha256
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
        if len({s.lower() for s in names+['_qc_fid','geom','qc_rev']})!=len(names)+3:
            raise ValueError('Reserved working copy field')
        specs.append(spec)
        path = './'+spec['id']+'.gpkg|layername='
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
        event = ET.fromstring(copy.project(spec,[0,0,1,1])).findall('projectlayers/maplayer')[1]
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


def available(c, device, editable, wanted=None):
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
            if wanted and not wanted.startswith(pid+'/'):
                continue
            try:
                specs,xml = prepare(document(bytes(blob)),allowed,database)
            except access.Forbidden:
                continue
            except (ValueError,ET.ParseError,BadZipFile,RuntimeError):
                logging.warning('Unsupported QGIS project %s',pid)
                continue
            version = sha256(bytes(blob)+json.dumps(specs,sort_keys=True).encode()).hexdigest()[:24]
            if not wanted or wanted==pid+'/'+version:
                yield dict(id=pid,name=name,version=version,layers=specs),xml


def get(c, device, editable, wanted, ticket=False):
    for meta,xml in available(c,device,editable,wanted):
        if ticket:
            return access.ticket(c,device,project=wanted)
        out = BytesIO()
        with ZipFile(out,'w',ZIP_DEFLATED) as z:
            z.writestr('QP-'+wanted.replace('/','-')+'.qgs',xml)
            z.writestr('project.json',json.dumps(meta))
            for item in meta['layers']:
                spec = copy.describe(resolve(c,device,item['id']),editable)
                z.writestr(item['id']+'.gpkg',copy.generate(c,spec,native=True))
        return out.getvalue()
    raise access.Forbidden()
