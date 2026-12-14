"""Project-scoped history and optimistic, retry-safe review of held commands."""
from datetime import datetime, timezone
from io import BytesIO
from uuid import UUID
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZIP_DEFLATED

import psycopg2
from psycopg2 import sql
import access
import engine
import integrations
from . import catalog, copy, design, projects, sync, table


def pending(c, meta, actor):
    c.execute("""SELECT h.change_id FROM qcloud365.project_history h
        JOIN qcloud365.receipt r USING(change_id)
        WHERE h.project=%s AND h.held AND r.actor=%s
        AND NOT EXISTS(SELECT FROM qcloud365.decision WHERE proposal=h.change_id)""",
        (meta['id'],actor))
    return [i for i, in c.fetchall()]


def timestamp(value):
    if not isinstance(value,str):
        raise ValueError('Expected ISO timestamp')
    dt = datetime.fromisoformat(value)
    if not dt.tzinfo:
        raise ValueError('Include a timezone')
    return dt.astimezone(timezone.utc)


def history(c, topics, before):
    c.execute("""SELECT stamp,kind,actor,topic,ref FROM qcloud365.timeline
        JOIN qcloud365.boundary USING(xid)
        WHERE topic=ANY(%s) AND stamp<%s AND stamp>=(
            SELECT min(stamp) FROM qcloud365.timeline JOIN qcloud365.boundary USING(xid)
            WHERE topic=%s AND kind='project')
        ORDER BY stamp DESC FETCH FIRST 200 ROWS WITH TIES""",
        (topics,before,topics[0]))
    rows = c.fetchall()
    return [dict(at=t.astimezone(timezone.utc).isoformat(),kind=k,actor=a,topic=p,ref=r) for t,k,a,p,r in rows]


def snapshot(c,device,topic,at,download):
    c.execute("""SELECT content,current_database() FROM qcloud365.timeline
        JOIN qcloud365.boundary USING(xid) WHERE topic=%s AND kind='project' AND stamp<=%s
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
        c.execute("""SELECT uid,value FROM (SELECT DISTINCT ON(uid) uid,value
            FROM qcloud365.feature_history h LEFT JOIN qcloud365.boundary b ON b.xid=h.transaction_id
            WHERE layer=%s AND (b.xid IS NULL OR stamp<=%s) ORDER BY uid,rev DESC) current_rows
            WHERE value IS NOT NULL LIMIT 10001""",(spec['id'],at))
        spec['features'] = dict(c.fetchall())
        if len(spec['features'])>10000:
            raise ValueError('Preview exceeds 10,000 features per layer. Download the snapshot.')
    return dict(at=at.astimezone(timezone.utc).isoformat(),layers=specs,xml=xml.decode())


def feature_state(c, spec, edits, lock=False):
    if lock:
        for key in sorted(e['uid'] for e in edits if e['kind']!='insert' or not spec['automatic']):
            c.execute(sql.SQL('SELECT 1 FROM {} WHERE {}=%s FOR UPDATE').format(
                table(spec),sql.Identifier(spec['key'])),(key,))
    result = []
    for edit in edits:
        c.execute("""SELECT rev,value,(SELECT value FROM qcloud365.feature_history b
            WHERE b.layer=h.layer AND b.uid=h.uid AND b.rev=%s)
            FROM qcloud365.feature_history h WHERE layer=%s AND uid=%s ORDER BY rev DESC LIMIT 1""",
            (edit['rev'],spec['id'],edit['uid']))
        rev,current,base = c.fetchone() or (0,None,None)
        result.append(dict(rev=rev,current=current,base=base,proposal=edit))
    return result


def reviews(c,meta,xml,actor,editable,only=None):
    pid = meta['id']
    specs = {s['id']:s for s in meta['layers']}
    c.execute("""SELECT r.change_id,r.actor,r.request,r.recorded_at
        FROM qcloud365.receipt r JOIN qcloud365.project_history h USING(change_id)
        WHERE h.project=%s AND h.held AND NOT EXISTS(
            SELECT FROM qcloud365.decision WHERE proposal=r.change_id)""",(pid,))
    root = ET.fromstring(xml)
    for uid,author,req,at in c.fetchall():
        if only and uid!=only:
            continue
        edit = req['edit']
        mid,key = edit['layer'],edit['section']
        if mid not in meta['bases']:
            continue
        current = design.text(design.lookup(root,mid).find(key))
        yield dict(id=uid,actor=author,at=at.astimezone(timezone.utc).isoformat(),section=key,proposal=edit,
                   version=meta['bases'][mid][key],current=current,
                   editable=editable and actor in projects.configured('QC365_PROJECT_EDITORS'))
    c.execute("""SELECT r.change_id,r.actor,r.request,r.recorded_at FROM qcloud365.feature_conflict f
        JOIN qcloud365.receipt r ON r.change_id=(f.proposal->>'id')::uuid
        WHERE f.layer=ANY(%s::uuid[]) AND r.request->'edits'->0->>'id'=r.change_id::text
        AND NOT EXISTS(SELECT FROM qcloud365.decision WHERE proposal=r.change_id)""",(list(specs),))
    for uid,author,req,at in c.fetchall():
        if only and uid!=only:
            continue
        spec = specs[req['layer']]
        rows = feature_state(c,spec,req['edits'],bool(only))
        yield dict(id=uid,actor=author,at=at.astimezone(timezone.utc).isoformat(),layer=spec['id'],name=spec['table'],
                   version=[r['rev'] for r in rows],rows=rows,editable=editable)


def apply_features(c,spec,rows):
    for row in rows:
        edit = dict(row['proposal'])
        patch = edit['changes']
        target = spec
        if edit['kind']=='update' and row['current'] is None:
            # Restore a deleted feature under its original primary key.
            writable = {col['name'] for col in spec['columns'] if col['writable']}
            patch = {**{k:v for k,v in row['base'].items() if k in writable},**patch}
            target = dict(spec,automatic=False)
            edit['kind'] = 'insert'
        elif edit['kind']=='delete' and row['current'] is None:
            continue
        elif edit['kind']=='insert' and row['current'] is not None and not spec['automatic']:
            edit['kind'] = 'update'
        sync.resolve_change(c,target,edit,row["rev"],patch)


def decide(c,device,actor,editable,pid,body):
    if not editable:
        raise access.Forbidden()
    if set(body)!={'id','proposal','version','choice'} or body['choice'] not in ('current','proposal'):
        raise ValueError('Invalid resolution')
    for k in ('id','proposal'):
        if not isinstance(body[k],str) or str(UUID(body[k]))!=body[k]:
            raise ValueError('Invalid UUID')
    uid = body['id']
    locked = next(projects.available(c,device,editable,editing=pid),None)
    if not locked:
        raise access.Forbidden()
    request = dict(project=pid,resolution=body)
    prior = engine.replay(c,[uid],actor,request)
    if prior:
        return prior
    meta,xml = locked[:2]
    c.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,367))',(body['proposal'],))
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
            c.execute("SELECT set_config('qcloud365.client',%s,true)",(actor,))
            try:
                apply_features(c,spec,issue['rows'])
            except (psycopg2.IntegrityError,psycopg2.DataError):
                raise projects.Conflict()
        else:
            edit = issue['proposal']
            projects.publish(c,device,actor,editable,pid,edit,locked,prefer=True)
    c.execute("SELECT nextval('qcloud365.change_number')")
    result = dict(ack={uid:str(c.fetchone()[0])},resolved=ids)
    engine.record(c,[uid],actor,request,result)
    c.executemany('INSERT INTO qcloud365.decision VALUES (%s,%s,%s)',[(i,uid,body['choice']) for i in ids])
    c.execute("""INSERT INTO qcloud365.timeline(topic,kind,actor,ref)
        VALUES (%s,%s,%s,%s)""",(topic,'resolved-'+body['choice'],actor,issue['id']))
    c.execute("SELECT pg_notify('qc365',%s)",(topic,))
    return result


def read(c,device,actor,editable,pid,body):
    item = next(projects.available(c,device,editable,subscription=pid),None)
    if not item:
        raise access.Forbidden()
    meta,xml,topic = item
    # Wait for transactions already assigned a stamp before fixing our cutoff.
    # Release before walking history so a large download cannot stall writers.
    c.execute('SELECT pg_advisory_lock_shared(365,7)')
    c.execute('SELECT greatest(clock_timestamp(),max(stamp)) FROM qcloud365.boundary')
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
