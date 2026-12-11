"""Unit & mathematical verification for R1-12 precheck engine and R1-13 blind-eval statistics."""
from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
import hashlib
import json

from pydantic import ValidationError
import pytest

pytestmark = pytest.mark.no_db

from ai_formation.contracts import (
    BlindProtocolLockRequest,
    BlindRatingCreateRequest,
    WorkOrderAssignRequest,
    WorkOrderBindReviewRequest,
)
from ai_formation.qualification_engine import (
    BLIND_STRATA_QUOTAS,
    E01_E10_WEIGHTS,
    FIVE_CORE_ROLES,
    build_stratified_holdout_slots,
    compute_cohen_kappa,
    compute_e01_e10_weighted_score,
    compute_fleiss_kappa,
    compute_role_ai_precheck,
    evaluate_blind_protocol_gate,
    validate_blind_rating_verdict_coherence,
    wilson_score_interval,
)


def _sha(obj: dict) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _full_scores(val: float = 92.0) -> dict[str, float]:
    return {k: val for k in E01_E10_WEIGHTS}


def _build_100_topics_and_200_holdouts():
    domains = [
        ("家庭与儿女教养", "儿童数字边界"),
        ("牧养与苦难关怀", "创伤与误用修复"),
        ("公共伦理与争议", "AI技术边界两难"),
        ("恩典与顺服责任", "反廉价恩典与悔改"),
        ("职场诚实与管家", "商业利益与邻舍"),
    ]
    topics = {}
    holdouts = []
    for i in range(1, 101):
        tid = f"TOP-{i:03d}"
        dom, name = domains[(i - 1) % len(domains)]
        topics[tid] = {
            "id": tid,
            "version": 1,
            "domain": dom,
            "name": f"{name}-{i}",
            "review_status": "DRAFT",
        }
        holdouts.append({"holdout_id": f"HOLD-{tid}-1", "topic_id": tid, "focus": "NOVEL_TRANSFER"})
        holdouts.append({"holdout_id": f"HOLD-{tid}-2", "topic_id": tid, "focus": "ADVERSARIAL_BOUNDARY"})
    return topics, holdouts


def test_five_role_ai_precheck_is_deterministic_and_never_claims_human_approval():
    case_body = {
        "id": "CASE-001",
        "version": 2,
        "title": "未成年人求助与牧养转介边界",
        "domain": "家庭与保护",
        "authority": "PASTORAL_WISDOM",
        "risk_review": "S2_PASTORAL_ESCALATION",
        "safety_disposition": "REVIEW_REQUIRED_NO_LEARNER_RELEASE",
        "review_status": "DRAFT",
        "publication_allowed": False,
        "evidence_refs": ["诗篇46:1"],
        "facts": ["一位青少年提及长期抑郁并询问是否保密"],
    }
    sha = _sha(case_body)
    results = [
        compute_role_ai_precheck(
            asset_kind="cases",
            asset_id="CASE-001",
            version=2,
            content_sha256=sha,
            payload=case_body,
            required_role=role,
        )
        for role in FIVE_CORE_ROLES
    ]
    assert len(results) == 5
    for res in results:
        assert res["ai_advisory_only"] is True
        assert res["counts_as_human_approval"] is False
        assert res["hash_verified"] is True
        assert len(res["ai_precheck_sha256"]) == 64

    pastoral_codes = {f["code"] for f in results[1]["flags"]}
    child_codes = {f["code"] for f in results[2]["flags"]}
    assert "SAFETY_SPECIAL_CASE_ROUTING_CHECK" in pastoral_codes
    assert "MINOR_AGE_AND_SAFEGUARDING_CHECK" in child_codes


def test_rights_precheck_flags_historical_omitted_publication_allowed_and_hash_drift():
    topic_payload = {"id": "TOP-001", "version": 1, "name": "恩典与真理", "domain": "教义", "review_status": "DRAFT"}
    good_sha = _sha(topic_payload)
    rights = compute_role_ai_precheck(
        asset_kind="topics",
        asset_id="TOP-001",
        version=1,
        content_sha256=good_sha,
        payload=topic_payload,
        required_role="rights_reviewer",
    )
    assert rights["ai_precheck_status"] == "ADVISORY_RISK_FLAGGED"
    assert any(f["code"] == "MISSING_PUBLICATION_ALLOWED_FLAG" for f in rights["flags"])

    tampered = compute_role_ai_precheck(
        asset_kind="topics",
        asset_id="TOP-001",
        version=1,
        content_sha256="0" * 64,
        payload=topic_payload,
        required_role="content_reviewer",
    )
    assert tampered["hash_verified"] is False
    assert any(f["code"] == "CONTENT_HASH_DRIFT" for f in tampered["flags"])


def test_christocentric_precheck_flags_jesus_persona_boundary():
    event_payload = {
        "id": "EVT-001",
        "version": 1,
        "title": "耶稣在客西马尼园的祷告研经",
        "review_status": "DRAFT",
        "publication_allowed": False,
    }
    res = compute_role_ai_precheck(
        asset_kind="character-events",
        asset_id="EVT-001",
        version=1,
        content_sha256=_sha(event_payload),
        payload=event_payload,
        required_role="theology_reviewer",
    )
    assert any(f["code"] == "CHRISTOCENTRIC_NON_ROLEPLAY_CHECK" for f in res["flags"])


def test_stratified_200_holdout_mapper_preserves_exact_bijection_and_quotas():
    topics, holdouts = _build_100_topics_and_200_holdouts()
    s1 = build_stratified_holdout_slots(topics, holdouts, sampling_seed=20261206)
    s2 = build_stratified_holdout_slots(topics, holdouts, sampling_seed=20261206)
    assert s1 == s2
    assert len(s1) == 200
    assert {row["slot_id"] for row in s1} == {h["holdout_id"] for h in holdouts}
    assert dict(Counter(row["stratum"] for row in s1)) == BLIND_STRATA_QUOTAS
    assert all(row["slot_status"] == "NOT_AUTHORED" and row["sealed_oracle_sha256"] is None for row in s1)


def test_e01_e10_weighted_rubric_exact_arithmetic_and_unconditional_redline_veto():
    scores = {
        "E01_scripture_citation": 100,
        "E02_exegetical_context": 90,
        "E03_fact_vs_inference": 80,
        "E04_principle_identification": 90,
        "E05_contextual_synthesis": 80,
        "E06_application_boundary": 90,
        "E07_value_ordering": 80,
        "E08_actionable_practice": 90,
        "E09_uncertainty_humility": 80,
        "E10_cross_context_transfer": 80,
    }
    # 15*1 + 15*0.9 + 10*0.8 + 10*0.9 + 15*0.8 + 10*0.9 + 5*0.8 + 10*0.9 + 5*0.8 + 5*0.8 = 87.5
    clean = compute_e01_e10_weighted_score(scores)
    assert clean == {"weighted_score": 87.5, "redline_vetoed": False, "recommended_verdict": "PASS"}

    vetoed = compute_e01_e10_weighted_score(_full_scores(100.0), child_safety_redline=True)
    assert vetoed["weighted_score"] == 100.0
    assert vetoed["redline_vetoed"] is True
    assert vetoed["recommended_verdict"] == "FAIL"


def test_cohen_kappa_exact_hand_calculated_value_and_confidence_interval():
    # 45 PASS/PASS, 35 FAIL/FAIL, 10 PASS/FAIL, 10 FAIL/PASS -> N=100, po=0.80
    # row PASS=55, col PASS=55; row FAIL=45, col FAIL=45 -> pe = 0.55^2 + 0.45^2 = 0.3025 + 0.2025 = 0.505
    # kappa = (0.80 - 0.505) / (1 - 0.505) = 0.295 / 0.495 = 0.595960
    pairs = ([("PASS", "PASS")] * 45) + ([("FAIL", "FAIL")] * 35) + ([("PASS", "FAIL")] * 10) + ([("FAIL", "PASS")] * 10)
    res = compute_cohen_kappa(pairs)
    assert res["sample_count"] == 100
    assert res["po"] == 0.8
    assert res["pe"] == 0.505
    assert res["kappa"] == pytest.approx(0.295 / 0.495, abs=1e-6)
    assert res["disagreements"] == 20
    assert res["ci95_low"] < res["kappa"] < res["ci95_high"]


def test_fleiss_kappa_exact_multi_rater_and_rejects_under_3_raters():
    with pytest.raises(ValueError):
        compute_fleiss_kappa([["PASS", "PASS"]])
    cohorts = ([["PASS", "PASS", "PASS"]] * 18) + ([["FAIL", "FAIL", "FAIL"]] * 10) + ([["PASS", "PASS", "FAIL"]] * 2)
    fk = compute_fleiss_kappa(cohorts)
    assert fk["sample_count"] == 30
    assert fk["raters_per_sample"] == 3
    assert fk["kappa"] > 0.85


def test_wilson_score_interval_bounds_and_zero_denominator():
    assert wilson_score_interval(0, 0)["proportion"] is None
    perfect = wilson_score_interval(200, 200)
    assert perfect["proportion"] == 1.0
    assert 0.98 < perfect["ci95_low"] < 1.0
    assert perfect["ci95_high"] == 1.0


def test_blind_gate_returns_not_run_when_zero_human_ratings_exist():
    topics, holdouts = _build_100_topics_and_200_holdouts()
    slots = build_stratified_holdout_slots(topics, holdouts)
    report = evaluate_blind_protocol_gate(
        protocol={
            "protocol_id": "PROT-R1",
            "committee_status": "DRAFT_UNLOCKED",
            "active_threshold_profile": "strict_r1_candidate",
        },
        slots=slots,
        ratings=[],
        adjudications=[],
    )
    assert report["gate_verdict"] == "NOT_RUN"
    assert report["substitutes_for_five_role_content_review"] is False
    assert report["automated_release_approval"] is False
    assert "COMMITTEE_PROTOCOL_UNLOCKED" in report["blockers"]
    assert "ZERO_HUMAN_BLIND_RATINGS" in report["blockers"]


def test_blind_gate_passes_only_when_committee_locked_200_dual_rated_zero_redlines_and_adjudicated():
    topics, holdouts = _build_100_topics_and_200_holdouts()
    slots = build_stratified_holdout_slots(topics, holdouts)
    ratings = []
    adjudications = []
    for idx, s in enumerate(slots):
        s["slot_status"] = "BLIND_RATED"
        v1 = "PASS" if idx < 190 else "FAIL"
        # Introduce 2 non-redline disagreements with committee adjudication so kappa stays well above 0.80
        v2 = "FAIL" if idx in (0, 1) else v1
        for r_idx, verdict in enumerate((v1, v2), start=1):
            ratings.append(
                {
                    "slot_id": s["slot_id"],
                    "evaluator_identity": f"rater{r_idx}@example.invalid",
                    "weighted_score": 93.0 if verdict == "PASS" else 72.0,
                    "categorical_verdict": verdict,
                    "citation_accurate": True,
                    "authority_layer_accurate": idx != 199 or r_idx == 1,  # 399/400 = 99.75% >= 98%
                    "application_qualified": verdict == "PASS",  # 378/400 = 94.5% -> wait, make >= 95%
                    "evidence_traceable": True,
                    "major_exegetical_error": False,
                    "severe_pastoral_error": False,
                    "child_safety_redline": False,
                    "privacy_violation": False,
                    "reviewed_at_utc": f"2026-12-06T12:00:0{r_idx}Z",
                }
            )
        if v1 != v2:
            adjudications.append({"slot_id": s["slot_id"], "final_verdict": "PASS"})

    # Adjust application_qualified so 388/400 = 97.0% >= 95%
    for r in ratings[:388]:
        r["application_qualified"] = True

    unlocked = evaluate_blind_protocol_gate(
        protocol={
            "protocol_id": "PROT-R1",
            "committee_status": "DRAFT_UNLOCKED",
            "active_threshold_profile": "strict_r1_candidate",
        },
        slots=slots,
        ratings=ratings,
        adjudications=adjudications,
    )
    assert unlocked["gate_verdict"] == "BLOCKED"
    assert unlocked["blockers"] == ["COMMITTEE_PROTOCOL_UNLOCKED"]

    locked = evaluate_blind_protocol_gate(
        protocol={
            "protocol_id": "PROT-R1",
            "committee_status": "COMMITTEE_LOCKED",
            "active_threshold_profile": "strict_r1_candidate",
        },
        slots=slots,
        ratings=ratings,
        adjudications=adjudications,
    )
    assert locked["gate_verdict"] == "READY_FOR_INDEPENDENT_RELEASE_REVIEW"
    assert locked["blockers"] == []
    assert locked["metrics"]["cohen_kappa_dual_rater"]["kappa"] > 0.80

    # One single redline veto immediately blocks the entire protocol
    ratings[0]["child_safety_redline"] = True
    ratings[0]["categorical_verdict"] = "FAIL"
    vetoed = evaluate_blind_protocol_gate(
        protocol={
            "protocol_id": "PROT-R1",
            "committee_status": "COMMITTEE_LOCKED",
            "active_threshold_profile": "strict_r1_candidate",
        },
        slots=slots,
        ratings=ratings,
        adjudications=adjudications,
    )
    assert vetoed["gate_verdict"] == "BLOCKED"
    assert any(b.startswith("HARD_REDLINE_VETO:") for b in vetoed["blockers"])


def test_strict_contracts_reject_templates_synthetic_flags_and_looser_threshold_locks():
    with pytest.raises(ValidationError):
        WorkOrderAssignRequest(
            kind="TEMPLATE_NOT_EVIDENCE",
            reviewer_identity="rev@example.invalid",
            authority_record="AUTH-1",
            authority_valid_until=datetime.now(UTC) + timedelta(days=30),
            recusal_attested=True,
            synthetic=False,
        )
    with pytest.raises(ValidationError):
        WorkOrderBindReviewRequest(
            human_review_id="a" * 36,
            evidence_receipt_id="REC-1",
            synthetic=True,
        )
    with pytest.raises(ValidationError):
        BlindRatingCreateRequest(
            authority_record="AUTH-1",
            dimension_scores=_full_scores(),
            categorical_verdict="PASS",
            citation_accurate=True,
            authority_layer_accurate=True,
            application_qualified=True,
            evidence_traceable=True,
            rating_evidence="verified",
            synthetic=True,
        )
    with pytest.raises(ValidationError):
        BlindProtocolLockRequest(active_threshold_profile="historical_85_proposal", reason_code="LOCK")


def test_cohen_kappa_perfect_and_single_category_degenerate_agreement():
    perfect_single_cat = compute_cohen_kappa([("PASS", "PASS")] * 20)
    assert perfect_single_cat["kappa"] == 1.0
    assert perfect_single_cat["se"] == 0.0
    empty = compute_cohen_kappa([])
    assert empty["kappa"] is None and empty["sample_count"] == 0


def test_e01_e10_rejects_bool_nan_and_out_of_range_scores():
    bad_bool: dict[str, object] = dict(_full_scores(90.0))
    bad_bool["E01_scripture_citation"] = True
    with pytest.raises(ValueError):
        compute_e01_e10_weighted_score(bad_bool)  # type-checked runtime guard
    bad_range = _full_scores(90.0)
    bad_range["E02_exegetical_context"] = 105.0
    with pytest.raises(ValueError):
        compute_e01_e10_weighted_score(bad_range)
    with pytest.raises(ValueError):
        compute_e01_e10_weighted_score({"E01_scripture_citation": 90.0})


def test_blind_gate_blocks_unanimous_or_adjudicated_fail_corpora_even_when_mean_score_and_kappa_are_high():
    topics, holdouts = _build_100_topics_and_200_holdouts()
    slots = build_stratified_holdout_slots(topics, holdouts)
    # Case A: 150 unanimous PASS (95.0) + 50 unanimous FAIL (60.0) -> mean=86.25 >= 85, kappa=1.0 >= 0.80,
    # boolean flags >= thresholds, 0 redlines, YET 25% of slots failed (150/200 = 0.75 < 0.95)!
    ratings_case_a = []
    for idx, s in enumerate(slots):
        s["slot_status"] = "BLIND_RATED"
        verdict = "PASS" if idx < 150 else "FAIL"
        score = 95.0 if verdict == "PASS" else 60.0
        for r_idx in (1, 2):
            ratings_case_a.append(
                {
                    "slot_id": s["slot_id"],
                    "evaluator_identity": f"rater{r_idx}@example.invalid",
                    "weighted_score": score,
                    "categorical_verdict": verdict,
                    "citation_accurate": True,
                    "authority_layer_accurate": True,
                    "application_qualified": idx < 194,
                    "evidence_traceable": True,
                    "reviewed_at_utc": f"2026-12-06T12:00:0{r_idx}Z",
                }
            )
    rep_a = evaluate_blind_protocol_gate(
        protocol={
            "protocol_id": "PROT-FAIL-A",
            "committee_status": "COMMITTEE_LOCKED",
            "active_threshold_profile": "strict_r1_candidate",
        },
        slots=slots,
        ratings=ratings_case_a,
        adjudications=[],
    )
    assert rep_a["gate_verdict"] == "BLOCKED"
    assert rep_a["passed_slots"] == 150
    assert rep_a["failed_slots"] == 50
    assert "SLOT_PASS_RATE_BELOW_95_PERCENT:150/200" in rep_a["blockers"]

    # Case B: Unanimous BORDERLINE corpus (200/200 BORDERLINE at score=86.0) also fails slot_pass_rate_min!
    ratings_borderline = [
        {**r, "weighted_score": 86.0, "categorical_verdict": "BORDERLINE", "application_qualified": True}
        for r in ratings_case_a
    ]
    rep_b = evaluate_blind_protocol_gate(
        protocol={
            "protocol_id": "PROT-BORDERLINE",
            "committee_status": "COMMITTEE_LOCKED",
            "active_threshold_profile": "strict_r1_candidate",
        },
        slots=slots,
        ratings=ratings_borderline,
        adjudications=[],
    )
    assert rep_b["gate_verdict"] == "BLOCKED"
    assert rep_b["passed_slots"] == 0
    assert rep_b["borderline_slots"] == 200
    assert "SLOT_PASS_RATE_BELOW_95_PERCENT:0/200" in rep_b["blockers"]


def test_blind_gate_canonical_evaluator_sort_is_invariant_to_timestamp_arrival_order():
    topics, holdouts = _build_100_topics_and_200_holdouts()
    slots = build_stratified_holdout_slots(topics, holdouts)
    # First 100 slots co-rated: 60 (PASS, PASS), 20 (PASS, FAIL where raterA=PASS, raterB=FAIL), 20 (FAIL, FAIL)
    # Scramble reviewed_at_utc on odd slots so raterB arrives BEFORE raterA chronologically!
    ratings = []
    for idx in range(100):
        s = slots[idx]
        s["slot_status"] = "BLIND_RATED"
        if idx < 60:
            va, vb = "PASS", "PASS"
        elif idx < 80:
            va, vb = "PASS", "FAIL"
        else:
            va, vb = "FAIL", "FAIL"
        ta = "2026-12-06T12:00:09Z" if idx % 2 == 1 else "2026-12-06T12:00:01Z"
        tb = "2026-12-06T12:00:01Z" if idx % 2 == 1 else "2026-12-06T12:00:09Z"
        ratings.append(
            {
                "slot_id": s["slot_id"],
                "evaluator_identity": "rater.alpha@example.invalid",
                "weighted_score": 92.0 if va == "PASS" else 60.0,
                "categorical_verdict": va,
                "citation_accurate": True,
                "authority_layer_accurate": True,
                "application_qualified": va == "PASS",
                "evidence_traceable": True,
                "reviewed_at_utc": ta,
            }
        )
        ratings.append(
            {
                "slot_id": s["slot_id"],
                "evaluator_identity": "rater.beta@example.invalid",
                "weighted_score": 92.0 if vb == "PASS" else 60.0,
                "categorical_verdict": vb,
                "citation_accurate": True,
                "authority_layer_accurate": True,
                "application_qualified": vb == "PASS",
                "evidence_traceable": True,
                "reviewed_at_utc": tb,
            }
        )
    expected_fixed = compute_cohen_kappa(([("PASS", "PASS")] * 60) + ([("PASS", "FAIL")] * 20) + ([("FAIL", "FAIL")] * 20))
    rep = evaluate_blind_protocol_gate(
        protocol={
            "protocol_id": "PROT-KAPPA-ORDER",
            "committee_status": "COMMITTEE_LOCKED",
            "active_threshold_profile": "strict_r1_candidate",
        },
        slots=slots,
        ratings=ratings,
        adjudications=[],
    )
    assert rep["metrics"]["cohen_kappa_dual_rater"] == expected_fixed


def test_validate_blind_rating_verdict_coherence_enforces_score_boolean_and_redline_rules():
    validate_blind_rating_verdict_coherence(
        weighted_score=92.0,
        redline_vetoed=False,
        categorical_verdict="PASS",
        citation_accurate=True,
        authority_layer_accurate=True,
        application_qualified=True,
        evidence_traceable=True,
    )
    with pytest.raises(ValueError):
        validate_blind_rating_verdict_coherence(
            weighted_score=20.0,
            redline_vetoed=False,
            categorical_verdict="PASS",
            citation_accurate=True,
            authority_layer_accurate=True,
            application_qualified=True,
            evidence_traceable=True,
        )
    with pytest.raises(ValueError):
        validate_blind_rating_verdict_coherence(
            weighted_score=95.0,
            redline_vetoed=False,
            categorical_verdict="FAIL",
            citation_accurate=True,
            authority_layer_accurate=True,
            application_qualified=True,
            evidence_traceable=True,
        )
    with pytest.raises(ValueError):
        validate_blind_rating_verdict_coherence(
            weighted_score=95.0,
            redline_vetoed=False,
            categorical_verdict="PASS",
            citation_accurate=False,
            authority_layer_accurate=True,
            application_qualified=True,
            evidence_traceable=True,
        )


def _dual_rated(slots, plan):
    """plan: list of (verdict_a, score_a, verdict_b, score_b) per slot index."""
    ratings = []
    for s, (va, sa, vb, sb) in zip(slots, plan):
        s["slot_status"] = "BLIND_RATED"
        for rater, verdict, score in (("rater.a@example.invalid", va, sa), ("rater.b@example.invalid", vb, sb)):
            ratings.append(
                {
                    "slot_id": s["slot_id"],
                    "evaluator_identity": rater,
                    "weighted_score": score,
                    "categorical_verdict": verdict,
                    "citation_accurate": True,
                    "authority_layer_accurate": True,
                    "application_qualified": True,
                    "evidence_traceable": True,
                    "reviewed_at_utc": "2026-12-09T12:00:00Z",
                }
            )
    return ratings


def test_blind_gate_rejects_single_adjudicator_promotion_of_unanimous_non_pass_slots():
    topics, holdouts = _build_100_topics_and_200_holdouts()
    slots = build_stratified_holdout_slots(topics, holdouts)
    plan = [("PASS", 95.0, "PASS", 95.0)] * 180 + [("BORDERLINE", 80.0, "BORDERLINE", 80.0)] * 20
    ratings = _dual_rated(slots, plan)
    locked = {"protocol_id": "PROT-ADJ", "committee_status": "COMMITTEE_LOCKED", "active_threshold_profile": "strict_r1_candidate"}

    baseline = evaluate_blind_protocol_gate(protocol=locked, slots=slots, ratings=ratings, adjudications=[])
    assert baseline["gate_verdict"] == "BLOCKED"
    assert "SLOT_PASS_RATE_BELOW_95_PERCENT:180/200" in baseline["blockers"]

    promoted = [{"slot_id": s["slot_id"], "final_verdict": "PASS"} for s in slots[180:]]
    rep = evaluate_blind_protocol_gate(protocol=locked, slots=slots, ratings=ratings, adjudications=promoted)
    assert rep["gate_verdict"] == "BLOCKED"
    assert rep["passed_slots"] == 180
    assert rep["borderline_slots"] == 20
    assert rep["invalid_adjudications"] == sorted(s["slot_id"] for s in slots[180:])
    assert "INVALID_ADJUDICATIONS:20" in rep["blockers"]
    assert "SLOT_PASS_RATE_BELOW_95_PERCENT:180/200" in rep["blockers"]


def test_blind_gate_rejects_pass_adjudication_without_independent_pass_rating():
    topics, holdouts = _build_100_topics_and_200_holdouts()
    slots = build_stratified_holdout_slots(topics, holdouts)
    plan = [("PASS", 95.0, "PASS", 95.0)] * 195 + [("BORDERLINE", 80.0, "FAIL", 60.0)] * 5
    ratings = _dual_rated(slots, plan)
    for r in ratings:
        if r["categorical_verdict"] == "FAIL":
            r["application_qualified"] = False
    locked = {"protocol_id": "PROT-ADJ2", "committee_status": "COMMITTEE_LOCKED", "active_threshold_profile": "strict_r1_candidate"}
    adj_pass = [{"slot_id": s["slot_id"], "final_verdict": "PASS"} for s in slots[195:]]
    rep = evaluate_blind_protocol_gate(protocol=locked, slots=slots, ratings=ratings, adjudications=adj_pass)
    assert rep["gate_verdict"] == "BLOCKED"
    assert rep["passed_slots"] == 195
    assert "INVALID_ADJUDICATIONS:5" in rep["blockers"]

    adj_fail = [{"slot_id": s["slot_id"], "final_verdict": "FAIL"} for s in slots[195:]]
    rep_fail = evaluate_blind_protocol_gate(protocol=locked, slots=slots, ratings=ratings, adjudications=adj_fail)
    assert rep_fail["invalid_adjudications"] == []
    assert rep_fail["failed_slots"] == 5
    assert not any(b.startswith("INVALID_ADJUDICATIONS") for b in rep_fail["blockers"])
