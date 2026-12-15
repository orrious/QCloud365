"""Connection factory for the shared native request pool."""
import os

import psycopg2
import _oneqgis

Busy = _oneqgis.Busy


def _connect():
    return psycopg2.connect('',connect_timeout=3)


def Pool(size,timeout=3.5):
    return _oneqgis.Pool(size,timeout,_connect)


requests = Pool(int(os.getenv('ONEQGIS_POOL_SIZE','12')))
