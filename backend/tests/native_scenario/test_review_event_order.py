"""Real HTTP/private-PG17.5 GOV-07 review event_seq consumer & historical timestamp tie checks.

Synthetic reviewer accounts verify deterministic database-sequenced review ordering
and fail-closed handling of ambiguous legacy timestamps; they never represent genuine
human signoffs or authorize BTPS qualification-asset publication.
"""
from __future__ import annotations

import ast
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid

from psycopg2.errors import LockNotAvailable
from psycopg2.extras import Json
import pytest

from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS, required_reviews
from backend.routers import main_extracted_auth_email as auth
from routers.ai_formation import _REVIEW_AUTHORITY_ENV
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service

AMBIGUOUS_TIE_DETAIL = "Historical review timestamp ambiguity requires fresh review"


def _digest(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _migration_paths(root: Path) -> tuple[Path, Path]:
    ups = sorted((root / "migrations").glob("*_btps_r1_review_order.sql"))
    downs = sorted((root / "migrations/rollback").glob("*_btps_r1_review_order.down.sql"))
    assert len(ups) == 1 and len(downs) == 1, f"Expected single review-order migration pair, got {ups} / {downs}"
    return ups[0], downs[0]


def _apply_review_order_sql(cur, sql_path: Path) -> None:
    cur.execute("SELECT current_schema()")
    schema = cur.fetchone()[0]
    sql = sql_path.read_text(encoding="utf-8")
    if schema != "public":
        sql = sql.replace("public.", f"{schema}.").replace("'public'::regnamespace", f"'{schema}'::regnamespace")
    cur.execute(sql)


@pytest.fixture(scope="module")
def order_service(service, scenario_service):
    client, database, namespace = service
    root = Path(__file__).resolve().parents[2]
    if "_is_current_admin" not in namespace:
        main_path = root / "main.py"
        nodes = [
            node
            for node in ast.parse(main_path.read_text()).body
            if isinstance(node, ast.FunctionDef) and node.name == "_is_current_admin"
        ]
        assert len(nodes) == 1
        namespace["LockNotAvailable"] = LockNotAvailable
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(main_path), "exec"), namespace)
    up_path, _down_path = _migration_paths(root)
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute((root / "migrations/0241_ai_formation_five_role_content_review.sql").read_text())
        _apply_review_order_sql(cur, up_path)
        conn.commit()
    return client, database, namespace, root


@pytest.fixture(scope="module")
def review_team(order_service):
    client, database, _namespace, _root = order_service
    roles = [*required_reviews("01"), "accessibility_reviewer"]
    team: dict[str, tuple[str, dict[str, str]]] = {}
    for role in roles:
        auth.limiter._storage.reset()
        resp, account = register(client, "bearer")
        assert resp.status_code == 200
        team[role] = (account["email"], {"Authorization": "Bearer " + resp.json()["token"]})
    auth.limiter._storage.reset()
    extra_resp, extra_acc = register(client, "bearer")
    assert extra_resp.status_code == 200
    alt_theology = (extra_acc["email"], {"Authorization": "Bearer " + extra_resp.json()["token"]})
    auth.limiter._storage.reset()
    pub_resp, pub_acc = register(client, "bearer")
    assert pub_resp.status_code == 200
    publisher = (pub_acc["email"], {"Authorization": "Bearer " + pub_resp.json()["token"]})
    with closing(database()) as conn, conn.cursor() as cur:
        for email, _ in [*team.values(), alt_theology, publisher]:
            cur.execute("UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s", (email,))
        conn.commit()
    client.cookies.clear()
    return team, alt_theology, publisher


def _configure_authorities(
    monkeypatch,
    team: dict[str, tuple[str, dict[str, str]]],
    publisher_email: str,
    extra_theology_email: str | None = None,
) -> None:
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    for role, (email, _) in team.items():
        val = f"{email},{extra_theology_email}" if role == "theology_reviewer" and extra_theology_email else email
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role], val)
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", publisher_email)


def _emit_postimage(database, label: str, content_id: str, version: str = "1.0.0") -> dict:
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        cur.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute "
            "WHERE attrelid=pg_catalog.to_regclass('sunday_school_ai_formation_content_reviews') "
            "AND attname='event_seq' AND NOT attisdropped)"
        )
        has_seq = bool(cur.fetchone()[0])
        if has_seq:
            cur.execute(
                "SELECT review_status,published_at::text,retired_at::text,content_sha256,review_event_seq_counter "
                "FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s",
                (content_id, version),
            )
            crow = cur.fetchone()
            content_state = {
                "review_status": crow[0],
                "published_at": crow[1],
                "retired_at": crow[2],
                "content_sha256": crow[3],
                "counter": crow[4],
            }
            cur.execute(
                "SELECT reviewer_role,reviewer_email,decision,event_seq,created_at::text "
                "FROM sunday_school_ai_formation_content_reviews "
                "WHERE content_id=%s AND content_version=%s ORDER BY (event_seq IS NOT NULL) DESC,event_seq DESC,created_at DESC,id DESC",
                (content_id, version),
            )
            reviews = [
                {"role": r[0], "email": r[1], "decision": r[2], "event_seq": r[3], "created_at": r[4]}
                for r in cur.fetchall()
            ]
        else:
            cur.execute(
                "SELECT review_status,published_at::text,retired_at::text,content_sha256 "
                "FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s",
                (content_id, version),
            )
            crow = cur.fetchone()
            content_state = {
                "review_status": crow[0],
                "published_at": crow[1],
                "retired_at": crow[2],
                "content_sha256": crow[3],
                "counter": None,
            }
            cur.execute(
                "SELECT reviewer_role,reviewer_email,decision,created_at::text "
                "FROM sunday_school_ai_formation_content_reviews "
                "WHERE content_id=%s AND content_version=%s ORDER BY created_at DESC,id DESC",
                (content_id, version),
            )
            reviews = [
                {"role": r[0], "email": r[1], "decision": r[2], "event_seq": None, "created_at": r[3]}
                for r in cur.fetchall()
            ]
        cur.execute(
            "SELECT action,reason_codes_json FROM sunday_school_ai_formation_audit "
            "WHERE resource_id=%s ORDER BY id",
            (f"{content_id}@{version}",),
        )
        audits = [{"action": r[0], "reasons": r[1]} for r in cur.fetchall()]
    blob = json.dumps(
        {"content": content_state, "reviews": reviews, "audits": audits},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()
    record = {"label": label, "backend_pid": pid, "sha256": digest, "content": content_state}
    print("GOV07_ORDER_POSTIMAGE " + json.dumps(record, sort_keys=True), flush=True)
    return {"content": content_state, "reviews": reviews, "audits": audits}


@contextmanager
def _seeded_content(
    database,
    *,
    content_id: str | None = None,
    version: str = "1.0.0",
    batch_id: str = "01",
    roles: list[str] | None = None,
    review_status: str = "theology_review",
    provenance: list[dict] | None = None,
    created_by: str = "author@example.invalid",
):
    cid = content_id or f"gov07.synthetic.{uuid.uuid4().hex[:12]}"
    payload = {"title": f"GOV07-{cid}", "summary": "Deterministic event_seq fixture"}
    digest = _digest(payload)
    req_roles = required_reviews(batch_id) if roles is None else roles
    prov = provenance if provenance is not None else [{"kind": "synthetic_test", "qualification_only": False, "publication_allowed": True}]
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content"
            "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
            "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
            "VALUES(%s,%s,'test-gov07',%s,%s,'PRODUCT_DEFAULT',%s,%s,'[\"adult\"]'::jsonb,%s,%s,%s)",
            (cid, batch_id, version, digest, review_status, Json(req_roles), Json(payload), Json(prov), created_by),
        )
        conn.commit()
    try:
        yield cid, f"{BASE}/content/{cid}/versions/{version}", digest
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (f"{cid}@{version}",))
            cur.execute("DELETE FROM sunday_school_ai_formation_content_reviews WHERE content_id=%s AND content_version=%s", (cid, version))
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s", (cid, version))
            conn.commit()


def _approve_roles_http(client, path: str, digest: str, team: dict[str, tuple[str, dict[str, str]]], roles: list[str]) -> None:
    for role in roles:
        _, headers = team[role]
        resp = client.post(
            f"{path}/reviews",
            headers=headers,
            json={
                "reviewer_role": role,
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                "note": f"sequenced-{role}",
            },
        )
        assert resp.status_code == 201, resp.text


@contextmanager
def _insert_legacy_null_seq_reviews(database, root: Path):
    """Temporarily drop trigger-assigned review order only when global counter==0, or disable trigger in isolated tx."""
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "ALTER TABLE sunday_school_ai_formation_content_reviews DISABLE TRIGGER btps_r1_review_assign_order"
        )
        try:
            yield cur
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.execute(
                "ALTER TABLE sunday_school_ai_formation_content_reviews ENABLE TRIGGER btps_r1_review_assign_order"
            )
            conn.commit()


def test_post_migration_same_timestamp_approve_then_reject_blocks_detail_and_publish(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, _root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")
    other_four = [r for r in all_roles if r != "theology_reviewer"]

    with _seeded_content(database, review_status="approved") as (cid, path, digest):
        _approve_roles_http(client, path, digest, team, other_four)
        theology_email, theology_headers = team["theology_reviewer"]
        # Insert two reviews in ONE transaction so created_at=NOW() is identical;
        # make approve row have higher UUID so naive created_at DESC / id DESC or first-heap-row picks 'approve'!
        with closing(database()) as conn, conn.cursor() as cur:
            fixed_ts = "2026-06-01T10:00:00+00:00"
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content_reviews"
                "(id,content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                "VALUES(%s,%s,'1.0.0',%s,%s,'theology_reviewer','approve',%s,'first-same-ts',%s)",
                (
                    "ffffffff-ffff-4fff-8fff-ffffffffffff",
                    cid,
                    digest,
                    theology_email,
                    Json(REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"]),
                    fixed_ts,
                ),
            )
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content_reviews"
                "(id,content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                "VALUES(%s,%s,'1.0.0',%s,%s,'theology_reviewer','reject','[\"LATER_SEQ_REJECT\"]'::jsonb,'second-same-ts',%s)",
                (
                    "00000000-0000-4000-8000-000000000001",
                    cid,
                    digest,
                    theology_email,
                    fixed_ts,
                ),
            )
            conn.commit()

        detail = client.get(path, headers=theology_headers)
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert "theology_reviewer" not in body["reviewSummary"]["approvedRoles"]
        assert "theology_reviewer" in body["reviewSummary"]["pendingRoles"]
        theology_items = [r for r in body["reviews"] if r["reviewer_role"] == "theology_reviewer"]
        assert [r["decision"] for r in theology_items] == ["reject", "approve"]
        assert theology_items[0]["event_seq"] > theology_items[1]["event_seq"]

        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "SAME_TS_REJECT_TEST"},
        )
        assert pub.status_code == 409, pub.text
        post = _emit_postimage(database, "same_ts_approve_then_reject", cid)
        assert post["content"]["published_at"] is None


def test_post_migration_older_xact_start_accepted_second_wins_by_event_seq(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, _root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")
    other_four = [r for r in all_roles if r != "pastoral_reviewer"]

    with _seeded_content(database, review_status="approved") as (cid, path, digest):
        _approve_roles_http(client, path, digest, team, other_four)
        pastoral_email, pastoral_headers = team["pastoral_reviewer"]

        older_conn = database()
        later_conn = database()
        older_conn.autocommit = False
        later_conn.autocommit = False
        blocked_result: dict[str, object] = {}
        try:
            with older_conn.cursor() as ocur:
                ocur.execute("SELECT pg_backend_pid(), transaction_timestamp()")
                older_pid, older_ts = ocur.fetchone()
            time.sleep(0.03)
            with later_conn.cursor() as lcur:
                lcur.execute("SELECT pg_backend_pid(), transaction_timestamp()")
                later_pid, later_ts = lcur.fetchone()
                assert older_pid != later_pid
                assert older_ts < later_ts
                # later_conn acquires parent lock first and inserts 'approve' (event_seq=5, larger created_at!)
                lcur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note) "
                    "VALUES(%s,'1.0.0',%s,%s,'pastoral_reviewer','approve',%s,'younger-xact-accepted-first') "
                    "RETURNING event_seq,created_at",
                    (cid, digest, pastoral_email, Json(REQUIRED_REVIEW_ATTESTATIONS["pastoral_reviewer"])),
                )
                first_seq, first_created = lcur.fetchone()

            def _insert_older_second() -> None:
                with older_conn.cursor() as ocur2:
                    ocur2.execute(
                        "INSERT INTO sunday_school_ai_formation_content_reviews"
                        "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note) "
                        "VALUES(%s,'1.0.0',%s,%s,'pastoral_reviewer','reject','[\"OLDER_XACT_REJECT\"]'::jsonb,'older-xact-accepted-second') "
                        "RETURNING event_seq,created_at",
                        (cid, digest, pastoral_email),
                    )
                    blocked_result["row"] = ocur2.fetchone()
                older_conn.commit()

            worker = threading.Thread(target=_insert_older_second, daemon=True)
            worker.start()
            time.sleep(0.05)
            later_conn.commit()
            worker.join(timeout=10)
            assert not worker.is_alive()
            second_seq, second_created = blocked_result["row"]
            assert second_seq == first_seq + 1
            assert second_created < first_created
        finally:
            older_conn.close()
            later_conn.close()

        detail = client.get(path, headers=pastoral_headers)
        assert detail.status_code == 200, detail.text
        assert "pastoral_reviewer" not in detail.json()["reviewSummary"]["approvedRoles"]
        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "XACT_INVERSION_TEST"},
        )
        assert pub.status_code == 409, pub.text
        post = _emit_postimage(database, "older_xact_accepted_second", cid)
        assert post["content"]["published_at"] is None


def test_post_migration_sequenced_approve_supersedes_skewed_future_timestamp_reject(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, _root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")
    other_four = [r for r in all_roles if r != "theology_reviewer"]

    with _seeded_content(database) as (cid, path, digest):
        _approve_roles_http(client, path, digest, team, other_four)
        theology_email, theology_headers = team["theology_reviewer"]
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content_reviews"
                "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                "VALUES(%s,'1.0.0',%s,%s,'theology_reviewer','reject','[\"SKEWED_CLOCK_REJECT\"]'::jsonb,'future-ts','2099-01-01T00:00:00+00:00')",
                (cid, digest, theology_email),
            )
            conn.commit()
        rev = client.post(
            f"{path}/reviews",
            headers=theology_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
                "note": "real-http-later-seq",
            },
        )
        assert rev.status_code == 201, rev.text
        assert rev.json()["reviewStatus"] == "approved"
        assert rev.json()["publishable"] is True
        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "SEQ_SUPERSEDES_SKEW"},
        )
        assert pub.status_code == 200, pub.text
        post = _emit_postimage(database, "seq_supersedes_skew", cid)
        assert post["content"]["published_at"] is not None


def test_historical_null_event_seq_same_timestamp_approve_reject_tie_fails_closed(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")
    other_four = [r for r in all_roles if r != "theology_reviewer"]

    with _seeded_content(database, review_status="approved") as (cid, path, digest):
        _approve_roles_http(client, path, digest, team, other_four)
        theology_email, theology_headers = team["theology_reviewer"]
        with _insert_legacy_null_seq_reviews(database, root) as cur:
            tied_ts = "2025-05-01T08:00:00+00:00"
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content_reviews"
                "(id,content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                "VALUES(%s,%s,'1.0.0',%s,%s,'theology_reviewer','approve',%s,'legacy-approve-first',%s)",
                (
                    "ffffffff-ffff-4fff-8fff-ffffffffffff",
                    cid,
                    digest,
                    theology_email,
                    Json(REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"]),
                    tied_ts,
                ),
            )
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content_reviews"
                "(id,content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                "VALUES(%s,%s,'1.0.0',%s,%s,'theology_reviewer','reject','[\"LEGACY_TIE_REJECT\"]'::jsonb,'legacy-reject-second',%s)",
                (
                    "00000000-0000-4000-8000-000000000002",
                    cid,
                    digest,
                    theology_email,
                    tied_ts,
                ),
            )
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET review_status='approved' WHERE id=%s AND version='1.0.0'",
                (cid,),
            )

        detail = client.get(path, headers=theology_headers)
        assert detail.status_code == 200, detail.text
        summary = detail.json()["reviewSummary"]
        assert "theology_reviewer" not in summary["approvedRoles"]
        assert "theology_reviewer" in summary["pendingRoles"]
        assert summary.get("ambiguousRoles") == ["theology_reviewer"]

        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "LEGACY_TIE_PUBLISH"},
        )
        assert pub.status_code == 409, pub.text
        assert pub.json()["detail"] == AMBIGUOUS_TIE_DETAIL
        post = _emit_postimage(database, "legacy_null_approve_reject_tie", cid)
        assert post["content"]["published_at"] is None


def test_historical_null_event_seq_same_timestamp_dual_approver_tie_fails_closed(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, root = order_service
    team, (alt_email, _alt_headers), (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email, extra_theology_email=alt_email)
    all_roles = required_reviews("01")
    other_four = [r for r in all_roles if r != "theology_reviewer"]

    with _seeded_content(database, review_status="approved") as (cid, path, digest):
        _approve_roles_http(client, path, digest, team, other_four)
        theology_email, theology_headers = team["theology_reviewer"]
        with _insert_legacy_null_seq_reviews(database, root) as cur:
            tied_ts = "2025-05-02T09:00:00+00:00"
            for idx, r_email in enumerate((theology_email, alt_email), 1):
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(id,content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                    "VALUES(%s,%s,'1.0.0',%s,%s,'theology_reviewer','approve',%s,%s,%s)",
                    (
                        f"00000000-0000-4000-8000-{idx:012d}",
                        cid,
                        digest,
                        r_email,
                        Json(REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"]),
                        f"dual-approve-{idx}",
                        tied_ts,
                    ),
                )
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET review_status='approved' WHERE id=%s AND version='1.0.0'",
                (cid,),
            )

        detail = client.get(path, headers=theology_headers)
        assert detail.status_code == 200, detail.text
        summary = detail.json()["reviewSummary"]
        assert "theology_reviewer" not in summary["approvedRoles"]
        assert summary.get("ambiguousRoles") == ["theology_reviewer"]

        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "DUAL_APPROVER_TIE"},
        )
        assert pub.status_code == 409, pub.text
        assert pub.json()["detail"] == AMBIGUOUS_TIE_DETAIL
        _emit_postimage(database, "legacy_null_dual_approver_tie", cid)


def test_fresh_sequenced_review_supersedes_historical_tie_and_unlocks_publish(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")
    other_four = [r for r in all_roles if r != "theology_reviewer"]

    with _seeded_content(database) as (cid, path, digest):
        _approve_roles_http(client, path, digest, team, other_four)
        theology_email, theology_headers = team["theology_reviewer"]
        with _insert_legacy_null_seq_reviews(database, root) as cur:
            tied_ts = "2025-05-03T10:00:00+00:00"
            for decision in ("approve", "reject"):
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                    "VALUES(%s,'1.0.0',%s,%s,'theology_reviewer',%s,%s,'tied',%s)",
                    (
                        cid,
                        digest,
                        theology_email,
                        decision,
                        Json(REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"] if decision == "approve" else ["TIE"]),
                        tied_ts,
                    ),
                )

        rev = client.post(
            f"{path}/reviews",
            headers=theology_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
                "note": "resolve-historical-tie",
            },
        )
        assert rev.status_code == 201, rev.text
        assert rev.json()["reviewStatus"] == "approved"
        assert rev.json()["publishable"] is True

        detail = client.get(path, headers=theology_headers)
        assert detail.status_code == 200, detail.text
        summary = detail.json()["reviewSummary"]
        assert set(summary.keys()) == {"approvedRoles", "pendingRoles", "requiredAttestations"}
        assert summary["pendingRoles"] == []

        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "RESOLVED_TIE_PUBLISH"},
        )
        assert pub.status_code == 200, pub.text
        post = _emit_postimage(database, "fresh_review_resolves_tie", cid)
        assert post["content"]["published_at"] is not None


def test_multi_role_historical_ties_resolve_incrementally_and_auto_retire_until_all_resolved(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")
    clean_three = [r for r in all_roles if r not in {"theology_reviewer", "pastoral_reviewer"}]

    with _seeded_content(database) as (cid, path, digest):
        _approve_roles_http(client, path, digest, team, clean_three)
        with _insert_legacy_null_seq_reviews(database, root) as cur:
            tied_ts = "2025-05-04T11:00:00+00:00"
            for role in ("theology_reviewer", "pastoral_reviewer"):
                r_email, _ = team[role]
                for decision in ("approve", "reject"):
                    cur.execute(
                        "INSERT INTO sunday_school_ai_formation_content_reviews"
                        "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                        "VALUES(%s,'1.0.0',%s,%s,%s,%s,%s,'multi-tie',%s)",
                        (
                            cid,
                            digest,
                            r_email,
                            role,
                            decision,
                            Json(REQUIRED_REVIEW_ATTESTATIONS[role] if decision == "approve" else ["TIE"]),
                            tied_ts,
                        ),
                    )
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET review_status='approved',published_at='2025-05-05T00:00:00+00:00' "
                "WHERE id=%s AND version='1.0.0'",
                (cid,),
            )

        _, theology_headers = team["theology_reviewer"]
        rev1 = client.post(
            f"{path}/reviews",
            headers=theology_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
                "note": "resolve-role-1",
            },
        )
        assert rev1.status_code == 201, rev1.text
        assert rev1.json()["reviewStatus"] == "pastoral_review"
        assert rev1.json()["publishable"] is False
        mid = _emit_postimage(database, "multi_tie_after_first_resolve", cid)
        assert mid["content"]["published_at"] is None
        assert mid["content"]["retired_at"] is not None
        assert any(a["action"] == "content.auto_retired" for a in mid["audits"])

        pub_mid = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "STILL_ONE_TIE"},
        )
        assert pub_mid.status_code == 409, pub_mid.text

        _, pastoral_headers = team["pastoral_reviewer"]
        rev2 = client.post(
            f"{path}/reviews",
            headers=pastoral_headers,
            json={
                "reviewer_role": "pastoral_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["pastoral_reviewer"],
                "note": "resolve-role-2",
            },
        )
        assert rev2.status_code == 201, rev2.text
        assert rev2.json()["reviewStatus"] == "approved"
        assert rev2.json()["publishable"] is True

        pub_ok = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "ALL_TIES_RESOLVED"},
        )
        assert pub_ok.status_code == 200, pub_ok.text
        final_post = _emit_postimage(database, "multi_tie_after_all_resolved", cid)
        assert final_post["content"]["published_at"] is not None


def test_unambiguous_legacy_null_event_seq_and_superseded_older_legacy_tie_remain_valid(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")

    with _seeded_content(database, review_status="approved") as (cid, path, digest):
        with _insert_legacy_null_seq_reviews(database, root) as cur:
            # Older tie at T1 on theology_reviewer superseded by single unambiguous legacy row at T2 > T1
            theology_email, theology_headers = team["theology_reviewer"]
            for decision in ("approve", "reject"):
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                    "VALUES(%s,'1.0.0',%s,%s,'theology_reviewer',%s,%s,'old-tie','2025-01-01T00:00:00+00:00')",
                    (
                        cid,
                        digest,
                        theology_email,
                        decision,
                        Json(REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"] if decision == "approve" else ["OLD"]),
                    ),
                )
            for idx, role in enumerate(all_roles, 1):
                r_email, _ = team[role]
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                    "VALUES(%s,'1.0.0',%s,%s,%s,'approve',%s,'unambiguous-legacy',%s)",
                    (
                        cid,
                        digest,
                        r_email,
                        role,
                        Json(REQUIRED_REVIEW_ATTESTATIONS[role]),
                        f"2025-01-02T00:00:0{idx}+00:00",
                    ),
                )

        detail = client.get(path, headers=theology_headers)
        assert detail.status_code == 200, detail.text
        summary = detail.json()["reviewSummary"]
        assert set(summary.keys()) == {"approvedRoles", "pendingRoles", "requiredAttestations"}
        assert summary["approvedRoles"] == sorted(all_roles)
        assert summary["pendingRoles"] == []

        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "UNAMBIGUOUS_LEGACY_OK"},
        )
        assert pub.status_code == 200, pub.text
        _emit_postimage(database, "unambiguous_legacy_ok", cid)


def test_extra_non_required_role_historical_tie_and_reject_block_approval_and_publish(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")
    acc_email, _ = team["accessibility_reviewer"]
    _, theology_headers = team["theology_reviewer"]

    with _seeded_content(database, review_status="approved") as (cid, path, digest):
        _approve_roles_http(client, path, digest, team, all_roles)
        with _insert_legacy_null_seq_reviews(database, root) as cur:
            tied_ts = "2025-06-01T00:00:00+00:00"
            for decision in ("approve", "reject"):
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                    "VALUES(%s,'1.0.0',%s,%s,'accessibility_reviewer',%s,'[\"ACC_CHECK\"]'::jsonb,'extra-role-tie',%s)",
                    (cid, digest, acc_email, decision, tied_ts),
                )

        detail = client.get(path, headers=theology_headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()["reviewSummary"].get("ambiguousRoles") == ["accessibility_reviewer"]

        rev_while_tied = client.post(
            f"{path}/reviews",
            headers=theology_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
                "note": "recheck-while-extra-role-tied",
            },
        )
        assert rev_while_tied.status_code == 201, rev_while_tied.text
        assert rev_while_tied.json()["reviewStatus"] == "pastoral_review"
        assert rev_while_tied.json()["publishable"] is False

        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET review_status='approved' WHERE id=%s AND version='1.0.0'",
                (cid,),
            )
            conn.commit()

        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "EXTRA_ROLE_TIE"},
        )
        assert pub.status_code == 409, pub.text
        assert pub.json()["detail"] == AMBIGUOUS_TIE_DETAIL

        # Even if unambiguous reject exists on extra non-required role while review_status was manually 'approved', publish must fail closed!
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content_reviews"
                "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note) "
                "VALUES(%s,'1.0.0',%s,%s,'accessibility_reviewer','reject','[\"ACC_BLOCK\"]'::jsonb,'unambiguous-extra-reject')",
                (cid, digest, acc_email),
            )
            conn.commit()
        pub_reject = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "EXTRA_ROLE_REJECT"},
        )
        assert pub_reject.status_code == 409, pub_reject.text
        _emit_postimage(database, "extra_role_tie_and_reject_blocked", cid)


def test_pre_migration_schema_without_event_seq_column_rejects_same_timestamp_tie(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    up_path, down_path = _migration_paths(root)
    all_roles = required_reviews("01")
    other_four = [r for r in all_roles if r != "theology_reviewer"]
    theology_email, theology_headers = team["theology_reviewer"]

    # Reset counter on test-only schema when zero review rows exist, then run guarded down/up
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM sunday_school_ai_formation_content_reviews WHERE event_seq IS NOT NULL")
        assert cur.fetchone()[0] == 0
        cur.execute("ALTER TABLE sunday_school_ai_formation_content DISABLE TRIGGER btps_r1_review_counter_no_decrease")
        cur.execute("UPDATE sunday_school_ai_formation_content SET review_event_seq_counter=0 WHERE review_event_seq_counter<>0")
        cur.execute("ALTER TABLE sunday_school_ai_formation_content ENABLE TRIGGER btps_r1_review_counter_no_decrease")
        _apply_review_order_sql(cur, down_path)
        conn.commit()
    try:
        with _seeded_content(database, review_status="approved") as (cid, path, digest):
            _approve_roles_http(client, path, digest, team, other_four)
            with closing(database()) as conn, conn.cursor() as cur:
                tied_ts = "2025-07-01T00:00:00+00:00"
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(id,content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                    "VALUES(%s,%s,'1.0.0',%s,%s,'theology_reviewer','approve',%s,'pre-mig-approve',%s)",
                    (
                        "ffffffff-ffff-4fff-8fff-ffffffffffff",
                        cid,
                        digest,
                        theology_email,
                        Json(REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"]),
                        tied_ts,
                    ),
                )
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(id,content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,created_at) "
                    "VALUES(%s,%s,'1.0.0',%s,%s,'theology_reviewer','reject','[\"PRE_MIG_REJECT\"]'::jsonb,'pre-mig-reject',%s)",
                    (
                        "00000000-0000-4000-8000-000000000009",
                        cid,
                        digest,
                        theology_email,
                        tied_ts,
                    ),
                )
                cur.execute(
                    "UPDATE sunday_school_ai_formation_content SET review_status='approved' WHERE id=%s AND version='1.0.0'",
                    (cid,),
                )
                conn.commit()

            detail = client.get(path, headers=theology_headers)
            assert detail.status_code == 200, detail.text
            summary = detail.json()["reviewSummary"]
            assert "theology_reviewer" not in summary["approvedRoles"]
            assert summary.get("ambiguousRoles") == ["theology_reviewer"]

            pub = client.post(
                f"{path}/publish",
                headers=publisher_headers,
                json={"content_sha256": digest, "reason_code": "PRE_MIG_TIE"},
            )
            assert pub.status_code == 409, pub.text
            assert pub.json()["detail"] == AMBIGUOUS_TIE_DETAIL
            _emit_postimage(database, "pre_migration_tie_blocked", cid)
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            _apply_review_order_sql(cur, up_path)
            conn.commit()


def test_btps_qualification_asset_with_sequenced_reviews_stays_blocked(
    order_service, review_team, isolated_rate_limits, monkeypatch
):
    client, database, _ns, _root = order_service
    team, _alt, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    all_roles = required_reviews("01")

    with _seeded_content(
        database,
        content_id=f"btps-kae.gov07.{uuid.uuid4().hex[:8]}",
        provenance=[{"kind": "btps_kae", "qualification_only": True, "publication_allowed": False}],
    ) as (cid, path, digest):
        for role in all_roles[:-1]:
            _approve_roles_http(client, path, digest, team, [role])
        last_role = all_roles[-1]
        _, last_headers = team[last_role]
        rev = client.post(
            f"{path}/reviews",
            headers=last_headers,
            json={
                "reviewer_role": last_role,
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[last_role],
                "note": "btps-still-blocked",
            },
        )
        assert rev.status_code == 201, rev.text
        assert rev.json()["publishable"] is False
        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "BTPS_MUST_NOT_PUBLISH"},
        )
        assert pub.status_code == 409, pub.text
        post = _emit_postimage(database, "btps_sequenced_still_blocked", cid)
        assert post["content"]["published_at"] is None
