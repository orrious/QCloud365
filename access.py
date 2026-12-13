"""Expiring credentials with optional grants to registered layers."""
import hashlib
import re
import secrets

TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')


class Unauthorized(Exception):
    pass


class Forbidden(Exception):
    pass


def install(c):
    c.execute("""
        CREATE TABLE IF NOT EXISTS qcloud365.device (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            digest bytea UNIQUE NOT NULL,
            actor text NOT NULL,
            editable boolean NOT NULL,
            expires_at timestamptz NOT NULL,
            revoked boolean NOT NULL DEFAULT false
        );
        CREATE TABLE IF NOT EXISTS qcloud365.download (
            digest bytea PRIMARY KEY,
            device bigint REFERENCES qcloud365.device(id) NOT NULL,
            expires_at timestamptz NOT NULL
        );
        ALTER TABLE qcloud365.download ADD COLUMN IF NOT EXISTS layer_id uuid;
        ALTER TABLE qcloud365.download ADD COLUMN IF NOT EXISTS project_ref text;
        ALTER TABLE qcloud365.conflicts ADD COLUMN IF NOT EXISTS actor text;
    """)


def digest(token):
    if not TOKEN.fullmatch(token):
        raise Unauthorized()
    return hashlib.sha256(token.encode('ascii')).digest()


def devices(c):
    c.execute("""SELECT id,actor,editable,expires_at,ARRAY(
                     SELECT layer FROM qcloud365.layer_access WHERE device=d.id ORDER BY layer
                 )::text[] FROM qcloud365.device d
                 WHERE NOT revoked AND expires_at > now() ORDER BY id""")
    return [dict(id=i, actor=a, editable=e, expires=t.isoformat(),layers=ids) for i,a,e,t,ids in c.fetchall()]


def manage(c, body):
    if not isinstance(body, dict):
        raise ValueError('Invalid device request')
    if body.get('action') == 'issue':
        actor = body.get('actor')
        if (not isinstance(actor,str) or not re.fullmatch(r'[a-zA-Z0-9_@.-]{1,80}', actor)
                or type(body.get('editable')) is not bool):
            raise ValueError('Invalid actor or permissions')
        token = secrets.token_urlsafe(32)
        c.execute("""INSERT INTO qcloud365.device(digest,actor,editable,expires_at)
                     VALUES (%s,%s,%s,now()+interval '30 days') RETURNING id""",
                  (digest(token),actor,body['editable']))
        return dict(id=c.fetchone()[0], token=token)
    if body.get('action') == 'revoke' and type(body.get('id')) is int:
        c.execute("UPDATE qcloud365.device SET revoked=true WHERE id=%s", (body['id'],))
        if c.rowcount:
            return dict(revoked=True)
    raise ValueError('Invalid device request')


def authenticate(c, headers):
    values = headers.get_all('Authorization', [])
    if len(values) != 1 or not values[0].startswith('Bearer '):
        raise Unauthorized()
    c.execute("""SELECT id,actor,editable FROM qcloud365.device
                 WHERE digest=%s AND NOT revoked AND expires_at>clock_timestamp()
                 FOR SHARE""", (digest(values[0][7:]),))
    row = c.fetchone()
    if not row:
        raise Unauthorized()
    return row


def package_name(layer, project):
    if project:
        return 'QP-'+project.replace('/','-')
    return 'QC-'+layer if layer else 'QCloud365'


def ticket(c, device, layer=None, project=None):
    # QField importUrl accepts a URL without custom authorization headers.
    token = secrets.token_urlsafe(32)
    c.execute('DELETE FROM qcloud365.download WHERE expires_at<=now()')
    c.execute("""INSERT INTO qcloud365.download(digest,device,expires_at,layer_id,project_ref) VALUES (%s,%s,now()+interval '60 seconds',%s,%s)""",
              (digest(token), device,layer,project))
    name = package_name(layer,project)
    return dict(path='/download/' + token + '/' + name + '.zip')


def redeem(c, path):
    match = re.fullmatch('/download/([A-Za-z0-9_-]{43})/(QCloud365|QP-[a-f0-9-]{36}-[a-f0-9]{24}|QC-[a-f0-9-]{36})[.]zip', path)
    if not match:
        raise Unauthorized()
    c.execute("""DELETE FROM qcloud365.download
                 WHERE digest=%s AND expires_at>clock_timestamp() RETURNING device,layer_id,project_ref""",
              (digest(match[1]),))
    row = c.fetchone()
    if row and match[2] == package_name(row[1],row[2]):
        c.execute("""SELECT id FROM qcloud365.device WHERE id=%s AND NOT revoked
                     AND expires_at>clock_timestamp() FOR SHARE""", (row[0],))
        if c.fetchone():
            return row
    raise Unauthorized()
