"""Run hourly with a dedicated maintenance DSN; print counts only, never content."""
import json
import os
from contextlib import closing

import psycopg2


def purge(conn):
    counts = {}
    with conn, conn.cursor() as cur:
        cur.execute('SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user')
        if cur.fetchone() != (True,):
            raise PermissionError('Maintenance requires an explicit operator role with BYPASSRLS')
        cur.execute("SET LOCAL statement_timeout='30s'")
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended('xiaodi-expiry-maintenance',0))")
        cur.execute('DELETE FROM jdt_memory_items WHERE expires_at<=now()')
        counts['preferences'] = cur.rowcount
        cur.execute('DELETE FROM jdt_playback_receipts WHERE expires_at<=now()')
        counts['playbackReceipts'] = cur.rowcount
        cur.execute("DELETE FROM jdt_tool_audit WHERE created_at<=now()-interval '7 days'")
        counts['toolAudit'] = cur.rowcount
    return counts


def main():
    dsn = os.getenv('JDT_MAINTENANCE_DATABASE_URL')
    if not dsn:
        raise SystemExit('JDT_MAINTENANCE_DATABASE_URL is required; application DATABASE_URL is not inherited')
    with closing(psycopg2.connect(dsn)) as conn:
        print(json.dumps(purge(conn)))


if __name__ == '__main__':
    main()
