"""Bridge the authenticated transaction to the native registered-layer engine."""
import json

import _qc365

import access
import engine


class Response(bytes):
    """Already encoded JSON, sent only after commit."""


def exchange(c, spec, payload, actor, editable):
    try:
        reply = access.run(c, _qc365.exchange, json.dumps(spec), payload, actor, editable)
    except _qc365.Reused:
        raise engine.ReusedID() from None
    return Response(reply) if reply.startswith(b'{"features":') else json.loads(reply)


def resolve_change(c, spec, edit, rev, patch):
    access.run(c, _qc365.resolve_change, json.dumps(spec), json.dumps(edit), rev, json.dumps(patch))
