"""Automated BTPS R1 4,135 five-role AI risk pre-audit and 200 blind-slot materializer.

Executes deterministic pre-review checks across all 827 latest BTPS logical assets x 5 roles
(4,135 slots, including 1,500 teaching-case slots and safety-special case flags) and
materializes the 200 stratified holdout blind-evaluation slots (50/50/30/30/20/20) from the
pinned v1.1.0 archive and recovered 207-payload export, optionally persisting all 4,135 + 200
records into PostgreSQL 17.

Hard governance boundary:
- AI risk pre-checks are advisory hints for authorized humans only (``counts_as_human_approval=False``).
- Never fabricates human reviewer identities, approvals, sealed oracles, or blind ratings.
- Preserves ``human_approved_slots=0``, ``blind_rated_slots=0``, ``release_gate='BLOCK'``,
  and ``certification='NOT_CERTIFIED'``.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import audit_btps_review_orders as review_orders_audit
import audit_btps_sources as core
from ai_formation.content_audit import canonical_json, sha256_text
from ai_formation.qualification_engine import (
    BLIND_STRATA_QUOTAS,
    E01_E10_WEIGHTS,
    FIVE_CORE_ROLES,
    THRESHOLD_PROFILES,
    build_stratified_holdout_slots,
    compute_role_ai_precheck,
    evaluate_blind_protocol_gate,
    is_safety_special_case,
    make_btps_content_id,
)
from ai_formation.work_order_content import WORK_ORDER_IDENTITY_MATCH, resolve_work_order_content_ids


def load_all_latest_payloads(archive: Path, recovered: Path) -> tuple[dict[str, Any], dict[tuple[str, str], tuple[int, str, dict[str, Any]]]]:
    work_sources = review_orders_audit.load_work_order_sources(archive, recovered)
    work_validation = review_orders_audit.validate_work_orders(
        work_sources["manifest"],
        work_sources["topics"],
        work_sources["case_orders"],
        work_sources["asset_orders"],
        work_sources["holdout_orders"],
    )
    _, manifest, all_payloads = core.inspect_source(archive, recovered)
    core.require(len(all_payloads) == 857, "Expected all 857 payloads")

    latest_keys = review_orders_audit.latest_manifest(manifest)
    latest_map: dict[tuple[str, str], tuple[int, str, dict[str, Any]]] = {}
    for logical, full_key in latest_keys.items():
        latest_map[logical] = (full_key[2], manifest[full_key], all_payloads[full_key])
    core.require(len(latest_map) == 827, "Expected 827 latest logical assets")
    return {"sources": work_sources, "validation": work_validation}, latest_map


def execute_qualification_automation(
    *,
    archive: Path,
    recovered: Path,
    candidate_commit: str,
    protocol_id: str = "btps-r1-holdout-200-v1",
    model_config_ref: str = "btps-r1-candidate-pending-committee-lock",
    sampling_seed: int = 20261206,
    database_url: str | None = None,
    protocol_creator: str = "btps-qualification-operator@system.local",
) -> dict[str, Any]:
    if len(candidate_commit) != 40 or any(c not in "0123456789abcdef" for c in candidate_commit):
        raise ValueError("candidate_commit must be a 40-char lowercase hex Git SHA")

    meta, latest_map = load_all_latest_payloads(archive, recovered)
    asset_orders = meta["sources"]["asset_orders"]
    holdout_orders = meta["sources"]["holdout_orders"]
    topics = meta["sources"]["topics"]

    prechecked_rows: list[dict[str, Any]] = []
    flag_code_counts: Counter[str] = Counter()
    status_by_role: dict[str, Counter[str]] = {r: Counter() for r in FIVE_CORE_ROLES}
    safety_special_cases: set[str] = set()

    for order in asset_orders:
        kind = order["asset_kind"]
        asset_id = order["asset_id"]
        ver_str = order["version"]
        sha = order["content_sha256"]
        role = order["required_role"]
        ver_int, expected_sha, payload = latest_map[(kind, asset_id)]
        core.require(str(ver_int) == ver_str and expected_sha == sha, "Work-order version/hash mismatch")

        packet = compute_role_ai_precheck(
            asset_kind=kind,
            asset_id=asset_id,
            version=ver_str,
            content_sha256=sha,
            payload=payload,
            required_role=role,
        )
        core.require(packet["hash_verified"] is True, f"Hash verification failed on {kind}:{asset_id}")
        is_case = kind == "cases"
        safety_special = is_case and is_safety_special_case(payload)
        if safety_special:
            safety_special_cases.add(asset_id)
        for flg in packet["flags"]:
            flag_code_counts[flg["code"]] += 1
        status_by_role[role][packet["ai_precheck_status"]] += 1

        prechecked_rows.append(
            {
                "slot_id": packet["slot_id"],
                "asset_kind": kind,
                "asset_id": asset_id,
                "content_id": make_btps_content_id(kind, asset_id),
                "content_version": ver_str,
                "content_sha256": sha,
                "required_role": role,
                "is_case_subset": is_case,
                "is_safety_special": safety_special,
                "assignment_status": "PENDING_UNASSIGNED",
                "ai_precheck_status": packet["ai_precheck_status"],
                "ai_precheck_flags": packet["flags"],
                "ai_precheck_sha256": packet["ai_precheck_sha256"],
            }
        )

    core.require(len(prechecked_rows) == 4135, "Expected exactly 4,135 pre-checked slots")
    core.require(sum(1 for r in prechecked_rows if r["is_case_subset"]) == 1500, "Expected 1,500 case subset slots")

    blind_slots = build_stratified_holdout_slots(topics, holdout_orders, sampling_seed=sampling_seed)
    core.require(len(blind_slots) == 200, "Expected 200 stratified blind-evaluation slots")
    protocol_meta = {
        "protocol_id": protocol_id,
        "version": "1.0.0",
        "sampling_seed": sampling_seed,
        "candidate_commit": candidate_commit,
        "model_config_ref": model_config_ref,
        "active_threshold_profile": "strict_r1_candidate",
        "committee_status": "DRAFT_UNLOCKED",
    }
    blind_gate = evaluate_blind_protocol_gate(
        protocol=protocol_meta,
        slots=blind_slots,
        ratings=[],
        adjudications=[],
    )
    core.require(blind_gate["gate_verdict"] == "NOT_RUN", "Fresh unrated blind protocol must be NOT_RUN")

    db_persistence: dict[str, Any] = {"persisted": False}
    if database_url:
        import psycopg2
        from psycopg2.extras import Json, execute_batch

        with closing(psycopg2.connect(database_url, connect_timeout=5)) as conn:
            conn.autocommit = False
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_backend_pid(), current_setting('server_version_num')::int")
                    backend_pid, pg_ver = cur.fetchone()
                    core.require(170000 <= pg_ver < 180000, "PostgreSQL 17 is required for DB persistence")

                    bindings = resolve_work_order_content_ids(
                        cur,
                        ((row["asset_kind"], row["asset_id"], row["content_version"], row["content_sha256"])
                         for row in prechecked_rows),
                    )
                    for row in prechecked_rows:
                        row["content_id"] = bindings[row["asset_kind"], row["asset_id"], row["content_version"]]

                    execute_batch(
                        cur,
                        "INSERT INTO sunday_school_ai_formation_review_work_orders AS w "
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,"
                        "is_case_subset,is_safety_special,ai_precheck_status,ai_precheck_flags_json,"
                        "ai_precheck_sha256,ai_precheck_ran_at) "
                        "VALUES(%(slot_id)s,%(asset_kind)s,%(asset_id)s,%(content_id)s,%(content_version)s,"
                        "%(content_sha256)s,%(required_role)s,%(is_case_subset)s,%(is_safety_special)s,"
                        "%(ai_precheck_status)s,%(flags_json)s,%(ai_precheck_sha256)s,NOW()) "
                        "ON CONFLICT (slot_id) DO UPDATE SET "
                        "ai_precheck_status=EXCLUDED.ai_precheck_status,"
                        "ai_precheck_flags_json=EXCLUDED.ai_precheck_flags_json,"
                        "ai_precheck_sha256=EXCLUDED.ai_precheck_sha256,"
                        "ai_precheck_ran_at=NOW(),updated_at=NOW() "
                        f"WHERE {WORK_ORDER_IDENTITY_MATCH}",
                        [
                            {**r, "flags_json": Json(r["ai_precheck_flags"])}
                            for r in prechecked_rows
                        ],
                        page_size=250,
                    )

                    # execute_batch exposes only its last statement's rowcount.
                    # Check every expected binding while the UPSERT row locks are
                    # still held, before writing a protocol or committing anything.
                    cur.execute(
                        "SELECT slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,"
                        "required_role,ai_precheck_sha256 FROM sunday_school_ai_formation_review_work_orders "
                        "WHERE slot_id=ANY(%s::text[])",
                        ([r["slot_id"] for r in prechecked_rows],),
                    )
                    observed = sorted(cur.fetchall())
                    expected = sorted(
                        (r["slot_id"], r["asset_kind"], r["asset_id"], r["content_id"], r["content_version"],
                         r["content_sha256"], r["required_role"], r["ai_precheck_sha256"])
                        for r in prechecked_rows
                    )
                    core.require(
                        observed == expected,
                        "Existing work-order slot has a different content_sha256, identity or precheck",
                    )
                    binding_digest = sha256_text(canonical_json([row[:-1] for row in observed]))

                    cur.execute(
                        "SELECT committee_status, candidate_commit, model_config_ref, sampling_seed "
                        "FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s FOR UPDATE",
                        (protocol_id,),
                    )
                    existing_prot = cur.fetchone()
                    if existing_prot is None:
                        cur.execute(
                            "INSERT INTO sunday_school_ai_formation_blind_protocols"
                            "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
                            "threshold_profiles_json,active_threshold_profile,committee_status,protocol_creator) "
                            "VALUES(%s,%s,%s,%s,%s,%s,'strict_r1_candidate','DRAFT_UNLOCKED',%s)",
                            (
                                protocol_id,
                                sampling_seed,
                                candidate_commit,
                                model_config_ref,
                                Json(E01_E10_WEIGHTS),
                                Json(THRESHOLD_PROFILES),
                                protocol_creator,
                            ),
                        )
                        observed_committee_status = "DRAFT_UNLOCKED"
                    else:
                        ex_status, ex_commit, ex_model, ex_seed = existing_prot
                        if ex_seed != sampling_seed:
                            raise ValueError(
                                f"Protocol {protocol_id!r} already exists with sampling_seed={ex_seed} != {sampling_seed}"
                            )
                        if ex_status == "DRAFT_UNLOCKED":
                            if ex_commit.strip() != candidate_commit or ex_model != model_config_ref:
                                cur.execute(
                                    "SELECT COUNT(*) FROM sunday_school_ai_formation_blind_slots "
                                    "WHERE protocol_id=%s AND slot_status <> 'NOT_AUTHORED'",
                                    (protocol_id,),
                                )
                                authored_under_old_candidate = cur.fetchone()[0]
                                if authored_under_old_candidate:
                                    raise ValueError(
                                        f"Protocol {protocol_id!r} already has {authored_under_old_candidate} sealed "
                                        "slot(s) bound to the existing candidate commit/model; refusing to rewrite"
                                    )
                                cur.execute(
                                    "UPDATE sunday_school_ai_formation_blind_protocols "
                                    "SET candidate_commit=%s,model_config_ref=%s "
                                    "WHERE protocol_id=%s AND committee_status='DRAFT_UNLOCKED'",
                                    (candidate_commit, model_config_ref, protocol_id),
                                )
                            observed_committee_status = "DRAFT_UNLOCKED"
                        else:
                            if ex_commit.strip() != candidate_commit or ex_model != model_config_ref:
                                raise ValueError(
                                    f"Protocol {protocol_id!r} is {ex_status} and cannot overwrite locked commit/model"
                                )
                            observed_committee_status = ex_status
                    execute_batch(
                        cur,
                        "INSERT INTO sunday_school_ai_formation_blind_slots"
                        "(protocol_id,slot_id,topic_id,focus,stratum,sample_id,slot_status) "
                        "VALUES(%s,%s,%s,%s,%s,%s,'NOT_AUTHORED') "
                        "ON CONFLICT (protocol_id, slot_id) DO NOTHING",
                        [
                            (protocol_id, s["slot_id"], s["topic_id"], s["focus"], s["stratum"], s["sample_id"])
                            for s in blind_slots
                        ],
                        page_size=200,
                    )

                    cur.execute(
                        "SELECT COUNT(*), "
                        "COUNT(*) FILTER (WHERE ai_precheck_status <> 'NOT_RUN'), "
                        "COUNT(*) FILTER (WHERE assignment_status = 'COMPLETED_APPROVED'), "
                        "COUNT(*) FILTER (WHERE is_case_subset) "
                        "FROM sunday_school_ai_formation_review_work_orders"
                    )
                    wo_total, wo_prechecked, wo_approved, wo_cases = cur.fetchone()

                    cur.execute(
                        "SELECT COUNT(*), COUNT(*) FILTER (WHERE slot_status <> 'NOT_AUTHORED') "
                        "FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s",
                        (protocol_id,),
                    )
                    bs_total, bs_authored = cur.fetchone()
                    cur.execute(
                        "SELECT COUNT(*) FROM sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s",
                        (protocol_id,),
                    )
                    br_total = cur.fetchone()[0]
                    # Verify post-images BEFORE commit so a violated invariant leaves the database unchanged.
                    core.require(
                        wo_total == 4135 and wo_prechecked == 4135 and wo_approved == 0 and wo_cases == 1500,
                        f"Unexpected DB work-order post-image counts: {(wo_total, wo_prechecked, wo_approved, wo_cases)}",
                    )
                    core.require(
                        bs_total == 200 and bs_authored == 0 and br_total == 0,
                        f"Unexpected DB blind-slot post-image counts: {(bs_total, bs_authored, br_total)}",
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        protocol_meta["committee_status"] = observed_committee_status
        blind_gate = evaluate_blind_protocol_gate(
            protocol=protocol_meta,
            slots=blind_slots,
            ratings=[],
            adjudications=[],
        )
        db_persistence = {
            "persisted": True,
            "pg_backend_pid": backend_pid,
            "work_orders_persisted": wo_total,
            "work_order_bindings_sha256": binding_digest,
            "work_orders_prechecked": wo_prechecked,
            "work_orders_human_approved": wo_approved,
            "blind_slots_persisted": bs_total,
            "blind_ratings_count": br_total,
        }

    work_orders_digest = sha256_text(
        canonical_json(
            [
                {"slot_id": r["slot_id"], "ai_precheck_sha256": r["ai_precheck_sha256"]}
                for r in sorted(prechecked_rows, key=lambda x: x["slot_id"])
            ]
        )
    )
    blind_slots_digest = sha256_text(canonical_json(blind_slots))

    return {
        "status": "AUTOMATED_PREAUDIT_AND_SLOT_MATERIALIZATION_COMPLETE",
        "scope": "ADVISORY_PREAUDIT_AND_EMPTY_HUMAN_SLOTS_ONLY_NO_FABRICATED_APPROVALS",
        "archive_sha256": core.ARCHIVE_SHA256,
        "candidate_commit": candidate_commit,
        "five_role_work_orders": {
            "total_slots": len(prechecked_rows),
            "logical_assets": 827,
            "roles": list(FIVE_CORE_ROLES),
            "case_subset_slots": 1500,
            "safety_special_cases_detected": len(safety_special_cases),
            "safety_special_slots": len(safety_special_cases) * 5,
            "ai_prechecked_slots": len(prechecked_rows),
            "advisory_clear_slots": sum(1 for r in prechecked_rows if r["ai_precheck_status"] == "ADVISORY_CLEAR"),
            "advisory_risk_flagged_slots": sum(
                1 for r in prechecked_rows if r["ai_precheck_status"] == "ADVISORY_RISK_FLAGGED"
            ),
            "status_by_role": {role: dict(counts) for role, counts in status_by_role.items()},
            "flag_code_counts": dict(sorted(flag_code_counts.items())),
            "work_orders_preaudit_sha256": work_orders_digest,
            "human_approved_slots": 0,
            "ai_advisory_only": True,
            "counts_as_human_approval": False,
        },
        "independent_blind_evaluation": {
            "protocol_id": protocol_id,
            "committee_status": protocol_meta["committee_status"],
            "active_threshold_profile": "strict_r1_candidate",
            "total_slots": len(blind_slots),
            "strata_quotas": BLIND_STRATA_QUOTAS,
            "strata_actual": {k: v["total"] for k, v in blind_gate["strata"].items()},
            "blind_slots_sha256": blind_slots_digest,
            "authored_slots": 0,
            "human_rated_slots": 0,
            "gate_verdict": blind_gate["gate_verdict"],
            "blockers": blind_gate["blockers"],
        },
        "database_persistence": db_persistence,
        "published_btps_rows": 0,
        "release_gate": "BLOCK",
        "certification": "NOT_CERTIFIED",
    }


def require_fresh_report(output: Path) -> None:
    try:
        output.lstat()
    except FileNotFoundError:
        return
    raise FileExistsError("OUTPUT_REPORT_ALREADY_EXISTS")


def write_fresh_report(output: Path, encoded: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".btps-preaudit-",
                                     dir=output.parent) as staged:
        staged.write(encoded)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, output, follow_symlinks=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--recovered-export", type=Path, required=True)
    parser.add_argument("--candidate-commit", required=True)
    parser.add_argument("--protocol-id", default="btps-r1-holdout-200-v1")
    parser.add_argument("--sampling-seed", type=int, default=20261206)
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--output-report", type=Path, default=None, help="Create a new JSON report without replacing files")
    args = parser.parse_args(argv)
    try:
        if args.output_report is not None:
            require_fresh_report(args.output_report)
        report = execute_qualification_automation(
            archive=args.archive,
            recovered=args.recovered_export,
            candidate_commit=args.candidate_commit,
            protocol_id=args.protocol_id,
            sampling_seed=args.sampling_seed,
            database_url=args.database_url,
        )
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as exc:
        print(json.dumps({"status": "REJECTED", "error": str(exc), "release_gate": "BLOCK"}), file=sys.stderr)
        return 1

    encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output_report is not None:
        try:
            write_fresh_report(args.output_report, encoded)
        except OSError as exc:
            print(json.dumps({"status": "REPORT_WRITE_FAILED", "error": str(exc),
                              "database_persisted": report["database_persistence"]["persisted"],
                              "release_gate": "BLOCK"}), file=sys.stderr)
            return 1
    sys.stdout.write(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
