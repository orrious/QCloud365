"""Host adapters for the native access and download APIs."""
import json

import psycopg2
import _qc365

Unauthorized = _qc365.Unauthorized
Forbidden = _qc365.Forbidden
package_name = _qc365.package_name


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


def run(c, operation, *args):
    """Lend the native operation the current transaction, never the pool lease."""
    if c.connection.status == psycopg2.extensions.STATUS_READY:
        # First operation on a WebSocket or background transaction. psycopg2
        # must open it so its context manager owns both commit and rollback.
        c.execute("SET LOCAL statement_timeout = '10s'")
    try:
        return operation(c.connection.pgconn_ptr, *args)
    except (Forbidden, Unauthorized, _qc365.Reused):
        raise
    except RuntimeError as exc:
        state = str(exc)
        if state == '42501':
            raise Forbidden() from None
        if state.startswith('22'):
            raise psycopg2.DataError() from None
        if state.startswith('23'):
            raise psycopg2.IntegrityError() from None
        raise psycopg2.DatabaseError('Native database failure', state) from None


def devices(c):
    return json.loads(run(c, _qc365.devices))


def manage(c, body):
    return json.loads(run(c, _qc365.manage, json.dumps(body)))


def authenticate(c, headers):
    return run(c, _qc365.authenticate, headers.get_all('Authorization', []))


def ticket(c, device, layer=None, project=None):
    return dict(path=run(c, _qc365.ticket, device, layer, project))


def redeem(c, path):
    return run(c, _qc365.redeem, path)
