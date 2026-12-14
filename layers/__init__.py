"""Registered-layer operations on the caller's authorized transaction."""
import json
import logging
import os
from pathlib import Path

import _oneqgis
from psycopg2 import sql
import access


def configured_schemas():
    return [s.strip() for s in os.getenv('ONEQGIS_SCHEMAS', '').split(',') if s.strip()]


def table(spec):
    return sql.Identifier(spec['schema'], spec['table'])


def register(c):
    for skipped in access.run(c, _oneqgis.register_layers, configured_schemas()):
        logging.warning('Skipped layer OID %s', skipped)


def install(c):
    c.execute(Path(__file__).with_name('schema.sql').read_text())
    c.execute("SET LOCAL lock_timeout = '3s'")
    register(c)


def catalog(c, device=None):
    return json.loads(access.run(c, _oneqgis.catalog, configured_schemas(), device))


def grant(c, device, ids):
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError('Invalid layer list')
    access.run(c, _oneqgis.grant, configured_schemas(), device, ids)


def resolve(c, device, layer):
    return json.loads(access.run(c, _oneqgis.resolve, configured_schemas(), device, layer))
