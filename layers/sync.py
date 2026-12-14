"""Bridge the authenticated transaction to the native registered-layer engine."""
import json

import _oneqgis

import access
import engine


class Response(bytes):
    """Already encoded JSON, sent only after commit."""


def exchange(c, spec, payload, actor, editable):
    try:
        reply = access.run(c, _oneqgis.exchange, json.dumps(spec), payload, actor, editable)
    except _oneqgis.Reused:
        raise engine.ReusedID() from None
    return Response(reply) if reply.startswith(b'{"features":') else json.loads(reply)


def resolve_change(c, spec, edit, rev, patch):
    access.run(c, _oneqgis.resolve_change, json.dumps(spec), json.dumps(edit), rev, json.dumps(patch))
