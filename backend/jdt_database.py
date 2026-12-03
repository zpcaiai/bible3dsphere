"""Purpose-scoped connections using the application's existing SQL pool."""
import atexit
import os

from db_pool import ConcurrentConnectionPool
from jdt_memory import JdtMemoryStore


class DedicatedJdtConnections:
    def __init__(self, dsn):
        # minconn=0 keeps startup independent of database availability. A failed
        # dedicated connection never falls back to the global application role.
        self.pool = ConcurrentConnectionPool(0, 3, dsn, connect_timeout=5)
        atexit.register(self.close)

    def acquire(self):
        conn = self.pool.getconn()
        try:
            with conn.cursor() as cur:
                cur.execute('''SELECT
                    (SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname=current_user),
                    (SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname=%s)''',
                    (conn.info.user,))
                if cur.fetchone() != (True, True):
                    raise RuntimeError('Dedicated Xiaodi connections require an ordinary login and effective role')
            conn.rollback()
            return conn
        except BaseException:
            self.pool.putconn(conn, close=True)
            raise

    def release(self, conn):
        self.pool.putconn(conn)

    def close(self):
        if not self.pool.closed:
            self.pool.closeall()
        atexit.unregister(self.close)


def memory_store(get_db, release_db):
    dsn = os.environ.get('JDT_DATABASE_URL', '').strip()
    if not dsn:
        return JdtMemoryStore(get_db, release_db)
    source = DedicatedJdtConnections(dsn)
    return JdtMemoryStore(source.acquire, source.release)
