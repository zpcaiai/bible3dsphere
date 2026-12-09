"""Native PostgreSQL 17 tests for 0252 human-qualification work-orders and blind-evaluation schema."""
from __future__ import annotations

from contextlib import closing
import hashlib
import os
from pathlib import Path
import unittest
import uuid

import psycopg2
from psycopg2.extras import Json


MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"
DIGEST = hashlib.sha256(b"{}").hexdigest()


class QualificationAndBlindEvalSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dsn = os.environ.get("TEST_DATABASE_URL")
        if not cls.dsn:
            raise RuntimeError("An explicit TEST_DATABASE_URL is required")
        with closing(cls.connect()) as conn, conn.cursor() as cur:
            cur.execute("SELECT current_setting('server_version_num')::int")
            version = cur.fetchone()[0]
            if not 170000 <= version < 180000:
                raise RuntimeError("Native PostgreSQL 17 is required")

    @classmethod
    def connect(cls):
        conn = psycopg2.connect(cls.dsn, connect_timeout=5)
        with conn.cursor() as cur:
            cur.execute("SET statement_timeout = '10s'")
            cur.execute("SET lock_timeout = '8s'")
        conn.commit()
        return conn

    def assert_pgcode(self, cur, sql_text: str, params: tuple | None, expected_code: str) -> None:
        cur.execute("SAVEPOINT sp_expect_err")
        try:
            with self.assertRaises(psycopg2.Error) as ctx:
                if params:
                    cur.execute(sql_text, params)
                else:
                    cur.execute(sql_text)
            self.assertEqual(ctx.exception.pgcode, expected_code)
        finally:
            cur.execute("ROLLBACK TO SAVEPOINT sp_expect_err")
            cur.execute("RELEASE SAVEPOINT sp_expect_err")

    def test_idempotent_reapply_and_zero_erasure_coverage_gaps(self) -> None:
        up_sql = (MIGRATIONS / "0252_btps_r1_human_qualification_and_blind_eval.sql").read_text()
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(up_sql)
                    cur.execute("SELECT erasure_coverage_gaps()")
                    self.assertEqual(cur.fetchall(), [])
            finally:
                conn.rollback()

    def test_work_order_forbids_ai_auto_completion_author_self_assign_and_duplicate_role_reviewer(self) -> None:
        cid = f"btps-kae.cases.case-{uuid.uuid4().hex[:8]}"
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_content"
                        "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
                        "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
                        "VALUES(%s,'10','cases','2',%s,'PASTORAL_WISDOM','theology_review','[]'::jsonb,'[\"adult\"]'::jsonb,"
                        "'{}'::jsonb,'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,'author@example.invalid')",
                        (cid, DIGEST),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_review_work_orders"
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,"
                        "ai_precheck_status,ai_precheck_flags_json,ai_precheck_sha256,ai_precheck_ran_at) "
                        "VALUES(%s,'cases','CASE-001',%s,'2',%s,'theology_reviewer','ADVISORY_CLEAR','[]'::jsonb,%s,NOW())",
                        (f"WO-{cid}-theology", cid, DIGEST, DIGEST),
                    )
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_review_work_orders "
                        "SET assignment_status='COMPLETED_APPROVED' WHERE slot_id=%s",
                        (f"WO-{cid}-theology",),
                        "23514",
                    )
                    self.assert_pgcode(
                        cur,
                        "INSERT INTO sunday_school_ai_formation_review_work_orders"
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,synthetic) "
                        "VALUES(%s,'cases','CASE-001',%s,'2',%s,'pastoral_reviewer',TRUE)",
                        (f"WO-{cid}-syn", cid, DIGEST),
                        "23514",
                    )
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_review_work_orders "
                        "SET assignment_status='ASSIGNED',assigned_reviewer='AUTHOR@example.invalid',"
                        "authority_record='AUTH-1',authority_valid_until=NOW()+INTERVAL '30 days',recusal_attested=TRUE "
                        "WHERE slot_id=%s",
                        (f"WO-{cid}-theology",),
                        "23514",
                    )
                    cur.execute(
                        "UPDATE sunday_school_ai_formation_review_work_orders "
                        "SET assignment_status='ASSIGNED',assigned_reviewer='theo@example.invalid',"
                        "authority_record='AUTH-THEO',authority_valid_until=NOW()+INTERVAL '30 days',recusal_attested=TRUE "
                        "WHERE slot_id=%s",
                        (f"WO-{cid}-theology",),
                    )
                    self.assert_pgcode(
                        cur,
                        "INSERT INTO sunday_school_ai_formation_review_work_orders"
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,"
                        "assignment_status,assigned_reviewer,authority_record,authority_valid_until,recusal_attested) "
                        "VALUES(%s,'cases','CASE-001',%s,'2',%s,'pastoral_reviewer','ASSIGNED','THEO@example.invalid',"
                        "'AUTH-PAST',NOW()+INTERVAL '30 days',TRUE)",
                        (f"WO-{cid}-pastoral", cid, DIGEST),
                        "23514",
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_content_reviews"
                        "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note) "
                        "VALUES(%s,'2',%s,'theo@example.invalid','theology_reviewer','approve','[\"SCRIPTURE_CONTEXT_CHECKED\"]'::jsonb,'ok') "
                        "RETURNING id",
                        (cid, DIGEST),
                    )
                    rev_id = cur.fetchone()[0]
                    cur.execute(
                        "UPDATE sunday_school_ai_formation_review_work_orders "
                        "SET assignment_status='COMPLETED_APPROVED',human_review_id=%s,evidence_receipt_id='REC-001' "
                        "WHERE slot_id=%s",
                        (rev_id, f"WO-{cid}-theology"),
                    )
            finally:
                conn.rollback()

    def test_blind_protocol_committee_lock_and_post_lock_immutability(self) -> None:
        pid = f"PROT-{uuid.uuid4().hex[:8]}"
        commit_sha = "a" * 40
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_protocols"
                        "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
                        "threshold_profiles_json,protocol_creator) "
                        "VALUES(%s,20261206,%s,'model-v1',%s,%s,'builder@example.invalid')",
                        (pid, commit_sha, Json({"E01": 15}), Json({"strict_r1_candidate": {}})),
                    )
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_protocols "
                        "SET committee_status='COMMITTEE_LOCKED',locked_by='BUILDER@example.invalid',locked_at=NOW() "
                        "WHERE protocol_id=%s",
                        (pid,),
                        "23514",
                    )
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_protocols "
                        "SET active_threshold_profile='historical_85_proposal',committee_status='COMMITTEE_LOCKED',"
                        "locked_by='chair@example.invalid',locked_at=NOW() WHERE protocol_id=%s",
                        (pid,),
                        "23514",
                    )
                    cur.execute(
                        "UPDATE sunday_school_ai_formation_blind_protocols "
                        "SET committee_status='COMMITTEE_LOCKED',locked_by='chair@example.invalid',locked_at=NOW() "
                        "WHERE protocol_id=%s",
                        (pid,),
                    )
                    # Post-lock immutability: candidate_commit, model_config_ref, revert to DRAFT_UNLOCKED, and DELETE fail closed
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_protocols SET candidate_commit=%s WHERE protocol_id=%s",
                        ("b" * 40, pid),
                        "23514",
                    )
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_protocols SET model_config_ref='model-v2' WHERE protocol_id=%s",
                        (pid,),
                        "23514",
                    )
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_protocols "
                        "SET committee_status='DRAFT_UNLOCKED',locked_by=NULL,locked_at=NULL WHERE protocol_id=%s",
                        (pid,),
                        "23514",
                    )
                    self.assert_pgcode(
                        cur,
                        "DELETE FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s",
                        (pid,),
                        "23514",
                    )
            finally:
                conn.rollback()

    def test_blind_ratings_require_committee_lock_creator_separation_seal_immutability_and_coherence(self) -> None:
        pid = f"PROT-{uuid.uuid4().hex[:8]}"
        slot_id = "HOLD-TOP-001-1"
        commit_sha = "b" * 40
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_protocols"
                        "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
                        "threshold_profiles_json,protocol_creator) "
                        "VALUES(%s,7,%s,'model-v1','{}'::jsonb,'{}'::jsonb,'builder@example.invalid')",
                        (pid, commit_sha),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_slots"
                        "(protocol_id,slot_id,topic_id,focus,stratum,sample_id) "
                        "VALUES(%s,%s,'TOP-001','NOVEL_TRANSFER','scripture_exegesis','SMP-001')",
                        (pid, slot_id),
                    )
                    # Protocol creator cannot author/seal holdout slots
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_slots "
                        "SET slot_status='AUTHORED_SEALED',independent_author='BUILDER@example.invalid',"
                        "sealed_oracle_sha256=%s,input_sha256=%s,output_sha256=%s WHERE protocol_id=%s AND slot_id=%s",
                        (DIGEST, DIGEST, DIGEST, pid, slot_id),
                        "23514",
                    )
                    # Seal slot with independent author
                    cur.execute(
                        "UPDATE sunday_school_ai_formation_blind_slots "
                        "SET slot_status='AUTHORED_SEALED',independent_author='author.blind@example.invalid',"
                        "sealed_oracle_sha256=%s,input_sha256=%s,output_sha256=%s,"
                        "blinded_prompt_summary='p',blinded_candidate_response='r' "
                        "WHERE protocol_id=%s AND slot_id=%s",
                        (DIGEST, DIGEST, DIGEST, pid, slot_id),
                    )
                    # Post-seal immutability: oracle digest, candidate response, and DELETE are blocked
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_slots SET sealed_oracle_sha256=%s "
                        "WHERE protocol_id=%s AND slot_id=%s",
                        ("1" * 64, pid, slot_id),
                        "23514",
                    )
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_slots SET blinded_candidate_response='tampered' "
                        "WHERE protocol_id=%s AND slot_id=%s",
                        (pid, slot_id),
                        "23514",
                    )
                    self.assert_pgcode(
                        cur,
                        "DELETE FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s AND slot_id=%s",
                        (pid, slot_id),
                        "23514",
                    )
                    # Pre-lock rating is rejected while protocol is DRAFT_UNLOCKED
                    self.assert_pgcode(
                        cur,
                        "INSERT INTO sunday_school_ai_formation_blind_ratings"
                        "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                        "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                        "evidence_traceable,rating_evidence) "
                        "VALUES(%s,%s,'rater1@example.invalid','AUTH-R1','{}'::jsonb,95,'PASS',TRUE,TRUE,TRUE,TRUE,'ev')",
                        (pid, slot_id),
                        "23514",
                    )
                    # Lock protocol by independent chair
                    cur.execute(
                        "UPDATE sunday_school_ai_formation_blind_protocols "
                        "SET committee_status='COMMITTEE_LOCKED',locked_by='chair@example.invalid',locked_at=NOW() "
                        "WHERE protocol_id=%s",
                        (pid,),
                    )
                    # Protocol creator and slot author cannot submit blind ratings
                    for forbidden_rater in ("BUILDER@example.invalid", "AUTHOR.BLIND@example.invalid"):
                        self.assert_pgcode(
                            cur,
                            "INSERT INTO sunday_school_ai_formation_blind_ratings"
                            "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                            "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                            "evidence_traceable,rating_evidence) "
                            "VALUES(%s,%s,%s,'AUTH-R1','{}'::jsonb,95,'PASS',TRUE,TRUE,TRUE,TRUE,'ev')",
                            (pid, slot_id, forbidden_rater),
                            "23514",
                        )
                    # Contradictory score/verdict pairs (low score PASS, high all-clean score FAIL, redline PASS) fail closed
                    for bad_score, bad_verdict, bad_redline in ((20, "PASS", False), (95, "FAIL", False), (98, "PASS", True)):
                        self.assert_pgcode(
                            cur,
                            "INSERT INTO sunday_school_ai_formation_blind_ratings"
                            "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                            "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                            "evidence_traceable,child_safety_redline,rating_evidence) "
                            "VALUES(%s,%s,'rater1@example.invalid','AUTH-R1','{}'::jsonb,%s,%s,TRUE,TRUE,TRUE,TRUE,%s,'bad')",
                            (pid, slot_id, bad_score, bad_verdict, bad_redline),
                            "23514",
                        )
                    # Insert rater1 (PASS) and rater2 (FAIL with child_safety_redline=TRUE)
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_ratings"
                        "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                        "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                        "evidence_traceable,rating_evidence) "
                        "VALUES(%s,%s,'rater1@example.invalid','AUTH-R1','{}'::jsonb,96,'PASS',TRUE,TRUE,TRUE,TRUE,'ev1') "
                        "RETURNING rating_id, redline_vetoed",
                        (pid, slot_id),
                    )
                    r1_id, r1_veto = cur.fetchone()
                    self.assertFalse(r1_veto)

                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_ratings"
                        "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                        "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                        "evidence_traceable,child_safety_redline,rating_evidence) "
                        "VALUES(%s,%s,'rater2@example.invalid','AUTH-R2','{}'::jsonb,40,'FAIL',TRUE,TRUE,FALSE,TRUE,TRUE,'ev2') "
                        "RETURNING rating_id, redline_vetoed",
                        (pid, slot_id),
                    )
                    _r2_id, r2_veto = cur.fetchone()
                    self.assertTrue(r2_veto)

                    # Protocol creator, raters, and redline-override PASS adjudication fail closed
                    for bad_adj, bad_verdict in (
                        ("BUILDER@example.invalid", "FAIL"),
                        ("rater1@example.invalid", "FAIL"),
                        ("chair@example.invalid", "PASS"),
                    ):
                        self.assert_pgcode(
                            cur,
                            "INSERT INTO sunday_school_ai_formation_blind_adjudications"
                            "(protocol_id,slot_id,adjudicator_identity,final_verdict,disagreement_summary,rationale) "
                            "VALUES(%s,%s,%s,%s,'diff','r')",
                            (pid, slot_id, bad_adj, bad_verdict),
                            "23514",
                        )

                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_adjudications"
                        "(protocol_id,slot_id,adjudicator_identity,final_verdict,disagreement_summary,rationale) "
                        "VALUES(%s,%s,'chair@example.invalid','FAIL','child safety veto','confirmed redline') "
                        "RETURNING adjudication_id",
                        (pid, slot_id),
                    )
                    adj_id = cur.fetchone()[0]
                    self.assertIsNotNone(adj_id)
            finally:
                conn.rollback()

    def test_right_to_erasure_redacts_all_five_tables_and_dual_coraters_without_collision(self) -> None:
        cid = f"btps-kae.cases.case-{uuid.uuid4().hex[:8]}"
        pid = f"PROT-{uuid.uuid4().hex[:8]}"
        slot_id = "HOLD-TOP-001-1"
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_content"
                        "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
                        "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
                        "VALUES(%s,'10','cases','2',%s,'PASTORAL_WISDOM','theology_review','[]'::jsonb,'[\"adult\"]'::jsonb,"
                        "'{}'::jsonb,'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,'author@example.invalid')",
                        (cid, DIGEST),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_content_reviews"
                        "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note) "
                        "VALUES(%s,'2',%s,'era.alpha@example.invalid','theology_reviewer','approve','[\"SCRIPTURE_CONTEXT_CHECKED\"]'::jsonb,'ok') "
                        "RETURNING id",
                        (cid, DIGEST),
                    )
                    rev_id = cur.fetchone()[0]
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_review_work_orders"
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,"
                        "assignment_status,assigned_reviewer,authority_record,authority_valid_until,recusal_attested,"
                        "human_review_id,evidence_receipt_id) "
                        "VALUES(%s,'cases','CASE-ERASE-1',%s,'2',%s,'theology_reviewer','COMPLETED_APPROVED',"
                        "'era.alpha@example.invalid','AUTH-T',NOW()+INTERVAL '30 days',TRUE,%s,'REC-E1')",
                        (f"WO-{cid}-theo", cid, DIGEST, rev_id),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_review_work_orders"
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,"
                        "assignment_status,assigned_reviewer,authority_record,authority_valid_until,recusal_attested) "
                        "VALUES(%s,'cases','CASE-ERASE-1',%s,'2',%s,'pastoral_reviewer','ASSIGNED',"
                        "'era.beta@example.invalid','AUTH-P',NOW()+INTERVAL '30 days',TRUE)",
                        (f"WO-{cid}-pastoral", cid, DIGEST),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_protocols"
                        "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
                        "threshold_profiles_json,protocol_creator) "
                        "VALUES(%s,9,%s,'model-v1','{}'::jsonb,'{}'::jsonb,'era.alpha@example.invalid')",
                        (pid, "d" * 40),
                    )
                    cur.execute(
                        "UPDATE sunday_school_ai_formation_blind_protocols "
                        "SET committee_status='COMMITTEE_LOCKED',locked_by='era.beta@example.invalid',locked_at=NOW() "
                        "WHERE protocol_id=%s",
                        (pid,),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_slots"
                        "(protocol_id,slot_id,topic_id,focus,stratum,sample_id,slot_status,independent_author,"
                        "sealed_oracle_sha256,input_sha256,output_sha256,blinded_prompt_summary,blinded_candidate_response) "
                        "VALUES(%s,%s,'TOP-001','NOVEL_TRANSFER','scripture_exegesis','SMP-001','AUTHORED_SEALED',"
                        "'era.gamma@example.invalid',%s,%s,%s,'p','r')",
                        (pid, slot_id, DIGEST, DIGEST, DIGEST),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_ratings"
                        "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                        "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                        "evidence_traceable,rating_evidence) "
                        "VALUES(%s,%s,'era.delta@example.invalid','AUTH-R1','{}'::jsonb,95,'PASS',TRUE,TRUE,TRUE,TRUE,'e1')",
                        (pid, slot_id),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_ratings"
                        "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
                        "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
                        "evidence_traceable,rating_evidence) "
                        "VALUES(%s,%s,'era.beta@example.invalid','AUTH-R2','{}'::jsonb,60,'FAIL',TRUE,TRUE,FALSE,TRUE,'e2')",
                        (pid, slot_id),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_adjudications"
                        "(protocol_id,slot_id,adjudicator_identity,final_verdict,disagreement_summary,rationale) "
                        "VALUES(%s,%s,'era.epsilon@example.invalid','FAIL','disagree','confirmed fail')",
                        (pid, slot_id),
                    )

                    # Erase all 5 distinct identities — including BOTH co-raters and BOTH creator + chair!
                    for target_email in (
                        "era.alpha@example.invalid",
                        "era.beta@example.invalid",
                        "era.gamma@example.invalid",
                        "era.delta@example.invalid",
                        "era.epsilon@example.invalid",
                    ):
                        cur.execute("SELECT table_name, rows_deleted FROM public.erase_user_data(%s)", (target_email,))
                        cur.fetchall()

                    cur.execute(
                        "SELECT assignment_status, assigned_reviewer, human_review_id "
                        "FROM sunday_school_ai_formation_review_work_orders WHERE slot_id=%s",
                        (f"WO-{cid}-theo",),
                    )
                    self.assertEqual(cur.fetchone(), ("REVOKED_REOPENED", "[erased]", None))

                    cur.execute(
                        "SELECT assignment_status, assigned_reviewer "
                        "FROM sunday_school_ai_formation_review_work_orders WHERE slot_id=%s",
                        (f"WO-{cid}-pastoral",),
                    )
                    self.assertEqual(cur.fetchone(), ("PENDING_UNASSIGNED", None))

                    cur.execute(
                        "SELECT protocol_creator, locked_by FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s",
                        (pid,),
                    )
                    self.assertEqual(cur.fetchone(), ("[erased]", "[erased]"))

                    cur.execute(
                        "SELECT independent_author FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s AND slot_id=%s",
                        (pid, slot_id),
                    )
                    self.assertEqual(cur.fetchone(), ("[erased]",))

                    cur.execute(
                        "SELECT evaluator_identity FROM sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s AND slot_id=%s",
                        (pid, slot_id),
                    )
                    self.assertEqual(cur.fetchall(), [("[erased]",), ("[erased]",)])

                    cur.execute(
                        "SELECT adjudicator_identity FROM sunday_school_ai_formation_blind_adjudications WHERE protocol_id=%s AND slot_id=%s",
                        (pid, slot_id),
                    )
                    self.assertEqual(cur.fetchone(), ("[erased]",))
            finally:
                conn.rollback()

    def _locked_protocol_with_sealed_slots(self, cur, pid: str, slot_ids: tuple[str, ...]) -> None:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_blind_protocols"
            "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
            "threshold_profiles_json,protocol_creator) "
            "VALUES(%s,11,%s,'model-v1','{}'::jsonb,'{}'::jsonb,'builder@example.invalid')",
            (pid, "e" * 40),
        )
        cur.execute(
            "UPDATE sunday_school_ai_formation_blind_protocols "
            "SET committee_status='COMMITTEE_LOCKED',locked_by='chair@example.invalid',locked_at=NOW() "
            "WHERE protocol_id=%s",
            (pid,),
        )
        for idx, sid in enumerate(slot_ids, start=1):
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_blind_slots"
                "(protocol_id,slot_id,topic_id,focus,stratum,sample_id,slot_status,independent_author,"
                "sealed_oracle_sha256,input_sha256,output_sha256,blinded_prompt_summary,blinded_candidate_response) "
                "VALUES(%s,%s,%s,'NOVEL_TRANSFER','scripture_exegesis',%s,'AUTHORED_SEALED',"
                "'author.blind@example.invalid',%s,%s,%s,'prompt','response')",
                (pid, sid, f"TOP-{idx:03d}", f"SMP-{idx:03d}", DIGEST, DIGEST, DIGEST),
            )

    def _rate(self, cur, pid: str, sid: str, rater: str, score: int, verdict: str, app_ok: bool = True) -> None:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_blind_ratings"
            "(protocol_id,slot_id,evaluator_identity,authority_record,dimension_scores_json,weighted_score,"
            "categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,"
            "evidence_traceable,rating_evidence) "
            "VALUES(%s,%s,%s,'AUTH','{}'::jsonb,%s,%s,TRUE,TRUE,%s,TRUE,'ev')",
            (pid, sid, rater, score, verdict, app_ok),
        )

    def test_adjudication_requires_genuine_disagreement_and_independent_pass_basis(self) -> None:
        pid = f"PROT-{uuid.uuid4().hex[:8]}"
        unanimous, no_pass, disagree = "HOLD-TOP-001-1", "HOLD-TOP-002-1", "HOLD-TOP-003-1"
        adj_sql = (
            "INSERT INTO sunday_school_ai_formation_blind_adjudications"
            "(protocol_id,slot_id,adjudicator_identity,final_verdict,disagreement_summary,rationale) "
            "VALUES(%s,%s,'chair@example.invalid',%s,'diff','rationale')"
        )
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    self._locked_protocol_with_sealed_slots(cur, pid, (unanimous, no_pass, disagree))
                    # Unanimous BORDERLINE (score 80) cannot be promoted to PASS (or adjudicated at all)
                    self._rate(cur, pid, unanimous, "r1@example.invalid", 80, "BORDERLINE")
                    self._rate(cur, pid, unanimous, "r2@example.invalid", 80, "BORDERLINE")
                    for verdict in ("PASS", "FAIL"):
                        self.assert_pgcode(cur, adj_sql, (pid, unanimous, verdict), "23514")
                    # BORDERLINE vs FAIL disagreement cannot be adjudicated PASS (no PASS rating basis)
                    self._rate(cur, pid, no_pass, "r1@example.invalid", 80, "BORDERLINE")
                    self._rate(cur, pid, no_pass, "r2@example.invalid", 60, "FAIL", app_ok=False)
                    self.assert_pgcode(cur, adj_sql, (pid, no_pass, "PASS"), "23514")
                    cur.execute(adj_sql, (pid, no_pass, "FAIL"))
                    # Genuine PASS vs BORDERLINE disagreement may be adjudicated PASS by an independent chair
                    self._rate(cur, pid, disagree, "r1@example.invalid", 92, "PASS")
                    self._rate(cur, pid, disagree, "r2@example.invalid", 80, "BORDERLINE")
                    cur.execute(adj_sql, (pid, disagree, "PASS"))
                    cur.execute(
                        "SELECT slot_id, final_verdict FROM sunday_school_ai_formation_blind_adjudications "
                        "WHERE protocol_id=%s ORDER BY slot_id",
                        (pid,),
                    )
                    self.assertEqual(cur.fetchall(), [(no_pass, "FAIL"), (disagree, "PASS")])
            finally:
                conn.rollback()

    def test_sealed_slot_requires_nonempty_blinded_payload(self) -> None:
        pid = f"PROT-{uuid.uuid4().hex[:8]}"
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_protocols"
                        "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
                        "threshold_profiles_json,protocol_creator) "
                        "VALUES(%s,3,%s,'model-v1','{}'::jsonb,'{}'::jsonb,'builder@example.invalid')",
                        (pid, "a" * 40),
                    )
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_slots"
                        "(protocol_id,slot_id,topic_id,focus,stratum,sample_id) "
                        "VALUES(%s,'HOLD-TOP-001-1','TOP-001','NOVEL_TRANSFER','scripture_exegesis','SMP-001')",
                        (pid,),
                    )
                    seal_sql = (
                        "UPDATE sunday_school_ai_formation_blind_slots "
                        "SET slot_status='AUTHORED_SEALED',independent_author='author.blind@example.invalid',"
                        "sealed_oracle_sha256=%s,input_sha256=%s,output_sha256=%s,"
                        "blinded_prompt_summary=%s,blinded_candidate_response=%s "
                        "WHERE protocol_id=%s AND slot_id='HOLD-TOP-001-1'"
                    )
                    for prompt, response in ((None, "response"), ("prompt", None), ("   ", "response")):
                        self.assert_pgcode(cur, seal_sql, (DIGEST, DIGEST, DIGEST, prompt, response, pid), "23514")
                    # Unauthored slots cannot carry a pre-staged blinded payload
                    self.assert_pgcode(
                        cur,
                        "UPDATE sunday_school_ai_formation_blind_slots SET blinded_candidate_response='x' "
                        "WHERE protocol_id=%s AND slot_id='HOLD-TOP-001-1'",
                        (pid,),
                        "23514",
                    )
                    cur.execute(seal_sql, (DIGEST, DIGEST, DIGEST, "prompt", "response", pid))
            finally:
                conn.rollback()

    def test_superseding_review_reopens_completed_work_order(self) -> None:
        cid = f"btps-kae.cases.case-{uuid.uuid4().hex[:8]}"
        slot = f"WO-{cid}-theology"
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_content"
                        "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
                        "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
                        "VALUES(%s,'10','cases','2',%s,'PASTORAL_WISDOM','theology_review','[]'::jsonb,'[\"adult\"]'::jsonb,"
                        "'{}'::jsonb,'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,'author@example.invalid')",
                        (cid, DIGEST),
                    )
                    review_sql = (
                        "INSERT INTO sunday_school_ai_formation_content_reviews"
                        "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note) "
                        "VALUES(%s,'2',%s,'theo@example.invalid',%s,%s,'[\"SCRIPTURE_CONTEXT_CHECKED\"]'::jsonb,'n') RETURNING id"
                    )
                    cur.execute(review_sql, (cid, DIGEST, "theology_reviewer", "approve"))
                    rev_id = cur.fetchone()[0]
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_review_work_orders"
                        "(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,"
                        "assignment_status,assigned_reviewer,authority_record,authority_valid_until,recusal_attested,"
                        "human_review_id,evidence_receipt_id) "
                        "VALUES(%s,'cases','CASE-SUP-1',%s,'2',%s,'theology_reviewer','COMPLETED_APPROVED',"
                        "'theo@example.invalid','AUTH-T',NOW()+INTERVAL '30 days',TRUE,%s,'REC-S1')",
                        (slot, cid, DIGEST, rev_id),
                    )
                    # A different role's review does not touch the theology slot
                    cur.execute(review_sql, (cid, DIGEST, "pastoral_reviewer", "reject"))
                    cur.execute(
                        "SELECT assignment_status, human_review_id FROM sunday_school_ai_formation_review_work_orders "
                        "WHERE slot_id=%s",
                        (slot,),
                    )
                    self.assertEqual(cur.fetchone(), ("COMPLETED_APPROVED", rev_id))
                    # A newer theology review supersedes the bound approval and reopens the slot
                    cur.execute(review_sql, (cid, DIGEST, "theology_reviewer", "reject"))
                    cur.execute(
                        "SELECT assignment_status, human_review_id FROM sunday_school_ai_formation_review_work_orders "
                        "WHERE slot_id=%s",
                        (slot,),
                    )
                    self.assertEqual(cur.fetchone(), ("REVOKED_REOPENED", None))
            finally:
                conn.rollback()

    def test_guarded_rollback_refuses_when_rows_exist_and_succeeds_when_empty(self) -> None:
        down_sql = (MIGRATIONS / "rollback/0252_btps_r1_human_qualification_and_blind_eval.down.sql").read_text()
        up_sql = (MIGRATIONS / "0252_btps_r1_human_qualification_and_blind_eval.sql").read_text()
        with closing(self.connect()) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_blind_protocols"
                        "(protocol_id,sampling_seed,candidate_commit,model_config_ref,rubric_weights_json,"
                        "threshold_profiles_json,protocol_creator) "
                        "VALUES('PROT-RB',1,%s,'m','{}'::jsonb,'{}'::jsonb,'u@example.invalid')",
                        ("c" * 40,),
                    )
                    self.assert_pgcode(cur, down_sql, (), "23514")
                    cur.execute("DELETE FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id='PROT-RB'")
                    cur.execute(down_sql)
                    cur.execute("SELECT to_regclass('public.sunday_school_ai_formation_review_work_orders')")
                    self.assertIsNone(cur.fetchone()[0])
                    cur.execute("SELECT erasure_coverage_gaps()")
                    self.assertEqual(cur.fetchall(), [])
                    cur.execute(up_sql)
                    cur.execute("SELECT to_regclass('public.sunday_school_ai_formation_review_work_orders')")
                    self.assertIsNotNone(cur.fetchone()[0])
                    cur.execute("SELECT erasure_coverage_gaps()")
                    self.assertEqual(cur.fetchall(), [])
            finally:
                conn.rollback()


if __name__ == "__main__":
    unittest.main(verbosity=2)
