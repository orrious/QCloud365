"""Host adapters for the native access and download APIs."""
import json

import psycopg2
import _oneqgis

Unauthorized = _oneqgis.Unauthorized
Forbidden = _oneqgis.Forbidden
package_name = _oneqgis.package_name


def install(c):
    c.execute("""
        CREATE TABLE IF NOT EXISTS oneqgis.device (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            digest bytea UNIQUE NOT NULL,
            actor text NOT NULL,
            editable boolean NOT NULL,
            expires_at timestamptz NOT NULL,
            revoked boolean NOT NULL DEFAULT false
        );
        CREATE TABLE IF NOT EXISTS oneqgis.download (
            digest bytea PRIMARY KEY,
            device bigint REFERENCES oneqgis.device(id) NOT NULL,
            expires_at timestamptz NOT NULL
        );
        ALTER TABLE oneqgis.download ADD COLUMN IF NOT EXISTS layer_id uuid;
        ALTER TABLE oneqgis.download ADD COLUMN IF NOT EXISTS project_ref text;
        ALTER TABLE oneqgis.conflicts ADD COLUMN IF NOT EXISTS actor text;
    """)


def run(c, operation, *args):
    """Lend the native operation the current transaction, never the pool lease."""
    if c.connection.status == psycopg2.extensions.STATUS_READY:
        # First operation on a WebSocket or background transaction. psycopg2
        # must open it so its context manager owns both commit and rollback.
        c.execute("SET LOCAL statement_timeout = '10s'")
    try:
        return operation(c.connection.pgconn_ptr, *args)
    except (Forbidden, Unauthorized, _oneqgis.Reused):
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


def manage(c, body):
    return json.loads(run(c, _oneqgis.manage, json.dumps(body)))


def authenticate(c, headers):
    return run(c, _oneqgis.authenticate, headers.get_all('Authorization', []))


def ticket(c, device, layer=None, project=None):
    return dict(path=run(c, _oneqgis.ticket, device, layer, project))


def redeem(c, path):
    return run(c, _oneqgis.redeem, path)
