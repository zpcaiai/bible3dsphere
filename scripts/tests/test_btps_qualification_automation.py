"""Real archive + PostgreSQL 17.5 tests for scripts/run_btps_qualification_automation.py."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import psycopg2

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import run_btps_qualification_automation as automation

ARCHIVE = Path(
    os.environ.get("BTPS_V110_ARCHIVE", "/Users/stephen/Downloads/BTPS-Complete-Codex-Skills-v1.1.0.zip")
)
RECOVERED = Path(
    os.environ.get(
        "BTPS_RECOVERED_EXPORT",
        "/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110/db-original-207.json",
    )
)
COMMIT_SHA = "0ca6fef2e5f879562013ad655437d8071460b0ec"


class QualificationAutomationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not ARCHIVE.is_file() or not RECOVERED.is_file():
            raise RuntimeError("Pinned BTPS v1.1.0 archive and recovered 207-payload export are required")
        cls.report = automation.execute_qualification_automation(
            archive=ARCHIVE,
            recovered=RECOVERED,
            candidate_commit=COMMIT_SHA,
        )

    def test_preaudits_exact_4135_five_role_slots_with_zero_fabricated_approvals(self) -> None:
        wo = self.report["five_role_work_orders"]
        self.assertEqual(wo["total_slots"], 4135)
        self.assertEqual(wo["logical_assets"], 827)
        self.assertEqual(wo["case_subset_slots"], 1500)
        self.assertEqual(wo["ai_prechecked_slots"], 4135)
        self.assertEqual(wo["advisory_clear_slots"] + wo["advisory_risk_flagged_slots"], 4135)
        self.assertEqual(wo["human_approved_slots"], 0)
        self.assertTrue(wo["ai_advisory_only"])
        self.assertFalse(wo["counts_as_human_approval"])
        # 107 historical topics (100) + legacy-character-profiles (7) omit publication_allowed
        self.assertEqual(wo["flag_code_counts"]["MISSING_PUBLICATION_ALLOWED_FLAG"], 107)

    def test_materializes_exact_200_stratified_blind_slots_in_not_run_state(self) -> None:
        be = self.report["independent_blind_evaluation"]
        self.assertEqual(be["total_slots"], 200)
        self.assertEqual(
            be["strata_actual"],
            {
                "scripture_exegesis": 50,
                "life_application": 50,
                "grace_responsibility": 30,
                "pastoral_misuse": 30,
                "child_youth": 20,
                "controversy_uncertainty": 20,
            },
        )
        self.assertEqual(be["authored_slots"], 0)
        self.assertEqual(be["human_rated_slots"], 0)
        self.assertEqual(be["gate_verdict"], "NOT_RUN")
        self.assertEqual(self.report["release_gate"], "BLOCK")
        self.assertEqual(self.report["certification"], "NOT_CERTIFIED")

    def test_deterministic_reproducibility_across_repeated_runs(self) -> None:
        second = automation.execute_qualification_automation(
            archive=ARCHIVE,
            recovered=RECOVERED,
            candidate_commit=COMMIT_SHA,
        )
        self.assertEqual(
            self.report["five_role_work_orders"]["work_orders_preaudit_sha256"],
            second["five_role_work_orders"]["work_orders_preaudit_sha256"],
        )
        self.assertEqual(
            self.report["independent_blind_evaluation"]["blind_slots_sha256"],
            second["independent_blind_evaluation"]["blind_slots_sha256"],
        )

    def test_rejects_invalid_commit_sha_or_missing_archive_with_nonzero_cli_exit(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "scripts/run_btps_qualification_automation.py"),
                "--archive",
                str(ARCHIVE),
                "--recovered-export",
                str(RECOVERED),
                "--candidate-commit",
                "not-a-valid-sha",
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 1)
        err = json.loads(proc.stderr)
        self.assertEqual(err["status"], "REJECTED")
        self.assertEqual(err["release_gate"], "BLOCK")

    def test_cli_writes_verified_report_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "preaudit-report.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(REPO_ROOT / "scripts/run_btps_qualification_automation.py"),
                    "--archive",
                    str(ARCHIVE),
                    "--recovered-export",
                    str(RECOVERED),
                    "--candidate-commit",
                    COMMIT_SHA,
                    "--output-report",
                    str(out_file),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            saved = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["five_role_work_orders"]["ai_prechecked_slots"], 4135)
            self.assertEqual(saved["independent_blind_evaluation"]["total_slots"], 200)

    def test_persists_all_4135_work_orders_and_200_blind_slots_idempotently_into_pg17(self) -> None:
        dsn = os.environ.get("TEST_DATABASE_URL")
        if not dsn:
            raise RuntimeError("TEST_DATABASE_URL is required for native PG17 persistence verification")
        first = automation.execute_qualification_automation(
            archive=ARCHIVE,
            recovered=RECOVERED,
            candidate_commit=COMMIT_SHA,
            database_url=dsn,
        )
        second = automation.execute_qualification_automation(
            archive=ARCHIVE,
            recovered=RECOVERED,
            candidate_commit=COMMIT_SHA,
            database_url=dsn,
        )
        for res in (first, second):
            dbp = res["database_persistence"]
            self.assertTrue(dbp["persisted"])
            self.assertGreater(dbp["pg_backend_pid"], 0)
            self.assertEqual(dbp["work_orders_persisted"], 4135)
            self.assertEqual(dbp["work_orders_prechecked"], 4135)
            self.assertEqual(dbp["work_orders_human_approved"], 0)
            self.assertEqual(dbp["blind_slots_persisted"], 200)
            self.assertEqual(dbp["blind_ratings_count"], 0)

        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
            cur.execute("SELECT required_role, COUNT(*) FROM sunday_school_ai_formation_review_work_orders GROUP BY 1")
            role_counts = dict(cur.fetchall())
            self.assertEqual(
                role_counts,
                {
                    "theology_reviewer": 827,
                    "pastoral_reviewer": 827,
                    "child_safety_reviewer": 827,
                    "rights_reviewer": 827,
                    "content_reviewer": 827,
                },
            )
            cur.execute(
                "SELECT stratum, COUNT(*) FROM sunday_school_ai_formation_blind_slots "
                "WHERE protocol_id='btps-r1-holdout-200-v1' GROUP BY 1"
            )
            strata_counts = dict(cur.fetchall())
            self.assertEqual(
                strata_counts,
                {
                    "scripture_exegesis": 50,
                    "life_application": 50,
                    "grace_responsibility": 30,
                    "pastoral_misuse": 30,
                    "child_youth": 20,
                    "controversy_uncertainty": 20,
                },
            )

    def test_locked_protocol_refuses_commit_or_model_overwrite_and_allows_exact_idempotent_rerun(self) -> None:
        dsn = os.environ.get("TEST_DATABASE_URL")
        if not dsn:
            raise RuntimeError("TEST_DATABASE_URL is required for native PG17 lock-protection verification")
        pid = "btps-r1-locked-guard-test"
        automation.execute_qualification_automation(
            archive=ARCHIVE,
            recovered=RECOVERED,
            candidate_commit=COMMIT_SHA,
            protocol_id=pid,
            database_url=dsn,
        )
        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_blind_protocols "
                "SET committee_status='COMMITTEE_LOCKED',locked_by='chair@example.invalid',locked_at=NOW() "
                "WHERE protocol_id=%s RETURNING locked_at",
                (pid,),
            )
            locked_at_before = cur.fetchone()[0]
            conn.commit()

        # Idempotent rerun with identical commit & model_config_ref succeeds without touching locked_at
        same_res = automation.execute_qualification_automation(
            archive=ARCHIVE,
            recovered=RECOVERED,
            candidate_commit=COMMIT_SHA,
            protocol_id=pid,
            database_url=dsn,
        )
        self.assertEqual(same_res["independent_blind_evaluation"]["committee_status"], "COMMITTEE_LOCKED")
        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT candidate_commit, locked_at FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s",
                (pid,),
            )
            self.assertEqual(cur.fetchone(), (COMMIT_SHA, locked_at_before))

        # Attempting to overwrite a COMMITTEE_LOCKED protocol with a different commit SHA fails closed
        with self.assertRaises(ValueError):
            automation.execute_qualification_automation(
                archive=ARCHIVE,
                recovered=RECOVERED,
                candidate_commit="f" * 40,
                protocol_id=pid,
                database_url=dsn,
            )

    def test_draft_protocol_with_sealed_slot_refuses_rewrite_and_failed_rerun_leaves_db_unchanged(self) -> None:
        dsn = os.environ.get("TEST_DATABASE_URL")
        if not dsn:
            raise RuntimeError("TEST_DATABASE_URL is required for native PG17 pre-commit invariant verification")
        pid = "btps-r1-draft-sealed-guard-test"
        automation.execute_qualification_automation(
            archive=ARCHIVE,
            recovered=RECOVERED,
            candidate_commit=COMMIT_SHA,
            protocol_id=pid,
            database_url=dsn,
        )
        sentinel_ts = "2000-01-01T00:00:00+00:00"
        digest = "a" * 64
        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_blind_slots "
                "SET slot_status='AUTHORED_SEALED',independent_author='holdout.author@example.invalid',"
                "sealed_oracle_sha256=%s,input_sha256=%s,output_sha256=%s,"
                "blinded_prompt_summary='sealed prompt',blinded_candidate_response='sealed response' "
                "WHERE protocol_id=%s AND slot_id=(SELECT min(slot_id) FROM sunday_school_ai_formation_blind_slots "
                "WHERE protocol_id=%s)",
                (digest, digest, digest, pid, pid),
            )
            self.assertEqual(cur.rowcount, 1)
            cur.execute(
                "UPDATE sunday_school_ai_formation_review_work_orders SET ai_precheck_ran_at=%s "
                "WHERE slot_id=(SELECT min(slot_id) FROM sunday_school_ai_formation_review_work_orders)",
                (sentinel_ts,),
            )
            conn.commit()

        # Different candidate commit on a DRAFT protocol that already has a sealed slot -> refused, nothing written
        with self.assertRaises(ValueError):
            automation.execute_qualification_automation(
                archive=ARCHIVE,
                recovered=RECOVERED,
                candidate_commit="e" * 40,
                protocol_id=pid,
                database_url=dsn,
            )
        # Same candidate commit still violates bs_authored==0; the check now runs before commit -> rolled back
        with self.assertRaises(ValueError):
            automation.execute_qualification_automation(
                archive=ARCHIVE,
                recovered=RECOVERED,
                candidate_commit=COMMIT_SHA,
                protocol_id=pid,
                database_url=dsn,
            )
        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT candidate_commit, committee_status FROM sunday_school_ai_formation_blind_protocols "
                "WHERE protocol_id=%s",
                (pid,),
            )
            self.assertEqual(cur.fetchone(), (COMMIT_SHA, "DRAFT_UNLOCKED"))
            cur.execute(
                "SELECT ai_precheck_ran_at = %s::timestamptz FROM sunday_school_ai_formation_review_work_orders "
                "WHERE slot_id=(SELECT min(slot_id) FROM sunday_school_ai_formation_review_work_orders)",
                (sentinel_ts,),
            )
            self.assertTrue(cur.fetchone()[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
