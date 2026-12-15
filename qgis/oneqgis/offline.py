"""Read-only timeline reconstruction. Never open the editing database for writes."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import struct


def grouped(events, layers, expanded):
    """UTC, newest first. Equal commit times always land in the same group."""
    names = {'layer:'+s['id']:s['table'] for s in layers}
    days = {}
    for event in events:
        days.setdefault(event['at'][:10],[]).append(event)

    def total(items):
        return sum(item.get('count',1) for item in items)

    def branch(rows,key,title,pad):
        marker = '▾ ' if key in expanded else '▸ '
        count = '1 change' if total(rows)==1 else f'{total(rows)} changes'
        return dict(at=rows[0]['at'], key=key, label=pad+marker+title+' · '+count)

    def contents(items,level,parent,pad):
        if total(items)>20 and level<2:
            buckets = {}
            for e in items:
                slot = 0 if level==0 else int(e['at'][14:16])//15*15
                stamp = e['at'][:14]+f'{slot:02d}'
                buckets.setdefault(stamp,[]).append(e)
            if len(buckets)==1:
                yield from contents(items,level+1,parent,pad)
                return
            for stamp,rows in buckets.items():
                key = f'{parent}/{level}/{stamp}'
                title = stamp.replace('T',' ')+(' · 1 h' if level==0 else ' · 15 min')
                yield branch(rows,key,title,pad)
                if key in expanded:
                    yield from contents(rows,level+1,key,pad+'   ')
            return
        topics = {}
        for e in items:
            if 'before' in e:
                yield dict(at=e['at'],load=e,label=pad+f"Load {e['count']} changes · {e['from'][11:19]} UTC")
                continue
            topics.setdefault(e['topic'],[]).append(e)
        for topic,rows in topics.items():
            name = names.get(topic,'Review' if topic.startswith('review:') else 'Project')
            if total(items)>20:
                key = parent+'/'+topic
                yield branch(rows,key,name,pad)
                if key not in expanded:
                    continue
            else:
                yield dict(at=rows[0]['at'], label=pad+name+' · '+str(len(rows)), heading=True)
            for e in rows:
                ref = ' #'+e['ref'] if e.get('ref') else ''
                yield dict(e, label=pad+f"   {e['kind']}{ref} · {e['actor']} · {e['at'][11:19]}")

    for date,day in days.items():
        yield branch(day,date,date,'')
        if date in expanded:
            yield from contents(day,0,date,'   ')


def path(cache, project, token):
    scope = sha256(token.encode()).hexdigest()
    return cache.parent/(cache.name+'-history')/scope/(project+'.sqlite')


def save(filename, project, data):
    if data['project'] != project or data['bbox'] or not data['designs']:
        raise ValueError('Incomplete project history')
    filename.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(filename)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS coverage (start TEXT, end TEXT, specs TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS design (at TEXT PRIMARY KEY, actor TEXT, xml TEXT)')
        db.execute('''CREATE TABLE IF NOT EXISTS history (
            layer TEXT, uid TEXT, rev INTEGER, at TEXT, kind TEXT, actor TEXT, value TEXT,
            PRIMARY KEY(layer,uid,rev)) WITHOUT ROWID''')
        db.execute('CREATE INDEX IF NOT EXISTS by_time ON history(at)')
        db.execute('DELETE FROM history')
        db.execute('DELETE FROM design')
        db.execute('DELETE FROM coverage')
        db.executemany('INSERT INTO design VALUES (:at,:actor,:xml)', data['designs'])
        specs = []
        for layer in data['layers']:
            specs.append({k:v for k,v in layer.items() if k!='events'})
            db.executemany('INSERT INTO history VALUES (:layer,:uid,:rev,:at,:kind,:actor,:value)',
                           (dict(e,layer=layer['id']) for e in layer['events']))
        db.execute('INSERT INTO coverage VALUES (?,?,?)',(data['start'],data['end'],json.dumps(specs)))


def read(filename):
    if not filename.is_file():
        raise ValueError('No cached history for this sign-in')
    with closing(sqlite3.connect(filename.as_uri()+'?mode=ro',uri=True)) as db:
        start,end,_ = db.execute('SELECT * FROM coverage').fetchone()
        db.row_factory = sqlite3.Row
        rows = list(map(dict,db.execute("""
            SELECT at,kind,actor,'layer:'||layer AS topic,uid AS ref FROM history WHERE at>=?
            UNION ALL SELECT at,'project',actor,'project','' FROM design WHERE at>=?
            ORDER BY at DESC""",(start,start))))
    return start,end,rows or [dict(at=start,topic='project',kind='baseline',actor='')]


def materialize(filename, at, source, target, current=False):
    from .registered import geometry
    with closing(sqlite3.connect(filename.as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('BEGIN')
        start,end,specs = db.execute('SELECT * FROM coverage').fetchone()
        if not start <= at <= end:
            raise ValueError('Outside cached history')
        xml, = db.execute('SELECT xml FROM design WHERE at<=? ORDER BY at DESC LIMIT 1',
                          (end if current else at,)).fetchone()
        (target/'History.qgs').write_text(xml,encoding='utf8')
        for layer in json.loads(specs):
            file = layer['id']+'.gpkg'
            with closing(sqlite3.connect((source/file).as_uri()+'?mode=ro',uri=True)) as orig, \
                    closing(sqlite3.connect(target/file)) as dest, dest:
                orig.backup(dest)
                dest.execute('DELETE FROM features')
                fields = layer['fields']
                keys = ['geom',layer['key'],'qc_rev']+[f['name'] for f in fields]
                cols = ','.join('"'+k.replace('"','""')+'"' for k in keys)
                params = ','.join('?' for k in keys)
                for uid,rev,raw in db.execute("""SELECT uid,rev,value FROM history h WHERE layer=? AND at<=?
                        AND value IS NOT NULL AND NOT EXISTS (SELECT 1 FROM history n
                        WHERE n.layer=h.layer AND n.uid=h.uid AND n.rev>h.rev AND n.at<=?)""",
                        (layer['id'],at,at)):
                    row = json.loads(raw)
                    shape = row[layer['geometry']]
                    blob = None if shape is None else b'GP\0\1'+struct.pack('<i',layer['srid'])+bytes(geometry(shape).asWkb())
                    values = [blob,uid,rev]
                    for field in fields:
                        v = row[field['name']]
                        values.append(json.dumps(v) if v is not None and field['type']=='jsonb' else v)
                    dest.execute(f'INSERT INTO features({cols}) VALUES ({params})',values)
                dest.execute('DELETE FROM oneqgis_events')
                dest.execute('UPDATE gpkg_contents SET min_x=NULL,min_y=NULL,max_x=NULL,max_y=NULL')
