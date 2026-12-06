"""Native PostgreSQL schema, isolation and rollback. No DB shims."""
import os
from pathlib import Path
from uuid import uuid4

import psycopg2
import pytest

pytestmark = pytest.mark.no_db
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _hermetic_voice(monkeypatch):
    from dataclasses import replace
    import jdt_speech
    if not jdt_speech.voice_ready():
        monkeypatch.setattr(jdt_speech, "settings", replace(jdt_speech.settings, elevenlabs_api_key="hermetic-protocol-fixture"))


@pytest.fixture
def database():
    # A task/CI-owned DSN is mandatory. Never inherit application DATABASE_URL.
    dsn = os.environ["JDT_TEST_DATABASE_URL"]
    schema = "jdt_" + uuid4().hex
    admin = psycopg2.connect(dsn)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'CREATE SCHEMA "{schema}"')
        cur.execute(f'SET search_path TO "{schema}"')
        cur.execute((ROOT / "migrations/0250_xiaodi_runtime.sql").read_text())
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname='xiaodi_runtime_test'")
        if not cur.fetchone():
            cur.execute("CREATE ROLE xiaodi_runtime_test NOLOGIN NOSUPERUSER NOBYPASSRLS")
        cur.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO xiaodi_runtime_test')
        cur.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA " + schema + " TO xiaodi_runtime_test")

    connections = []

    def connect():
        conn = psycopg2.connect(dsn)
        connections.append(conn)
        with conn.cursor() as cur:
            cur.execute(f'SET search_path TO "{schema}"')
            cur.execute("SET ROLE xiaodi_runtime_test")
        conn.commit()
        return conn

    yield connect, admin
    for conn in connections:
        conn.close()
    with admin.cursor() as cur:
        cur.execute(f'DROP SCHEMA "{schema}" CASCADE')
    admin.close()


def owner(cur, email="one@example.test", tenant="tenant-one"):
    cur.execute("SELECT set_config('app.jdt_owner',%s,true),set_config('app.jdt_tenant',%s,true)", (email, tenant))


def test_rls_and_explicit_consent_constraints(database):
    connect, _ = database
    with connect() as conn:
        with conn.cursor() as cur:
            owner(cur)
            cur.execute("INSERT INTO jdt_memory_consent(owner_email,tenant_id) VALUES ('one@example.test','tenant-one') RETURNING enabled")
            assert cur.fetchone()[0] is False
            cur.execute("SELECT pg_backend_pid()")
            assert cur.fetchone()[0] > 0
    with connect() as conn:
        with conn.cursor() as cur:
            owner(cur, tenant="tenant-two")
            cur.execute("SELECT * FROM jdt_memory_consent")
            assert cur.fetchall() == []
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute("INSERT INTO jdt_memory_consent(owner_email,tenant_id) VALUES ('other@example.test','tenant-one')")


def test_expiry_boundary_and_actual_rollback(database):
    connect, admin = database
    with connect() as conn:
        with conn.cursor() as cur:
            owner(cur)
            cur.execute("INSERT INTO jdt_memory_consent(owner_email,tenant_id,enabled) VALUES ('one@example.test','tenant-one',true)")
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute("INSERT INTO jdt_memory_items(id,owner_email,tenant_id,kind,value,expires_at) VALUES (%s,'one@example.test','tenant-one','language','zh',now()+interval '31 days')", (str(uuid4()),))
    with admin.cursor() as cur:
        cur.execute((ROOT / "migrations/rollback/0250_xiaodi_runtime_down.sql").read_text())
        cur.execute("SELECT to_regclass('jdt_memory_items')")
        assert cur.fetchone()[0] is None


def test_existing_account_erasure_discovers_and_purges_all_xiaodi_identity_rows(database):
    connect, admin = database
    from jdt_memory import JdtMemoryStore
    from jdt_speech import issue_receipt
    store = JdtMemoryStore(connect, lambda c: c.close())
    for email, tenant in [('one@example.test','tenant-one'), ('one@example.test','tenant-two'), ('two@example.test','tenant-one')]:
        user = {'email':email, 'tenant_id':tenant}
        store.set_consent(user, True)
        store.remember(user, 'language', '中文')
        store.audit(user, 'calculator', {'expression':'2+2'}, 'STARTED')
        issue_receipt(store, user, '学习', '今天学习一个新概念。')
    with admin.cursor() as cur:
        cur.execute((ROOT / 'migrations/0249_industrial_erasure_and_safety_indexes.sql').read_text())
        cur.execute('SELECT table_name FROM erasure_coverage_gaps()')
        assert cur.fetchall() == []
        cur.execute("SELECT table_name FROM personal_email_tables() WHERE table_name LIKE 'jdt_%'")
        assert {r[0] for r in cur.fetchall()} == {'jdt_memory_consent','jdt_memory_items','jdt_tool_audit','jdt_playback_receipts'}
        cur.execute("SELECT * FROM erase_user_data('ONE@example.test')")
        assert cur.fetchall()
        for table in ['jdt_memory_consent','jdt_memory_items','jdt_tool_audit','jdt_playback_receipts']:
            cur.execute(f'SELECT DISTINCT owner_email FROM {table}')
            assert cur.fetchall() == [('two@example.test',)]


def test_erasure_grant_is_hermetic_without_ambient_voice_env(database, monkeypatch):
    from jdt_memory import JdtMemoryStore
    from jdt_speech import issue_receipt
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    connect, _ = database
    store = JdtMemoryStore(connect, lambda c: c.close())
    grant = issue_receipt(store, {"email": "one@example.test", "tenant_id": "tenant-one"}, "学习", "今天学习一个新概念。")
    assert grant["available"] is True and grant["token"]
