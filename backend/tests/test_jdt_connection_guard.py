"""Real PostgreSQL and ThreadedConnectionPool; no persistence/transport substitutes."""
import hashlib
import inspect
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg2 import sql
from psycopg2.extensions import TRANSACTION_STATUS_IDLE
from psycopg2.pool import ThreadedConnectionPool

from jdt_memory import JdtMemoryStore
from test_jdt_memory_schema import database

pytestmark = pytest.mark.no_db
ONE = {'email': 'one@example.test', 'tenant_id': 'tenant-one'}
TABLES = ('jdt_memory_consent', 'jdt_memory_items', 'jdt_tool_audit', 'jdt_playback_receipts')


@pytest.fixture(autouse=True)
def verify_actual_subject_source():
    expected = Path(os.environ.get('JDT_RUNTIME_ROLE_SOURCE',
                    str(Path(__file__).resolve().parents[1] / 'jdt_memory.py'))).resolve()
    actual = Path(inspect.unwrap(JdtMemoryStore.transaction).__code__.co_filename).resolve()
    assert actual == expected
    expected_sha = os.environ.get('JDT_RUNTIME_ROLE_SOURCE_SHA256')
    if expected_sha:
        assert hashlib.sha256(actual.read_bytes()).hexdigest() == expected_sha


def row_digest(admin):
    rows = {}
    with admin.cursor() as cur:
        for table in TABLES:
            cur.execute(sql.SQL("SELECT COALESCE(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text),'[]'::jsonb) FROM {} t").format(sql.Identifier(table)))
            rows[table] = cur.fetchone()[0]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def switch_role(pool, role):
    conn = pool.getconn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql.SQL('SET ROLE {}').format(sql.Identifier(role)))
            cur.execute('SELECT pg_backend_pid(),rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user')
            result = cur.fetchone()
        conn.commit()
        return result
    finally:
        pool.putconn(conn)


@pytest.fixture
def pooled(database):
    _, admin = database
    with admin.cursor() as cur:
        cur.execute('SELECT current_schema(),current_user')
        schema, login = cur.fetchone()
    # The same task-owned DSN as the schema fixture, never application DATABASE_URL.
    pool = ThreadedConnectionPool(1, 1, os.environ['JDT_TEST_DATABASE_URL'],
                                  options='-c search_path=' + schema)
    switch_role(pool, 'xiaodi_runtime_test')
    try:
        yield pool, admin, schema, login
    finally:
        pool.closeall()


def assert_released_and_context_cleared(pool):
    # A leaked lease would exhaust this actual maxconn=1 pool.
    conn = pool.getconn()
    try:
        assert conn.get_transaction_status() == TRANSACTION_STATUS_IDLE
        with conn.cursor() as cur:
            cur.execute("SELECT pg_backend_pid(),current_setting('app.jdt_owner',true),current_setting('app.jdt_tenant',true)")
            pid, owner, tenant = cur.fetchone()
            assert pid > 0 and owner in (None, '') and tenant in (None, '')
        conn.rollback()
    finally:
        pool.putconn(conn)


@pytest.mark.parametrize('privilege', ['superuser', 'bypass'])
@pytest.mark.parametrize('operation', ['memory', 'audit'])
def test_privileged_effective_role_denied_before_business_rows(pooled, privilege, operation):
    pool, admin, schema, login = pooled
    role = login if privilege == 'superuser' else 'jdt_bypass_' + uuid4().hex
    if privilege == 'bypass':
        with admin.cursor() as cur:
            cur.execute(sql.SQL('CREATE ROLE {} NOLOGIN NOSUPERUSER BYPASSRLS').format(sql.Identifier(role)))
            cur.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(role)))
            cur.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(role)))
    try:
        pid, superuser, bypass = switch_role(pool, role)
        assert pid > 0 and (superuser or bypass)
        if privilege == 'bypass':
            assert superuser is False and bypass is True
        before = row_digest(admin)
        store = JdtMemoryStore(pool.getconn, pool.putconn)
        with pytest.raises(HTTPException) as denied:
            if operation == 'memory':
                store.snapshot(ONE)
            else:
                store.audit(ONE, 'calculator', {'expression': '2+2'}, 'STARTED')
        assert denied.value.status_code == 503
        assert denied.value.detail == '小迪的数据库暂不可用，本次未确认完成'
        assert role not in denied.value.detail and ONE['email'] not in denied.value.detail
        with admin.cursor() as cur:
            for table in TABLES:
                cur.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(table)))
                assert cur.fetchone()[0] == 0
        assert_released_and_context_cleared(pool)
        after = row_digest(admin)
        assert after == before
        print(json.dumps({'case': operation + ':' + privilege, 'backend_pid': pid,
                          'before_sha256': before, 'after_sha256': after}))
    finally:
        switch_role(pool, 'xiaodi_runtime_test')
        if privilege == 'bypass':
            with admin.cursor() as cur:
                cur.execute(sql.SQL('DROP OWNED BY {}').format(sql.Identifier(role)))
                cur.execute(sql.SQL('DROP ROLE {}').format(sql.Identifier(role)))


def test_same_backend_role_change_is_checked_again_and_lease_returned(pooled):
    pool, admin, _, login = pooled
    store = JdtMemoryStore(pool.getconn, pool.putconn)
    original_pid, superuser, bypass = switch_role(pool, 'xiaodi_runtime_test')
    assert superuser is False and bypass is False
    assert store.snapshot(ONE)['enabled'] is False
    before = row_digest(admin)
    changed_pid, _, _ = switch_role(pool, login)
    assert changed_pid == original_pid
    with pytest.raises(HTTPException) as denied:
        store.set_consent(ONE, True)
    assert denied.value.status_code == 503
    after = row_digest(admin)
    assert after == before
    assert_released_and_context_cleared(pool)
    print(json.dumps({'case': 'pooled-role-change', 'backend_pid': original_pid,
                      'before_sha256': before, 'after_sha256': after}))


def test_real_ordinary_pool_keeps_memory_tenant_isolation_and_clean_context(pooled):
    pool, _, _, _ = pooled
    store = JdtMemoryStore(pool.getconn, pool.putconn)
    store.set_consent(ONE, True)
    store.remember(ONE, 'reply_style', '简洁')
    assert store.context(ONE) == {'reply_style': '简洁'}
    assert store.snapshot({**ONE, 'tenant_id': 'tenant-two'})['items'] == []
    assert store.snapshot({**ONE, 'email': 'two@example.test'})['items'] == []
    assert_released_and_context_cleared(pool)
