"""Review epochs on isolated PostgreSQL 17 databases, never genuine human votes.

The native operator needs CREATEDB on a disposable local test cluster. Each
case creates and removes only its own database. No live qualification DSN.
"""
from __future__ import annotations

import ast
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import uuid

import psycopg2
from psycopg2 import errors, sql
from psycopg2.extensions import make_dsn, parse_dsn
import pytest

from core.migrations import MIGRATIONS_DIR, _migration_files, run_migrations


ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "migrations/0254_btps_r1_reviewer_epoch.sql"
DOWN = ROOT / "migrations/rollback/0254_btps_r1_reviewer_epoch.down.sql"
REVIEWER = "test-reviewer@example.invalid"
POLICY = str(uuid.uuid4())


def _bootstrap(cur) -> None:
    tree = ast.parse((ROOT / "db_schema.py").read_text())
    statements = [
        node.args[0].value for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "execute" and node.args
        and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
    ]
    for table in ("users", "user_roles"):
        cur.execute(next(s for s in statements if f"CREATE TABLE IF NOT EXISTS {table} (" in s))
    for line in (ROOT / "migrations/0042_admin_console.sql").read_text().splitlines():
        if line.startswith("ALTER TABLE users ADD COLUMN IF NOT EXISTS is_"):
            cur.execute(line)
    for number in ("0238", "0239", "0241", "0246", "0251"):
        path, = (ROOT / "migrations").glob(f"{number}_*.sql")
        cur.execute(path.read_text())
    cur.execute("INSERT INTO users (email,is_admin) VALUES (%s,true)", (REVIEWER,))
    cur.execute(
        "INSERT INTO sunday_school_ai_formation_content "
        "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
        "content_json,created_by,content_sha256) VALUES "
        "('case','01','lesson','v1','PRODUCT_DEFAULT','draft','[]','{}','author',repeat('a',64))"
    )


@pytest.fixture
def cluster(tmp_path):
    options = parse_dsn(os.environ["NATIVE_AUTH_TEST_DSN"])
    host = options.get("host", "")
    assert host.startswith("/") or host in {"127.0.0.1", "::1"}
    assert "hostaddr" not in options and "service" not in options
    assert options["dbname"].startswith("btps_") and "," not in host
    db = "btps_epoch_" + uuid.uuid4().hex
    dsn = make_dsn(**{**options, "dbname": db})
    with closing(psycopg2.connect(**options)) as owner:
        owner.autocommit = True
        with owner.cursor() as admin:
            admin.execute("SELECT current_setting('server_version_num')::int,inet_server_addr()::text")
            version, addr = admin.fetchone()
            assert 170000 <= version < 180000 and addr in {None, "127.0.0.1", "::1"}
            admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(db)))
            try:
                with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
                    _bootstrap(cur)
                if UP.exists():
                    shutil.copyfile(UP, tmp_path / UP.name)
                yield dsn, tmp_path
            finally:
                admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(db)))


def _apply(cluster) -> None:
    dsn, migrations = cluster
    result = run_migrations(dsn, migrations, strict=True)
    assert [r.version for r in result] == ["0254"]
    assert result[0].checksum == hashlib.sha256(UP.read_bytes()).hexdigest()
    assert run_migrations(dsn, migrations, strict=True) == []


def test_live_startup_and_strict_cli_discover_only_the_forward_asset():
    assert MIGRATIONS_DIR.resolve() == ROOT / "migrations"
    discovered = _migration_files()
    assert [p for p in discovered if p.name.startswith("0254_")] == [UP]
    assert DOWN.is_file() and DOWN not in discovered
    startup = ast.parse((ROOT / "main.py").read_text())
    assert any(isinstance(node, ast.ImportFrom) and node.module in {"backend.core.migrations", "core.migrations"}
               and any(alias.name == "run_migrations" for alias in node.names) for node in ast.walk(startup))
    assert any(isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
               and call.func.attr == "to_thread" and call.args
               and isinstance(call.args[0], ast.Name) and call.args[0].id == "run_migrations"
               for call in ast.walk(startup))
    runner = ast.parse((ROOT / "core/migrations.py").read_text())
    entry, = (node for node in runner.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    assert any(isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
               and call.func.id == "run_migrations" and any(k.arg == "strict" for k in call.keywords)
               for call in ast.walk(entry))


def _approve(cur, policy=POLICY, *, supplied=None, email=REVIEWER):
    cur.execute(
        "INSERT INTO sunday_school_ai_formation_content_reviews "
        "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,"
        "reason_codes_json,reviewer_policy_revision,reviewer_epoch) "
        "VALUES ('case','v1',repeat('a',64),%s,'theology_reviewer','approve','[]',%s,%s) "
        "RETURNING reviewer_epoch,reviewer_policy_revision,event_seq", (email, policy, supplied),
    )
    row = cur.fetchone()
    assert row[0] and row[1] == policy
    return row


def _current(cur):
    cur.execute("SELECT coalesce(btps_reviewer_epoch,%s::uuid)::text FROM users WHERE email=%s",
                (str(uuid.UUID(int=0)), REVIEWER))
    return cur.fetchone()[0]


def test_strict_replay_and_guarded_down_up(cluster):
    _apply(cluster)
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        cur.execute("UPDATE schema_migrations SET checksum=repeat('0',64) WHERE version='0254'")
        with pytest.raises(errors.ObjectNotInPrerequisiteState):
            cur.execute(DOWN.read_text())
        conn.rollback()
        cur.execute(DOWN.read_text())
        cur.execute("SELECT count(*) FROM schema_migrations WHERE version='0254'")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT count(*) FROM information_schema.columns "
                    "WHERE table_schema='public' AND column_name IN "
                    "('btps_reviewer_epoch','reviewer_epoch','reviewer_policy_revision')")
        assert cur.fetchone() == (0,)
        conn.commit()
    _apply(cluster)


def test_legacy_reviews_remain_unbound_and_block_down(cluster):
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content_reviews "
            "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json) "
            "VALUES ('case','v1',repeat('a',64),%s,'theology_reviewer','approve','[]')", (REVIEWER,)
        )
        conn.commit()
        _apply(cluster)
        with pytest.raises(errors.ObjectNotInPrerequisiteState):
            cur.execute(DOWN.read_text())
        conn.rollback()
        cur.execute("SELECT reviewer_epoch,reviewer_policy_revision,event_seq "
                    "FROM sunday_school_ai_formation_content_reviews")
        assert cur.fetchall() == [(None, None, 1)]
        assert _approve(cur)[2] == 2


@pytest.mark.parametrize(("loss", "restore"), [
    ("UPDATE users SET is_admin=false", "UPDATE users SET is_admin=true"),
    ("UPDATE users SET is_banned=true", "UPDATE users SET is_banned=false"),
    ("UPDATE users SET email='new@example.invalid'", f"UPDATE users SET email='{REVIEWER}'"),
    ("DELETE FROM users", f"INSERT INTO users (email,is_admin) VALUES ('{REVIEWER}',true)"),
    ("INSERT INTO user_roles (email,role) SELECT upper(email),'admin' FROM users",
     "DELETE FROM user_roles"),
    ("INSERT INTO account_deletion_requests (user_id,status) SELECT id,'processing' FROM users",
     "UPDATE account_deletion_requests SET status='cancelled'"),
])
def test_regrant_never_reuses_an_approval_epoch(cluster, loss, restore):
    _apply(cluster)
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        initial = _approve(cur)
        assert initial[0] == _current(cur)
        cur.execute("UPDATE users SET nickname='display',is_admin=is_admin")
        assert initial[0] == _current(cur)
        cur.execute(loss)
        cur.execute(restore)
        conn.rollback()
        assert initial[0] == _current(cur)
        initial = _approve(cur)
        conn.commit()
        cur.execute(loss)
        cur.execute(restore)
        assert initial[0] != _current(cur)
        fresh = _approve(cur)
        assert fresh[0] == _current(cur) and fresh[2] == initial[2] + 1
        conn.commit()
        writer = conn.get_backend_pid()
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        cur.execute("SELECT reviewer_epoch,reviewer_policy_revision,event_seq "
                    "FROM sunday_school_ai_formation_content_reviews ORDER BY event_seq")
        rows = cur.fetchall()
        assert rows == [initial, fresh] and _current(cur) == fresh[0]
        assert conn.get_backend_pid() != writer > 0
        print("BTPS_EPOCH_READBACK", writer, conn.get_backend_pid(),
              hashlib.sha256(json.dumps(rows).encode()).hexdigest())


def test_cannot_stamp_or_rewrite_an_epoch_and_erasure_is_terminal(cluster):
    _apply(cluster)
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        for kwargs in (dict(supplied=str(uuid.uuid4())), dict(policy=None),
                       dict(policy=str(uuid.UUID(int=0))), dict(email="unknown@example.invalid")):
            with pytest.raises(errors.CheckViolation):
                _approve(cur, **kwargs)
            conn.rollback()
        initial = _approve(cur)
        assert initial[2] == 1
        conn.commit()
        cur.execute("UPDATE users SET btps_reviewer_epoch=gen_random_uuid()")
        cur.execute("UPDATE users SET btps_reviewer_epoch=%s", (initial[0],))
        assert _current(cur) != initial[0]
        conn.commit()
        with pytest.raises(errors.CheckViolation):
            cur.execute("UPDATE sunday_school_ai_formation_content_reviews SET reviewer_epoch=gen_random_uuid()")
        conn.rollback()
        cur.execute("UPDATE sunday_school_ai_formation_content_reviews SET reviewer_email='[erased]'")
        cur.execute("SELECT reviewer_epoch FROM sunday_school_ai_formation_content_reviews")
        assert cur.fetchone() == (initial[0],)
        with pytest.raises(errors.CheckViolation):
            cur.execute("UPDATE sunday_school_ai_formation_content_reviews SET reviewer_email=%s", (REVIEWER,))


def test_ambiguous_or_banned_identity_and_optimistic_lock_failure(cluster):
    _apply(cluster)
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        for change in ("INSERT INTO users (email,is_admin) SELECT upper(email),true FROM users",
                       "UPDATE users SET is_banned=true"):
            cur.execute(change)
            with pytest.raises(errors.CheckViolation):
                _approve(cur)
            conn.rollback()
        with closing(psycopg2.connect(cluster[0])) as other, other.cursor() as competing:
            competing.execute("UPDATE users SET is_admin=false")
            cur.execute("SET LOCAL lock_timeout='2s'")
            with pytest.raises(errors.LockNotAvailable):
                _approve(cur)
            conn.rollback()
            other.rollback()
            assert _approve(cur)[2] == 1
            competing.execute("SET LOCAL lock_timeout='100ms'")
            with pytest.raises(errors.LockNotAvailable):
                competing.execute("UPDATE users SET is_admin=false")


def test_alias_role_transfer_deletion_and_unrelated_writes(cluster):
    _apply(cluster)
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        first = _approve(cur)[0]
        cur.execute("INSERT INTO users (email) VALUES ('other@example.invalid')")
        cur.execute("INSERT INTO user_roles (email,role) VALUES ('other@example.invalid','admin')")
        cur.execute("INSERT INTO account_deletion_requests (user_id) SELECT id FROM users WHERE email=%s",
                    (REVIEWER,))
        cur.execute("UPDATE account_deletion_requests SET status='cancelled'")
        assert _current(cur) == first
        cur.execute("UPDATE user_roles SET email=%s", (REVIEWER,))
        second = _current(cur)
        assert second != first
        cur.execute("UPDATE user_roles SET role=role,updated_at=now()")
        assert _current(cur) == second
        cur.execute("UPDATE user_roles SET role='user'")
        third = _current(cur)
        assert third != second
        cur.execute("UPDATE account_deletion_requests SET status='processing'")
        fourth = _current(cur)
        assert fourth != third
        cur.execute("DELETE FROM account_deletion_requests")
        fifth = _current(cur)
        assert fifth != fourth
        cur.execute("INSERT INTO users (email) VALUES (upper(%s))", (REVIEWER,))
        cur.execute("DELETE FROM users WHERE email=upper(%s)", (REVIEWER,))
        assert _current(cur) != fifth


def test_negative_review_never_carries_approval_metadata(cluster):
    _apply(cluster)
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        statement = (
            "INSERT INTO sunday_school_ai_formation_content_reviews "
            "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,"
            "reason_codes_json,reviewer_policy_revision) "
            "VALUES ('case','v1',repeat('a',64),%s,'theology_reviewer','reject','[]',%s) "
            "RETURNING reviewer_epoch,reviewer_policy_revision,event_seq"
        )
        with pytest.raises(errors.CheckViolation):
            cur.execute(statement, (REVIEWER, POLICY))
        conn.rollback()
        cur.execute(statement, (REVIEWER, None))
        assert cur.fetchone() == (None, None, 1)


def test_missing_immutable_trigger_blocks_migration_and_ledger_write(cluster):
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        cur.execute("ALTER TABLE sunday_school_ai_formation_content_reviews "
                    "DISABLE TRIGGER btps_r1_review_immutable_event")
        conn.commit()
        with pytest.raises(errors.ObjectNotInPrerequisiteState):
            run_migrations(*cluster, strict=True)
        cur.execute("SELECT count(*) FROM schema_migrations WHERE version='0254'")
        assert cur.fetchone() == (0,)
        cur.execute("ALTER TABLE sunday_school_ai_formation_content_reviews "
                    "ENABLE TRIGGER btps_r1_review_immutable_event")
        conn.commit()
        _apply(cluster)


def test_rollback_refuses_successor_or_changed_catalog(cluster):
    _apply(cluster)
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        for change in (
            "INSERT INTO schema_migrations (version,name,checksum) VALUES ('0255','later',repeat('b',64))",
            "ALTER TABLE users ALTER COLUMN btps_reviewer_epoch SET DEFAULT gen_random_uuid()",
        ):
            cur.execute(change)
            with pytest.raises(errors.ObjectNotInPrerequisiteState):
                cur.execute(DOWN.read_text())
            conn.rollback()
            cur.execute("SELECT count(*) FROM schema_migrations WHERE version='0254'")
            assert cur.fetchone() == (1,)
        assert _approve(cur)[2] == 1
