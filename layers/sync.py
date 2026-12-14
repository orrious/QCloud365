"""Bridge the authenticated transaction to the native registered-layer engine."""
import json

import psycopg2
import _qc365

import access
import engine


class Response(bytes):
    """Already encoded JSON, sent only after commit."""


def _run(c, spec, operation, *args):
    # The pool lends this connection exclusively. Both modules use Ubuntu's
    # system libpq. The native call never retains the pointer after returning.
    try:
        return operation(c.connection.pgconn_ptr, json.dumps(spec), *args)
    except _qc365.Forbidden:
        raise access.Forbidden() from None
    except _qc365.Reused:
        raise engine.ReusedID() from None
    except RuntimeError as exc:
        state = str(exc)
        if state == '42501':
            raise access.Forbidden() from None
        if state.startswith('22'):
            raise psycopg2.DataError() from None
        if state.startswith('23'):
            raise psycopg2.IntegrityError() from None
        raise psycopg2.DatabaseError('Native database failure', state) from None


def exchange(c, spec, payload, actor, editable):
    reply = _run(c, spec, _qc365.exchange, payload, actor, editable)
    return Response(reply) if reply.startswith(b'{"features":') else json.loads(reply)


def resolve_change(c, spec, edit, rev, patch):
    _run(c, spec, _qc365.resolve_change, json.dumps(edit), rev, json.dumps(patch))
