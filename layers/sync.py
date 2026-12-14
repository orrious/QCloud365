"""Bridge the authenticated transaction to the native registered-layer engine."""
import json

import _oneqgis

import access
import engine
from . import configured_schemas


class Response(bytes):
    """Already encoded JSON, sent only after commit."""


def exchange(c, device, layer, payload, actor, editable):
    try:
        reply = access.run(c, _oneqgis.exchange, configured_schemas(), device, layer, payload, actor, editable)
    except _oneqgis.Reused:
        raise engine.ReusedID() from None
    return Response(reply) if reply.startswith(b'{"features":') else json.loads(reply)


def resolve_group(c, spec, rows, actor):
    access.run(c, _oneqgis.resolve_group, json.dumps(spec), json.dumps(rows), actor)
