"""Private-PG/HTTP redaction lifecycle on synthetic data; no genuine human ratings."""
from contextlib import closing
import hashlib
import json
import uuid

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
        cur.execute("SELECT * FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s", (protocol_id,))
        protocol = cur.fetchall()
        cur.execute("SELECT * FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s ORDER BY slot_id", (protocol_id,))
        slots = cur.fetchall()
        cur.execute("SELECT * FROM sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s ORDER BY rating_id", (protocol_id,))
        ratings = cur.fetchall()
        cur.execute("SELECT count(*) FROM sunday_school_ai_formation_audit")
        audits = cur.fetchone()[0]
    assert pid > 0 and len(slots) == 200 and len(ratings) == 2
    value = (protocol, slots, ratings, audits)
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    print("BLIND_RATER_POSTIMAGE " + json.dumps({"backend_pid": pid, "sha256": hashlib.sha256(raw).hexdigest(),
          "slots": len(slots), "ratings": len(ratings), "audit_rows": audits}), flush=True)
    return value


@pytest.mark.parametrize("erased", [0, 1, 2], ids=["named", "one-erased", "two-erased"])
def test_real_report_retains_redacted_ratings_but_blocks_unverifiable_independence(
    qual_api_service, actors, isolated_rate_limits, monkeypatch, erased,
):
    _configure_env(monkeypatch, actors)
    client, database = qual_api_service["client"], qual_api_service["operator_db"]
    protocol_id = "synthetic-rater-" + uuid.uuid4().hex
    topics, holdouts = _topics_and_holdouts()
    slot = "HOLD-TOP-001-1"
    with _bound_runtime_pool(qual_api_service):
        created = client.post(BASE + "/qualification/blind-eval/protocols", headers=actors["protocol_creator"][1],
                              json={"protocol_id": protocol_id, "sampling_seed": 1, "candidate_commit": "a" * 40,
                                    "model_config_ref": "synthetic-local-model", "topics": topics, "holdout_orders": holdouts})
        assert created.status_code == 201, created.text
        locked = client.post(f"{BASE}/qualification/blind-eval/protocols/{protocol_id}/lock",
                             headers=actors["committee_chair"][1],
                             json={"active_threshold_profile": "strict_r1_candidate", "reason_code": "SYNTHETIC_TEST"})
        assert locked.status_code == 200, locked.text
        sealed = client.post(f"{BASE}/qualification/blind-eval/protocols/{protocol_id}/slots/{slot}/seal",
                             headers=actors["blind_author"][1],
                             json={"sealed_oracle_sha256": "1" * 64, "input_sha256": "2" * 64, "output_sha256": "3" * 64,
                                   "blinded_prompt_summary": "Synthetic independent-rating gate fixture",
                                   "blinded_candidate_response": "Synthetic response, not source acceptance"})
        assert sealed.status_code == 200, sealed.text
        for key in ("blind_rater_1", "blind_rater_2"):
            rated = client.post(f"{BASE}/qualification/blind-eval/protocols/{protocol_id}/slots/{slot}/ratings",
                                headers=actors[key][1],
                                json={"authority_record": "SYNTHETIC-OPERATOR-TEST",
                                      "dimension_scores": {k: 95.0 for k in E01_E10_WEIGHTS}, "categorical_verdict": "PASS",
                                      "citation_accurate": True, "authority_layer_accurate": True,
                                      "application_qualified": True, "evidence_traceable": True,
                                      "rating_evidence": "Synthetic authorization-path fixture, not actual human review"})
            assert rated.status_code == 201, rated.text
        # Use the existing legal identity-redaction UPDATE path; no trigger, role, or original rating is disabled/deleted.
        if erased:
            with closing(database()) as conn, conn.cursor() as cur:
                keys = ["blind_rater_1", "blind_rater_2"][:erased]
                cur.execute("UPDATE sunday_school_ai_formation_blind_ratings SET evaluator_identity='[erased]' "
                            "WHERE protocol_id=%s AND evaluator_identity=ANY(%s)",
                            (protocol_id, [actors[key][0] for key in keys]))
                assert cur.rowcount == erased
                conn.commit()
        before = snapshot(database, protocol_id)
        response = client.get(f"{BASE}/qualification/blind-eval/protocols/{protocol_id}/report",
                              headers=actors["committee_chair"][1])
        after = snapshot(database, protocol_id)
        assert response.status_code == 200, response.text
        result = response.json()["report"]
        assert result["total_ratings"] == 2
        assert result["gate_verdict"] == "BLOCKED"  # Remaining 199 slots are intentionally unrated.
        if erased:
            assert f"UNVERIFIABLE_EVALUATOR_IDENTITIES:{erased}" in result["blockers"]
        else:
            assert not any(code.startswith("UNVERIFIABLE_EVALUATOR_IDENTITIES:") for code in result["blockers"])
        assert result["automated_release_approval"] is False
        assert after == before
    # Immutable local rows are retained until the owning temporary cluster is destroyed by the supervisor.
