"""Real bounded SQL statement counts and atomicity; private synthetic protocols only."""
from collections import Counter
from contextlib import closing
import hashlib
import json
import uuid

import pytest

from ai_formation.qualification_engine import build_stratified_holdout_slots
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service
from test_qualification_and_blind_eval_api import qual_api_service, _bound_runtime_pool, _topics_and_holdouts


@pytest.fixture(scope="module")
def creator(qual_api_service):
    response, account = register(qual_api_service["client"], "bearer")
    assert response.status_code == 200, response.text
    with closing(qual_api_service["operator_db"]()) as conn, conn.cursor() as cur:
        cur.execute("UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s", (account["email"],))
        assert cur.rowcount == 1
        conn.commit()
    qual_api_service["client"].cookies.clear()
    return {"Authorization": "Bearer " + response.json()["token"]}


def body():
    topics, holdouts = _topics_and_holdouts()
    return {"protocol_id": "synthetic-bulk-" + uuid.uuid4().hex, "sampling_seed": 1,
            "candidate_commit": "a" * 40, "model_config_ref": "synthetic-local-model",
            "topics": topics, "holdout_orders": holdouts}


def snapshot(database, protocol_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        cur.execute("SELECT * FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s", (protocol_id,))
        protocols = cur.fetchall()
        cur.execute("SELECT slot_id,topic_id,focus,stratum,sample_id,slot_status,independent_author,"
                    "sealed_oracle_sha256,input_sha256,output_sha256 FROM sunday_school_ai_formation_blind_slots "
                    "WHERE protocol_id=%s ORDER BY slot_id", (protocol_id,))
        slots = cur.fetchall()
        cur.execute("SELECT * FROM sunday_school_ai_formation_audit WHERE resource_type='blind_protocol' "
                    "AND resource_id=%s ORDER BY id", (protocol_id,))
        audit = cur.fetchall()
    raw = json.dumps((protocols, slots, audit), sort_keys=True, separators=(",", ":"), default=str).encode()
    assert pid > 0
    print("BLIND_BULK_POSTIMAGE " + json.dumps({"backend_pid": pid, "protocols": len(protocols), "slots": len(slots),
          "audit_rows": len(audit), "byte_count": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}), flush=True)
    return protocols, slots, audit


def insert_counter(svc):
    with closing(svc["runtime_db"]()) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user")
        role, superuser, bypass = cur.fetchone()
        assert superuser is False and bypass is False
    with closing(svc["operator_db"]()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid(),COALESCE(sum(calls),0),COALESCE(sum(rows),0) "
                    "FROM public.pg_stat_statements WHERE dbid=(SELECT oid FROM pg_database WHERE datname=current_database()) "
                    "AND userid=(SELECT oid FROM pg_roles WHERE rolname=%s) "
                    "AND query LIKE 'INSERT INTO sunday_school_ai_formation_blind_slots%%'", (role,))
        pid, calls, rows = cur.fetchone()
    assert pid > 0
    result = {"backend_pid": pid, "calls": int(calls), "rows": int(rows)}
    print("BLIND_BULK_COUNTER " + json.dumps(result), flush=True)
    return result


def create(svc, headers, payload):
    with _bound_runtime_pool(svc):
        return svc["client"].post(BASE + "/qualification/blind-eval/protocols", headers=headers, json=payload)


def test_real_protocol_persists_exact_200_slots_in_one_server_statement(qual_api_service, creator, monkeypatch):
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    payload = body()
    before = insert_counter(qual_api_service)
    response = create(qual_api_service, creator, payload)
    assert response.status_code == 201, response.text
    after = insert_counter(qual_api_service)
    protocols, slots, audit = snapshot(qual_api_service["operator_db"], payload["protocol_id"])
    assert len(protocols) == len(audit) == 1 and len(slots) == 200
    # Persistence must match the existing source-pinned generator; this does not re-test its sampling algorithm.
    generated = build_stratified_holdout_slots(payload["topics"], payload["holdout_orders"], sampling_seed=1)
    assert slots == [(s["slot_id"], s["topic_id"], s["focus"], s["stratum"], s["sample_id"], "NOT_AUTHORED",
                      None, None, None, None) for s in generated]
    assert Counter(r[3] for r in slots) == {"scripture_exegesis": 50, "life_application": 50, "pastoral_misuse": 30,
                                          "child_youth": 20, "controversy_uncertainty": 20, "grace_responsibility": 30}
    assert after["rows"] - before["rows"] == 200
    assert after["calls"] - before["calls"] == 1
    assert response.json()["completedSlots"] == 0


def test_duplicate_protocol_rejection_preserves_all_existing_rows_and_audit(qual_api_service, creator, monkeypatch):
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    payload = body()
    first = create(qual_api_service, creator, payload)
    assert first.status_code == 201, first.text
    before = snapshot(qual_api_service["operator_db"], payload["protocol_id"])
    counter = insert_counter(qual_api_service)
    duplicate = create(qual_api_service, creator, payload)
    after = snapshot(qual_api_service["operator_db"], payload["protocol_id"])
    after_counter = insert_counter(qual_api_service)
    assert duplicate.status_code == 409, duplicate.text
    assert before == after
    assert after_counter["calls"] == counter["calls"]
    assert after_counter["rows"] == counter["rows"]


def test_private_row_constraint_rejects_entire_protocol_transaction(qual_api_service, creator, monkeypatch):
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    payload = body()
    database = qual_api_service["operator_db"]
    before = snapshot(database, payload["protocol_id"])
    assert before == ([], [], [])
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("ALTER TABLE sunday_school_ai_formation_blind_slots ADD CONSTRAINT btps_bulk_test_reject_topic "
                    "CHECK (topic_id <> 'TOP-050') NOT VALID")
        conn.commit()
    try:
        rejected = create(qual_api_service, creator, payload)
        after = snapshot(database, payload["protocol_id"])
        assert rejected.status_code == 409, rejected.text
        assert before == after == ([], [], [])
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("ALTER TABLE sunday_school_ai_formation_blind_slots DROP CONSTRAINT btps_bulk_test_reject_topic")
            conn.commit()
