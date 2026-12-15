"""Managed profile policy. A missing response never authorizes deletion."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import time
import uuid
from pathlib import Path
from .outbox import Outbox


def deadline(session):
    return datetime.fromisoformat(session['expires'].replace('Z','+00:00')).timestamp()


def mode(policy, now=None):
    if not policy:
        return 'locked'
    now = time.time() if now is None else now
    if now <= policy['expires'] + policy['days']*86400:
        return 'edit'
    return 'locked' if policy['requireLogin'] else 'read'


def protected(policy, project):
    ids = policy.get('encrypted',[])
    return '*' in ids or (project in ids if project else bool(ids))


def forget_history(cache):
    # A historical window can include layers no longer present in the
    # current project. Discard all rebuildable windows for this profile.
    root = cache.parent/(cache.name+'-history')
    if not root.is_symlink():
        for path in root.glob('*/*.sqlite*'):
            if path.parent.resolve().parent == root.resolve():
                path.unlink(missing_ok=True)


def erase_db(path):
    for suffix in ('','-wal','-shm','-journal'):
        Path(str(path)+suffix).unlink(missing_ok=True)


def scrub(path, keys):
    # OGR triggers also journal local removals. Clean the replay log after
    # the visible rows have been removed, including baseline geometries.
    if not path.is_file() or not keys:
        return
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('PRAGMA secure_delete=ON')
        db.executemany('DELETE FROM oneqgis_events WHERE qc_key=?',[(k,) for k in keys])
        db.execute('UPDATE gpkg_contents SET min_x=NULL,min_y=NULL,max_x=NULL,max_y=NULL')


def isolate(cache, box, spec):
    # Preserve original IDs, base revisions, and atomic command boundaries.
    # Stage before removing anything. Replaying an interrupted move is safe.
    root = cache.parent/(cache.name+'-review')
    root.mkdir(mode=0o700,exist_ok=True)
    if root.is_symlink():
        raise ValueError('Invalid review directory')
    root.chmod(0o700)
    with box.transaction() as db:
        commands = db.execute('SELECT command FROM queue ORDER BY seq').fetchall()
        if not commands:
            return
        proof = spec['reviewProof']
        rev = dict(db.execute('SELECT uid,rev FROM state'))
        aliases = dict(db.execute('SELECT local,permanent FROM aliases'))
        for command, in commands:
            edits=json.loads(command)
            for edit in edits:
                uid=edit['uid']=aliases.get(edit['uid'],edit['uid'])
                edit.setdefault('rev',0 if edit['kind']=='insert' else rev.get(uid,0))
                # Re-fetch the current approved version even if it has the
                # same revision as the edit's original base.
                db.execute('UPDATE state SET refresh=1 WHERE uid=?',(uid,))
            target=root/(str(uuid.UUID(edits[0]['id']))+'.json')
            temp=target.with_suffix('.tmp')
            temp.write_text(json.dumps(dict(layer=spec['id'],proof=proof,edits=edits)))
            temp.chmod(0o600)
            temp.replace(target)
        db.execute('DELETE FROM queue')


def submit(cache, token, fetch):
    root = cache.parent/(cache.name+'-review')
    for f in sorted(root.glob('*.json'), key=lambda p:p.stat().st_mtime_ns):
        item=json.loads(f.read_text())
        layer=item.pop('layer')
        reply=json.loads(fetch('/v2/layers/'+layer+'/review',token,dict(item,client='QGIS')))
        if set(reply['ack'])!={e['id'] for e in item['edits']}:
            raise ValueError('Missing review receipt')
        with Outbox(root,{}).transaction() as db:
            for e in item['edits']:
                db.execute('INSERT OR IGNORE INTO receipts VALUES (?,?,?,?)',
                           (e['id'],reply['ack'][e['id']],reply['held'],reply['revisions'][e['uid']]))
        f.unlink()
