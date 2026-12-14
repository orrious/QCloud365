"""Short PostgreSQL leases for HTTP and WebSocket authorization.

The listener and background worker keep their dedicated connections. Never
hold a lease for the lifetime of a socket or while invoking an external worker.
"""
from contextlib import contextmanager
import os
from queue import Empty, LifoQueue

import psycopg2


class Busy(psycopg2.OperationalError):
    """No request connection became available within the wait budget."""


class Pool:
    def __init__(self, size, timeout=3.5):
        if not 1 <= size <= 256:
            raise ValueError('ONEQGIS_POOL_SIZE must be between 1 and 256')
        self.timeout = timeout
        self.free = LifoQueue(size)
        for _ in range(size):
            self.free.put(None)

    @contextmanager
    def borrow(self):
        try:
            db = self.free.get(timeout=self.timeout)
        except Empty:
            raise Busy() from None
        try:
            if db is None or db.closed:
                db = psycopg2.connect('', connect_timeout=3)
            yield db
        finally:
            # Discard any leaked transaction, session settings, advisory locks
            # and temporary objects before another device can use the session.
            try:
                if db is not None and not db.closed:
                    db.reset()
            except psycopg2.Error:
                db.close()
            finally:
                self.free.put_nowait(None if db is None or db.closed else db)


requests = Pool(int(os.getenv('ONEQGIS_POOL_SIZE', '12')))
