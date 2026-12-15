"""Bridge the authenticated transaction to the native registered-layer engine."""
import json

import _oneqgis

import access


class Response(bytes):
    """Already encoded JSON, sent only after commit."""


def resolve_group(c, spec, rows, actor):
    access.run(c, _oneqgis.resolve_group, json.dumps(spec), json.dumps(rows), actor)
