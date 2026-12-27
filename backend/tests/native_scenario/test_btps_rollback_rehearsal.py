"""Exercise both operator rehearsals on an owned, socket-only PG17 cluster."""

from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

import psycopg2
from psycopg2 import errors, sql
from psycopg2.extensions import make_dsn, parse_dsn
import pytest

from core.migrations import run_migrations
from scripts import verify_ai_formation_migrations as local
from scripts import verify_full_postgis_migration_chain as full


pytestmark = pytest.mark.integration
VERSIONS = ["0238", "0239", "0240", "0241", "0251", "0252", "0253", "0254"]


@pytest.fixture(scope="module")
def cluster():
    dsn = os.environ["NATIVE_AUTH_TEST_DSN"]
    params = parse_dsn(dsn)
    root = Path(params["host"]).parent
    assert root.parent == Path("/private/tmp") and root.name.startswith("btps-pg17-")
    assert root.resolve() == root and root.stat().st_uid == os.getuid()
    assert root.stat().st_mode & 0o077 == 0 and (root / "owner").is_file()
    assert params["host"] == str(root / "sock") and "hostaddr" not in params
    assert params["dbname"].startswith("btps_r1_rollback_gate_")
    assert params["user"] == "btps_operator"
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database(), current_setting('data_directory'), "
                    "current_setting('listen_addresses'), inet_server_addr(), "
                    "to_regclass('public.schema_migrations')")
        assert cur.fetchone() == (params["dbname"], str(root / "pg"), "", None, None)
        assert conn.server_version // 10000 == 17
    full._extensions(dsn)
    full._bootstrap_legacy_tables(dsn)
    applied = run_migrations(dsn, strict=True)
    assert len(applied) == len(list(full.MIGRATIONS_DIR.glob("*.sql")))
    assert [m.version for m in applied[-4:]] == VERSIONS[-4:]
    # Application imports can hold a pool on the default test DB. Never
    # disconnect its sessions to make it eligible for CREATE DATABASE.
    with _clone(dsn, empty=True) as template:
        full._extensions(template)
        full._bootstrap_legacy_tables(template)
        assert run_migrations(template, strict=True) == applied
        yield template
    # The external observer requires zero sessions after it disconnects.
    # Let autovacuum finish on the newly seeded database without cancelling it.
    with closing(psycopg2.connect(make_dsn(dsn, dbname="postgres"))) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            deadline = time.monotonic() + 12
            while True:
                cur.execute("SELECT pid FROM pg_stat_activity WHERE datname=%s "
                            "AND backend_type='autovacuum worker'", (params["dbname"],))
                workers = cur.fetchall()
                if not workers:
                    break
                assert time.monotonic() < deadline, workers
                print("waiting for PostgreSQL autovacuum", workers)
                time.sleep(0.2)


@contextmanager
def _clone(cluster, *, empty=False):
    template = "template0" if empty else parse_dsn(cluster)["dbname"]
    name = "btps_gate_" + uuid.uuid4().hex
    with closing(psycopg2.connect(make_dsn(cluster, dbname="postgres"))) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(name), sql.Identifier(template)))
            try:
                yield make_dsn(cluster, dbname=name)
            finally:
                cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture
def database(cluster):
    with _clone(cluster) as dsn:
        yield dsn


@pytest.fixture(scope="module")
def prior_versions(cluster):
    with _clone(cluster) as dsn:
        yield dsn


@pytest.fixture(scope="module")
def drift_database(cluster):
    with _clone(cluster) as dsn:
        yield dsn


@pytest.fixture
def ledger_database(drift_database):
    # One isolated clone for the read-only refusal cases. Restore only the
    # injected drift, and check the complete post-image before reusing it.
    before = _image(drift_database)
    with closing(psycopg2.connect(drift_database)) as conn, conn.cursor() as cur:
        cur.execute("SELECT version,name,checksum,applied_at FROM schema_migrations "
                    "WHERE version = ANY(%s)", (VERSIONS,))
        installed = cur.fetchall()
        conn.commit()
        try:
            yield drift_database
        finally:
            cur.execute("DELETE FROM schema_migrations WHERE version = ANY(%s)", (VERSIONS + ["0255"],))
            cur.executemany("INSERT INTO schema_migrations(version,name,checksum,applied_at) "
                            "VALUES (%s,%s,%s,%s)", installed)
            cur.execute("ALTER TABLE users ENABLE TRIGGER btps_r1_alias_epoch")
            up, = full.MIGRATIONS_DIR.glob("0253_*.sql")
            cur.execute(up.read_text(encoding="utf-8"))
            conn.commit()
            assert _image(drift_database) == before


def _image(dsn):
    rows = []
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        assert cur.fetchone()[0] > 0
        for table in ("schema_migrations", "users", *local.EXPECTED_TABLES):
            cur.execute("SELECT to_regclass(%s)", ("public." + table,))
            oid = cur.fetchone()[0]
            rows.append((table, oid))
            if oid is not None:
                cur.execute(sql.SQL("SELECT to_jsonb(t)::text FROM {} t ORDER BY 1")
                            .format(sql.Identifier(table)))
                rows.extend(cur.fetchall())
        cur.execute("SELECT attrelid, attname, atttypid FROM pg_attribute "
                    "WHERE NOT attisdropped AND attnum > 0 AND "
                    "(attrelid = 'users'::regclass OR attname LIKE 'review%') ORDER BY 1,2")
        rows.extend(cur.fetchall())
        cur.execute("SELECT oid,tgrelid,tgname,tgenabled FROM pg_trigger "
                    "WHERE tgname LIKE 'btps%' ORDER BY oid")
        rows.extend(cur.fetchall())
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def _execute(dsn, statement):
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(statement)


def test_full_historical_chain_commits_exactly_eight_reapplications(cluster):
    with _clone(cluster, empty=True) as dsn:
        result = full.verify(dsn)
        assert result["aiFormationReappliedVersions"] == VERSIONS
        assert result["strictForwardAppliedCount"] == result["historicalMigrationFileCount"]
        assert result["strictIdempotentReapplyCount"] == 0
        assert result["metrics"] == {"appliedMigrationCount": result["historicalMigrationFileCount"],
                                     "contentVersionCount": 67, "publishedContentCount": 0}
        assert all(result["aiFormationRollback"].values())
        assert result["aiFormationRollback"]["reviewAuthorityRemoved"]
        assert not run_migrations(dsn, strict=True)
        print("BTPS_GUARDED_ROLLBACK_REAPPLIED", result["aiFormationReappliedVersions"])


@pytest.mark.parametrize("remove", [0, 1, 2])
def test_local_rehearsal_restores_ledger_and_objects(prior_versions, remove):
    database = prior_versions
    assert not run_migrations(database, strict=True)
    for version in reversed(VERSIONS[len(VERSIONS) - remove:]):
        down, = (full.MIGRATIONS_DIR / "rollback").glob(version + "_*.down.sql")
        _execute(database, down.read_text(encoding="utf-8"))
    before = _image(database)
    try:
        result = local.rehearse(database)
        assert [p[:4] for p in result["forwardMigrations"]] == VERSIONS
        assert [p[:4] for p in result["rollbackMigrations"]] == VERSIONS[::-1]
        assert not result["transactionPersisted"] and result["seedAssets"] == 67
        assert before == _image(database)
    finally:
        restored = run_migrations(database, strict=True)
    assert [record.version for record in restored] == VERSIONS[len(VERSIONS) - remove:]


@pytest.mark.parametrize("change", [
    "UPDATE schema_migrations SET checksum=repeat('a',64) WHERE version='0239'",
    "UPDATE schema_migrations SET name='other' WHERE version='0253'",
    "DELETE FROM schema_migrations WHERE version='0240'",
    "DELETE FROM schema_migrations WHERE version='0254'",
    "DELETE FROM schema_migrations WHERE version IN ('0238','0239','0240','0241','0251','0252','0253','0254')",
    "INSERT INTO schema_migrations(version,name,checksum) VALUES('0255','later',repeat('a',64))",
    "DROP INDEX public.uq_btps_wo_asset_version_reviewer",
    "ALTER TABLE public.users DISABLE TRIGGER btps_r1_alias_epoch",
])
def test_corrupt_or_untracked_state_cannot_be_laundered(ledger_database, change):
    database = ledger_database
    _execute(database, change)
    before = _image(database)
    for operator in (local.rehearse, full._rollback_ai_migrations):
        with pytest.raises(RuntimeError, match="migration|review authority"):
            operator(database)
        assert _image(database) == before


@pytest.mark.parametrize(("statement", "error"), [
    ("INSERT INTO sunday_school_ai_formation_content_reviews "
     "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json) "
     "SELECT id,version,content_sha256,'history@example.invalid','theology_reviewer',"
     "'request_changes','[]' FROM sunday_school_ai_formation_content LIMIT 1",
     errors.ObjectNotInPrerequisiteState),
    ("INSERT INTO sunday_school_ai_formation_review_work_orders "
     "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role) "
     "SELECT 'pending','cases',id,id,version,repeat('a',64),'pastoral_reviewer' "
     "FROM sunday_school_ai_formation_content LIMIT 1", errors.CheckViolation),
])
def test_native_down_guards_preserve_history_and_restore_earlier_ddl(database, statement, error):
    _execute(database, statement)
    before = _image(database)
    for operator in (full._rollback_ai_migrations, local.rehearse):
        with pytest.raises(error):
            operator(database)
        assert _image(database) == before
        assert not run_migrations(database, strict=True)


def test_disposable_rollback_refuses_unpublished_non_seed_content(database):
    _execute(database, "UPDATE sunday_school_ai_formation_content SET created_by='another-author'")
    before = _image(database)
    with pytest.raises(RuntimeError, match="seed"):
        full._rollback_ai_migrations(database)
    assert _image(database) == before


def test_seed_label_cannot_hide_an_unlisted_content_identity(database):
    _execute(database, "UPDATE sunday_school_ai_formation_content SET version='other'")
    before = _image(database)
    with pytest.raises(RuntimeError, match="seed"):
        full._rollback_ai_migrations(database)
    assert _image(database) == before


def test_empty_module_rehearsal_does_not_persist_ddl_or_ledger(database):
    assert all(full._rollback_ai_migrations(database).values())
    before = _image(database)
    result = local.rehearse(database)
    assert result["rollbackMigrations"] == [p.name for p in local.ROLLBACK]
    assert _image(database) == before


def test_disposable_gate_uses_actual_database_and_never_displays_dsn(cluster):
    assert full._database_name(cluster) == parse_dsn(cluster)["dbname"]
    full._require_disposable("postgresql://localhost/ai_gate", True)
    with pytest.raises(SystemExit, match="refusing migration rehearsal"):
        full._require_disposable("postgresql://localhost/live?dbname=ai_gate", True)
    with pytest.raises(SystemExit, match="refusing migration rehearsal"):
        full._require_disposable("postgresql://localhost/ai_gate?dbname=live", True)


@pytest.mark.parametrize("override", ["host=other.invalid", "hostaddr=192.0.2.1", "service=other"])
def test_local_operator_checks_effective_libpq_target(override):
    with pytest.raises(ValueError, match="refuses non-local"):
        local._database_url("postgresql://localhost/ai_gate?" + override)
