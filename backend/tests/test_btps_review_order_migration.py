"""Native review-order contract; run directly against an operator-prepared PG17 DB.

Preparation deliberately belongs to the operator, so baseline execution exercises
the existing database rather than silently installing the candidate migration.
"""

import os
from contextlib import closing
import hashlib
import json
from pathlib import Path
import threading
import time
import unittest
import uuid

import psycopg2


CONTENT = "sunday_school_ai_formation_content"
REVIEWS = "sunday_school_ai_formation_content_reviews"
OWNER = "btps-s02-native-fixture"
DIGEST = hashlib.sha256(b"{}").hexdigest()
MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


class ReviewOrderMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = os.environ.get("TEST_DATABASE_URL")
        if not cls.dsn:
            raise RuntimeError("An explicit TEST_DATABASE_URL is required")
        with closing(cls.connect()) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_database(), current_setting('server_version_num')::int")
                database, version = cur.fetchone()
                if database not in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"}:
                    raise RuntimeError("Refusing an unqualified database")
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

    def setUp(self):
        self.content_id = "btps-s02-native-" + uuid.uuid4().hex
        self.conn = self.connect()
        with self.conn.cursor() as cur:
            self.insert_content(cur, self.content_id)
        self.conn.commit()

    def tearDown(self):
        self.conn.rollback()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    f"DELETE FROM {CONTENT} WHERE id=%s AND version='1' AND created_by=%s",
                    (self.content_id, OWNER),
                )
                self.assertEqual(cur.rowcount, 1, "Owned content cleanup must be exact")
            self.conn.commit()
        finally:
            self.conn.close()

    @staticmethod
    def insert_content(cur, content_id):
        cur.execute(
            f"""INSERT INTO {CONTENT}
            (id,batch_id,content_kind,version,authority_level,review_status,
             age_bands_json,content_json,created_by,content_sha256)
            VALUES (%s,'01','btps-native-fixture','1','PRODUCT_DEFAULT',
                    'theology_review','[\"adult\"]','{{}}',%s,%s)""",
            (content_id, OWNER, DIGEST),
        )

    def insert_review(self, cur, *, digest=DIGEST, decision="approve", extra_seq=None):
        columns = "content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json"
        values = [self.content_id, "1", digest, "reviewer@example.invalid", "theology_reviewer", decision, "[]"]
        if extra_seq is not None:
            columns += ",event_seq"
            values.append(extra_seq)
        cur.execute(
            f"INSERT INTO {REVIEWS} ({columns}) VALUES ({','.join(['%s'] * len(values))}) "
            "RETURNING id,event_seq,created_at",
            values,
        )
        return cur.fetchone()

    def counter(self, cur):
        cur.execute(f"SELECT review_event_seq_counter FROM {CONTENT} WHERE id=%s AND version='1'", (self.content_id,))
        return cur.fetchone()[0]

    def rejected(self, cur, statement, params, sqlstate):
        cur.execute("SAVEPOINT expected_rejection")
        try:
            with self.assertRaises(psycopg2.Error) as caught:
                cur.execute(statement, params)
            self.assertEqual(caught.exception.pgcode, sqlstate)
        finally:
            cur.execute("ROLLBACK TO SAVEPOINT expected_rejection")

    def test_server_assigns_sequence_and_freezes_event_bindings(self):
        with self.conn.cursor() as cur:
            self.assertEqual(self.counter(cur), 0)
            first_id, first_seq, _ = self.insert_review(cur)
            second_id, second_seq, _ = self.insert_review(cur, decision="reject")
            self.assertEqual((first_seq, second_seq, self.counter(cur)), (1, 2, 2))
            supplied = f"""INSERT INTO {REVIEWS}
                (content_id,content_version,content_sha256,reviewer_email,reviewer_role,
                 decision,reason_codes_json,event_seq)
                VALUES (%s,'1',%s,'reviewer@example.invalid','theology_reviewer','approve','[]',99)"""
            self.rejected(cur, supplied, (self.content_id, DIGEST), "23514")
            for column, value in (
                ("id", str(uuid.uuid4())), ("content_id", self.content_id + "-other"),
                ("content_version", "2"), ("content_sha256", "b" * 64),
                ("reviewer_email", "other@example.invalid"), ("reviewer_role", "rights_reviewer"),
                ("decision", "request_changes"), ("reason_codes_json", '["changed"]'),
                ("note", "rewritten event"), ("event_seq", 90),
                ("created_at", "2000-01-01T00:00:00Z"),
            ):
                with self.subTest(immutable=column):
                    self.rejected(cur, f"UPDATE {REVIEWS} SET {column}=%s WHERE id=%s", (value, first_id), "23514")
            self.rejected(cur, f"UPDATE {CONTENT} SET review_event_seq_counter=1 WHERE id=%s", (self.content_id,), "23514")
            self.rejected(cur, f"UPDATE {CONTENT} SET review_event_seq_counter=-1 WHERE id=%s", (self.content_id,), "23514")
            self.rejected(cur, f"UPDATE {CONTENT} SET review_event_seq_counter=NULL WHERE id=%s", (self.content_id,), "23502")
            cur.execute(f"UPDATE {REVIEWS} SET event_seq=event_seq WHERE id=%s", (second_id,))
            mismatched = f"""INSERT INTO {REVIEWS}
                (content_id,content_version,content_sha256,reviewer_email,reviewer_role,
                 decision,reason_codes_json)
                VALUES (%s,'1',%s,'reviewer@example.invalid','theology_reviewer','approve','[]')"""
            self.rejected(cur, mismatched, (self.content_id, "b" * 64), "23503")
            self.rejected(cur, mismatched, (self.content_id, None), "23503")
            self.assertEqual(self.counter(cur), 2)
            cur.execute("SAVEPOINT bigint_boundary")
            cur.execute(
                f"UPDATE {CONTENT} SET review_event_seq_counter=%s WHERE id=%s",
                (9223372036854775807, self.content_id),
            )
            self.rejected(cur, mismatched, (self.content_id, DIGEST), "22003")
            self.assertEqual(self.counter(cur), 9223372036854775807)
            cur.execute("ROLLBACK TO SAVEPOINT bigint_boundary")
            self.assertEqual(self.counter(cur), 2)

    def test_rollback_and_real_audit_failure_do_not_consume_order(self):
        with self.conn.cursor() as cur:
            first_id, sequence, _ = self.insert_review(cur)
            self.assertEqual(sequence, 1)
            self.assertEqual(self.counter(cur), 1)
        self.conn.rollback()
        with self.conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM {REVIEWS} WHERE id=%s", (first_id,))
            self.assertEqual(cur.fetchone()[0], 0)
            self.assertEqual(self.counter(cur), 0)
            failed_id, sequence, _ = self.insert_review(cur)
            self.assertEqual(sequence, 1)
            with self.assertRaises(psycopg2.errors.NotNullViolation):
                cur.execute("INSERT INTO sunday_school_ai_formation_audit (tenant_id) VALUES ('btps-s02-native')")
        self.conn.rollback()
        with self.conn.cursor() as cur:
            cur.execute(f"SELECT count(*) FROM {REVIEWS} WHERE id=%s", (failed_id,))
            self.assertEqual(cur.fetchone()[0], 0)
            self.assertEqual(self.counter(cur), 0)
            _, sequence, _ = self.insert_review(cur)
            self.assertEqual(sequence, 1)
        self.conn.commit()

    def test_acceptance_order_survives_older_transaction_waiting(self):
        older = self.connect()
        later = self.connect()
        thread = None
        outcome = []
        started = threading.Event()
        try:
            with older.cursor() as cur:
                cur.execute("SELECT pg_backend_pid(),transaction_timestamp()")
                older_pid, older_start = cur.fetchone()
            with later.cursor() as cur:
                cur.execute(f"SELECT review_event_seq_counter FROM {CONTENT} WHERE id=%s FOR UPDATE", (self.content_id,))
                self.assertEqual(cur.fetchone()[0], 0)
                cur.execute("SELECT pg_backend_pid(),transaction_timestamp()")
                later_pid, later_start = cur.fetchone()
                later_review = self.insert_review(cur, decision="reject")
            self.assertNotEqual(older_pid, later_pid)
            self.assertLess(older_start, later_start)

            def accept_older():
                try:
                    with older.cursor() as cur:
                        started.set()
                        result = self.insert_review(cur)
                    older.commit()
                    outcome.append(result)
                except BaseException as error:
                    older.rollback()
                    outcome.append(error)

            thread = threading.Thread(target=accept_older, daemon=True)
            thread.start()
            self.assertTrue(started.wait(2), "Older backend did not submit its insert")
            observed = False
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                with self.conn.cursor() as cur:
                    cur.execute("SELECT wait_event_type,pg_blocking_pids(pid) FROM pg_stat_activity WHERE pid=%s", (older_pid,))
                    state = cur.fetchone()
                self.conn.commit()
                if state and state[0] == "Lock" and later_pid in state[1]:
                    observed = True
                    break
                if outcome:
                    break
                time.sleep(0.02)
            self.assertTrue(observed, "No physical parent-lock wait was observed")
            later.commit()
            thread.join(10)
            self.assertFalse(thread.is_alive(), "Older transaction failed to finish")
            self.assertEqual(len(outcome), 1)
            if isinstance(outcome[0], BaseException):
                raise outcome[0]
            older_review = outcome[0]
            self.assertEqual((later_review[1], older_review[1]), (1, 2))
            self.assertLess(older_review[2], later_review[2], "NOW must still show transaction-start order")
            with self.conn.cursor() as cur:
                cur.execute(f"SELECT id,event_seq FROM {REVIEWS} WHERE content_id=%s ORDER BY event_seq", (self.content_id,))
                self.assertEqual(cur.fetchall(), [(later_review[0], 1), (older_review[0], 2)])
                cur.execute(
                    f"SELECT id,event_seq,content_sha256,decision,created_at FROM {REVIEWS} "
                    "WHERE content_id=%s ORDER BY event_seq", (self.content_id,),
                )
                actual_rows = cur.fetchall()
                actual_counter = self.counter(cur)
            self.assertEqual(actual_counter, 2)
            post_image = json.dumps(
                {"reviews": actual_rows, "parent_counter": actual_counter},
                default=str, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")
            print(json.dumps({
                "kind": "postgres_review_lock_order_observation",
                "older_pid": older_pid, "later_pid": later_pid,
                "older_xact_start": older_start.isoformat(),
                "later_xact_start": later_start.isoformat(),
                "wait_event_type": state[0], "blocking_pids": state[1],
                "ordered_rows": actual_rows, "parent_counter": actual_counter,
                "db_post_image_sha256": hashlib.sha256(post_image).hexdigest(),
            }, default=str, sort_keys=True, separators=(",", ":")), flush=True)
        finally:
            later.rollback()
            if thread is not None and thread.is_alive():
                older.cancel()
                thread.join(10)
            older.rollback()
            later.close()
            older.close()
            self.assertTrue(thread is None or not thread.is_alive(), "Uncertain native backend cleanup")

    def test_guarded_down_up_preserves_legacy_without_inventing_order(self):
        with self.conn.cursor() as cur:
            self.assertEqual(self.counter(cur), 0)
            up = (MIGRATIONS / "0251_btps_r1_review_order.sql").read_text(encoding="utf-8")
            down = (MIGRATIONS / "rollback/0251_btps_r1_review_order.down.sql").read_text(encoding="utf-8")
            cur.execute(down)
            cur.execute(
                f"""INSERT INTO {REVIEWS}
                (content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,created_at)
                VALUES (%s,'1',%s,'legacy@example.invalid','theology_reviewer','approve','[]','2000-01-01T00:00:00Z')
                RETURNING id,created_at""", (self.content_id, DIGEST),
            )
            legacy_id, legacy_created = cur.fetchone()
            cur.execute(up)
            cur.execute(f"SELECT event_seq,created_at FROM {REVIEWS} WHERE id=%s", (legacy_id,))
            self.assertEqual(cur.fetchone(), (None, legacy_created))
            self.assertEqual(self.counter(cur), 0)
            cur.execute(down)
            cur.execute(up)
            cur.execute(f"SELECT event_seq,created_at FROM {REVIEWS} WHERE id=%s", (legacy_id,))
            self.assertEqual(cur.fetchone(), (None, legacy_created))
            accepted_id, sequence, _ = self.insert_review(cur)
            self.assertEqual(sequence, 1)
            self.rejected(cur, down, None, "23514")
            cur.execute(f"SELECT event_seq FROM {REVIEWS} WHERE id=%s", (accepted_id,))
            self.assertEqual(cur.fetchone()[0], 1)
            cur.execute(f"DELETE FROM {REVIEWS} WHERE id=%s", (accepted_id,))
            self.rejected(cur, down, None, "23514")
            self.assertEqual(self.counter(cur), 1)

    def test_canonical_erasure_redacts_only_terminal_reviewer_identity(self):
        reviewer_email = "btps-s02-erasure-" + uuid.uuid4().hex + "@example.invalid"
        with self.conn.cursor() as cur:
            cur.execute(
                f"""INSERT INTO {REVIEWS}
                (content_id,content_version,content_sha256,reviewer_email,reviewer_role,
                 decision,reason_codes_json,note)
                VALUES (%s,'1',%s,%s,'theology_reviewer','approve','[]','retained event')
                RETURNING id,event_seq,created_at""", (self.content_id, DIGEST, reviewer_email),
            )
            review_id, sequence, created_at = cur.fetchone()
            self.assertEqual(sequence, 1)
            self.assertEqual(self.counter(cur), 1)
            cur.execute(f"SELECT to_jsonb(r) FROM {REVIEWS} r WHERE id=%s", (review_id,))
            before = cur.fetchone()[0]
            self.rejected(
                cur, f"UPDATE {REVIEWS} SET reviewer_email=%s WHERE id=%s",
                ("arbitrary@example.invalid", review_id), "23514",
            )
            for column, value in (
                ("id", str(uuid.uuid4())), ("content_id", self.content_id + "-other"),
                ("content_version", "2"), ("content_sha256", "b" * 64),
                ("reviewer_role", "rights_reviewer"), ("decision", "request_changes"),
                ("reason_codes_json", '["changed"]'), ("note", "rewritten event"),
                ("event_seq", 90), ("created_at", "2000-01-01T00:00:00Z"),
            ):
                with self.subTest(redaction_cannot_change=column):
                    self.rejected(
                        cur, f"UPDATE {REVIEWS} SET reviewer_email='[erased]',{column}=%s WHERE id=%s",
                        (value, review_id), "23514",
                    )
            cur.execute(f"SELECT to_jsonb(r) FROM {REVIEWS} r WHERE id=%s", (review_id,))
            self.assertEqual(cur.fetchone()[0], before)

            cur.execute("SELECT table_name,rows_deleted FROM public.erase_user_data(%s)", (reviewer_email,))
            erasure_rows = cur.fetchall()
            self.assertIn((REVIEWS + ".reviewer_email", 1), erasure_rows)
            cur.execute(f"SELECT to_jsonb(r),event_seq,created_at FROM {REVIEWS} r WHERE id=%s", (review_id,))
            after, actual_sequence, actual_created_at = cur.fetchone()
            expected = dict(before)
            expected["reviewer_email"] = "[erased]"
            self.assertEqual(after, expected)
            self.assertEqual((actual_sequence, actual_created_at), (sequence, created_at))
            self.assertEqual(self.counter(cur), 1)
            for forbidden_email in (reviewer_email, "other@example.invalid", ""):
                self.rejected(
                    cur, f"UPDATE {REVIEWS} SET reviewer_email=%s WHERE id=%s",
                    (forbidden_email, review_id), "23514",
                )
            cur.execute(f"UPDATE {REVIEWS} SET reviewer_email='[erased]' WHERE id=%s", (review_id,))
            cur.execute(f"SELECT to_jsonb(r) FROM {REVIEWS} r WHERE id=%s", (review_id,))
            self.assertEqual(cur.fetchone()[0], expected)
            self.assertEqual(self.counter(cur), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
