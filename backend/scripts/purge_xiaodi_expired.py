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


def run_cli(environ=None):
    env = os.environ if environ is None else environ
    raw_dsn = env.get('JDT_MAINTENANCE_DATABASE_URL', '')
    dsn = raw_dsn.strip() if isinstance(raw_dsn, str) else ''
    if not dsn or dsn.startswith(('your_', 'placeholder')):
        print(json.dumps({'ok': False, 'state': 'MAINTENANCE_DSN_REQUIRED'}))
        return 2
    try:
        with closing(psycopg2.connect(dsn, connect_timeout=10, application_name='xiaodi-expiry-maintenance')) as conn:
            print(json.dumps(purge(conn)))
            return 0
    except PermissionError:
        print(json.dumps({'ok': False, 'state': 'MAINTENANCE_ROLE_DENIED'}))
        return 2
    except (psycopg2.Error, ValueError, OSError):
        # Never print raw connection strings, hosts or credentials in cron logs.
        print(json.dumps({'ok': False, 'state': 'MAINTENANCE_CONNECTION_FAILED'}))
        return 2


def main():
    raise SystemExit(run_cli())


if __name__ == '__main__':
    main()
