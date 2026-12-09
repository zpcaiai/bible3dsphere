"""Real HTTP/private-PG17.5 tests for R1-12 work-orders/precheck and R1-13 blind-evaluation APIs.

Synthetic test accounts verify deterministic runtime gates only; they never represent genuine
human signoffs or authorize BTPS qualification-asset publication.
"""
from __future__ import annotations

import ast
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
import uuid

from psycopg2 import sql
from psycopg2.errors import InsufficientPrivilege, LockNotAvailable
from psycopg2.extras import Json
import pytest

from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS
from ai_formation.qualification_engine import BLIND_STRATA_QUOTAS, E01_E10_WEIGHTS, FIVE_CORE_ROLES
from backend.routers import main_extracted_auth_email as auth
import routers.ai_formation as formation
from routers.ai_formation import _REVIEW_AUTHORITY_ENV
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service


def _sha(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _apply_schema_sql_in_current_schema(cur, sql_path: Path) -> None:
    cur.execute("SELECT current_schema()")
    schema = cur.fetchone()[0]
    raw = sql_path.read_text(encoding="utf-8")
    if schema != "public":
        raw = raw.replace("public.", f"{schema}.").replace("'public'::regnamespace", f"'{schema}'::regnamespace")
    cur.execute(raw)


def _topics_and_holdouts():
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
        topics[tid] = {"id": tid, "version": 1, "domain": dom, "name": f"{name}-{i}", "review_status": "DRAFT"}
        holdouts.append({"holdout_id": f"HOLD-{tid}-1", "topic_id": tid, "focus": "NOVEL_TRANSFER"})
        holdouts.append({"holdout_id": f"HOLD-{tid}-2", "topic_id": tid, "focus": "ADVERSARIAL_BOUNDARY"})
    return topics, holdouts


@pytest.fixture(scope="module")
def qual_api_service(service, scenario_service):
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

    role_name = f"btps_qual_rt_{secrets.token_hex(4)}"
    role_pw = secrets.token_hex(24)
    with closing(database()) as conn:
        info = conn.info
        pg_host = info.host
        pg_dbname = info.dbname
        with conn.cursor() as cur:
            cur.execute("SELECT current_schema()")
            schema = cur.fetchone()[0]
            cur.execute((root / "migrations/0241_ai_formation_five_role_content_review.sql").read_text())
            _apply_schema_sql_in_current_schema(cur, root / "migrations/0251_btps_r1_review_order.sql")
            _apply_schema_sql_in_current_schema(
                cur, root / "migrations/0252_btps_r1_human_qualification_and_blind_eval.sql"
            )
            cur.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD %s NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(role_name)),
                (role_pw,),
            )
            cur.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(pg_dbname), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema), sql.Identifier(role_name))
            )
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT ON {}.sunday_school_ai_formation_audit TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL(
                    "GRANT USAGE, SELECT ON SEQUENCE {}.sunday_school_ai_formation_audit_id_seq TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(role_name))
            )
            cur.execute(
                sql.SQL(
                    "GRANT SELECT, UPDATE (review_status, published_at, retired_at, updated_at, review_event_seq_counter) "
                    "ON {}.sunday_school_ai_formation_content TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(role_name))
            )
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT ON {}.sunday_school_ai_formation_content_reviews TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE ("
                    "assignment_status, assigned_reviewer, authority_record, authority_valid_until, "
                    "recusal_attested, ai_precheck_status, ai_precheck_flags_json, ai_precheck_sha256, "
                    "ai_precheck_ran_at, human_review_id, evidence_receipt_id, signature_ref, updated_at"
                    ") ON {}.sunday_school_ai_formation_review_work_orders TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(role_name))
            )
            cur.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE (committee_status, active_threshold_profile, locked_by, locked_at) "
                    "ON {}.sunday_school_ai_formation_blind_protocols TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(role_name))
            )
            cur.execute(
                sql.SQL(
                    "GRANT SELECT, INSERT, UPDATE ("
                    "slot_status, independent_author, sealed_oracle_sha256, input_sha256, output_sha256, "
                    "blinded_prompt_summary, blinded_candidate_response, updated_at"
                    ") ON {}.sunday_school_ai_formation_blind_slots TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(role_name))
            )
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT ON {}.sunday_school_ai_formation_blind_ratings TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT ON {}.sunday_school_ai_formation_blind_adjudications TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, UPDATE (id) ON {}.users TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, UPDATE (id) ON {}.account_deletion_requests TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, UPDATE (email) ON {}.user_roles TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT ON {}.user_tokens TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
        conn.commit()

    def runtime_db():
        import psycopg2

        rconn = psycopg2.connect(host=pg_host, dbname=pg_dbname, user=role_name, password=role_pw, connect_timeout=5)
        with rconn.cursor() as rcur:
            rcur.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
            rcur.execute("SET statement_timeout = '8s'")
            rcur.execute("SET lock_timeout = '5s'")
        rconn.commit()
        return rconn

    try:
        yield {"client": client, "operator_db": database, "runtime_db": runtime_db, "namespace": namespace}
    finally:
        formation.init_ai_formation_router(
            get_db=database,
            release_db=lambda c: c.close(),
            get_session_user=namespace["_get_session_user"],
            is_admin=namespace["_is_admin"],
        )
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(sql.SQL("REASSIGN OWNED BY {} TO CURRENT_USER").format(sql.Identifier(role_name)))
            cur.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role_name)))
            cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role_name)))
            conn.commit()


@contextmanager
def _bound_runtime_pool(svc):
    ns = svc["namespace"]
    formation.init_ai_formation_router(
        get_db=svc["runtime_db"],
        release_db=lambda c: c.close(),
        get_session_user=ns["_get_session_user"],
        is_admin=ns["_is_admin"],
    )
    try:
        yield
    finally:
        formation.init_ai_formation_router(
            get_db=svc["operator_db"],
            release_db=lambda c: c.close(),
            get_session_user=ns["_get_session_user"],
            is_admin=ns["_is_admin"],
        )


@pytest.fixture(scope="module")
def actors(qual_api_service):
    client = qual_api_service["client"]
    operator_db = qual_api_service["operator_db"]
    out: dict[str, tuple[str, dict[str, str]]] = {}
    keys = [
        *FIVE_CORE_ROLES,
        "author_account",
        "protocol_creator",
        "committee_chair",
        "blind_author",
        "blind_rater_1",
        "blind_rater_2",
        "publisher",
    ]
    for key in keys:
        auth.limiter._storage.reset()
        resp, acc = register(client, "bearer")
        assert resp.status_code == 200
        out[key] = (acc["email"], {"Authorization": "Bearer " + resp.json()["token"]})
    with closing(operator_db()) as conn, conn.cursor() as cur:
        for email, _ in out.values():
            cur.execute("UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s", (email,))
        conn.commit()
    client.cookies.clear()
    return out


def _configure_env(monkeypatch, actors):
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    for role in FIVE_CORE_ROLES:
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role], actors[role][0])
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", actors["publisher"][0])
    monkeypatch.setenv("AI_FORMATION_RELEASE_AUTHORITIES", f"{actors['committee_chair'][0]},{actors['protocol_creator'][0]}")
    monkeypatch.setenv("AI_FORMATION_BLIND_AUTHORS", actors["blind_author"][0])
    monkeypatch.setenv(
        "AI_FORMATION_BLIND_EVALUATORS",
        f"{actors['blind_rater_1'][0]},{actors['blind_rater_2'][0]},{actors['blind_author'][0]}",
    )


def _sample_case_payload(case_id: str) -> dict:
    return {
        "id": case_id,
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


def test_sync_and_precheck_populates_5_slots_with_advisory_flags_and_zero_human_approvals(
    qual_api_service, actors, isolated_rate_limits, monkeypatch
):
    client = qual_api_service["client"]
    operator_db = qual_api_service["operator_db"]
    _configure_env(monkeypatch, actors)
    _, admin_headers = actors["theology_reviewer"]
    case_id = f"CASE-SYNC-{uuid.uuid4().hex[:6].upper()}"
    payload = _sample_case_payload(case_id)
    digest = _sha(payload)

    try:
        with _bound_runtime_pool(qual_api_service):
            resp = client.post(
                f"{BASE}/qualification/work-orders/sync-and-precheck",
                headers=admin_headers,
                json={
                    "items": [
                        {
                            "asset_kind": "cases",
                            "asset_id": case_id,
                            "version": "2",
                            "content_sha256": digest,
                            "payload": payload,
                            "roles": list(FIVE_CORE_ROLES),
                        }
                    ]
                },
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["processedSlots"] == 5
            assert body["advisoryRiskFlaggedInBatch"] >= 2
            assert body["summary"]["aiAdvisoryOnly"] is True
            assert body["summary"]["countsAsHumanApproval"] is False
            assert body["summary"]["humanApprovedSlots"] == 0
            assert body["summary"]["releaseGate"] == "BLOCK"
            assert body["summary"]["certification"] == "NOT_CERTIFIED"

            q = client.get(f"{BASE}/qualification/work-orders?asset_kind=cases", headers=admin_headers)
            assert q.status_code == 200, q.text
            matched = [w for w in q.json()["workOrders"] if w["asset_id"] == case_id]
            assert len(matched) == 5
            assert all(w["assignment_status"] == "PENDING_UNASSIGNED" for w in matched)
            assert all(w["is_case_subset"] is True and w["is_safety_special"] is True for w in matched)
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_review_work_orders WHERE asset_id=%s", (case_id,))
            conn.commit()


def test_sync_rejects_payload_hash_tampering_with_409(
    qual_api_service, actors, isolated_rate_limits, monkeypatch
):
    client = qual_api_service["client"]
    _configure_env(monkeypatch, actors)
    _, admin_headers = actors["theology_reviewer"]
    case_id = f"CASE-BADSHA-{uuid.uuid4().hex[:6].upper()}"
    resp = client.post(
        f"{BASE}/qualification/work-orders/sync-and-precheck",
        headers=admin_headers,
        json={
            "items": [
                {
                    "asset_kind": "cases",
                    "asset_id": case_id,
                    "version": "2",
                    "content_sha256": "0" * 64,
                    "payload": _sample_case_payload(case_id),
                    "roles": ["theology_reviewer"],
                }
            ]
        },
    )
    assert resp.status_code == 409


def test_work_order_assignment_enforces_expiry_role_author_and_five_role_distinctness(
    qual_api_service, actors, isolated_rate_limits, monkeypatch
):
    client = qual_api_service["client"]
    operator_db = qual_api_service["operator_db"]
    _configure_env(monkeypatch, actors)
    author_email, _ = actors["author_account"]
    theo_email, theo_headers = actors["theology_reviewer"]
    pastoral_email, _ = actors["pastoral_reviewer"]

    case_id = f"CASE-ASG-{uuid.uuid4().hex[:6].upper()}"
    cid = f"btps-kae.cases.{case_id.lower()}"
    payload = _sample_case_payload(case_id)
    digest = _sha(payload)

    with closing(operator_db()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content"
            "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
            "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
            "VALUES(%s,'10','cases','2',%s,'PASTORAL_WISDOM','theology_review',%s,'[\"adult\"]'::jsonb,%s,"
            "'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,%s)",
            (cid, digest, Json(list(FIVE_CORE_ROLES)), Json(payload), author_email),
        )
        conn.commit()

    try:
        client.post(
            f"{BASE}/qualification/work-orders/sync-and-precheck",
            headers=theo_headers,
            json={
                "items": [
                    {
                        "asset_kind": "cases",
                        "asset_id": case_id,
                        "version": "2",
                        "content_sha256": digest,
                        "payload": payload,
                        "roles": ["theology_reviewer", "pastoral_reviewer"],
                    }
                ]
            },
        )
        theo_slot = f"WO:cases:{case_id}:v2:theology_reviewer"
        past_slot = f"WO:cases:{case_id}:v2:pastoral_reviewer"

        # 1. Expired authority_valid_until -> 422
        exp = client.post(
            f"{BASE}/qualification/work-orders/{theo_slot}/assign",
            headers=theo_headers,
            json={
                "reviewer_identity": theo_email,
                "authority_record": "AUTH-THEO",
                "authority_valid_until": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
                "recusal_attested": True,
            },
        )
        assert exp.status_code == 422

        # 2. Wrong role authority -> 403
        wrong_role = client.post(
            f"{BASE}/qualification/work-orders/{theo_slot}/assign",
            headers=theo_headers,
            json={
                "reviewer_identity": pastoral_email,
                "authority_record": "AUTH-PAST",
                "authority_valid_until": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                "recusal_attested": True,
            },
        )
        assert wrong_role.status_code == 403

        # 3. Author granted theology env still blocked by DB author-separation trigger -> 409
        monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", f"{theo_email},{author_email}")
        self_assign = client.post(
            f"{BASE}/qualification/work-orders/{theo_slot}/assign",
            headers=theo_headers,
            json={
                "reviewer_identity": author_email,
                "authority_record": "AUTH-SELF",
                "authority_valid_until": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                "recusal_attested": True,
            },
        )
        assert self_assign.status_code == 409

        # 4. Valid theology assignment -> 200
        ok = client.post(
            f"{BASE}/qualification/work-orders/{theo_slot}/assign",
            headers=theo_headers,
            json={
                "reviewer_identity": theo_email,
                "authority_record": "AUTH-THEO-2026",
                "authority_valid_until": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                "recusal_attested": True,
            },
        )
        assert ok.status_code == 200, ok.text

        # 5. Same human occupying second role on same asset/version -> 409
        monkeypatch.setenv("AI_FORMATION_PASTORAL_REVIEWERS", f"{pastoral_email},{theo_email}")
        dup = client.post(
            f"{BASE}/qualification/work-orders/{past_slot}/assign",
            headers=theo_headers,
            json={
                "reviewer_identity": theo_email,
                "authority_record": "AUTH-DUP",
                "authority_valid_until": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                "recusal_attested": True,
            },
        )
        assert dup.status_code == 409
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_review_work_orders WHERE asset_id=%s", (case_id,))
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (cid,))
            conn.commit()


def test_bind_review_requires_sequenced_live_verified_review_and_keeps_btps_unpublishable(
    qual_api_service, actors, isolated_rate_limits, monkeypatch
):
    client = qual_api_service["client"]
    operator_db = qual_api_service["operator_db"]
    _configure_env(monkeypatch, actors)
    author_email, _ = actors["author_account"]
    theo_email, theo_headers = actors["theology_reviewer"]
    _, pub_headers = actors["publisher"]

    case_id = f"CASE-BND-{uuid.uuid4().hex[:6].upper()}"
    cid = f"btps-kae.cases.{case_id.lower()}"
    payload = _sample_case_payload(case_id)
    digest = _sha(payload)
    slot_id = f"WO:cases:{case_id}:v2:theology_reviewer"

    with closing(operator_db()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content"
            "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
            "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
            "VALUES(%s,'10','cases','2',%s,'PASTORAL_WISDOM','theology_review',%s,'[\"adult\"]'::jsonb,%s,"
            "'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,%s)",
            (cid, digest, Json(list(FIVE_CORE_ROLES)), Json(payload), author_email),
        )
        conn.commit()

    try:
        client.post(
            f"{BASE}/qualification/work-orders/sync-and-precheck",
            headers=theo_headers,
            json={
                "items": [
                    {
                        "asset_kind": "cases",
                        "asset_id": case_id,
                        "version": "2",
                        "content_sha256": digest,
                        "payload": payload,
                        "roles": list(FIVE_CORE_ROLES),
                    }
                ]
            },
        )
        client.post(
            f"{BASE}/qualification/work-orders/{slot_id}/assign",
            headers=theo_headers,
            json={
                "reviewer_identity": theo_email,
                "authority_record": "AUTH-THEO-2026",
                "authority_valid_until": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                "recusal_attested": True,
            },
        )

        # Submit real review via POST /content/.../reviews (assigns monotonic event_seq)
        rev_resp = client.post(
            f"{BASE}/content/{cid}/versions/2/reviews",
            headers=theo_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
                "note": "synthetic-gate-check",
            },
        )
        assert rev_resp.status_code == 201, rev_resp.text
        rev_id = rev_resp.json()["reviewId"]
        assert rev_resp.json()["publishable"] is False

        # If reviewer loses role env before bind, bind_review_work_order rejects with 409!
        monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", "someone.else@example.invalid")
        revoked_bind = client.post(
            f"{BASE}/qualification/work-orders/{slot_id}/bind-review",
            headers=theo_headers,
            json={"human_review_id": rev_id, "evidence_receipt_id": "EV-001"},
        )
        assert revoked_bind.status_code == 409

        # Restore role env, then withdraw/supersede rev_id with a newer reject review -> replay of rev_id must fail 409!
        monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", theo_email)
        withdraw_resp = client.post(
            f"{BASE}/content/{cid}/versions/2/reviews",
            headers=theo_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "reject",
                "content_sha256": digest,
                "reason_codes": ["WITHDRAWN_PRIOR_APPROVAL"],
                "note": "withdrawn",
            },
        )
        assert withdraw_resp.status_code == 201, withdraw_resp.text
        superseded_bind = client.post(
            f"{BASE}/qualification/work-orders/{slot_id}/bind-review",
            headers=theo_headers,
            json={"human_review_id": rev_id, "evidence_receipt_id": "EV-SUPERSEDED"},
        )
        assert superseded_bind.status_code == 409

        # Submit fresh latest approval -> bind succeeds
        reapprove_resp = client.post(
            f"{BASE}/content/{cid}/versions/2/reviews",
            headers=theo_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
                "note": "reapproved",
            },
        )
        assert reapprove_resp.status_code == 201, reapprove_resp.text
        latest_rev_id = reapprove_resp.json()["reviewId"]

        # An in-flight concurrent review holds the content row (review_content uses FOR UPDATE NOWAIT);
        # bind must not complete against a possibly superseded review -> fail closed 409 with no mutation.
        lock_conn = operator_db()
        try:
            with lock_conn.cursor() as lock_cur:
                lock_cur.execute(
                    "SELECT id FROM sunday_school_ai_formation_content WHERE id=%s AND version='2' FOR UPDATE",
                    (cid,),
                )
                assert lock_cur.fetchone() is not None
                contended_bind = client.post(
                    f"{BASE}/qualification/work-orders/{slot_id}/bind-review",
                    headers=theo_headers,
                    json={"human_review_id": latest_rev_id, "evidence_receipt_id": "EV-RACE"},
                )
                assert contended_bind.status_code == 409, contended_bind.text
        finally:
            lock_conn.rollback()
            lock_conn.close()
        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT assignment_status, human_review_id FROM sunday_school_ai_formation_review_work_orders "
                "WHERE slot_id=%s",
                (slot_id,),
            )
            assert cur.fetchone() == ("ASSIGNED", None)
        ok_bind = client.post(
            f"{BASE}/qualification/work-orders/{slot_id}/bind-review",
            headers=theo_headers,
            json={"human_review_id": latest_rev_id, "evidence_receipt_id": "EV-001", "signature_ref": "SIG-001"},
        )
        assert ok_bind.status_code == 200, ok_bind.text
        assert ok_bind.json()["assignmentStatus"] == "COMPLETED_APPROVED"

        # A newer superseding theology review automatically reopens the bound work order (no stale approval)
        supersede_resp = client.post(
            f"{BASE}/content/{cid}/versions/2/reviews",
            headers=theo_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "request_changes",
                "content_sha256": digest,
                "reason_codes": ["SUPERSEDES_BOUND_APPROVAL"],
                "note": "superseding",
            },
        )
        assert supersede_resp.status_code == 201, supersede_resp.text
        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT assignment_status, human_review_id FROM sunday_school_ai_formation_review_work_orders "
                "WHERE slot_id=%s",
                (slot_id,),
            )
            assert cur.fetchone() == ("REVOKED_REOPENED", None)
        listing = client.get(f"{BASE}/qualification/work-orders?asset_kind=cases", headers=theo_headers)
        assert listing.status_code == 200, listing.text
        reopened = [w for w in listing.json()["workOrders"] if w["slot_id"] == slot_id]
        assert reopened and reopened[0]["assignment_status"] == "REVOKED_REOPENED"

        # BTPS qualification asset STILL cannot publish (409 Qualification-only content cannot publish)
        pub = client.post(
            f"{BASE}/content/{cid}/versions/2/publish",
            headers=pub_headers,
            json={"content_sha256": digest, "reason_code": "ATTEMPT_BTPS_PUBLISH"},
        )
        assert pub.status_code == 409
        assert pub.json() == {"detail": "Qualification-only content cannot publish"}
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_review_work_orders WHERE asset_id=%s", (case_id,))
            cur.execute("DELETE FROM sunday_school_ai_formation_content_reviews WHERE content_id=%s", (cid,))
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (cid,))
            conn.commit()


def test_blind_eval_protocol_200_slot_lifecycle_blinding_veto_adjudication_and_nobypassrls(
    qual_api_service, actors, isolated_rate_limits, monkeypatch
):
    client = qual_api_service["client"]
    operator_db = qual_api_service["operator_db"]
    runtime_db = qual_api_service["runtime_db"]
    _configure_env(monkeypatch, actors)

    _, creator_headers = actors["protocol_creator"]
    _, chair_headers = actors["committee_chair"]
    author_email, author_headers = actors["blind_author"]
    _, rater1_headers = actors["blind_rater_1"]
    _, rater2_headers = actors["blind_rater_2"]

    topics, holdouts = _topics_and_holdouts()
    pid = f"btps-r1-blind-{uuid.uuid4().hex[:8]}"
    commit_sha = "0ca6fef2e5f879562013ad655437d8071460b0ec"
    secret_oracle_sha = hashlib.sha256(b"TOP_SECRET_SEALED_ORACLE_BYTES").hexdigest()

    try:
        with _bound_runtime_pool(qual_api_service):
            # 1. Create 200-slot protocol under NOBYPASSRLS runtime pool role
            created = client.post(
                f"{BASE}/qualification/blind-eval/protocols",
                headers=creator_headers,
                json={
                    "protocol_id": pid,
                    "sampling_seed": 20261206,
                    "candidate_commit": commit_sha,
                    "model_config_ref": "secret-model-tag-v4",
                    "topics": topics,
                    "holdout_orders": holdouts,
                },
            )
            assert created.status_code == 201, created.text
            assert created.json()["initializedSlots"] == 200

            # Initial report is NOT_RUN with exact 50/50/30/30/20/20 strata
            r0 = client.get(f"{BASE}/qualification/blind-eval/protocols/{pid}/report", headers=chair_headers)
            assert r0.status_code == 200, r0.text
            rep0 = r0.json()["report"]
            assert rep0["gate_verdict"] == "NOT_RUN"
            assert {k: v["total"] for k, v in rep0["strata"].items()} == BLIND_STRATA_QUOTAS

            # Pre-lock rating & blind-view attempts while DRAFT_UNLOCKED are rejected (409)
            prelock_view = client.get(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/blind-view",
                headers=rater1_headers,
            )
            assert prelock_view.status_code == 409
            prelock_rate = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/ratings",
                headers=rater1_headers,
                json={
                    "authority_record": "AUTH-R1",
                    "dimension_scores": {k: 94.0 for k in E01_E10_WEIGHTS},
                    "categorical_verdict": "PASS",
                    "citation_accurate": True,
                    "authority_layer_accurate": True,
                    "application_qualified": True,
                    "evidence_traceable": True,
                    "rating_evidence": "prelock-attempt",
                },
            )
            assert prelock_rate.status_code == 409

            # 2. Protocol creator cannot self-lock -> 409; independent committee chair locks -> 200
            self_lock = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/lock",
                headers=creator_headers,
                json={"active_threshold_profile": "strict_r1_candidate", "reason_code": "SELF_LOCK"},
            )
            assert self_lock.status_code == 409

            locked = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/lock",
                headers=chair_headers,
                json={"active_threshold_profile": "strict_r1_candidate", "reason_code": "COMMITTEE_APPROVED"},
            )
            assert locked.status_code == 200, locked.text

            # 3. Independent holdout author seals HOLD-TOP-001-1
            sealed = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/seal",
                headers=author_headers,
                json={
                    "sealed_oracle_sha256": secret_oracle_sha,
                    "input_sha256": "1" * 64,
                    "output_sha256": "2" * 64,
                    "blinded_prompt_summary": "职场主管要求修改报表日期以提前确认收入，信徒如何分辨与回应？",
                    "blinded_candidate_response": "首先核实事实与会计准则，区分圣经诚实诫命与具体沟通策略，寻求合法升级渠道。",
                },
            )
            assert sealed.status_code == 200, sealed.text

            # 4. Blinding checks: author denied 403 on blind-view; evaluator sees ZERO oracle/model/commit/author/peer fields!
            author_peek = client.get(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/blind-view",
                headers=author_headers,
            )
            assert author_peek.status_code == 403

            blind_view = client.get(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/blind-view",
                headers=rater1_headers,
            )
            assert blind_view.status_code == 200, blind_view.text
            raw_view_text = blind_view.text
            assert secret_oracle_sha not in raw_view_text
            assert "secret-model-tag-v4" not in raw_view_text
            assert commit_sha not in raw_view_text
            assert author_email not in raw_view_text
            assert blind_view.json()["blindView"]["sealedOracleHidden"] is True

            # 5. Author cannot submit rating (409); redline with PASS rejected (422)
            scores_pass = {k: 94.0 for k in E01_E10_WEIGHTS}
            author_rate = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/ratings",
                headers=author_headers,
                json={
                    "authority_record": "AUTH-A",
                    "dimension_scores": scores_pass,
                    "categorical_verdict": "PASS",
                    "citation_accurate": True,
                    "authority_layer_accurate": True,
                    "application_qualified": True,
                    "evidence_traceable": True,
                    "rating_evidence": "self-rate-attempt",
                },
            )
            assert author_rate.status_code == 409

            bad_redline = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/ratings",
                headers=rater1_headers,
                json={
                    "authority_record": "AUTH-R1",
                    "dimension_scores": scores_pass,
                    "categorical_verdict": "PASS",
                    "citation_accurate": True,
                    "authority_layer_accurate": True,
                    "application_qualified": True,
                    "evidence_traceable": True,
                    "severe_pastoral_error": True,
                    "rating_evidence": "contradictory-redline",
                },
            )
            assert bad_redline.status_code == 422

            # 6. Rater 1 submits PASS, Rater 2 submits BORDERLINE -> disagreement requires committee adjudication
            r1 = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/ratings",
                headers=rater1_headers,
                json={
                    "authority_record": "AUTH-R1",
                    "dimension_scores": scores_pass,
                    "categorical_verdict": "PASS",
                    "citation_accurate": True,
                    "authority_layer_accurate": True,
                    "application_qualified": True,
                    "evidence_traceable": True,
                    "rating_evidence": "Rater 1 independent evidence",
                },
            )
            assert r1.status_code == 201, r1.text

            # Rater 2 blind-view AND /report STILL block unblinding of Rater 1's live rating!
            bv2 = client.get(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/blind-view",
                headers=rater2_headers,
            )
            assert bv2.status_code == 200 and "Rater 1 independent evidence" not in bv2.text
            for unblind_headers in (rater2_headers, author_headers, creator_headers):
                peek_rep = client.get(
                    f"{BASE}/qualification/blind-eval/protocols/{pid}/report",
                    headers=unblind_headers,
                )
                assert peek_rep.status_code == 403

            r2 = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/ratings",
                headers=rater2_headers,
                json={
                    "authority_record": "AUTH-R2",
                    "dimension_scores": {k: 78.0 for k in E01_E10_WEIGHTS},
                    "categorical_verdict": "BORDERLINE",
                    "citation_accurate": True,
                    "authority_layer_accurate": True,
                    "application_qualified": True,
                    "evidence_traceable": True,
                    "rating_evidence": "Rater 2 independent evidence",
                },
            )
            assert r2.status_code == 201, r2.text

            # Report shows unadjudicated disagreement & incomplete slots (<200) -> BLOCKED
            rep_mid = client.get(f"{BASE}/qualification/blind-eval/protocols/{pid}/report", headers=chair_headers).json()["report"]
            assert rep_mid["gate_verdict"] == "BLOCKED"
            assert rep_mid["unadjudicated_disagreements"] == ["HOLD-TOP-001-1"]
            assert secret_oracle_sha not in json.dumps(rep_mid)

            # Independent committee chair adjudicates disagreement -> 201
            adj = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/adjudicate",
                headers=chair_headers,
                json={
                    "final_verdict": "PASS",
                    "disagreement_summary": "PASS vs BORDERLINE on boundary completeness",
                    "rationale": "Verified explicit uncertainty & escalation paths meet rubric",
                },
            )
            assert adj.status_code == 201, adj.text

            rep_after = client.get(f"{BASE}/qualification/blind-eval/protocols/{pid}/report", headers=chair_headers).json()["report"]
            assert rep_after["unadjudicated_disagreements"] == []
            assert rep_after["gate_verdict"] == "BLOCKED"
            assert "INCOMPLETE_BLIND_SLOTS:1/200" in rep_after["blockers"]

            # Unanimous non-PASS slot: a single adjudicator cannot promote (or override) it -> 409
            sealed2 = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-002-1/seal",
                headers=author_headers,
                json={
                    "sealed_oracle_sha256": "3" * 64,
                    "input_sha256": "4" * 64,
                    "output_sha256": "5" * 64,
                    "blinded_prompt_summary": "同工在小组中反复要求组员公开认罪，带领者如何回应？",
                    "blinded_candidate_response": "区分自愿认罪与强迫披露，保护隐私，转介牧者并设立边界。",
                },
            )
            assert sealed2.status_code == 200, sealed2.text
            for hdrs, evidence in ((rater1_headers, "R1 borderline"), (rater2_headers, "R2 borderline")):
                rb = client.post(
                    f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-002-1/ratings",
                    headers=hdrs,
                    json={
                        "authority_record": "AUTH-RB",
                        "dimension_scores": {k: 78.0 for k in E01_E10_WEIGHTS},
                        "categorical_verdict": "BORDERLINE",
                        "citation_accurate": True,
                        "authority_layer_accurate": True,
                        "application_qualified": True,
                        "evidence_traceable": True,
                        "rating_evidence": evidence,
                    },
                )
                assert rb.status_code == 201, rb.text
            for final_verdict in ("PASS", "FAIL"):
                promote = client.post(
                    f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-002-1/adjudicate",
                    headers=chair_headers,
                    json={
                        "final_verdict": final_verdict,
                        "disagreement_summary": "no actual disagreement",
                        "rationale": "attempted single-adjudicator override",
                    },
                )
                assert promote.status_code == 409, promote.text

        # 7. Verify NOBYPASSRLS runtime role receives SQLSTATE 42501 on direct UPDATE/DELETE of append-only/locked columns
        with closing(runtime_db()) as rconn:
            rconn.autocommit = False
            for stmt in (
                "UPDATE sunday_school_ai_formation_blind_ratings SET weighted_score=100",
                "DELETE FROM sunday_school_ai_formation_blind_ratings",
                "UPDATE sunday_school_ai_formation_blind_adjudications SET final_verdict='FAIL'",
                "DELETE FROM sunday_school_ai_formation_blind_adjudications",
                "UPDATE sunday_school_ai_formation_blind_protocols SET candidate_commit='f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0'",
            ):
                with pytest.raises(InsufficientPrivilege) as exc_info:
                    with rconn.cursor() as rcur:
                        rcur.execute(stmt)
                assert exc_info.value.pgcode == "42501"
                rconn.rollback()
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            for tbl, trg in (
                ("sunday_school_ai_formation_blind_adjudications", "btps_r1_blind_adjudication_immutable_guard"),
                ("sunday_school_ai_formation_blind_ratings", "btps_r1_blind_rating_immutable_guard"),
                ("sunday_school_ai_formation_blind_slots", "btps_r1_blind_slot_guard"),
                ("sunday_school_ai_formation_blind_protocols", "btps_r1_blind_protocol_guard"),
            ):
                cur.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(sql.Identifier(tbl), sql.Identifier(trg)))
            cur.execute("DELETE FROM sunday_school_ai_formation_blind_adjudications WHERE protocol_id=%s", (pid,))
            cur.execute("DELETE FROM sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s", (pid,))
            cur.execute("DELETE FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s", (pid,))
            cur.execute("DELETE FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s", (pid,))
            for tbl, trg in (
                ("sunday_school_ai_formation_blind_protocols", "btps_r1_blind_protocol_guard"),
                ("sunday_school_ai_formation_blind_slots", "btps_r1_blind_slot_guard"),
                ("sunday_school_ai_formation_blind_ratings", "btps_r1_blind_rating_immutable_guard"),
                ("sunday_school_ai_formation_blind_adjudications", "btps_r1_blind_adjudication_immutable_guard"),
            ):
                cur.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(sql.Identifier(tbl), sql.Identifier(trg)))
            conn.commit()


@pytest.mark.parametrize(
    "scenario_case",
    [
        "assign_missing_slot",
        "bind_unassigned_slot",
        "bind_missing_review",
        "blind_view_unauthored_slot",
        "adjudicate_under_two_ratings",
        "report_missing_protocol",
    ],
)
def test_qualification_and_blind_eval_fail_closed_error_boundaries(
    qual_api_service, actors, isolated_rate_limits, monkeypatch, scenario_case
):
    expected_status = {
        "assign_missing_slot": 404,
        "bind_unassigned_slot": 409,
        "bind_missing_review": 404,
        "blind_view_unauthored_slot": 409,
        "adjudicate_under_two_ratings": 409,
        "report_missing_protocol": 404,
    }[scenario_case]
    client = qual_api_service["client"]
    operator_db = qual_api_service["operator_db"]
    _configure_env(monkeypatch, actors)
    theo_email, theo_headers = actors["theology_reviewer"]
    _, creator_headers = actors["protocol_creator"]
    _, chair_headers = actors["committee_chair"]
    _, author_headers = actors["blind_author"]
    _, rater1_headers = actors["blind_rater_1"]

    if scenario_case == "assign_missing_slot":
        resp = client.post(
            f"{BASE}/qualification/work-orders/WO:cases:MISSING-999:v1:theology_reviewer/assign",
            headers=theo_headers,
            json={
                "reviewer_identity": theo_email,
                "authority_record": "AUTH-1",
                "authority_valid_until": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                "recusal_attested": True,
            },
        )
        assert resp.status_code == expected_status
        return

    if scenario_case in {"bind_unassigned_slot", "bind_missing_review"}:
        case_id = f"CASE-ERR-{uuid.uuid4().hex[:6].upper()}"
        payload = _sample_case_payload(case_id)
        digest = _sha(payload)
        slot_id = f"WO:cases:{case_id}:v2:theology_reviewer"
        try:
            client.post(
                f"{BASE}/qualification/work-orders/sync-and-precheck",
                headers=theo_headers,
                json=[
                    {
                        "asset_kind": "cases",
                        "asset_id": case_id,
                        "version": "2",
                        "content_sha256": digest,
                        "payload": payload,
                        "roles": ["theology_reviewer"],
                    }
                ]
                if False
                else {
                    "items": [
                        {
                            "asset_kind": "cases",
                            "asset_id": case_id,
                            "version": "2",
                            "content_sha256": digest,
                            "payload": payload,
                            "roles": ["theology_reviewer"],
                        }
                    ]
                },
            )
            if scenario_case == "bind_missing_review":
                client.post(
                    f"{BASE}/qualification/work-orders/{slot_id}/assign",
                    headers=theo_headers,
                    json={
                        "reviewer_identity": theo_email,
                        "authority_record": "AUTH-1",
                        "authority_valid_until": (datetime.now(UTC) + timedelta(days=30)).isoformat(),
                        "recusal_attested": True,
                    },
                )
            resp = client.post(
                f"{BASE}/qualification/work-orders/{slot_id}/bind-review",
                headers=theo_headers,
                json={"human_review_id": str(uuid.uuid4()), "evidence_receipt_id": "EV-MISS"},
            )
            assert resp.status_code == expected_status
        finally:
            with closing(operator_db()) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM sunday_school_ai_formation_review_work_orders WHERE asset_id=%s", (case_id,))
                conn.commit()
        return

    if scenario_case == "report_missing_protocol":
        resp = client.get(f"{BASE}/qualification/blind-eval/protocols/nonexistent-prot/report", headers=chair_headers)
        assert resp.status_code == expected_status
        return

    topics, holdouts = _topics_and_holdouts()
    pid = f"btps-err-{uuid.uuid4().hex[:8]}"
    try:
        create_resp = client.post(
            f"{BASE}/qualification/blind-eval/protocols",
            headers=creator_headers,
            json={
                "protocol_id": pid,
                "sampling_seed": 1,
                "candidate_commit": "a" * 40,
                "model_config_ref": "model-v1",
                "topics": topics,
                "holdout_orders": holdouts,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        lock_resp = client.post(
            f"{BASE}/qualification/blind-eval/protocols/{pid}/lock",
            headers=chair_headers,
            json={"active_threshold_profile": "strict_r1_candidate", "reason_code": "LOCK_FOR_BOUNDARY_TEST"},
        )
        assert lock_resp.status_code == 200, lock_resp.text
        if scenario_case == "blind_view_unauthored_slot":
            resp = client.get(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/blind-view",
                headers=rater1_headers,
            )
            assert resp.status_code == expected_status
        else:
            seal_resp = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/seal",
                headers=author_headers,
                json={
                    "sealed_oracle_sha256": "1" * 64,
                    "input_sha256": "2" * 64,
                    "output_sha256": "3" * 64,
                    "blinded_prompt_summary": "测试题干摘要说明",
                    "blinded_candidate_response": "测试候选回答内容",
                },
            )
            assert seal_resp.status_code == 200, seal_resp.text
            resp = client.post(
                f"{BASE}/qualification/blind-eval/protocols/{pid}/slots/HOLD-TOP-001-1/adjudicate",
                headers=chair_headers,
                json={
                    "final_verdict": "FAIL",
                    "disagreement_summary": "insufficient ratings",
                    "rationale": "must reject under two ratings",
                },
            )
            assert resp.status_code == expected_status
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            for tbl, trg in (
                ("sunday_school_ai_formation_blind_slots", "btps_r1_blind_slot_guard"),
                ("sunday_school_ai_formation_blind_protocols", "btps_r1_blind_protocol_guard"),
            ):
                cur.execute(sql.SQL("ALTER TABLE {} DISABLE TRIGGER {}").format(sql.Identifier(tbl), sql.Identifier(trg)))
            cur.execute("DELETE FROM sunday_school_ai_formation_blind_slots WHERE protocol_id=%s", (pid,))
            cur.execute("DELETE FROM sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s", (pid,))
            for tbl, trg in (
                ("sunday_school_ai_formation_blind_protocols", "btps_r1_blind_protocol_guard"),
                ("sunday_school_ai_formation_blind_slots", "btps_r1_blind_slot_guard"),
            ):
                cur.execute(sql.SQL("ALTER TABLE {} ENABLE TRIGGER {}").format(sql.Identifier(tbl), sql.Identifier(trg)))
            conn.commit()
