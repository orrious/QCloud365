"""Project-scoped history and optimistic, retry-safe review of held commands."""
from datetime import datetime, timezone
from io import BytesIO
from uuid import UUID
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

import json
import psycopg2
import _oneqgis
import access
import integrations
from . import catalog, copy, design, projects, sync


def pending(c, items, actor):
    ids = [m["id"] for m in items]
    held = json.loads(access.run(c,_oneqgis.pending,ids,actor)) if ids else {}
    return {pid:held.get(pid,[]) for pid in ids}


def timestamp(value):
    if not isinstance(value,str):
        raise ValueError('Expected ISO timestamp')
    dt = datetime.fromisoformat(value)
    if not dt.tzinfo:
        raise ValueError('Include a timezone')
    return dt.astimezone(timezone.utc)


def history(c,topics,before):
    return json.loads(access.run(c,_oneqgis.history,topics,before.isoformat()))


def snapshot(c,device,topic,at,download):
    c.execute("""SELECT content,current_database() FROM oneqgis.timeline
        JOIN oneqgis.boundary USING(xid) WHERE topic=%s AND kind='project' AND stamp<=%s
        ORDER BY stamp DESC LIMIT 1""",(topic,at))
    row = c.fetchone()
    if not row or not row[0]:
        raise ValueError('No project snapshot at this time')
    allowed = {(s['schema'],s['table'],s['geometry']):copy.describe(s,False) for s in catalog(c,device)}
    specs,xml = projects.prepare(projects.document(bytes(row[0])),allowed,row[1])
    if download:
        buf = BytesIO()
        with ZipFile(buf,'w',ZIP_DEFLATED) as z:
            z.writestr('History.qgs',xml)
            for spec in specs:
                z.writestr(spec['id']+'.gpkg',copy.generate(c,copy.describe(spec,False),native=True,at=at))
        return buf.getvalue()
    for spec in specs:
        spec['features'] = json.loads(access.run(c,_oneqgis.preview,spec['id'],at.isoformat()))
    return dict(at=at.astimezone(timezone.utc).isoformat(),layers=specs,xml=xml.decode())


def reviews(c,meta,xml,actor,editable,only=None):
    specs = {s['id']:s for s in meta['layers']}
    proposals = access.run(c,_oneqgis.proposals,meta['id'],list(specs),only or '')
    root = None
    for issue in json.loads(proposals):
        req = issue.pop('request')
        if 'edit' in req:
            edit = req['edit']
            mid,key = edit['layer'],edit['section']
            if mid not in meta['bases']:
                continue
            if root is None:
                root = ET.fromstring(xml)
            current = design.text(design.lookup(root,mid).find(key))
            yield dict(issue,section=key,proposal=edit,version=meta['bases'][mid][key],current=current,
                       editable=editable and actor in projects.configured('ONEQGIS_PROJECT_EDITORS'))
        else:
            spec = specs[req['layer']]
            rows = json.loads(access.run(c,_oneqgis.feature_state,json.dumps(spec),
                                         json.dumps(req['edits']),bool(only)))
            yield dict(issue,layer=spec['id'],name=spec['table'],version=[r['rev'] for r in rows],
                       rows=rows,editable=editable)


def decide(c,device,actor,editable,pid,body):
    if not editable:
        raise access.Forbidden()
    if set(body)!={'id','proposal','version','choice'} or body['choice'] not in ('current','proposal'):
        raise ValueError('Invalid resolution')
    for k in ('id','proposal'):
        if not isinstance(body[k],str) or str(UUID(body[k]))!=body[k]:
            raise ValueError('Invalid UUID')
    locked = next(projects.available(c,device,editable,editing=pid),None)
    if not locked:
        raise access.Forbidden()
    request = json.dumps(dict(project=pid,resolution=body))
    prior,_ = design.begin_review(c,actor,request)
    if prior:
        return prior
    meta,xml = locked[:2]
    issue = next(reviews(c,meta,xml,actor,editable,body['proposal']),None)
    if not issue or issue['version']!=body['version']:
        raise projects.Conflict()
    if not issue['editable']:
        raise access.Forbidden()
    topic = 'review:'+pid
    ids = [issue['id']]
    if 'rows' in issue:
        topic = 'layer:'+issue['layer']
        ids = [r['proposal']['id'] for r in issue['rows']]
    if body['choice']=='proposal':
        if 'rows' in issue:
            spec = next(s for s in meta['layers'] if s['id']==issue['layer'])
            try:
                sync.resolve_group(c,spec,issue["rows"],actor)
            except (psycopg2.IntegrityError,psycopg2.DataError):
                raise projects.Conflict()
        else:
            edit = issue['proposal']
            projects.publish(c,device,actor,editable,pid,edit,locked,prefer=True)
    return json.loads(access.run(c,_oneqgis.finish_decision,actor,request,topic,ids))


def read(c,device,actor,editable,pid,body):
    item = next(projects.available(c,device,editable,subscription=pid),None)
    if not item:
        raise access.Forbidden()
    meta,xml,topic = item
    # Wait for transactions already assigned a stamp before fixing our cutoff.
    # Release before walking history so a large download cannot stall writers.
    c.execute('SELECT pg_advisory_lock_shared(365,7)')
    c.execute('SELECT greatest(clock_timestamp(),max(stamp)) FROM oneqgis.boundary')
    now = c.fetchone()[0]
    c.execute('SELECT pg_advisory_unlock_shared(365,7)')
    if 'at' in body:
        at = timestamp(body['at'])
        if at>now:
            raise ValueError('Future snapshot')
        if "entry" in body:
            key = body["entry"]
            entries = integrations.timeline_entries(c)
            if not isinstance(key,str) or key not in entries:
                raise access.Forbidden()
            return integrations.TimelineAction(entries[key],pid,snapshot(c,device,topic,at,False))
        return snapshot(c,device,topic,at,body.get("download") is True)
    topics = [topic,'review:'+pid]+['layer:'+s['id'] for s in meta['layers']]
    before = timestamp(body['before']) if 'before' in body else now
    return dict(now=now.astimezone(timezone.utc).isoformat(),actions=list(integrations.timeline_entries(c)),events=history(c,topics,before),
                conflicts=list(reviews(c,meta,xml,actor,editable)))
