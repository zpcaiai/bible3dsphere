"""Real report HTTP on private SQL synthetic panels; not genuine human rating acceptance."""
from contextlib import closing
import hashlib
import json
import uuid

from psycopg2.extras import Json, execute_values
import pytest

from ai_formation.qualification_engine import E01_E10_WEIGHTS
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service
from test_qualification_and_blind_eval_api import (
    actors, qual_api_service, _bound_runtime_pool, _configure_env, _topics_and_holdouts,
)


def snapshot(database, protocol_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        rows = []
        for query in (
            "SELECT * FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s",
            "SELECT * FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s ORDER BY slot_id",
            "SELECT * FROM sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s ORDER BY rating_id",
            "SELECT * FROM sunday_school_ai_formation_blind_adjudications WHERE protocol_id=%s ORDER BY slot_id",
        ):
            cur.execute(query, (protocol_id,))
            rows.append(cur.fetchall())
        cur.execute("SELECT count(*) FROM sunday_school_ai_formation_audit")
        rows.append(cur.fetchone())
    assert pid > 0 and len(rows[1]) == 200 and len(rows[2]) == 400 and not rows[3]
    raw = json.dumps(rows, sort_keys=True, separators=(",", ":"), default=str).encode()
    print("BLIND_COHEN_POSTIMAGE " + json.dumps({"backend_pid": pid, "byte_count": len(raw),
          "sha256": hashlib.sha256(raw).hexdigest(), "slots": 200, "ratings": 400}), flush=True)
    return rows


@pytest.mark.parametrize("panel", ["fixed", "reverse", "shared", "disjoint"])
def test_real_200_slot_report_cannot_treat_different_panels_as_one_cohen_pair(
    qual_api_service, actors, isolated_rate_limits, monkeypatch, panel,
):
    _configure_env(monkeypatch, actors)
    client, database = qual_api_service["client"], qual_api_service["operator_db"]
    protocol_id = "synthetic-cohen-" + uuid.uuid4().hex
    topics, holdouts = _topics_and_holdouts()
    with _bound_runtime_pool(qual_api_service):
        created = client.post(BASE + "/qualification/blind-eval/protocols", headers=actors["protocol_creator"][1],
                              json={"protocol_id": protocol_id, "sampling_seed": 1, "candidate_commit": "a" * 40,
                                    "model_config_ref": "synthetic-local-model", "topics": topics, "holdout_orders": holdouts})
        assert created.status_code == 201, created.text
        locked = client.post(f"{BASE}/qualification/blind-eval/protocols/{protocol_id}/lock",
                             headers=actors["committee_chair"][1],
                             json={"active_threshold_profile": "strict_r1_candidate", "reason_code": "SYNTHETIC_TEST"})
        assert locked.status_code == 200, locked.text
        # Operator-owned fixtures exercise the real guards without disabling any trigger.
        # These rows do not claim that a person authored, rated or approved the source corpus.
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("UPDATE sunday_school_ai_formation_blind_slots SET slot_status='AUTHORED_SEALED',"
                        "independent_author=%s,sealed_oracle_sha256=%s,input_sha256=%s,output_sha256=%s,"
                        "blinded_prompt_summary=%s,blinded_candidate_response=%s WHERE protocol_id=%s",
                        (actors["blind_author"][0], "1" * 64, "2" * 64, "3" * 64,
                         "Synthetic panel fixture, not independently authored", "Synthetic response", protocol_id))
            assert cur.rowcount == 200
            cur.execute("SELECT slot_id FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s ORDER BY slot_id",
                        (protocol_id,))
            slot_ids = [r[0] for r in cur.fetchall()]
            payload = []
            for index, slot in enumerate(slot_ids):
                pair = [actors["blind_rater_1"][0], actors["blind_rater_2"][0]]
                if index == 199 and panel in {"shared", "disjoint"}:
                    pair[1] = actors["theology_reviewer"][0]
                    if panel == "disjoint":
                        pair[0] = actors["pastoral_reviewer"][0]
                score, verdict = (95.0, "PASS") if index < 190 else (65.0, "FAIL")
                for identity in pair:
                    payload.append((protocol_id, slot, identity, "SYNTHETIC-OPERATOR-FIXTURE",
                                    Json({k: score for k in E01_E10_WEIGHTS}), score, verdict,
                                    True, True, True, True, "Synthetic SQL fixture, not genuine human review"))
            if panel == "reverse":
                payload.reverse()
            execute_values(cur, "INSERT INTO sunday_school_ai_formation_blind_ratings "
                           "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                           "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                           "evidence_traceable,rating_evidence) VALUES %s", payload)
            cur.execute("UPDATE sunday_school_ai_formation_blind_slots SET slot_status='BLIND_RATED' WHERE protocol_id=%s",
                        (protocol_id,))
            assert cur.rowcount == 200
            conn.commit()
        before = snapshot(database, protocol_id)
        with closing(qual_api_service["runtime_db"]()) as conn, conn.cursor() as cur:
            cur.execute("SELECT rolsuper,rolbypassrls,pg_backend_pid() FROM pg_roles WHERE rolname=current_user")
            superuser, bypass, pid = cur.fetchone()
            assert superuser is False and bypass is False and pid > 0
        response = client.get(f"{BASE}/qualification/blind-eval/protocols/{protocol_id}/report",
                              headers=actors["committee_chair"][1])
        after = snapshot(database, protocol_id)
        assert response.status_code == 200, response.text
        result = response.json()["report"]
        assert result["total_slots"] == result["rated_slots"] == 200
        assert result["total_ratings"] == 400
        assert result["passed_slots"] == 190
        assert result["metrics"]["cohen_kappa_dual_rater"]["kappa"] == 1.0
        if panel in {"shared", "disjoint"}:
            assert result["gate_verdict"] == "BLOCKED"
            assert "COHEN_RATER_COHORT_MISMATCH:2" in result["blockers"]
        else:
            assert result["gate_verdict"] == "READY_FOR_INDEPENDENT_RELEASE_REVIEW"
            assert result["blockers"] == []
        assert result["automated_release_approval"] is False
        assert after == before
    # All synthetic immutable rows remain until the supervisor destroys this owned private cluster.
