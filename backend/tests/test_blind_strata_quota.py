"""Synthetic model checks for frozen blind strata; never human acceptance."""
from copy import deepcopy

import pytest

from ai_formation.qualification_engine import BLIND_STRATA_QUOTAS, evaluate_blind_protocol_gate

pytestmark = pytest.mark.no_db


def cohort():
    slots = [
        {"slot_id": f"S-{i:03}", "stratum": stratum, "slot_status": "BLIND_RATED"}
        for i, stratum in enumerate(
            stratum for stratum, count in BLIND_STRATA_QUOTAS.items() for _ in range(count)
        )
    ]
    ratings = [
        {"slot_id": slot["slot_id"], "evaluator_identity": identity,
         "categorical_verdict": "PASS", "weighted_score": 95.0,
         "citation_accurate": True, "authority_layer_accurate": True,
         "application_qualified": True, "evidence_traceable": True}
        for slot in slots for identity in ("alpha@example.invalid", "beta@example.invalid")
    ]
    return slots, ratings


def report(slots, ratings):
    return evaluate_blind_protocol_gate(
        protocol={"protocol_id": "synthetic-quota-model", "committee_status": "COMMITTEE_LOCKED",
                  "active_threshold_profile": "strict_r1_candidate"},
        slots=slots, ratings=ratings, adjudications=[],
    )


@pytest.mark.parametrize("order", ["original", "reversed", "rotated"])
def test_exact_six_strata_preserve_existing_readiness_and_metrics(order):
    slots, ratings = cohort()
    if order == "reversed":
        slots, ratings = list(reversed(slots)), list(reversed(ratings))
    elif order == "rotated":
        slots, ratings = slots[73:] + slots[:73], ratings[101:] + ratings[:101]
    result = report(slots, ratings)
    assert result["gate_verdict"] == "READY_FOR_INDEPENDENT_RELEASE_REVIEW"
    assert result["blockers"] == []
    assert result["total_slots"] == result["rated_slots"] == result["passed_slots"] == 200
    assert result["total_ratings"] == 400
    assert result["automated_release_approval"] is False
    assert result["substitutes_for_five_role_content_review"] is False
    assert {key: value["total"] for key, value in result["strata"].items()} == BLIND_STRATA_QUOTAS


@pytest.mark.parametrize("source", list(BLIND_STRATA_QUOTAS))
def test_one_slot_moved_between_strata_blocks_even_with_200_passing_slots(source):
    slots, ratings = cohort()
    target = next(key for key in BLIND_STRATA_QUOTAS if key != source)
    next(slot for slot in slots if slot["stratum"] == source)["stratum"] = target
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert result["total_slots"] == result["passed_slots"] == 200
    assert f"STRATUM_DENOMINATOR_MISMATCH:{source}:{BLIND_STRATA_QUOTAS[source]-1}/{BLIND_STRATA_QUOTAS[source]}" in result["blockers"]
    assert f"STRATUM_DENOMINATOR_MISMATCH:{target}:{BLIND_STRATA_QUOTAS[target]+1}/{BLIND_STRATA_QUOTAS[target]}" in result["blockers"]


@pytest.mark.parametrize("stratum", [None, "unregistered-private-label", [], {}],
                         ids=["null", "unknown", "list", "object"])
def test_unrecognized_stratum_cannot_hide_outside_the_six_denominators(stratum):
    slots, ratings = cohort()
    slots[0]["stratum"] = stratum
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert "UNKNOWN_BLIND_STRATA:1" in result["blockers"]
    assert "STRATUM_DENOMINATOR_MISMATCH:scripture_exegesis:49/50" in result["blockers"]
    assert result["total_slots"] == 200
    assert "unregistered-private-label" not in str(result["blockers"])


@pytest.mark.parametrize("missing", ["absent", "empty"])
def test_missing_stratum_cannot_be_counted_as_a_complete_200_slot_cohort(missing):
    slots, ratings = cohort()
    if missing == "absent":
        del slots[0]["stratum"]
    else:
        slots[0]["stratum"] = ""
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert "UNKNOWN_BLIND_STRATA:1" in result["blockers"]
    assert result["total_slots"] == 200


def test_evaluation_does_not_rewrite_slot_labels_or_rating_inputs():
    slots, ratings = cohort()
    slots[0]["stratum"] = "life_application"
    before = deepcopy((slots, ratings))
    report(slots, ratings)
    assert (slots, ratings) == before


def test_unrated_exact_cohort_remains_not_run_without_fabricating_approvals():
    slots, _ = cohort()
    for slot in slots:
        slot["slot_status"] = "NOT_AUTHORED"
    result = report(slots, [])
    assert result["gate_verdict"] == "NOT_RUN"
    assert result["passed_slots"] == result["rated_slots"] == result["total_ratings"] == 0
    assert not any(code.startswith("STRATUM_DENOMINATOR_MISMATCH:") for code in result["blockers"])
    assert not any(code.startswith("UNKNOWN_BLIND_STRATA:") for code in result["blockers"])
