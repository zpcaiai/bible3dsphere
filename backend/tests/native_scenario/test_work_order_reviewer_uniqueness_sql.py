"""Real PG17 work-order constraints on disposable databases, never human approval.

The fixed native observer supplies a private cluster and a byte-pinned migration
directory. RED uses the original baseline; GREEN adds only migration 0253.
No auth session/error campaign, HTTP substitute or disabled constraint is used.
"""
import ast
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json
import pytest

from core.migrations import MIGRATIONS_DIR, _migration_files, run_migrations


ROOT = Path(__file__).resolve().parents[2]
UP = ROOT / "migrations/0253_btps_r1_reviewer_uniqueness.sql"
DOWN = ROOT / "migrations/rollback/0253_btps_r1_reviewer_uniqueness.down.sql"
TABLE = "public.sunday_school_ai_formation_review_work_orders"
INDEX = "public.uq_btps_wo_asset_version_reviewer"


@pytest.fixture
def database():
    params = psycopg2.extensions.parse_dsn(os.environ["NATIVE_AUTH_TEST_DSN"])
    socket_path = Path(params["host"])
    owned = Path("/Volumes/ELMOSWork/btps-workorder-db-unique-01a23b3f/tmp")
    assert socket_path.parent.parent == owned
    assert socket_path.name == "sock" and socket_path.parent.name.startswith("btps-pg17-")
    assert (socket_path.stat().st_mode & 0o777) == 0o700
    name = "btps_wo_u_" + uuid.uuid4().hex
    with closing(psycopg2.connect(**params)) as admin:
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute("SELECT current_setting('data_directory'),inet_server_addr(),"
                        "current_setting('server_version_num')::int")
            assert cur.fetchone() == (str(socket_path.parent / "pg"), None, 170005)
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        subject = dict(params, dbname=name)
        dsn = psycopg2.extensions.make_dsn(**subject)

        def connect():
            return psycopg2.connect(dsn, options="-cstatement_timeout=8000 -clock_timeout=5000")

        try:
            # These four statements are extracted from the actual schema AST;
            # original migration SQL is then run without namespace rewriting.
            tree = ast.parse((ROOT / "db_schema.py").read_text())
            statements = [n.args[0].value for n in ast.walk(tree)
                          if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                          and n.func.attr == "execute" and n.args
                          and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)]
            with closing(connect()) as conn, conn.cursor() as cur:
                for table in ("users", "user_tokens", "security_audit", "user_roles"):
                    matches = [s for s in statements if f"CREATE TABLE IF NOT EXISTS {table} (" in s]
                    assert len(matches) == 1
                    cur.execute(matches[0])
                cur.execute("ALTER TABLE users ADD COLUMN is_admin BOOLEAN DEFAULT FALSE")
                cur.execute("ALTER TABLE users ADD COLUMN is_banned BOOLEAN DEFAULT FALSE")
                conn.commit()
            directory = Path(os.environ["BTPS_WO_MIGRATION_DIRECTORY"])
            assert directory.parent.name.startswith("sql-unique-")
            run_migrations(dsn, directory, strict=True)
            yield connect, dsn
        finally:
            with admin.cursor() as cur:
                cur.execute("SELECT count(*) FROM pg_stat_activity WHERE datname=%s", (name,))
                assert cur.fetchone()[0] == 0, "Owned test connections leaked"
                cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


def make_orders(connect, shape="same-asset"):
    asset = "CASE-DBUNIQUE-" + uuid.uuid4().hex
    slots = []
    parents = set()
    with closing(connect()) as conn, conn.cursor() as cur:
        for offset, role in enumerate(("theology_reviewer", "pastoral_reviewer")):
            aid = asset + ("-other" if offset and shape == "different-asset" else "")
            version = "3" if offset and shape == "different-version" else "2"
            cid = "btps-kae.cases." + aid.lower()
            payload = {"qualification_only": True, "publication_allowed": False, "asset_id": aid}
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            if (cid, version) not in parents:
                cur.execute("INSERT INTO sunday_school_ai_formation_content "
                            "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
                            "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
                            "VALUES(%s,'10','cases',%s,%s,'PASTORAL_WISDOM','theology_review',"
                            "'[\"theology_reviewer\",\"pastoral_reviewer\"]'::jsonb,'[\"adult\"]'::jsonb,"
                            "%s,'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,'author@example.test')",
                            (cid, version, digest, Json(payload)))
                parents.add((cid, version))
            slot = f"WO:cases:{aid}:v{version}:{role}"
            cur.execute("INSERT INTO " + TABLE + " (slot_id,asset_kind,asset_id,content_id,content_version,"
                        "content_sha256,required_role,is_case_subset) VALUES(%s,'cases',%s,%s,%s,%s,%s,TRUE)",
                        (slot, aid, cid, version, digest, role))
            slots.append(slot)
        conn.commit()
    return slots


def snapshot(connect):
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        images = {}
        for table, order in ((TABLE, "slot_id"), ("public.sunday_school_ai_formation_audit", "id")):
            cur.execute(sql.SQL("SELECT * FROM {} ORDER BY {}").format(
                sql.Identifier(*table.split(".")), sql.Identifier(order)))
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(",", ":")).encode()
            images[table] = {"rows": len(rows), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        cur.execute("SELECT slot_id,assigned_reviewer FROM " + TABLE + " ORDER BY slot_id")
        assignments = cur.fetchall()
    print("UNIQUE_POSTIMAGE " + json.dumps({"backend_pid": pid, "images": images}), flush=True)
    return images, assignments


def assign(connect, slot, person):
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        try:
            cur.execute("UPDATE " + TABLE + " SET assigned_reviewer=%s,assignment_status='ASSIGNED',"
                        "authority_record='SYNTHETIC-DATABASE-CONSTRAINT-TEST',"
                        "authority_valid_until=now()+interval '1 day',recusal_attested=TRUE WHERE slot_id=%s",
                        (person, slot))
            assert cur.rowcount == 1
            conn.commit()
            return pid, "COMMIT"
        except psycopg2.Error as exc:
            conn.rollback()
            assert exc.pgcode is not None
            return pid, exc.pgcode


def overlap(connect, slots):
    key = int(uuid.uuid4().hex[:14], 16)
    with closing(connect()) as holder, closing(connect()) as observer:
        with holder.cursor() as cur:
            cur.execute("SELECT pg_backend_pid(),pg_advisory_xact_lock(%s)", (key,))
            holder_pid = cur.fetchone()[0]
        with observer.cursor() as cur:
            cur.execute(sql.SQL("CREATE FUNCTION public.zz_wo_unique_barrier() RETURNS trigger "
                                "LANGUAGE plpgsql AS $b$ BEGIN IF NEW.slot_id={} THEN "
                                "PERFORM pg_catalog.pg_advisory_xact_lock({}); END IF; RETURN NEW; END; $b$").format(
                                    sql.Literal(slots[0]), sql.Literal(key)))
            cur.execute("CREATE TRIGGER zz_wo_unique_barrier BEFORE UPDATE ON " + TABLE +
                        " FOR EACH ROW EXECUTE FUNCTION public.zz_wo_unique_barrier()")
            cur.execute("SELECT t.tgname,p.proname FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
                        "WHERE t.tgrelid=%s::regclass AND NOT t.tgisinternal ORDER BY t.tgname", (TABLE,))
            triggers = cur.fetchall()
            assert triggers[-1] == ("zz_wo_unique_barrier", "zz_wo_unique_barrier")
            assert any(fn == "btps_r1_wo_integrity_guard" for _, fn in triggers[:-1])
            observer.commit()
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                first = pool.submit(assign, connect, slots[0], " Reviewer@Example.test ")
                try:
                    deadline = time.monotonic() + 3
                    blocked = []
                    while time.monotonic() < deadline:
                        with observer.cursor() as cur:
                            cur.execute("SELECT pid,pg_blocking_pids(pid),wait_event_type FROM pg_stat_activity "
                                        "WHERE %s=ANY(pg_blocking_pids(pid))", (holder_pid,))
                            blocked = cur.fetchall()
                        observer.rollback()
                        if blocked:
                            break
                        time.sleep(0.01)
                    assert len(blocked) == 1 and blocked[0][0] != holder_pid and blocked[0][2] == "Lock"
                    second = assign(connect, slots[1], "reviewer@example.test")
                    assert second[0] != blocked[0][0] and second[1] == "COMMIT"
                finally:
                    holder.rollback()
                result = first.result(timeout=5)
            proof = {"holder_pid": holder_pid, "first": result, "second": second, "blocked": blocked}
            print("UNIQUE_OVERLAP " + json.dumps(proof), flush=True)
            return result, second
        finally:
            holder.rollback()
            with observer.cursor() as cur:
                cur.execute("DROP TRIGGER zz_wo_unique_barrier ON " + TABLE)
                cur.execute("DROP FUNCTION public.zz_wo_unique_barrier()")
                observer.commit()


def apply_up(dsn, tmp_path):
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / UP.name).write_bytes(UP.read_bytes())
    return run_migrations(dsn, tmp_path, strict=True)


def apply_down(connect):
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute(DOWN.read_text())
        conn.commit()


@pytest.mark.parametrize("shape", ["same-asset", "different-asset", "different-version"])
def test_direct_sql_overlap_has_one_reviewer_per_asset_version(database, shape):
    connect, _ = database
    slots = make_orders(connect, shape)
    before, _ = snapshot(connect)
    first, second = overlap(connect, slots)
    after, assignments = snapshot(connect)
    expected = 1 if shape == "same-asset" else 2
    assert sum(person is not None for _, person in assignments) == expected
    assert first[1] == ("23505" if shape == "same-asset" else "COMMIT")
    assert second[1] == "COMMIT"
    assert after[TABLE]["rows"] == before[TABLE]["rows"] == 2
    assert after["public.sunday_school_ai_formation_audit"] == before["public.sunday_school_ai_formation_audit"]


def test_canonical_identity_author_null_and_literal_erasure_rules_are_preserved(database):
    connect, _ = database
    slots = make_orders(connect)
    before, _ = snapshot(connect)
    assert assign(connect, slots[0], " AUTHOR@EXAMPLE.TEST ")[1] == "23514"
    assert snapshot(connect)[0] == before
    assert assign(connect, slots[0], " Reviewer@Example.test ")[1] == "COMMIT"
    assigned = snapshot(connect)[0]
    assert assign(connect, slots[1], "reviewer@example.test")[1] == "23514"
    assert snapshot(connect)[0] == assigned
    with closing(connect()) as conn, conn.cursor() as cur:
        for slot in slots:
            cur.execute("UPDATE " + TABLE + " SET assigned_reviewer='[erased]',"
                        "assignment_status='REVOKED_REOPENED' WHERE slot_id=%s", (slot,))
        conn.commit()
        cur.execute("UPDATE " + TABLE + " SET assigned_reviewer='[ERASED]' WHERE slot_id=%s", (slots[0],))
        conn.commit()
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute("UPDATE " + TABLE + " SET assigned_reviewer=' [Erased] ' WHERE slot_id=%s", (slots[1],))
        conn.rollback()
        cur.execute("UPDATE " + TABLE + " SET assigned_reviewer=NULL,assignment_status='PENDING_UNASSIGNED'")
        conn.commit()
        cur.execute("SELECT count(*) FROM " + TABLE + " WHERE assigned_reviewer IS NULL")
        assert cur.fetchone()[0] == 2
    snapshot(connect)


def test_canonical_runner_and_owned_rollback_replay_up_down_up(database, tmp_path):
    connect, dsn = database
    slots = make_orders(connect)
    assert assign(connect, slots[0], "reviewer@example.test")[1] == "COMMIT"
    before, _ = snapshot(connect)
    assert UP in _migration_files(MIGRATIONS_DIR) and DOWN not in _migration_files(MIGRATIONS_DIR)
    assert apply_up(dsn, tmp_path) == []
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_get_indexdef(%s::regclass)", (INDEX,))
        definition = cur.fetchone()[0]
        cur.execute("SELECT pg_get_functiondef('public.btps_r1_wo_integrity_guard()'::regprocedure)")
        guard = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace AND relrowsecurity")
        rls = cur.fetchone()[0]
        assert rls > 0
    apply_down(connect)
    apply_down(connect)
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s),count(*) FROM schema_migrations WHERE version='0253'", (INDEX,))
        assert cur.fetchone() == (None, 0)
    assert snapshot(connect)[0] == before
    assert [r.version for r in apply_up(dsn, tmp_path)] == ["0253"]
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_get_indexdef(%s::regclass)", (INDEX,))
        assert cur.fetchone()[0] == definition
        cur.execute("SELECT pg_get_functiondef('public.btps_r1_wo_integrity_guard()'::regprocedure)")
        assert cur.fetchone()[0] == guard
        cur.execute("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace AND relrowsecurity")
        assert cur.fetchone()[0] == rls
    assert snapshot(connect)[0] == before


def test_legacy_concurrent_duplicates_block_migration_atomically(database, tmp_path):
    connect, dsn = database
    apply_down(connect)
    slots = make_orders(connect)
    assert [result[1] for result in overlap(connect, slots)] == ["COMMIT", "COMMIT"]
    before, assignments = snapshot(connect)
    assert len(assignments) == 2 and all(person is not None for _, person in assignments)
    with pytest.raises(psycopg2.errors.UniqueViolation):
        apply_up(dsn, tmp_path)
    assert snapshot(connect)[0] == before
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass(%s),count(*) FROM schema_migrations WHERE version='0253'", (INDEX,))
        assert cur.fetchone() == (None, 0)


@pytest.mark.parametrize("shape", ["nonunique", "wrong-expression"])
def test_same_name_incompatible_index_is_not_silently_accepted_or_dropped(database, tmp_path, shape):
    connect, dsn = database
    apply_down(connect)
    make_orders(connect)
    before = snapshot(connect)[0]
    with closing(connect()) as conn, conn.cursor() as cur:
        prefix = "CREATE INDEX" if shape == "nonunique" else "CREATE UNIQUE INDEX"
        cur.execute(prefix + " uq_btps_wo_asset_version_reviewer ON " + TABLE + " (slot_id)")
        conn.commit()
        cur.execute("SELECT pg_get_indexdef(%s::regclass)", (INDEX,))
        definition = cur.fetchone()[0]
    with pytest.raises(psycopg2.errors.ObjectNotInPrerequisiteState):
        apply_up(dsn, tmp_path)
    with pytest.raises(psycopg2.errors.ObjectNotInPrerequisiteState):
        apply_down(connect)
    with closing(connect()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_get_indexdef(%s::regclass)", (INDEX,))
        assert cur.fetchone()[0] == definition
        cur.execute("SELECT count(*) FROM schema_migrations WHERE version='0253'")
        assert cur.fetchone()[0] == 0
    assert snapshot(connect)[0] == before
