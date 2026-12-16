"""Original eleven API cases on exact public0253 plus one native GUC rollback case.

Imported tests keep their original bytecode, fixtures' behavioral assertions and
source files. Only the independently authored host binds a fresh public schema.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_qualification_and_blind_eval_api import (
    test_sync_and_precheck_populates_5_slots_with_advisory_flags_and_zero_human_approvals,
    test_sync_rejects_payload_hash_tampering_with_409,
    test_work_order_assignment_enforces_expiry_role_author_and_five_role_distinctness,
    test_bind_review_requires_sequenced_live_verified_review_and_keeps_btps_unpublishable,
    test_blind_eval_protocol_200_slot_lifecycle_blinding_veto_adjudication_and_nobypassrls,
    test_qualification_and_blind_eval_fail_closed_error_boundaries,
)
from test_work_order_reviewer_uniqueness_sql import snapshot as _sql_snapshot


def test_public_0253_restores_caller_gucs_and_rollback_preserves_index_ledger_and_rows(qualification_index):
    database = qualification_index['operator_db']
    root = Path(__file__).resolve().parents[2]
    up = root / 'migrations/0253_btps_r1_reviewer_uniqueness.sql'
    down = root / 'migrations/rollback/0253_btps_r1_reviewer_uniqueness.down.sql'
    before, _ = _sql_snapshot(database)
    settings = []
    with closing(database()) as conn, conn.cursor() as cur:
        try:
            cur.execute("SET LOCAL lock_timeout = '1500ms'")
            cur.execute("SELECT current_setting('search_path'),current_setting('lock_timeout'),pg_backend_pid()")
            original = cur.fetchone()
            assert original[0] == 'public' and original[1] != '5s' and original[2] > 0
            for name, source in [('up', up), ('down', down), ('down-noop', down)]:
                cur.execute(source.read_text())
                cur.execute("SELECT current_setting('search_path'),current_setting('lock_timeout'),pg_backend_pid()")
                observed = cur.fetchone()
                assert observed == original
                settings.append({'operation': name, 'search_path': observed[0],
                                 'lock_timeout': observed[1], 'backend_pid': observed[2]})
                if name.startswith('down'):
                    cur.execute("SELECT to_regclass('public.uq_btps_wo_asset_version_reviewer'),"
                                "count(*) FROM public.schema_migrations WHERE version='0253'")
                    assert cur.fetchone() == (None, 0)
        finally:
            conn.rollback()
    after, _ = _sql_snapshot(database)
    assert after == before
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid(),to_regclass('public.uq_btps_wo_asset_version_reviewer') IS NOT NULL")
        pid, present = cur.fetchone()
        assert pid > 0 and present
        cur.execute("SELECT checksum FROM public.schema_migrations WHERE version='0253'")
        assert cur.fetchone() == (hashlib.sha256(up.read_bytes()).hexdigest(),)
    print('PUBLIC_0253_GUC_ROLLBACK ' + json.dumps({'settings': settings, 'rollback_backend_pid': pid,
          'work_order_and_audit_images': after, 'scope': 'LOCAL_SYNTHETIC_ONLY'}), flush=True)
