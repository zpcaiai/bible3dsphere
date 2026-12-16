"""Read-only database prerequisites, not migration execution or release approval."""
import argparse
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path

import psycopg2
from psycopg2.extensions import TRANSACTION_STATUS_IDLE

MIGRATION = Path(__file__).resolve().parents[1] / 'migrations/0250_xiaodi_runtime.sql'
TABLES = ('jdt_memory_consent', 'jdt_memory_items', 'jdt_tool_audit', 'jdt_playback_receipts')
IDENTITY_FIELDS = ('host', 'port', 'database', 'schema', 'role')


def validate_expected_binding(expected):
    """Accept one explicit target; never infer it from the connection being tested."""
    if expected is None:
        return
    if not isinstance(expected, dict) or set(expected) != set(IDENTITY_FIELDS):
        raise ValueError('Complete expected database identity required')
    for field in ('host', 'database', 'schema', 'role'):
        value = expected[field]
        if (not isinstance(value, str) or not value or len(value) > 256
                or value != value.strip() or any(ord(c) < 32 for c in value)):
            raise ValueError('Invalid expected database identity')
    if ',' in expected['host']:
        raise ValueError('Single expected host required')
    port = expected['port']
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Invalid expected database port')


def identity_digest(identity):
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode()).hexdigest()


def inspect_connection(conn, expected_binding=None):
    """Only accept a dedicated idle connection; query catalogs and migration metadata."""
    if conn.get_transaction_status() != TRANSACTION_STATUS_IDLE:
        raise ValueError('Dedicated idle connection required')
    validate_expected_binding(expected_binding)
    conn.set_session(readonly=True, autocommit=False)
    report = {'schema': 'xiaodi-database-preflight/v1', 'readOnly': True,
              'ready': False, 'runtimeAcceptance': 'NOT_RUN',
              'certification': 'NOT_CERTIFIED', 'migrationExecuted': False}
    with conn, conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='5s'")
        cur.execute('SHOW transaction_read_only')
        report['transactionReadOnly'] = cur.fetchone()[0] == 'on'
        cur.execute('SELECT pg_backend_pid(),rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user')
        report['backendPid'], report['roleBypassesRls'] = cur.fetchone()
        cur.execute('''SELECT current_database(), current_schema(), current_user,
            (SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=%s)''',
                    (conn.info.user,))
        database, schema, role, login_bypasses = cur.fetchone()
        # libpq reports the host/port of this connection; SQL reports the actual
        # database, namespace and effective role. No DSN or raw identity is emitted.
        identity = {'host': conn.info.host, 'port': conn.info.port,
                    'database': database, 'schema': schema, 'role': role}
        mismatches = ([] if expected_binding is None else
                      [field for field in IDENTITY_FIELDS
                       if identity[field] != expected_binding[field]])
        report['binding'] = {
            'state': ('NOT_CHECKED' if expected_binding is None else
                      'MISMATCH' if mismatches else 'MATCH'),
            'mismatchedFields': mismatches,
            'identitySha256': identity_digest(identity),
            'expectedSha256': (None if expected_binding is None else
                               identity_digest(expected_binding)),
            'loginRoleBypassesRls': login_bypasses,
            'runtimeLocation': 'NOT_ATTESTED',
        }
        cur.execute('''SELECT c.relname,c.relkind,c.relrowsecurity,c.relforcerowsecurity,
            has_table_privilege(c.oid,'SELECT') AND has_table_privilege(c.oid,'INSERT')
            AND has_table_privilege(c.oid,'UPDATE') AND has_table_privilege(c.oid,'DELETE'),
            (SELECT count(*) FROM pg_policy p WHERE p.polrelid=c.oid),
            EXISTS(SELECT 1 FROM pg_policy p WHERE p.polrelid=c.oid
                AND p.polname=c.relname||'_owner' AND p.polcmd='*'
                AND p.polpermissive AND p.polroles=ARRAY[0::oid]
                AND pg_get_expr(p.polqual,p.polrelid)=
                    %s AND pg_get_expr(p.polwithcheck,p.polrelid)=%s)
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=current_schema() AND c.relname=ANY(%s)''', (
                "((owner_email = current_setting('app.jdt_owner'::text, true)) AND (tenant_id = current_setting('app.jdt_tenant'::text, true)))",
                "((owner_email = current_setting('app.jdt_owner'::text, true)) AND (tenant_id = current_setting('app.jdt_tenant'::text, true)))",
                list(TABLES)))
        rows = cur.fetchall()
        report['missingTables'] = sorted(set(TABLES) - {row[0] for row in rows})
        report['tables'] = [{'name': name, 'safe': kind in ('r', 'p') and rls and force
                            and privileges and policies == 1 and owner_policy}
                           for name, kind, rls, force, privileges, policies, owner_policy in rows]
        cur.execute("SELECT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=current_schema() AND c.relname='schema_migrations' AND c.relkind='r')")
        report['migration0250'] = 'LEDGER_MISSING'
        if cur.fetchone()[0]:
            cur.execute("SELECT checksum FROM schema_migrations WHERE version='0250'")
            record = cur.fetchone()
            expected = hashlib.sha256(MIGRATION.read_text().encode()).hexdigest()
            report['migration0250'] = ('NOT_APPLIED' if record is None else
                                       'MATCH' if record[0] == expected else 'CHECKSUM_DRIFT')
        report['ready'] = (report['transactionReadOnly'] and not report['roleBypassesRls']
                           and not report['missingTables'] and all(t['safe'] for t in report['tables'])
                           and report['migration0250'] == 'MATCH'
                           and (expected_binding is None or
                                (not mismatches and login_bypasses is False)))
    return report


def check_database(dsn=None, *, expected_binding=None, require_binding=False):
    if require_binding and expected_binding is None:
        return {'ready': False, 'readOnly': True, 'state': 'EXPECTED_TARGET_REQUIRED'}
    try:
        validate_expected_binding(expected_binding)
    except ValueError:
        return {'ready': False, 'readOnly': True, 'state': 'INVALID_EXPECTED_TARGET'}
    dsn = os.getenv('DATABASE_URL', '') if dsn is None else dsn
    if not dsn:
        return {'ready': False, 'readOnly': True, 'state': 'DATABASE_NOT_CONFIGURED'}
    try:
        # Preserve startup options: replacing them can make this preflight pass
        # a DSN that the actual runtime cannot connect with (notably poolers).
        # inspect_connection sets readonly before issuing any catalog SQL.
        with closing(psycopg2.connect(dsn, connect_timeout=8,
                                      application_name='xiaodi-readonly-preflight')) as conn:
            return inspect_connection(conn, expected_binding)
    except (psycopg2.Error, ValueError, OSError):
        # Exception strings can contain credentials, hosts or personal identities.
        return {'ready': False, 'readOnly': True, 'state': 'DATABASE_CHECK_FAILED'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--require-binding', action='store_true')
    parser.add_argument('--expected-host')
    parser.add_argument('--expected-port', type=int)
    parser.add_argument('--expected-database')
    parser.add_argument('--expected-schema')
    parser.add_argument('--expected-role')
    args = parser.parse_args(argv)
    supplied = [getattr(args, 'expected_' + field) for field in IDENTITY_FIELDS]
    expected = None
    if any(value is not None for value in supplied):
        expected = dict(zip(IDENTITY_FIELDS, supplied))
    report = check_database(expected_binding=expected, require_binding=args.require_binding)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report['ready'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
