"""Real read-only HTTP/SQL reports on synthetic, unauthored private-PG cohorts."""
from contextlib import closing
import hashlib
import json
import uuid

from psycopg2.extras import Json
import pytest

from ai_formation.qualification_engine import BLIND_STRATA_QUOTAS, E01_E10_WEIGHTS, THRESHOLD_PROFILES
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service
from test_qualification_and_blind_eval_api import (
    actors, qual_api_service, _bound_runtime_pool, _configure_env,
)


def snapshot(database, protocol_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        cur.execute("SELECT * FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s", (protocol_id,))
        protocol = cur.fetchall()
        cur.execute("SELECT * FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s ORDER BY slot_id", (protocol_id,))
        slots = cur.fetchall()
        cur.execute("SELECT count(*) FROM sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s", (protocol_id,))
        ratings = cur.fetchone()[0]
        cur.execute("SELECT count(*) FROM sunday_school_ai_formation_blind_adjudications WHERE protocol_id=%s", (protocol_id,))
        adjudications = cur.fetchone()[0]
    value = (protocol, slots, ratings, adjudications)
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    assert pid > 0 and len(slots) == 200 and ratings == adjudications == 0
    print("BLIND_COHORT_POSTIMAGE " + json.dumps({"backend_pid": pid, "sha256": hashlib.sha256(raw).hexdigest(),
          "slots": len(slots), "ratings": ratings, "adjudications": adjudications}), flush=True)
    return value


@pytest.mark.parametrize("skewed", [False, True], ids=["canonical", "one-slot-shift"])
def test_real_report_checks_stratum_denominators_without_mutating_unrated_cohort(
    qual_api_service, actors, isolated_rate_limits, monkeypatch, skewed,
):
    _configure_env(monkeypatch, actors)
    client, database = qual_api_service["client"], qual_api_service["operator_db"]
    protocol_id = "synthetic-quota-" + uuid.uuid4().hex
    # Operator inserts disposable DRAFT data; no trigger is disabled or human rating fabricated.
    try:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO sunday_school_ai_formation_blind_protocols "
                        "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
                        "threshold_profiles_json,protocol_creator) VALUES(%s,1,%s,%s,%s,%s,%s)",
                        (protocol_id, "a" * 40, "synthetic-local-model", Json(E01_E10_WEIGHTS),
                         Json(THRESHOLD_PROFILES), actors["protocol_creator"][0]))
            strata = [name for name, count in BLIND_STRATA_QUOTAS.items() for _ in range(count)]
            if skewed:
                strata[0] = "life_application"
            for index, stratum in enumerate(strata):
                cur.execute("INSERT INTO sunday_school_ai_formation_blind_slots "
                            "(protocol_id,slot_id,topic_id,focus,stratum,sample_id) VALUES(%s,%s,%s,%s,%s,%s)",
                            (protocol_id, f"HOLD-SYNTHETIC_{index}-1", f"TOP-SYNTHETIC-{index}",
                             "NOVEL_TRANSFER", stratum, f"SYNTHETIC-{index}"))
            conn.commit()
        before = snapshot(database, protocol_id)
        with _bound_runtime_pool(qual_api_service):
            with closing(qual_api_service["runtime_db"]()) as conn, conn.cursor() as cur:
                cur.execute("SELECT rolsuper,rolbypassrls,pg_backend_pid() FROM pg_roles WHERE rolname=current_user")
                superuser, bypass, pid = cur.fetchone()
                assert superuser is False and bypass is False and pid > 0
            response = client.get(f"{BASE}/qualification/blind-eval/protocols/{protocol_id}/report",
                                  headers=actors["committee_chair"][1])
        after = snapshot(database, protocol_id)
        assert response.status_code == 200, response.text
        result = response.json()["report"]
        assert result["gate_verdict"] == "NOT_RUN"
        assert result["total_slots"] == 200
        assert result["total_ratings"] == result["passed_slots"] == result["rated_slots"] == 0
        if skewed:
            assert "STRATUM_DENOMINATOR_MISMATCH:scripture_exegesis:49/50" in result["blockers"]
            assert "STRATUM_DENOMINATOR_MISMATCH:life_application:51/50" in result["blockers"]
        else:
            assert not any(code.startswith("STRATUM_DENOMINATOR_MISMATCH:") for code in result["blockers"])
        assert result["automated_release_approval"] is False
        assert after == before
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s", (protocol_id,))
            cur.execute("DELETE FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s", (protocol_id,))
            conn.commit()
