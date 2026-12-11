"""Actual isolated PostgreSQL; no SQL transport or core persistence substitutes."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import closing
from uuid import uuid4

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import make_dsn
import pytest
from psycopg2.errors import ReadOnlySqlTransaction
from scripts.check_xiaodi_database import inspect_connection, check_database, MIGRATION
from test_jdt_memory_schema import database  # Existing real, isolated SQL fixture.

pytestmark = pytest.mark.no_db


def install_ledger(admin):
    with admin.cursor() as cur:
        cur.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY,checksum text NOT NULL)')
        cur.execute('INSERT INTO schema_migrations VALUES (%s,%s)',
                    ('0250', hashlib.sha256(MIGRATION.read_text().encode()).hexdigest()))
        cur.execute('GRANT SELECT ON schema_migrations TO xiaodi_runtime_test')


def test_real_normal_role_and_ledger_are_readonly_without_user_row_access(database):
    connect, admin = database
    install_ledger(admin)
    with closing(connect()) as conn:
        report = inspect_connection(conn)
        assert report['ready'] is True
        assert report['transactionReadOnly'] is True
        assert report['backendPid'] > 0
        assert report['runtimeAcceptance'] == 'NOT_RUN'
        with conn.cursor() as cur:
            with pytest.raises(ReadOnlySqlTransaction):
                cur.execute('CREATE TABLE forbidden_write(id int)')


def test_missing_ledger_and_privileged_role_do_not_pass(database):
    connect, admin = database
    with closing(connect()) as conn:
        report = inspect_connection(conn)
        assert report['ready'] is False and report['migration0250'] == 'LEDGER_MISSING'
    install_ledger(admin)
    # The fixture's admin connection is autocommit; create a dedicated ordinary
    # connection, then explicitly return to its actual database login role.
    with closing(connect()) as conn:
        with conn.cursor() as cur:
            cur.execute('RESET ROLE')
        conn.commit()
        report = inspect_connection(conn)
        assert report['roleBypassesRls'] is True and report['ready'] is False


@pytest.mark.parametrize('change', ['drift', 'missing_table', 'rls', 'policy', 'privileges'])
def test_actual_schema_or_ledger_damage_is_rejected(database, change):
    connect, admin = database
    install_ledger(admin)
    with admin.cursor() as cur:
        if change == 'drift':
            cur.execute("UPDATE schema_migrations SET checksum='altered' WHERE version='0250'")
        elif change == 'missing_table':
            cur.execute('DROP TABLE jdt_tool_audit')
        elif change == 'rls':
            cur.execute('ALTER TABLE jdt_tool_audit DISABLE ROW LEVEL SECURITY')
        elif change == 'policy':
            cur.execute('CREATE POLICY overly_broad ON jdt_tool_audit USING (true)')
        else:
            cur.execute('REVOKE UPDATE ON jdt_tool_audit FROM xiaodi_runtime_test')
    with closing(connect()) as conn:
        report = inspect_connection(conn)
        assert report['ready'] is False
        if change == 'drift':
            assert report['migration0250'] == 'CHECKSUM_DRIFT'


def test_no_configuration_or_bad_dsn_never_leaks_exception_details(monkeypatch, capsys):
    monkeypatch.delenv('DATABASE_URL', raising=False)
    assert check_database()['state'] == 'DATABASE_NOT_CONFIGURED'
    report = check_database('private-credential-canary invalid connection syntax')
    assert report['ready'] is False
    assert 'private-credential-canary' not in json.dumps(report) + capsys.readouterr().out


def test_active_connection_is_not_committed_or_rolled_back(database):
    connect, _ = database
    with closing(connect()) as conn:
        with conn.cursor() as cur:
            cur.execute('SELECT 1')
        with pytest.raises(ValueError, match='Dedicated idle'):
            inspect_connection(conn)


@pytest.fixture
def ordinary_login(database):
    """Create a real LOGIN role in the task-owned PostgreSQL, not SET ROLE alone."""
    _, admin = database
    install_ledger(admin)
    role = 'jdt_binding_' + uuid4().hex
    with admin.cursor() as cur:
        cur.execute('SELECT current_database(), current_schema()')
        dbname, schema = cur.fetchone()
        cur.execute(sql.SQL('CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB PASSWORD %s').format(sql.Identifier(role)), ('task-owned-password-canary',))
        cur.execute(sql.SQL('ALTER ROLE {} SET search_path TO {}').format(sql.Identifier(role), sql.Identifier(schema)))
        cur.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(role)))
        cur.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(role)))
    dsn = make_dsn(os.environ['JDT_TEST_DATABASE_URL'], user=role,
                   password='task-owned-password-canary')
    expected = {'host': admin.info.host, 'port': admin.info.port,
                'database': dbname, 'schema': schema, 'role': role}
    try:
        yield dsn, expected
    finally:
        with admin.cursor() as cur:
            cur.execute(sql.SQL('DROP OWNED BY {}').format(sql.Identifier(role)))
            cur.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(role)))


def test_real_login_binding_is_exact_and_does_not_attest_hf_location(ordinary_login):
    dsn, expected = ordinary_login
    report = check_database(dsn, expected_binding=expected, require_binding=True)
    assert report['ready'] is True
    assert report['backendPid'] > 0 and report['transactionReadOnly'] is True
    assert report['binding']['state'] == 'MATCH'
    assert report['binding']['mismatchedFields'] == []
    assert report['binding']['identitySha256'] == report['binding']['expectedSha256']
    assert report['binding']['loginRoleBypassesRls'] is False
    assert report['roleBypassesRls'] is False
    assert report['binding']['runtimeLocation'] == 'NOT_ATTESTED'
    assert report['runtimeAcceptance'] == 'NOT_RUN'
    output = json.dumps(report)
    assert 'task-owned-password-canary' not in output
    assert expected['role'] not in output and expected['schema'] not in output


def test_preflight_does_not_hide_runtime_rejected_startup_options(ordinary_login):
    from scripts.xiaodi_runtime_probe import inspect_runtime

    dsn, expected = ordinary_login
    invalid = make_dsn(dsn, options='-c xiaodi_unknown_startup_parameter=1')
    # Both paths must exercise the caller's actual libpq startup options. The
    # preflight must not replace rejected options with its own readonly setting.
    runtime = inspect_runtime({'JDT_DATABASE_URL': invalid})
    assert runtime['state'] == 'DATABASE_CHECK_FAILED'
    report = check_database(invalid, expected_binding=expected, require_binding=True)
    assert report['ready'] is False
    assert report['state'] == 'DATABASE_CHECK_FAILED'
    assert 'task-owned-password-canary' not in json.dumps(report)


@pytest.mark.parametrize('field,value', [
    ('host', 'binding-canary.invalid'), ('port', 1),
    ('database', 'binding_canary_database'), ('schema', 'binding_canary_schema'),
    ('role', 'binding_canary_role'),
])
def test_real_connection_wrong_target_is_rejected(ordinary_login, field, value):
    dsn, expected = ordinary_login
    changed = {**expected, field: value}
    report = check_database(dsn, expected_binding=changed, require_binding=True)
    assert report['ready'] is False
    assert report['binding']['state'] == 'MISMATCH'
    assert report['binding']['mismatchedFields'] == [field]
    assert report['binding']['identitySha256'] != report['binding']['expectedSha256']
    assert 'binding_canary_' not in json.dumps(report)


@pytest.mark.parametrize('switch', ['role', 'session_authorization'])
def test_privileged_login_cannot_hide_behind_effective_ordinary_role(database, switch):
    connect, admin = database
    install_ledger(admin)
    with closing(connect()) as conn:
        with conn.cursor() as cur:
            if switch == 'session_authorization':
                cur.execute('RESET ROLE')
                cur.execute('SET SESSION AUTHORIZATION xiaodi_runtime_test')
            cur.execute('SELECT current_database(),current_schema(),current_user')
            dbname, schema, role = cur.fetchone()
        conn.commit()
        expected = {'host': conn.info.host, 'port': conn.info.port,
                    'database': dbname, 'schema': schema, 'role': role}
        report = inspect_connection(conn, expected)
        assert report['binding']['state'] == 'MATCH'
        assert report['roleBypassesRls'] is False
        assert report['binding']['loginRoleBypassesRls'] is True
        assert report['ready'] is False


def test_schema_only_success_never_claims_binding(database):
    connect, admin = database
    install_ledger(admin)
    with closing(connect()) as conn:
        report = inspect_connection(conn)
    assert report['ready'] is True
    assert report['binding']['state'] == 'NOT_CHECKED'
    assert report['binding']['expectedSha256'] is None


@pytest.mark.parametrize('expected', [{}, {'host': 'missing-fields'},
    {'host': 'localhost', 'port': True, 'database': 'db', 'schema': 'public', 'role': 'app'},
    {'host': 'one,two', 'port': 5432, 'database': 'db', 'schema': 'public', 'role': 'app'},
    {'host': 'localhost', 'port': 5432, 'database': 'db\nsecret', 'schema': 'public', 'role': 'app'}])
def test_incomplete_or_invalid_expected_target_is_rejected_before_connect(expected):
    report = check_database('invalid-credential-canary', expected_binding=expected)
    assert report == {'ready': False, 'readOnly': True, 'state': 'INVALID_EXPECTED_TARGET'}
    assert check_database('invalid-credential-canary', require_binding=True) == {
        'ready': False, 'readOnly': True, 'state': 'EXPECTED_TARGET_REQUIRED'}


def test_native_cli_binding_and_missing_target_exit_codes(ordinary_login):
    dsn, expected = ordinary_login
    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, 'PYTHONPATH': str(root / 'backend'), 'DATABASE_URL': dsn}
    command = [sys.executable, '-m', 'scripts.check_xiaodi_database', '--require-binding']
    missing = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=20)
    assert missing.returncode == 2
    assert json.loads(missing.stdout)['state'] == 'EXPECTED_TARGET_REQUIRED'
    for field, value in expected.items():
        command += ['--expected-' + field, str(value)]
    actual = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=20)
    assert actual.returncode == 0 and actual.stderr == ''
    report = json.loads(actual.stdout)
    assert report['binding']['state'] == 'MATCH' and report['backendPid'] > 0
    assert 'task-owned-password-canary' not in actual.stdout + actual.stderr
