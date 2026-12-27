"""Synthetic panel identities test the pooled-Cohen input boundary, not human independence."""
from copy import deepcopy

import pytest

from backend.tests.test_blind_strata_quota import cohort, report

pytestmark = pytest.mark.no_db


@pytest.mark.parametrize("shape", ["original", "reversed", "normalized"])
def test_one_exact_canonical_rater_pair_preserves_readiness(shape):
    slots, ratings = cohort()
    if shape == "reversed":
        ratings.reverse()
    elif shape == "normalized":
        for row in ratings[::2]:
            row["evaluator_identity"] = " ALPHA@EXAMPLE.INVALID "
    result = report(slots, ratings)
    assert result["gate_verdict"] == "READY_FOR_INDEPENDENT_RELEASE_REVIEW"
    assert result["blockers"] == []
    assert result["total_ratings"] == 400


@pytest.mark.parametrize("panel", ["shared-left", "shared-right", "disjoint", "per-slot"])
def test_different_rater_pairs_cannot_pool_into_one_cohen_readiness_claim(panel):
    slots, ratings = cohort()
    if panel == "shared-left":
        ratings[-1]["evaluator_identity"] = "gamma@example.invalid"
    elif panel == "shared-right":
        ratings[-2]["evaluator_identity"] = "gamma@example.invalid"
    elif panel == "disjoint":
        ratings[-2]["evaluator_identity"] = "gamma@example.invalid"
        ratings[-1]["evaluator_identity"] = "delta@example.invalid"
    else:
        for index, row in enumerate(ratings[::2]):
            row["evaluator_identity"] = f"panel-{index}@example.invalid"
    expected = 200 if panel == "per-slot" else 2
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert f"COHEN_RATER_COHORT_MISMATCH:{expected}" in result["blockers"]
    assert result["metrics"]["cohen_kappa_dual_rater"]["kappa"] == 1.0
    assert result["total_ratings"] == 400
    assert result["passed_slots"] == 200


@pytest.mark.parametrize("order", ["forward", "reverse"])
def test_cohort_guard_is_independent_of_input_row_order(order):
    slots, ratings = cohort()
    ratings[-1]["evaluator_identity"] = "gamma@example.invalid"
    if order == "reverse":
        slots.reverse()
        ratings.reverse()
    result = report(slots, ratings)
    assert result["blockers"] == ["COHEN_RATER_COHORT_MISMATCH:2"]


@pytest.mark.parametrize("shape", ["one-dual-slot", "all-triple", "one-dual-rest-triple"])
def test_zero_or_one_usable_dual_panel_preserves_existing_other_gates(shape):
    slots, ratings = cohort()
    if shape == "one-dual-slot":
        ratings = ratings[:2]
    else:
        offset = 0 if shape == "all-triple" else 2
        ratings.extend({**row, "evaluator_identity": "gamma@example.invalid"} for row in ratings[offset::2])
    result = report(slots, ratings)
    assert not any(code.startswith("COHEN_RATER_COHORT_MISMATCH:") for code in result["blockers"])
    assert result["gate_verdict"] == ("BLOCKED" if shape == "one-dual-slot" else "READY_FOR_INDEPENDENT_RELEASE_REVIEW")


@pytest.mark.parametrize("identity", [None, "alpha@example.invalid"], ids=["unverifiable", "duplicate"])
def test_invalid_identity_pair_cannot_become_a_valid_dual_panel(identity):
    slots, ratings = cohort()
    ratings[1]["evaluator_identity"] = identity
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert not any(code.startswith("COHEN_RATER_COHORT_MISMATCH:") for code in result["blockers"])
    expected = "UNVERIFIABLE_EVALUATOR_IDENTITIES:1" if identity is None else "NON_DISTINCT_EVALUATOR_SLOTS:1"
    assert expected in result["blockers"]


def test_mixed_panel_guard_preserves_every_redline_rating():
    slots, ratings = cohort()
    ratings[-1].update(evaluator_identity="gamma@example.invalid", child_safety_redline=True, categorical_verdict="FAIL")
    result = report(slots, ratings)
    assert "COHEN_RATER_COHORT_MISMATCH:2" in result["blockers"]
    assert "HARD_REDLINE_VETO:1" in result["blockers"]
    assert result["redline_counts"]["child_safety_redline"] == 1
    assert result["total_ratings"] == 400


def test_panel_validation_never_rewrites_or_drops_input_rows():
    slots, ratings = cohort()
    ratings[-1]["evaluator_identity"] = "gamma@example.invalid"
    before = deepcopy((slots, ratings))
    result = report(slots, ratings)
    assert (slots, ratings) == before
    assert result["total_ratings"] == 400
    assert result["automated_release_approval"] is False
