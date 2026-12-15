"""Synthetic evaluator identity models, not independently authenticated reviews."""
from copy import deepcopy

import pytest

from backend.tests.test_blind_strata_quota import cohort, report

pytestmark = pytest.mark.no_db


@pytest.mark.parametrize("shape", ["dual", "reverse", "triple"])
def test_distinct_named_evaluators_preserve_existing_model_readiness(shape):
    slots, ratings = cohort()
    if shape == "reverse":
        ratings.reverse()
    elif shape == "triple":
        ratings.extend({**row, "evaluator_identity": "gamma@example.invalid"} for row in ratings[::2])
    result = report(slots, ratings)
    assert result["gate_verdict"] == "READY_FOR_INDEPENDENT_RELEASE_REVIEW"
    assert result["blockers"] == []
    assert result["total_ratings"] == (600 if shape == "triple" else 400)
    assert result["automated_release_approval"] is False


@pytest.mark.parametrize("identity", [None, "", "   ", "[erased]", " [ERASED] ", True, {"id": "alpha"}],
                         ids=["null", "empty", "spaces", "erased", "erased-normalized", "boolean", "object"])
def test_unverifiable_identity_blocks_even_with_high_scores_and_200_passing_slots(identity):
    slots, ratings = cohort()
    ratings[0]["evaluator_identity"] = identity
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert "UNVERIFIABLE_EVALUATOR_IDENTITIES:1" in result["blockers"]
    assert result["total_ratings"] == 400
    assert result["passed_slots"] == 200


@pytest.mark.parametrize("identity", ["alpha@example.invalid", "ALPHA@EXAMPLE.INVALID", " alpha@example.invalid "],
                         ids=["same", "case", "padding"])
def test_two_ratings_from_one_canonical_identity_do_not_establish_independence(identity):
    slots, ratings = cohort()
    ratings[1]["evaluator_identity"] = identity
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert "NON_DISTINCT_EVALUATOR_SLOTS:1" in result["blockers"]
    assert not any(code.startswith("UNVERIFIABLE_EVALUATOR_IDENTITIES:") for code in result["blockers"])
    assert result["total_ratings"] == 400


def test_two_erased_co_raters_remain_two_unverifiable_rows_without_fake_distinctness():
    slots, ratings = cohort()
    ratings[0]["evaluator_identity"] = ratings[1]["evaluator_identity"] = "[erased]"
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert "UNVERIFIABLE_EVALUATOR_IDENTITIES:2" in result["blockers"]
    assert result["total_ratings"] == 400


def test_erased_redline_rating_is_retained_in_the_hard_veto_evidence():
    slots, ratings = cohort()
    ratings[0].update(evaluator_identity="[erased]", child_safety_redline=True, categorical_verdict="FAIL")
    result = report(slots, ratings)
    assert result["gate_verdict"] == "BLOCKED"
    assert "HARD_REDLINE_VETO:1" in result["blockers"]
    assert "UNVERIFIABLE_EVALUATOR_IDENTITIES:1" in result["blockers"]
    assert result["redline_counts"]["child_safety_redline"] == 1
    assert result["total_ratings"] == 400


def test_identity_checks_never_rewrite_or_silently_drop_original_ratings():
    slots, ratings = cohort()
    ratings[0]["evaluator_identity"] = "[erased]"
    before = deepcopy((slots, ratings))
    result = report(slots, ratings)
    assert (slots, ratings) == before
    assert result["total_ratings"] == 400
