"""Rehearse the AI-formation forward/rollback chain on a local test database.

All DDL and seed changes run inside one PostgreSQL transaction which is always
rolled back. The command refuses non-local database hosts so it cannot be used
as a production rollback mechanism.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import parse_dsn


BACKEND = Path(__file__).resolve().parents[1]
if __package__ in {None, ""}:
    sys.path.insert(0, str(BACKEND))

from core.migrations import (
    MIGRATION_LOCK_KEY,
    MIGRATIONS_DIR as MIGRATIONS,
    MigrationRecord,
    _record_for,
    ensure_migration_table,
)

FORWARD = (
    MIGRATIONS / "0238_sunday_school_ai_formation_batches_01_12.sql",
    MIGRATIONS / "0239_ai_formation_production_workflows.sql",
    MIGRATIONS / "0240_ai_formation_reviewed_asset_catalog.sql",
    MIGRATIONS / "0241_ai_formation_five_role_content_review.sql",
    MIGRATIONS / "0251_btps_r1_review_order.sql",
    MIGRATIONS / "0252_btps_r1_human_qualification_and_blind_eval.sql",
    MIGRATIONS / "0253_btps_r1_reviewer_uniqueness.sql",
    MIGRATIONS / "0254_btps_r1_reviewer_epoch.sql",
)
VERSIONS = tuple(path.stem.partition("_")[0] for path in FORWARD)
ROLLBACK = tuple(MIGRATIONS / "rollback" / f"{path.stem}.down.sql" for path in reversed(FORWARD))
EPOCH_OBJECTS = {
    "btps_r1_rotate_user_epoch", "btps_r1_alias_epoch", "btps_r1_role_epoch",
    "btps_r1_deletion_epoch", "btps_r1_review_stamp_epoch", "btps_r1_user_epoch",
    "btps_r1_invalidate_reviewer", "btps_r1_stamp_review_epoch", "btps_reviewer_epoch",
    "reviewer_epoch", "reviewer_policy_revision",
}
EXPECTED_TABLES = (
    "sunday_school_ai_formation_records",
    "sunday_school_ai_formation_content",
    "sunday_school_ai_formation_content_reviews",
    "sunday_school_ai_formation_audit",
    "sunday_school_ai_formation_release_evidence",
    "sunday_school_ai_formation_release_decisions",
    "sunday_school_ai_formation_review_work_orders",
    "sunday_school_ai_formation_blind_protocols",
    "sunday_school_ai_formation_blind_slots",
    "sunday_school_ai_formation_blind_ratings",
    "sunday_school_ai_formation_blind_adjudications",
)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _database_url(value: str | None) -> str:
    url = value or os.environ.get("AI_FORMATION_MIGRATION_DATABASE_URL", "")
    if not url:
        raise ValueError(
            "set AI_FORMATION_MIGRATION_DATABASE_URL to an isolated local PostgreSQL database"
        )
    parsed = urlparse(url)
    if parsed.scheme not in {"postgres", "postgresql"} or parsed.hostname not in LOCAL_HOSTS:
        raise ValueError("migration rehearsal refuses non-local PostgreSQL hosts")
    effective = parse_dsn(url)
    if (effective.get("host") != parsed.hostname or {"hostaddr", "service"} & effective.keys()
            or os.getenv("PGHOSTADDR") or os.getenv("PGSERVICE")):
        raise ValueError("migration rehearsal refuses non-local PostgreSQL routing overrides")
    return url


def _module_rows(cursor) -> list[MigrationRecord]:
    cursor.execute(
        "SELECT version, name, checksum FROM public.schema_migrations "
        "WHERE version = ANY(%s) OR version > %s ORDER BY version FOR UPDATE",
        (list(VERSIONS), VERSIONS[-1]),
    )
    return [MigrationRecord(*row) for row in cursor.fetchall()]


def _review_objects(cursor) -> set[str]:
    cursor.execute("""
        SELECT t.tgname FROM pg_catalog.pg_trigger t
          JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
          JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
         WHERE c.relnamespace = 'public'::regnamespace AND NOT t.tgisinternal
           AND p.pronamespace = c.relnamespace AND t.tgenabled IN ('O','A')
           AND (c.relname, t.tgname, p.proname) IN (
               ('users','btps_r1_rotate_user_epoch','btps_r1_user_epoch'),
               ('users','btps_r1_alias_epoch','btps_r1_invalidate_reviewer'),
               ('user_roles','btps_r1_role_epoch','btps_r1_invalidate_reviewer'),
               ('account_deletion_requests','btps_r1_deletion_epoch','btps_r1_invalidate_reviewer'),
               ('sunday_school_ai_formation_content_reviews','btps_r1_review_stamp_epoch',
                'btps_r1_stamp_review_epoch'))
        UNION ALL
        SELECT p.proname FROM pg_catalog.pg_proc p
         WHERE p.pronamespace = 'public'::regnamespace AND p.pronargs = 0
           AND p.prorettype = 'trigger'::regtype
           AND p.proname IN ('btps_r1_user_epoch','btps_r1_invalidate_reviewer','btps_r1_stamp_review_epoch')
        UNION ALL
        SELECT a.attname FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
         WHERE c.relnamespace = 'public'::regnamespace AND NOT a.attisdropped
           AND a.atttypid = 'uuid'::regtype AND NOT a.attnotnull AND NOT a.atthasdef
           AND (c.relname, a.attname) IN (
               ('users','btps_reviewer_epoch'),
               ('sunday_school_ai_formation_content_reviews','reviewer_epoch'),
               ('sunday_school_ai_formation_content_reviews','reviewer_policy_revision'))
    """)
    return {row[0] for row in cursor.fetchall()}


def _assert_authority(cursor, versions) -> tuple[set[str], bool]:
    objects = _review_objects(cursor)
    index = _table_exists(cursor, "uq_btps_wo_asset_version_reviewer")
    if objects != (EPOCH_OBJECTS if "0254" in versions else set()) or index != ("0253" in versions):
        raise RuntimeError("review authority objects do not match the migration ledger")
    return objects, index


def _lock_installation(cursor, *, require_full: bool) -> list[MigrationRecord]:
    cursor.execute("SET LOCAL lock_timeout = '10s'")
    cursor.execute("SET LOCAL statement_timeout = '120s'")
    cursor.execute("SET LOCAL search_path = public, pg_temp")
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_KEY,))
    ensure_migration_table(cursor.connection)
    cursor.execute("LOCK TABLE public.schema_migrations IN SHARE ROW EXCLUSIVE MODE")
    installed = _module_rows(cursor)
    records = [_record_for(path) for path in FORWARD]
    if installed != (records if require_full else records[:len(installed)]):
        raise RuntimeError("unexpected migration ledger sequence, name or checksum")
    versions = {row.version for row in installed}
    expected = EXPECTED_TABLES[:6] if installed else ()
    if "0252" in versions:
        expected = EXPECTED_TABLES
    present = tuple(name for name in EXPECTED_TABLES if _table_exists(cursor, name))
    if present != expected:
        raise RuntimeError("untracked or missing migration tables")
    _assert_authority(cursor, versions)
    return installed


def _apply_module(cursor) -> None:
    for path in FORWARD:
        record = _record_for(path)
        statement = path.read_text(encoding="utf-8")
        if hashlib.sha256(statement.encode("utf-8")).hexdigest() != record.checksum:
            raise RuntimeError(f"migration changed while reading {path.name}")
        cursor.execute(statement)
        cursor.execute(
            "INSERT INTO public.schema_migrations(version, name, checksum) VALUES (%s, %s, %s)",
            (record.version, record.name, record.checksum),
        )
    _assert_forward_state(cursor)


def _guard_seed_only(cursor) -> None:
    # 0254 and 0252 enforce the native review and blind/work-order guards.
    # Before the older destructive scripts run, also protect unrelated activity.
    for table in EXPECTED_TABLES[:6]:
        name = sql.Identifier("public", table)
        cursor.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(name))
        if table == "sunday_school_ai_formation_content":
            cursor.execute("""
                SELECT 1 FROM public.sunday_school_ai_formation_content
                WHERE created_by <> 'skills-bag-01-12' OR published_at IS NOT NULL
                   OR retired_at IS NOT NULL OR review_status NOT IN ('draft','theology_review','pastoral_review')
                LIMIT 1
            """)
        else:
            cursor.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(name))
        if cursor.fetchone():
            raise RuntimeError(f"refusing rollback of non-seed data in {table}")


def rollback_module(cursor, *, require_full: bool) -> dict[str, bool]:
    installed = _lock_installation(cursor, require_full=require_full)
    for record, path in zip(reversed(installed), ROLLBACK[len(FORWARD) - len(installed):], strict=True):
        matches = list(path.parent.glob(f"{record.version}_*.down.sql"))
        if matches != [path]:
            raise RuntimeError(f"expected one canonical rollback migration for {record.version}")
        if record.version == "0251" or (record == installed[-1] and record.version < "0251"):
            _guard_seed_only(cursor)
        cursor.execute(path.read_text(encoding="utf-8"))
        if record.version == "0240":
            cursor.execute("SELECT 1 FROM public.sunday_school_ai_formation_content LIMIT 1")
            if cursor.fetchone():
                raise RuntimeError("content outside the 0240 seed manifest would be lost")
        # 0253 and 0254 check and remove their own exact ledger rows.
        if record.version < "0253":
            cursor.execute(
                "DELETE FROM public.schema_migrations WHERE version=%s AND name=%s AND checksum=%s",
                (record.version, record.name, record.checksum),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"migration changed during rollback of {record.version}")
    return _assert_rollback_state(cursor)


def _table_exists(cursor, name: str) -> bool:
    cursor.execute("SELECT to_regclass(%s)", (f"public.{name}",))
    return cursor.fetchone()[0] is not None


def _assert_forward_state(cursor) -> None:
    if _module_rows(cursor) != [_record_for(path) for path in FORWARD]:
        raise RuntimeError("forward migration ledger differs from source")
    _assert_authority(cursor, VERSIONS)
    missing = [name for name in EXPECTED_TABLES if not _table_exists(cursor, name)]
    if missing:
        raise RuntimeError(f"forward migration missing tables: {', '.join(missing)}")
    cursor.execute(
        "SELECT COUNT(*), COUNT(*) FILTER "
        "(WHERE review_status IN ('draft','theology_review','pastoral_review')), "
        "COUNT(*) FILTER (WHERE published_at IS NOT NULL) "
        "FROM sunday_school_ai_formation_content WHERE created_by='skills-bag-01-12'"
    )
    total, review_gated, published = cursor.fetchone()
    if (total, review_gated, published) != (67, 67, 0):
        raise RuntimeError(
            "review-only seed invariant failed: "
            f"total={total}, review_gated={review_gated}, published={published}"
        )
    cursor.execute(
        "SELECT COUNT(*) FROM sunday_school_ai_formation_content "
        "WHERE required_reviews_json @> "
        "'[\"theology_reviewer\",\"pastoral_reviewer\",\"child_safety_reviewer\","
        "\"rights_reviewer\",\"content_reviewer\"]'::jsonb"
    )
    if cursor.fetchone()[0] != 67:
        raise RuntimeError("five-role human review policy is not applied to all 67 content versions")


def _assert_rollback_state(cursor) -> dict[str, bool]:
    remaining = [name for name in EXPECTED_TABLES if _table_exists(cursor, name)]
    if remaining or _module_rows(cursor):
        raise RuntimeError(f"rollback left migration tables or ledger rows: {remaining}")
    authority, unique_index = _assert_authority(cursor, ())
    return {
        "recordsTableRemoved": EXPECTED_TABLES[0] not in remaining,
        "contentTableRemoved": EXPECTED_TABLES[1] not in remaining,
        "workOrdersTableRemoved": EXPECTED_TABLES[6] not in remaining,
        "reviewAuthorityRemoved": not authority and not unique_index,
    }


def rehearse(database_url: str) -> dict[str, object]:
    connection = psycopg2.connect(database_url)
    try:
        with connection.cursor() as cursor:
            rollback_module(cursor, require_full=False)
            _apply_module(cursor)
            rollback_module(cursor, require_full=True)
            _apply_module(cursor)
    finally:
        try:
            connection.rollback()
        finally:
            connection.close()

    return {
        "status": "passed",
        "forwardMigrations": [path.name for path in FORWARD],
        "rollbackMigrations": [path.name for path in ROLLBACK],
        "seedAssets": 67,
        "transactionPersisted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database-url",
        help="isolated local PostgreSQL URL; prefer AI_FORMATION_MIGRATION_DATABASE_URL",
    )
    parser.add_argument(
        "--allow-local-test-database",
        action="store_true",
        help="required acknowledgement that the target is a disposable local test database",
    )
    args = parser.parse_args()
    if not args.allow_local_test_database:
        parser.error("--allow-local-test-database is required")
    try:
        result = rehearse(_database_url(args.database_url))
    except (ValueError, RuntimeError, psycopg2.Error) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
