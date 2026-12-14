"""Client-independent incremental exchange for shared project properties."""
from copy import deepcopy
import uuid
from xml.etree import ElementTree as ET

import access
import engine
from . import projects


def install(c):
    c.execute("""CREATE TABLE IF NOT EXISTS qcloud365.project_history (
        change_id uuid PRIMARY KEY REFERENCES qcloud365.receipt(change_id),
        project uuid NOT NULL, layer_id text NOT NULL, section text NOT NULL,
        before_xml text, after_xml text, held boolean NOT NULL
    )""")


def text(node):
    if node is None:
        return ''
    return ET.tostring(node,encoding='unicode').strip()


def lookup(root,mid):
    if not mid:
        return root
    for layer in root.findall('projectlayers/maplayer'):
        if layer.findtext('id')==mid:
            return layer
    raise projects.Conflict()


def pull(meta,xml,known):
    if not isinstance(known,dict) or not all(isinstance(s,dict) for s in known.values()):
        raise ValueError('Invalid project baseline')
    root = ET.fromstring(xml)
    changes = []
    for mid,sections in meta['bases'].items():
        target = lookup(root,mid)
        for key,base in sections.items():
            if known.get(mid,{}).get(key)!=base:
                changes.append(dict(layer=mid,section=key,base=base,xml=text(target.find(key))))
    return dict(version=meta['version'],changes=changes,removed=sorted(set(known)-set(meta['bases'])))


def normalized(node):
    if node is None:
        return None
    return (node.tag,sorted(node.attrib.items()),content(node),[normalized(child) for child in node])


def content(node):
    return None if len(node) and not (node.text or '').strip() else node.text


def children(node):
    result = {}
    for child in node:
        identifier = next(((key,child.get(key)) for key in ('id','field','name','key') if child.get(key)),None)
        identity = (child.tag,identifier)
        if identity in result:
            # A list without stable identifiers must be merged as one property.
            raise projects.Conflict()
        result[identity] = child
    return result


def merge(old,new,live,prefer=False):
    """Merge independently named elements, attributes and text. Never guess list identity."""
    if normalized(old)==normalized(new) or normalized(new)==normalized(live):
        return live
    if normalized(old)==normalized(live):
        return new
    if old is None or new is None or live is None:
        if prefer:
            return new
        raise projects.Conflict()
    merged = deepcopy(live)
    for name in set(old.attrib)|set(new.attrib):
        if old.get(name)==new.get(name):
            continue
        if not prefer and live.get(name) not in (old.get(name),new.get(name)):
            raise projects.Conflict()
        if name in new.attrib:
            merged.set(name,new.get(name))
        else:
            merged.attrib.pop(name,None)
    if content(old)!=content(new):
        if not prefer and content(live) not in (content(old),content(new)):
            raise projects.Conflict()
        merged.text = new.text
    if [normalized(n) for n in old]==[normalized(n) for n in new]:
        return merged
    prior,proposal,current = children(old),children(new),children(merged)
    order = list(current)
    if list(prior)!=list(proposal):
        if order!=list(prior) and order!=list(proposal):
            raise projects.Conflict()
        order = list(proposal)
    result = {k:merge(prior.get(k),proposal.get(k),current.get(k),prefer)
              for k in set(prior)|set(proposal)|set(current)}
    merged[:] = [result[k] for k in order if result[k] is not None]
    return merged


def exchange(c,device,actor,editable,pid,body):
    if not isinstance(body,dict):
        raise ValueError('Invalid project exchange')
    if set(body)=={'known'}:
        for meta,xml in projects.available(c,device,editable):
            if meta['id']==pid:
                return pull(meta,xml,body['known'])
        raise access.Forbidden()
    if not editable or actor not in projects.configured('QC365_PROJECT_EDITORS'):
        raise access.Forbidden()
    required = {'id','layer','section','base','xml','before'}
    if set(body)!=required or not all(isinstance(v,str) for v in body.values()):
        raise ValueError('Invalid project edit')
    change = body['id']
    if str(uuid.UUID(change))!=change:
        raise ValueError('Invalid change UUID')
    mid,key = body['layer'],body['section']
    if key not in (projects.LAYER_SECTIONS if mid else projects.PROJECT_SECTIONS):
        raise ValueError('Unknown project property')
    request = dict(project=pid,edit=body)
    for meta,xml,table,blob in projects.available(c,device,editable,editing=pid):
        prior = engine.replay(c,[change],actor,request)
        if prior:
            return prior
        if mid not in meta['bases']:
            raise projects.Conflict()
        original = lookup(ET.fromstring(xml),mid).find(key)
        held = False
        after = original
        try:
            c.execute("""SELECT 1 FROM qcloud365.project_history h WHERE project=%s
                AND layer_id=%s AND section=%s AND held AND NOT EXISTS (
                    SELECT FROM qcloud365.decision WHERE proposal=h.change_id) LIMIT 1""",(pid,mid,key))
            if c.fetchone():
                raise projects.Conflict()
            result = projects.publish(c,device,actor,editable,pid,body,(meta,xml,table,blob))
            base = result['base']
            # Record what every reader sees after the merge, without native database URIs.
            changed = next(projects.available(c,device,editable,editing=pid),None)
            if not changed:
                raise ValueError('Change would make the project unreadable')
            after = lookup(ET.fromstring(changed[1]),mid).find(key)
        except projects.Conflict:
            held = True
            base = meta['bases'][mid][key]
        c.execute("SELECT nextval('qcloud365.change_number')")
        reply = dict(ack={change:str(c.fetchone()[0])},base=base,held=held,
                     merged=not held and body['base']!=meta['bases'][mid][key])
        engine.record(c,[change],actor,request,reply)
        c.execute("""INSERT INTO qcloud365.project_history
            (change_id,project,layer_id,section,before_xml,after_xml,held)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (change,pid,mid,key,text(original),text(after),held))
        if held:
            c.execute("INSERT INTO qcloud365.timeline(topic,kind,actor,ref) VALUES (%s,'conflict',%s,%s)",
                      ("review:"+pid,actor,change))
            c.execute("SELECT pg_notify('qc365',%s)",("review:"+pid,))
        return reply
    raise access.Forbidden()
