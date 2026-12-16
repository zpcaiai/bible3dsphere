"""Owned work-order concurrency fixtures; no genuine review or approval is created."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
import hashlib
import json
import time
import uuid

import httpx
from psycopg2 import sql
from psycopg2.extras import Json
import pytest

from ai_formation.qualification_engine import FIVE_CORE_ROLES
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service
from test_qualification_and_blind_eval_api import (
    actors, qual_api_service, _bound_runtime_pool, _configure_env, _sample_case_payload, _sha,
)


def make_orders(database, actors, shape):
    first_asset = "CASE-ASSIGN-" + uuid.uuid4().hex[:10].upper()
    second_asset = first_asset if shape != "different-asset" else first_asset + "-OTHER"
    pairs = [(first_asset, "2", "theology_reviewer"),
             (second_asset, "3" if shape == "different-version" else "2", "pastoral_reviewer")]
    parents = set()
    slots = []
    with closing(database()) as conn, conn.cursor() as cur:
        for asset, version, role in pairs:
            cid = "btps-kae.cases." + asset.lower()
            payload = _sample_case_payload(asset)
            digest = _sha(payload)
            if (cid, version) not in parents:
                cur.execute("INSERT INTO sunday_school_ai_formation_content "
                            "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
                            "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
                            "VALUES(%s,'10','cases',%s,%s,'PASTORAL_WISDOM','theology_review',%s,"
                            "'[\"adult\"]'::jsonb,%s,'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,%s)",
                            (cid, version, digest, Json(list(FIVE_CORE_ROLES)), Json(payload), actors["author_account"][0]))
                parents.add((cid, version))
            slot = f"WO:cases:{asset}:v{version}:{role}"
            cur.execute("INSERT INTO sunday_school_ai_formation_review_work_orders "
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,is_case_subset) "
                        "VALUES(%s,'cases',%s,%s,%s,%s,%s,TRUE)", (slot, asset, cid, version, digest, role))
            slots.append(slot)
        conn.commit()
    return slots


def snapshot(database, slots):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        cur.execute("SELECT slot_id,asset_kind,asset_id,content_version,required_role,assignment_status,"
                    "assigned_reviewer,human_review_id,evidence_receipt_id FROM sunday_school_ai_formation_review_work_orders "
                    "WHERE slot_id=ANY(%s) ORDER BY slot_id", (slots,))
        rows = cur.fetchall()
        cur.execute("SELECT id,action,resource_id FROM sunday_school_ai_formation_audit "
                    "WHERE resource_type='work_order' AND resource_id=ANY(%s) ORDER BY id", (slots,))
        audits = cur.fetchall()
    assert pid > 0 and len(rows) == 2 and all(row[7] is None for row in rows)
    raw = json.dumps((rows, audits), sort_keys=True, separators=(",", ":"), default=str).encode()
    print("ASSIGNMENT_POSTIMAGE " + json.dumps({"backend_pid": pid, "byte_count": len(raw),
          "sha256": hashlib.sha256(raw).hexdigest(), "rows": len(rows),
          "assigned": sum(row[5] == "ASSIGNED" for row in rows), "audit_rows": len(audits), "human_reviews": 0}), flush=True)
    return rows, audits


def assign(client, slot, headers, person):
    return client.post(f"{BASE}/qualification/work-orders/{slot}/assign", headers=headers,
                       json={"reviewer_identity": person, "authority_record": "SYNTHETIC-OPERATOR-ASSIGNMENT",
                             "authority_valid_until": (datetime.now(UTC) + timedelta(days=1)).isoformat(),
                             "recusal_attested": True})


@pytest.mark.parametrize("shape", ["same-asset", "different-asset", "different-version"])
def test_actual_overlap_preserves_per_asset_version_role_distinctness(
    qual_api_service, actors, isolated_rate_limits, monkeypatch, shape,
):
    _configure_env(monkeypatch, actors)
    person = actors["content_reviewer"][0]
    monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", person)
    monkeypatch.setenv("AI_FORMATION_PASTORAL_REVIEWERS", person)
    database = qual_api_service["operator_db"]
    slots = make_orders(database, actors, shape)
    before = snapshot(database, slots)
    suffix = uuid.uuid4().hex[:10]
    trigger, function = "zz_assignment_barrier_" + suffix, "assignment_barrier_" + suffix
    key = int(suffix, 16)
    with closing(database()) as holder, closing(database()) as observer:
        with holder.cursor() as cur:
            cur.execute("SELECT pg_backend_pid(),pg_advisory_xact_lock(%s)", (key,))
            holder_pid = cur.fetchone()[0]
        with observer.cursor() as cur:
            cur.execute("SELECT current_schema()")
            schema = cur.fetchone()[0]
            cur.execute(sql.SQL("CREATE FUNCTION {}.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                                "BEGIN IF NEW.slot_id={} THEN PERFORM pg_catalog.pg_advisory_xact_lock({}); "
                                "END IF; RETURN NEW; END; $body$").format(
                                    sql.Identifier(schema), sql.Identifier(function), sql.Literal(slots[0]), sql.Literal(key)))
            # Runs after the unchanged btps_r1_wo_integrity_guard. It only pauses an owned synthetic UPDATE.
            cur.execute(sql.SQL("CREATE TRIGGER {} BEFORE UPDATE ON {}.sunday_school_ai_formation_review_work_orders "
                                "FOR EACH ROW EXECUTE FUNCTION {}.{}()").format(
                                    sql.Identifier(trigger), sql.Identifier(schema), sql.Identifier(schema), sql.Identifier(function)))
            observer.commit()
        base_url = str(qual_api_service["client"].base_url)
        assert httpx.URL(base_url).host == "127.0.0.1"
        try:
            with _bound_runtime_pool(qual_api_service), httpx.Client(base_url=base_url, timeout=5, trust_env=False) as first_client, \
                    httpx.Client(base_url=base_url, timeout=5, trust_env=False) as second_client, ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(assign, first_client, slots[0], actors["theology_reviewer"][1], person)
                try:
                    deadline = time.monotonic() + 2
                    blocked = []
                    while time.monotonic() < deadline:
                        with observer.cursor() as cur:
                            cur.execute("SELECT pid,pg_blocking_pids(pid),wait_event_type,wait_event FROM pg_stat_activity "
                                        "WHERE %s=ANY(pg_blocking_pids(pid)) AND backend_type='client backend'", (holder_pid,))
                            blocked = cur.fetchall()
                        observer.rollback()
                        if blocked:
                            break
                        time.sleep(0.01)
                    assert len(blocked) == 1 and blocked[0][0] != holder_pid and blocked[0][2] == "Lock"
                    print("ASSIGNMENT_OVERLAP " + json.dumps({"holder_pid": holder_pid, "first_request_pid": blocked[0][0],
                          "blocking_pids": blocked[0][1], "wait_type": blocked[0][2], "wait_event": blocked[0][3]}), flush=True)
                    second = assign(second_client, slots[1], actors["pastoral_reviewer"][1], person)
                finally:
                    holder.rollback()
                first = future.result(timeout=5)
            after = snapshot(database, slots)
            assert first.status_code == 200, first.text
            expected = 409 if shape == "same-asset" else 200
            assert second.status_code == expected, second.text
            if expected == 409:
                assert second.json()["detail"] == "Asset reviewer assignments are being changed"
            assigned = sum(row[5] == "ASSIGNED" for row in after[0])
            assert assigned == (1 if shape == "same-asset" else 2)
            assert len(after[1]) == assigned
            assert all(row[5] == "PENDING_UNASSIGNED" for row in before[0])
        finally:
            holder.rollback()
            with observer.cursor() as cur:
                cur.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON {}.sunday_school_ai_formation_review_work_orders").format(
                    sql.Identifier(trigger), sql.Identifier(schema)))
                cur.execute(sql.SQL("DROP FUNCTION IF EXISTS {}.{}()").format(sql.Identifier(schema), sql.Identifier(function)))
                observer.commit()


def test_assignment_audit_failure_rolls_back_and_transaction_lock_does_not_survive(
    qual_api_service, actors, isolated_rate_limits, monkeypatch,
):
    _configure_env(monkeypatch, actors)
    person = actors["content_reviewer"][0]
    monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", person)
    monkeypatch.setenv("AI_FORMATION_PASTORAL_REVIEWERS", person)
    database = qual_api_service["operator_db"]
    slots = make_orders(database, actors, "same-asset")
    before = snapshot(database, slots)
    constraint = "assignment_audit_reject_" + uuid.uuid4().hex[:8]
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("ALTER TABLE sunday_school_ai_formation_audit ADD CONSTRAINT {} "
                            "CHECK (resource_id <> {}) NOT VALID").format(sql.Identifier(constraint), sql.Literal(slots[0])))
        conn.commit()
    try:
        with _bound_runtime_pool(qual_api_service):
            rejected = assign(qual_api_service["client"], slots[0], actors["theology_reviewer"][1], person)
        after = snapshot(database, slots)
        assert rejected.status_code == 409, rejected.text
        assert after == before
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(sql.SQL("ALTER TABLE sunday_school_ai_formation_audit DROP CONSTRAINT {}").format(sql.Identifier(constraint)))
            conn.commit()
    with _bound_runtime_pool(qual_api_service):
        recovered = assign(qual_api_service["client"], slots[1], actors["pastoral_reviewer"][1], person)
    final = snapshot(database, slots)
    assert recovered.status_code == 200, recovered.text
    assert sum(row[5] == "ASSIGNED" for row in final[0]) == len(final[1]) == 1


@pytest.mark.parametrize("isolation", ["repeatable read", "serializable"])
def test_unsupported_assignment_isolation_fails_closed_without_mutation(
    qual_api_service, actors, isolated_rate_limits, monkeypatch, isolation,
):
    _configure_env(monkeypatch, actors)
    person = actors["content_reviewer"][0]
    monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", person)
    database = qual_api_service["operator_db"]
    slots = make_orders(database, actors, "same-asset")
    before = snapshot(database, slots)
    with closing(qual_api_service["runtime_db"]()) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_user")
        role = cur.fetchone()[0]
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("ALTER ROLE {} SET default_transaction_isolation TO {}").format(
            sql.Identifier(role), sql.Literal(isolation)))
        conn.commit()
    try:
        with closing(qual_api_service["runtime_db"]()) as conn, conn.cursor() as cur:
            cur.execute("SELECT current_setting('transaction_isolation'),pg_backend_pid()")
            observed, pid = cur.fetchone()
            assert observed == isolation and pid > 0
        with _bound_runtime_pool(qual_api_service):
            response = assign(qual_api_service["client"], slots[0], actors["theology_reviewer"][1], person)
        after = snapshot(database, slots)
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "Reviewer assignment requires READ COMMITTED isolation"
        assert after == before
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(sql.SQL("ALTER ROLE {} RESET default_transaction_isolation").format(sql.Identifier(role)))
            conn.commit()
