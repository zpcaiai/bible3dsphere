"""Live PostgreSQL acceptance for the Batch 01-12 trust boundaries."""

from __future__ import annotations

import os
import hashlib
import json
import uuid
from pathlib import Path

import pytest

import main
from psycopg2 import sql
from psycopg2.errors import RaiseException
from psycopg2.extras import Json, RealDictCursor


ROOT = Path(__file__).parents[1]
BASE = "/api/v1/sunday-school/ai-formation"
_test_client_ip_counter = 10


@pytest.fixture(scope="module")
def _test_db_session():
    """One real lifespan owns schema startup, the pool and shutdown per module."""
    from fastapi.testclient import TestClient

    # The shared session fixture initializes the DB before TestClient initializes
    # it again. This module exercises the complete native lifespan directly.
    with TestClient(main.app) as live_client:
        yield live_client


@pytest.fixture
def client(_test_db_session):
    """Keep request identities isolated while retaining the real running app."""
    _test_db_session.cookies.clear()
    try:
        yield _test_db_session
    finally:
        _test_db_session.cookies.clear()


@pytest.fixture(scope="module", autouse=True)
def ai_formation_schema(_test_db_session):
    """Apply pending migrations once through the application's checksum ledger."""
    from core.migrations import run_migrations

    # Replaying 0239 manually reinstates its older reviewer-role constraint
    # after 0241 has already admitted five-role reviews in a previous run.
    # The canonical runner preserves order, checksum validation and its lock.
    run_migrations(main.DATABASE_URL, strict=True)


def _register(client, label: str) -> tuple[str, dict[str, str]]:
    global _test_client_ip_counter
    _test_client_ip_counter += 1
    # These are distinct human roles, so model them as distinct clients instead
    # of defeating the production five-per-minute verification-code limiter.
    client_headers = {"X-Forwarded-For": f"198.51.100.{_test_client_ip_counter}"}
    email = f"ai-formation-{label}-{uuid.uuid4().hex[:10]}@example.com"
    sent = client.post("/api/auth/email/send-code", json={"email": email}, headers=client_headers)
    assert sent.status_code == 200
    registered = client.post(
        "/api/auth/email/register",
        json={"email": email, "code": sent.json()["dev_code"], "password": "testpassword123", "nickname": label},
        headers=client_headers,
    )
    assert registered.status_code == 200
    token = client.cookies.get("biblesphere_session")
    assert token
    return email, {"Authorization": f"Bearer {token}", **client_headers}


def _make_admin(email: str) -> None:
    conn = main._get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=TRUE WHERE LOWER(email)=LOWER(%s)", (email,))
        conn.commit()
    finally:
        main._release_db(conn)
    main._ADMIN_CACHE.pop(email, None)


def _context(age_band: str = "adult") -> dict:
    return {
        "role": "learner",
        "age_band": age_band,
        "locale": "zh-CN",
        "goals": ["ai_discernment"],
        "accessibility_needs": [],
        "device_context": "prefer_not_to_say",
        "consent": {
            "data_minimization_accepted": True,
            "guardian_confirmed": True if age_band != "adult" else None,
            "pastoral_followup_allowed": False,
        },
    }


def test_owner_scoped_record_lifecycle_age_gate_and_data_rights(client, monkeypatch):
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    _email, headers = _register(client, "learner")
    body = {
        "record_type": "learner_context",
        "payload": _context(),
        "idempotency_key": f"context-{uuid.uuid4()}",
        "retention_days": 30,
    }
    created = client.post(f"{BASE}/records", json=body, headers=headers)
    assert created.status_code == 201, created.text
    record = created.json()["record"]
    replay = client.post(f"{BASE}/records", json=body, headers=headers)
    assert replay.status_code == 201
    assert replay.json()["idempotentReplay"] is True

    changed = _context()
    changed["goals"] = ["attention", "ai_discernment"]
    updated = client.patch(
        f"{BASE}/records/{record['id']}",
        json={"payload": changed, "expected_revision": 1},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["record"]["revision"] == 2
    stale = client.patch(
        f"{BASE}/records/{record['id']}",
        json={"payload": changed, "expected_revision": 1},
        headers=headers,
    )
    assert stale.status_code == 409
    paused = client.post(
        f"{BASE}/records/{record['id']}/transition",
        json={"transition": "pause", "expected_revision": 2},
        headers=headers,
    )
    assert paused.status_code == 200
    assert paused.json()["record"]["status"] == "paused"

    mismatch = client.get(f"{BASE}/content?age_band=13_15", headers=headers)
    assert mismatch.status_code == 403
    export = client.get(f"{BASE}/data-rights/export", headers=headers)
    assert export.status_code == 200
    assert [item["id"] for item in export.json()["records"]] == [record["id"]]
    deleted = client.delete(f"{BASE}/data-rights/records", headers=headers)
    assert deleted.status_code == 200
    assert deleted.json()["deletedRecords"] == 1
    assert client.get(f"{BASE}/data-rights/export", headers=headers).json()["records"] == []


def test_content_requires_named_distinct_reviewers_and_separate_publisher(client, monkeypatch):
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    reviewers = {
        role: _register(client, role)
        for role in (
            "theology_reviewer", "pastoral_reviewer", "child_safety_reviewer",
            "rights_reviewer", "content_reviewer",
        )
    }
    publisher_email, publisher_headers = _register(client, "publisher")
    for email, _headers in (*reviewers.values(), (publisher_email, publisher_headers)):
        _make_admin(email)
    reviewer_env = {
        "theology_reviewer": "AI_FORMATION_THEOLOGY_REVIEWERS",
        "pastoral_reviewer": "AI_FORMATION_PASTORAL_REVIEWERS",
        "child_safety_reviewer": "AI_FORMATION_CHILD_SAFETY_REVIEWERS",
        "rights_reviewer": "AI_FORMATION_PRIVACY_RIGHTS_REVIEWERS",
        "content_reviewer": "AI_FORMATION_CONTENT_REVIEWERS",
    }
    for role, (email, _headers) in reviewers.items():
        monkeypatch.setenv(reviewer_env[role], email)
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", publisher_email)
    # The product intentionally prefers its HttpOnly browser cookie over a
    # Bearer token. Clear the last registration cookie so each test request can
    # exercise a distinct native-client identity through Authorization.
    client.cookies.clear()

    theology_email, theology_headers = reviewers["theology_reviewer"]
    queue = client.get(f"{BASE}/content/review-queue?batch_id=01", headers=theology_headers)
    assert queue.status_code == 200
    required_roles = [
        "theology_reviewer", "pastoral_reviewer", "child_safety_reviewer",
        "rights_reviewer", "content_reviewer",
    ]
    content = next(item for item in queue.json()["content"] if item["required_reviews_json"] == required_roles)
    path = f"{BASE}/content/{content['id']}/versions/{content['version']}"
    unauthorized = client.post(
        f"{path}/reviews",
        json={
            "reviewer_role": "pastoral_reviewer", "decision": "approve",
            "content_sha256": content["content_sha256"], "reason_codes": ["TEST_ROLE_BOUNDARY"],
        },
        headers=theology_headers,
    )
    assert unauthorized.status_code == 403
    missing_attestations = client.post(
        f"{path}/reviews",
        json={
            "reviewer_role": "theology_reviewer", "decision": "approve",
            "content_sha256": content["content_sha256"], "reason_codes": ["TEST_APPROVAL"],
        },
        headers=theology_headers,
    )
    assert missing_attestations.status_code == 422
    assert missing_attestations.json()["detail"]["missingAttestations"]

    from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS

    for role in required_roles:
        _email, headers = reviewers[role]
        reviewed = client.post(
            f"{path}/reviews",
            json={
                "reviewer_role": role, "decision": "approve",
                "content_sha256": content["content_sha256"],
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
            },
            headers=headers,
        )
        assert reviewed.status_code == 201, reviewed.text
    assert reviewed.json()["reviewStatus"] == "approved"
    detail = client.get(path, headers=theology_headers).json()
    assert detail["reviewSummary"]["pendingRoles"] == []
    assert set(detail["reviewSummary"]["approvedRoles"]) == set(required_roles)

    reviewer_publish = client.post(
        f"{path}/publish",
        json={"content_sha256": content["content_sha256"], "reason_code": "TEST_PUBLISH"},
        headers=theology_headers,
    )
    assert reviewer_publish.status_code == 403
    published = client.post(
        f"{path}/publish",
        json={"content_sha256": content["content_sha256"], "reason_code": "TEST_PUBLISH"},
        headers=publisher_headers,
    )
    assert published.status_code == 200, published.text
    retired = client.post(f"{path}/retire", headers=publisher_headers)
    assert retired.status_code == 200


def test_release_decision_fails_closed_without_exact_evidence(client, monkeypatch):
    release_email, headers = _register(client, "release")
    _make_admin(release_email)
    monkeypatch.setenv("AI_FORMATION_RELEASE_AUTHORITIES", release_email)
    artifact_sha = "a" * 64
    decision = {
        "artifact_id": "ai-formation-web-api",
        "artifact_version": "test-1",
        "environment": "staging",
        "artifact_sha256": artifact_sha,
        "decision": "approved",
        "rollout_percent": 100,
        "rollback_owner": "rollback@example.com",
        "incident_owner": "incident@example.com",
        "reason_codes": ["TEST_ONLY"],
    }
    blocked = client.post(f"{BASE}/certification/release-decisions", json=decision, headers=headers)
    assert blocked.status_code == 409
    detail = blocked.json()["detail"]
    assert detail["message"] == "Release gates are not ready"
    assert len(detail["blockers"]) == 10


def test_scenario_runtime_pins_approved_version_and_accepts_bounded_choices_only(client, monkeypatch):
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    _email, headers = _register(client, "scenario")
    context = client.post(
        f"{BASE}/records",
        json={
            "record_type": "learner_context", "payload": _context(),
            "idempotency_key": f"scenario-context-{uuid.uuid4()}", "retention_days": 30,
        },
        headers=headers,
    )
    assert context.status_code == 201

    # Content review/publisher separation is accepted above. This test fixture
    # activates the exact immutable scenario seed only to exercise the runtime.
    conn = main._get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET review_status='approved',published_at=NOW(),retired_at=NULL "
                "WHERE batch_id='10' AND content_kind='scenario-runtime-scenarios.seed'"
            )
        conn.commit()
    finally:
        main._release_db(conn)

    available = client.get(f"{BASE}/scenarios", headers=headers)
    assert available.status_code == 200
    scenario = available.json()["scenarios"][0]
    started = client.post(
        f"{BASE}/scenarios/sessions",
        json={"scenario_id": scenario["id"], "idempotency_key": f"scenario-{uuid.uuid4()}", "retention_days": 30},
        headers=headers,
    )
    assert started.status_code == 201, started.text
    session = started.json()["session"]
    assert started.json()["scenario"]["contentSha256"] == scenario["contentSha256"]
    assert {item["id"] for item in started.json()["choices"]} == {"observe", "pause", "seek_help", "repair", "skip", "complete"}

    paused = client.post(
        f"{BASE}/scenarios/sessions/{session['id']}/choices",
        json={"choice": "pause", "expected_revision": 1}, headers=headers,
    )
    assert paused.status_code == 200
    assert paused.json()["rawFreeTextPersisted"] is False
    stale = client.post(
        f"{BASE}/scenarios/sessions/{session['id']}/choices",
        json={"choice": "observe", "expected_revision": 1}, headers=headers,
    )
    assert stale.status_code == 409
    completed = client.post(
        f"{BASE}/scenarios/sessions/{session['id']}/choices",
        json={"choice": "complete", "expected_revision": 2}, headers=headers,
    )
    assert completed.status_code == 200
    assert completed.json()["session"]["status"] == "completed"


@pytest.fixture(scope="module")
def r1_client(_test_db_session):
    """Use the same actual application, authentication and PostgreSQL pool."""
    yield _test_db_session


@pytest.fixture(scope="module")
def r1_review_team(r1_client):
    """Six real test identities may independently review multiple test assets."""
    roles = [
        "theology_reviewer", "pastoral_reviewer", "child_safety_reviewer",
        "rights_reviewer", "content_reviewer",
    ]
    identities = {role: _register(r1_client, f"r1-{role}") for role in roles}
    publisher, publisher_headers = _register(r1_client, "r1-publisher")
    for email, _headers in identities.values():
        _make_admin(email)
    _make_admin(publisher)
    r1_client.cookies.clear()
    return identities, publisher, publisher_headers


@pytest.fixture
def r1_published_content(r1_client, r1_review_team, monkeypatch, request):
    """Synthetic, non-BTPS content approved through the real authenticated API."""
    client = r1_client
    from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS
    from routers.ai_formation import _REVIEW_AUTHORITY_ENV

    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    identities, publisher, publisher_headers = r1_review_team
    roles = list(identities)
    for role, (email, _headers) in identities.items():
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role], email)
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", publisher)
    client.cookies.clear()
    content_id = f"r1-regression-{uuid.uuid4().hex}"
    payload = {"title": "Synthetic transaction regression fixture"}
    digest = hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    conn = main._get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content "
                "(id,batch_id,content_kind,version,authority_level,review_status,"
                "age_bands_json,content_json,created_by,content_sha256,required_reviews_json) "
                "VALUES(%s,'01','r1-transaction-fixture','1','PRODUCT_DEFAULT','theology_review',"
                "%s,%s,'synthetic-author@example.test',%s,%s)",
                (content_id, Json(["adult"]), Json(payload), digest, Json(roles)),
            )
        conn.commit()
    finally:
        main._release_db(conn)
    def cleanup_content():
        conn = main._get_db()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (content_id,))
            conn.commit()
        finally:
            main._release_db(conn)

    request.addfinalizer(cleanup_content)
    path = f"{BASE}/content/{content_id}/versions/1"
    for role, (_email, headers) in identities.items():
        response = client.post(f"{path}/reviews", headers=headers, json={
            "reviewer_role": role, "decision": "approve", "content_sha256": digest,
            "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
        })
        assert response.status_code == 201, response.text
    published = client.post(f"{path}/publish", headers=publisher_headers, json={
        "content_sha256": digest, "reason_code": "SYNTHETIC_REGRESSION_ONLY",
    })
    assert published.status_code == 200, published.text
    return {
        "id": content_id, "path": path, "digest": digest,
        "headers": identities["theology_reviewer"][1],
        "published_at": published.json()["publishedAt"],
        "attestations": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
    }


def _r1_postimage(content_id):
    """Read committed state on a newly borrowed physical DB connection."""
    conn = main._get_db()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT review_status,published_at,retired_at,updated_at "
                "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1'",
                (content_id,),
            )
            content = dict(cur.fetchone())
            cur.execute(
                "SELECT id,decision FROM sunday_school_ai_formation_content_reviews "
                "WHERE content_id=%s AND content_version='1' ORDER BY id",
                (content_id,),
            )
            reviews = [dict(row) for row in cur.fetchall()]
            cur.execute(
                "SELECT action,reason_codes_json FROM sunday_school_ai_formation_audit "
                "WHERE resource_id=%s ORDER BY id", (f"{content_id}@1",),
            )
            audit = [dict(row) for row in cur.fetchall()]
        return content, reviews, audit
    finally:
        conn.rollback()
        main._release_db(conn)


@pytest.mark.parametrize("decision", ["reject", "request_changes"])
def test_r1_negative_review_withdraws_atomically_and_reapproval_stays_unpublished(
    r1_client, r1_published_content, decision,
):
    client = r1_client
    fixture = r1_published_content
    before, _, _ = _r1_postimage(fixture["id"])
    reviewed = client.post(f"{fixture['path']}/reviews", headers=fixture["headers"], json={
        "reviewer_role": "theology_reviewer", "decision": decision,
        "content_sha256": fixture["digest"], "reason_codes": ["SYNTHETIC_REVIEW_CHANGE"],
    })
    assert reviewed.status_code == 201, reviewed.text
    content, reviews, audit = _r1_postimage(fixture["id"])
    assert content["published_at"] is None
    assert content["review_status"] != "approved"
    assert before["published_at"] <= content["retired_at"] <= content["updated_at"]
    assert len(reviews) == 6
    withdrawal = [row for row in audit if row["action"] == "content.auto_retired"]
    assert len(withdrawal) == 1
    assert set(withdrawal[0]["reason_codes_json"]) == {
        "REVIEW_APPROVAL_LOST", f"REVIEW_ID:{reviewed.json()['reviewId']}",
        f"CONTENT_SHA256:{fixture['digest']}",
        f"PREVIOUS_PUBLISHED_AT:{before['published_at'].isoformat()}",
    }
    approved = client.post(f"{fixture['path']}/reviews", headers=fixture["headers"], json={
        "reviewer_role": "theology_reviewer", "decision": "approve",
        "content_sha256": fixture["digest"], "reason_codes": fixture["attestations"],
    })
    assert approved.status_code == 201, approved.text
    after, _, _ = _r1_postimage(fixture["id"])
    assert after["review_status"] == "approved"
    assert after["published_at"] is None
    assert after["retired_at"] == content["retired_at"]


@pytest.mark.parametrize("failed_action", ["content.reviewed", "content.auto_retired"])
def test_r1_actual_database_audit_failure_rolls_back_review_and_withdrawal(
    r1_client, r1_published_content, failed_action,
):
    client = r1_client
    fixture = r1_published_content
    before = _r1_postimage(fixture["id"])
    identifier = f"r1_audit_failure_{uuid.uuid4().hex}"
    conn = main._get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(sql.SQL(
                "CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                "BEGIN IF NEW.resource_id={} AND NEW.action={} THEN "
                "RAISE EXCEPTION 'synthetic scoped R1 audit failure'; END IF; RETURN NEW; END $body$"
            ).format(sql.Identifier(identifier), sql.Literal(f"{fixture['id']}@1"), sql.Literal(failed_action)))
            cur.execute(sql.SQL(
                "CREATE TRIGGER {} BEFORE INSERT ON sunday_school_ai_formation_audit "
                "FOR EACH ROW EXECUTE FUNCTION {}()"
            ).format(sql.Identifier(identifier), sql.Identifier(identifier)))
        conn.commit()
        with pytest.raises(RaiseException, match="synthetic scoped R1 audit failure"):
            client.post(f"{fixture['path']}/reviews", headers=fixture["headers"], json={
                "reviewer_role": "theology_reviewer", "decision": "reject",
                "content_sha256": fixture["digest"], "reason_codes": ["SYNTHETIC_FAILURE_TEST"],
            })
        assert _r1_postimage(fixture["id"]) == before
    finally:
        conn.rollback()
        try:
            with conn.cursor() as cur:
                cur.execute(sql.SQL("DROP TRIGGER IF EXISTS {} ON sunday_school_ai_formation_audit").format(
                    sql.Identifier(identifier),
                ))
                cur.execute(sql.SQL("DROP FUNCTION IF EXISTS {}()").format(sql.Identifier(identifier)))
            conn.commit()
        finally:
            main._release_db(conn)


@pytest.mark.parametrize("revocation", ["reviewer", "publisher", "named_role"])
def test_r1_publication_rechecks_current_authority(
    r1_client, r1_published_content, r1_review_team, monkeypatch, revocation,
):
    from psycopg2 import connect

    fixture = r1_published_content
    identities, publisher, publisher_headers = r1_review_team
    reviewer, reviewer_headers = identities["theology_reviewer"]
    target = publisher if revocation == "publisher" else reviewer
    assert target.lower() not in main.ADMIN_EMAILS
    warmed = r1_client.get(fixture["path"], headers=publisher_headers)
    assert warmed.status_code == 200, warmed.text
    assert main._is_admin(publisher) is True
    physical = connect(main.DATABASE_URL, connect_timeout=10, application_name="btps_gov02_authority_oracle")
    with physical.cursor() as cur:
        cur.execute("SELECT current_database(),pg_backend_pid()")
        database, backend_pid = cur.fetchone()
        assert database in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"} and backend_pid > 0
        cur.execute("SELECT is_admin FROM users WHERE email=%s", (target,))
        original_admin = cur.fetchone()[0]
        cur.execute("SELECT role,updated_at FROM user_roles WHERE email=%s", (target,))
        original_role = cur.fetchone()
    physical.commit()
    print("BTPS_GOV02_OWNED_AUTHORITY "+json.dumps({
        "revocation": revocation, "database": database, "backend_pid": backend_pid,
    }), flush=True)

    def restore_exact_grants():
        physical.rollback()
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=%s WHERE email=%s", (original_admin, target))
            if original_role is None:
                cur.execute("DELETE FROM user_roles WHERE email=%s", (target,))
            else:
                cur.execute(
                    "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,%s,%s) "
                    "ON CONFLICT(email) DO UPDATE SET role=EXCLUDED.role,updated_at=EXCLUDED.updated_at",
                    (target, original_role[0], original_role[1]),
                )
        physical.commit()
        main._ADMIN_CACHE.pop(target, None)

    body = {"content_sha256": fixture["digest"], "reason_code": "SYNTHETIC_CURRENT_AUTHORITY_ONLY"}
    old_named_authority = os.environ["AI_FORMATION_THEOLOGY_REVIEWERS"]
    try:
        if revocation == "reviewer":
            revoked = r1_client.post(
                f"/api/admin/users/{reviewer}/set-admin", headers=publisher_headers,
                json={"is_admin": False},
            )
            assert revoked.status_code == 200, revoked.text
            denied = r1_client.get(fixture["path"], headers=reviewer_headers)
            assert denied.status_code == 403, denied.text
        elif revocation == "publisher":
            # A real independently committed grant change leaves this worker's
            # genuine preheated cache intact. This is not a multi-worker claim.
            with physical.cursor() as cur:
                cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (publisher,))
                cur.execute(
                    "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
                    "ON CONFLICT(email) DO UPDATE SET role='user',updated_at=NOW()", (publisher,),
                )
            physical.commit()
            assert main._is_admin(publisher) is True
        else:
            # Trusted process configuration only: not persistent/cross-worker revocation.
            monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", "")
        attempted = r1_client.post(f"{fixture['path']}/publish", headers=publisher_headers, json=body)
        assert attempted.status_code == (403 if revocation == "publisher" else 409), attempted.text

        restore_exact_grants()
        monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", old_named_authority)
        if revocation == "publisher":
            # Create only a non-grant role row when none existed so its real
            # lock is observable; the exact original absence is restored below.
            with physical.cursor() as cur:
                cur.execute(
                    "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
                    "ON CONFLICT(email) DO NOTHING", (target,),
                )
            physical.commit()
        before = _r1_postimage(fixture["id"])
        with physical.cursor() as cur:
            if revocation == "publisher":
                cur.execute("SELECT role FROM user_roles WHERE email=%s FOR UPDATE", (target,))
            else:
                cur.execute("SELECT is_admin FROM users WHERE email=%s FOR UPDATE", (target,))
            assert cur.fetchone() is not None
        contended = r1_client.post(f"{fixture['path']}/publish", headers=publisher_headers, json=body)
        assert contended.status_code == 409, contended.text
        assert _r1_postimage(fixture["id"]) == before
        physical.rollback()
        recovered = r1_client.post(f"{fixture['path']}/publish", headers=publisher_headers, json=body)
        assert recovered.status_code == 200, recovered.text
        before_content_lock = _r1_postimage(fixture["id"])
        with physical.cursor() as cur:
            cur.execute(
                "SELECT id FROM sunday_school_ai_formation_content WHERE id=%s AND version='1' FOR UPDATE",
                (fixture["id"],),
            )
            assert cur.fetchone() is not None
        busy_content = r1_client.post(f"{fixture['path']}/publish", headers=publisher_headers, json=body)
        assert busy_content.status_code == 409, busy_content.text
        assert _r1_postimage(fixture["id"]) == before_content_lock
        physical.rollback()
        final_recovery = r1_client.post(f"{fixture['path']}/publish", headers=publisher_headers, json=body)
        assert final_recovery.status_code == 200, final_recovery.text
    finally:
        try:
            restore_exact_grants()
            monkeypatch.setenv("AI_FORMATION_THEOLOGY_REVIEWERS", old_named_authority)
        finally:
            physical.close()


@pytest.mark.parametrize("profile,expected", [
    ("role_only", True), ("static_allowlist", True), ("banned", False), ("missing", False), ("deleting", False),
])
def test_r1_current_authority_cursor_mode_uses_real_account_and_role_rows(r1_client, monkeypatch, profile, expected):
    from psycopg2 import connect

    if profile == "missing":
        email = f"missing-authority-{uuid.uuid4().hex}@example.com"
    else:
        email, _headers = _register(r1_client, "r1-authority-"+profile)
    assert email.lower() not in main.ADMIN_EMAILS
    conn = connect(main.DATABASE_URL, connect_timeout=10, application_name="btps_gov02_native_predicate")
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT current_database() AS database,pg_backend_pid() AS pid")
            observed = cur.fetchone()
            assert observed["database"] in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"}
            assert observed["pid"] > 0
            if profile == "role_only":
                cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
                cur.execute(
                    "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'admin',NOW()) "
                    "ON CONFLICT(email) DO UPDATE SET role='admin',updated_at=NOW()", (email,),
                )
            elif profile == "banned":
                cur.execute("UPDATE users SET is_admin=TRUE,is_banned=TRUE WHERE email=%s", (email,))
            elif profile == "deleting":
                cur.execute("UPDATE users SET is_admin=TRUE WHERE email=%s", (email,))
                cur.execute(
                    "INSERT INTO account_deletion_requests(user_id,status) "
                    "SELECT id,'processing' FROM users WHERE email=%s", (email,),
                )
            if profile in {"static_allowlist", "banned", "missing", "deleting"}:
                monkeypatch.setattr(main, "ADMIN_EMAILS", main.ADMIN_EMAILS | {email.lower()})
            conn.commit()
            assert main._is_admin(email, cursor=cur) is expected
    finally:
        conn.rollback()
        conn.close()
        r1_client.cookies.clear()


@pytest.fixture
def r1_admin_read_draft(r1_client, r1_review_team, request):
    """An owned draft needs no publication or simulated human signoff."""
    from psycopg2 import connect

    _identities, email, headers = r1_review_team
    content_id = f"r1-admin-read-{uuid.uuid4().hex}"
    payload = {"title": "Synthetic administrator read transaction fixture"}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    physical = connect(main.DATABASE_URL, connect_timeout=10, application_name="btps_admin_read_oracle")
    scope_verified = False
    grants_captured = False
    original_admin = None
    original_role = None

    def restore_grants():
        if not grants_captured:
            raise RuntimeError("Original grants have not been captured")
        physical.rollback()
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=%s WHERE email=%s", (original_admin, email))
            if original_role is None:
                cur.execute("DELETE FROM user_roles WHERE email=%s", (email,))
            else:
                cur.execute(
                    "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,%s,%s) "
                    "ON CONFLICT(email) DO UPDATE SET role=EXCLUDED.role,updated_at=EXCLUDED.updated_at",
                    (email, original_role[0], original_role[1]),
                )
        physical.commit()

    def cleanup():
        try:
            physical.rollback()
            if grants_captured:
                restore_grants()
            if scope_verified:
                with physical.cursor() as cur:
                    cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (content_id,))
                physical.commit()
        finally:
            physical.rollback()
            physical.close()
            main._ADMIN_CACHE.pop(email, None)
            r1_client.cookies.clear()

    request.addfinalizer(cleanup)
    with physical.cursor() as cur:
        cur.execute("SELECT current_database(),pg_backend_pid()")
        database, pid = cur.fetchone()
        assert database in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"} and pid > 0
        scope_verified = True
        cur.execute("SELECT is_admin FROM users WHERE email=%s", (email,))
        original_admin = cur.fetchone()[0]
        cur.execute("SELECT role,updated_at FROM user_roles WHERE email=%s", (email,))
        original_role = cur.fetchone()
        grants_captured = True
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
            "content_json,created_by,content_sha256,required_reviews_json) "
            "VALUES(%s,'01','r1-admin-read-fixture','1','PRODUCT_DEFAULT','theology_review',"
            "%s,%s,'synthetic-author@example.test',%s,%s)",
            (content_id, Json(["adult"]), Json(payload), digest, Json([])),
        )
    physical.commit()
    main._ADMIN_CACHE.pop(email, None)
    r1_client.cookies.clear()
    return {"id": content_id, "email": email, "headers": headers, "physical": physical,
            "restore_grants": restore_grants, "backend_pid": pid}


@pytest.mark.parametrize("entrypoint", ["queue", "detail"])
@pytest.mark.parametrize("profile", ["revoked", "granted", "locked"])
def test_r1_admin_reads_use_current_transaction_authority(r1_client, r1_admin_read_draft, entrypoint, profile):
    from concurrent.futures import Future
    from psycopg2 import connect
    from psycopg2.errors import LockNotAvailable
    from threading import Event, Thread
    from time import monotonic

    fixture = r1_admin_read_draft
    physical, email = fixture["physical"], fixture["email"]
    path = f"{BASE}/content/review-queue?batch_id=01" if entrypoint == "queue" else f"{BASE}/content/{fixture['id']}/versions/1"

    def read():
        return r1_client.get(path, headers=fixture["headers"])

    def assert_owned_draft(response):
        assert response.status_code == 200, response.text
        value = response.json()["content"]
        assert any(row["id"] == fixture["id"] for row in value) if entrypoint == "queue" else value["id"] == fixture["id"]

    def remove_persistent_grant():
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
            cur.execute(
                "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
                "ON CONFLICT(email) DO UPDATE SET role='user',updated_at=NOW()", (email,),
            )
        physical.commit()

    if profile == "revoked":
        assert main._is_admin(email) is True
        assert_owned_draft(read())
        remove_persistent_grant()
        assert main._is_admin(email) is True
        denied = read()
        assert denied.status_code == 403, denied.text
    elif profile == "granted":
        remove_persistent_grant()
        assert main._is_admin(email) is False
        fixture["restore_grants"]()
        assert main._is_admin(email) is False
        assert_owned_draft(read())
    else:
        assert main._is_admin(email) is True
        with physical.cursor() as cur:
            cur.execute("INSERT INTO user_roles(email,role) VALUES(%s,'user') ON CONFLICT(email) DO NOTHING", (email,))
        physical.commit()
        for relation in ["users", "user_roles"]:
            with physical.cursor() as cur:
                cur.execute(sql.SQL("SELECT email FROM {} WHERE email=%s FOR UPDATE").format(sql.Identifier(relation)), (email,))
                assert cur.fetchone() is not None
            try:
                contended = read()
                assert contended.status_code == 409, contended.text
            finally:
                physical.rollback()
            assert_owned_draft(read())

        observer = connect(main.DATABASE_URL, connect_timeout=10, application_name="btps_admin_read_lock_observer")
        pending = Future()
        release_wait = Event()
        backend = None

        def execute_read():
            try:
                pending.set_result(read())
            except BaseException as exc:
                pending.set_exception(exc)

        worker = None
        try:
            with physical.cursor() as cur:
                cur.execute("LOCK TABLE sunday_school_ai_formation_content IN ACCESS EXCLUSIVE MODE NOWAIT")
            worker = Thread(target=execute_read, name="btps-owned-admin-read", daemon=True)
            worker.start()
            deadline = monotonic() + 10
            while monotonic() < deadline and not pending.done():
                with observer.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        "SELECT pid,backend_start,pg_blocking_pids(pid) AS blockers FROM pg_stat_activity "
                        "WHERE datname=current_database() AND wait_event_type='Lock' "
                        "AND %s=ANY(pg_blocking_pids(pid)) "
                        "AND query LIKE 'SELECT id,batch_id,content_kind,version,content_sha256,%%'",
                        (fixture["backend_pid"],),
                    )
                    blocked = cur.fetchall()
                observer.rollback()
                assert len(blocked) <= 1
                if blocked:
                    backend = dict(blocked[0])
                    break
                release_wait.wait(0.05)
            assert backend is not None, "Actual content SELECT never waited on the exact owned table-lock backend"
            print("BTPS_ADMIN_READ_HELD_TRANSACTION "+json.dumps({
                "entrypoint": entrypoint, "request_backend_pid": backend["pid"],
                "table_lock_backend_pid": fixture["backend_pid"], "blockers": backend["blockers"],
            }), flush=True)
            try:
                with observer.cursor() as cur:
                    with pytest.raises(LockNotAvailable):
                        cur.execute("SELECT email FROM users WHERE email=%s FOR UPDATE NOWAIT", (email,))
            finally:
                observer.rollback()
        finally:
            physical.rollback()
            if worker is not None and worker.ident is not None:
                worker.join(timeout=10)
            if worker is not None and worker.is_alive() and backend:
                with observer.cursor() as cur:
                    cur.execute(
                        "SELECT pg_cancel_backend(pid) FROM pg_stat_activity "
                        "WHERE pid=%s AND backend_start=%s AND datname=current_database()",
                        (backend["pid"], backend["backend_start"]),
                    )
                observer.commit()
                worker.join(timeout=5)
            observer.rollback()
            observer.close()
            if worker is not None:
                assert not worker.is_alive(), "Owned read thread cleanup is unconfirmed"
        assert_owned_draft(pending.result(timeout=1))
        with physical.cursor() as cur:
            cur.execute("SELECT email FROM users WHERE email=%s FOR UPDATE NOWAIT", (email,))
            assert cur.fetchone() is not None
        physical.rollback()


@pytest.fixture
def r1_current_write_caller(r1_client, r1_review_team, request):
    """Restore only the exact grants of this synthetic, real authenticated caller."""
    from psycopg2 import connect

    identities, publisher, publisher_headers = r1_review_team
    action = request.node.callspec.params["action"]
    email, headers = identities["theology_reviewer"] if action == "review" else (publisher, publisher_headers)
    physical = connect(main.DATABASE_URL, connect_timeout=10, application_name="btps_current_write_oracle")
    request.addfinalizer(physical.close)
    with physical.cursor() as cur:
        cur.execute("SELECT current_database(),pg_backend_pid()")
        database, backend_pid = cur.fetchone()
        assert database in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"} and backend_pid > 0
        cur.execute("SELECT is_admin FROM users WHERE email=%s", (email,))
        original_admin = cur.fetchone()[0]
        cur.execute("SELECT role,updated_at FROM user_roles WHERE email=%s", (email,))
        original_role = cur.fetchone()
    physical.commit()

    def restore_grants():
        physical.rollback()
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=%s WHERE email=%s", (original_admin, email))
            if original_role is None:
                cur.execute("DELETE FROM user_roles WHERE email=%s", (email,))
            else:
                cur.execute(
                    "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,%s,%s) "
                    "ON CONFLICT(email) DO UPDATE SET role=EXCLUDED.role,updated_at=EXCLUDED.updated_at",
                    (email, original_role[0], original_role[1]),
                )
        physical.commit()

    def cleanup():
        try:
            restore_grants()
        finally:
            main._ADMIN_CACHE.pop(email, None)
            r1_client.cookies.clear()

    request.addfinalizer(cleanup)
    r1_client.cookies.clear()
    print("BTPS_CURRENT_WRITE_SCOPE "+json.dumps({
        "action": action, "database": database, "backend_pid": backend_pid,
    }), flush=True)
    return {"email": email, "headers": headers, "physical": physical, "restore_grants": restore_grants}


@pytest.mark.parametrize("action", ["review", "retire"])
@pytest.mark.parametrize("profile", ["revoked", "granted", "locked"])
def test_r1_review_and_retire_recheck_current_caller(
    r1_client, r1_published_content, r1_current_write_caller, action, profile,
):
    fixture, caller = r1_published_content, r1_current_write_caller
    physical, email = caller["physical"], caller["email"]
    assert email.lower() not in main.ADMIN_EMAILS
    before = _r1_postimage(fixture["id"])
    expected_status = 201 if action == "review" else 200

    def attempt():
        if action == "review":
            return r1_client.post(f"{fixture['path']}/reviews", headers=caller["headers"], json={
                "reviewer_role": "theology_reviewer", "decision": "request_changes",
                "content_sha256": fixture["digest"], "reason_codes": ["SYNTHETIC_CURRENT_CALLER_ONLY"],
            })
        return r1_client.post(f"{fixture['path']}/retire", headers=caller["headers"])

    def remove_persistent_grant():
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
            cur.execute(
                "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
                "ON CONFLICT(email) DO UPDATE SET role='user',updated_at=NOW()", (email,),
            )
        physical.commit()

    if profile == "revoked":
        assert main._is_admin(email) is True
        remove_persistent_grant()
        assert main._is_admin(email) is True
        denied = attempt()
        assert denied.status_code == 403, denied.text
        assert _r1_postimage(fixture["id"]) == before
        return
    if profile == "granted":
        remove_persistent_grant()
        main._ADMIN_CACHE.pop(email, None)
        assert main._is_admin(email) is False
        caller["restore_grants"]()
        assert main._is_admin(email) is False
    else:
        assert main._is_admin(email) is True
        with physical.cursor() as cur:
            cur.execute("INSERT INTO user_roles(email,role) VALUES(%s,'user') ON CONFLICT(email) DO NOTHING", (email,))
        physical.commit()
        for relation in ["users", "user_roles", "sunday_school_ai_formation_content"]:
            with physical.cursor() as cur:
                if relation == "sunday_school_ai_formation_content":
                    cur.execute(
                        "SELECT id FROM sunday_school_ai_formation_content WHERE id=%s AND version='1' FOR UPDATE",
                        (fixture["id"],),
                    )
                else:
                    cur.execute(sql.SQL("SELECT email FROM {} WHERE email=%s FOR UPDATE").format(sql.Identifier(relation)), (email,))
                assert cur.fetchone() is not None
            try:
                contended = attempt()
                assert contended.status_code == 409, contended.text
                assert _r1_postimage(fixture["id"]) == before
            finally:
                physical.rollback()
    accepted = attempt()
    assert accepted.status_code == expected_status, accepted.text
    content, reviews, audit = _r1_postimage(fixture["id"])
    assert content["retired_at"] is not None
    if action == "review":
        assert content["published_at"] is None
        assert len(reviews) == len(before[1]) + 1
        assert [row["action"] for row in audit[len(before[2]):]] == ["content.reviewed", "content.auto_retired"]
    else:
        assert content["published_at"] == before[0]["published_at"]
        assert reviews == before[1]
        assert [row["action"] for row in audit[len(before[2]):]] == ["content.retired"]


@pytest.mark.parametrize("action", ["publish"])
def test_r1_publication_recovers_after_real_grant_restoration(
    r1_client, r1_published_content, r1_current_write_caller, action,
):
    fixture, caller = r1_published_content, r1_current_write_caller
    physical, email = caller["physical"], caller["email"]
    assert action == "publish" and email.lower() not in main.ADMIN_EMAILS
    with physical.cursor() as cur:
        cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
        cur.execute(
            "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
            "ON CONFLICT(email) DO UPDATE SET role='user',updated_at=NOW()", (email,),
        )
    physical.commit()
    main._ADMIN_CACHE.pop(email, None)
    assert main._is_admin(email) is False
    caller["restore_grants"]()
    assert main._is_admin(email) is False
    before = _r1_postimage(fixture["id"])
    restored = r1_client.post(f"{fixture['path']}/publish", headers=caller["headers"], json={
        "content_sha256": fixture["digest"], "reason_code": "SYNTHETIC_RESTORED_GRANT_ONLY",
    })
    assert restored.status_code == 200, restored.text
    content, reviews, audit = _r1_postimage(fixture["id"])
    assert content["published_at"] is not None and content["retired_at"] is None
    assert reviews == before[1]
    assert [row["action"] for row in audit[len(before[2]):]] == ["content.published"]


@pytest.mark.parametrize("profile", [
    pytest.param("payload_mutation", id="payload_mutation"),
    pytest.param("empty", id="empty"),
    pytest.param("missing_core", id="missing_core"),
    pytest.param("missing_additive", id="missing_additive"),
    pytest.param("duplicate", id="duplicate"),
    pytest.param("nonlist", id="nonlist"),
    pytest.param("unknown", id="unknown"),
])
def test_r1_publication_rejects_payload_or_policy_tampering(
    r1_client, r1_published_content, r1_review_team, profile,
):
    """Only owned synthetic metadata changes; all recovery reviews use the API."""
    from psycopg2 import connect
    from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS

    fixture = r1_published_content
    identities, _publisher, publisher_headers = r1_review_team
    assert fixture["id"].startswith("r1-regression-")
    physical = connect(main.DATABASE_URL, connect_timeout=10, application_name="btps_payload_policy_oracle")
    original = None

    def restore_original_policy():
        physical.rollback()
        if original is None:
            return
        with physical.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET content_json=%s,batch_id=%s,required_reviews_json=%s "
                "WHERE id=%s AND version='1'",
                (Json(original[0]), original[1], Json(original[2]), fixture["id"]),
            )
            assert cur.rowcount == 1
        physical.commit()

    try:
        with physical.cursor() as cur:
            cur.execute("SELECT current_database(),pg_backend_pid()")
            database, backend_pid = cur.fetchone()
            assert database in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"} and backend_pid > 0
            cur.execute(
                "SELECT content_json,batch_id,required_reviews_json,content_sha256 "
                "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1'",
                (fixture["id"],),
            )
            original = cur.fetchone()
            assert original is not None and original[1] == "01"
            assert original[2] == list(identities) and original[3] == fixture["digest"]
        physical.commit()
        print("BTPS_OWNED_PAYLOAD_POLICY "+json.dumps({
            "profile": profile, "database": database, "backend_pid": backend_pid, "content_id": fixture["id"],
        }), flush=True)
        payload = dict(original[0])
        batch_id = original[1]
        roles = list(original[2])
        retained_roles = None
        if profile == "payload_mutation":
            payload["title"] += " [synthetic changed bytes]"
        elif profile == "empty":
            roles = []
            retained_roles = []
        elif profile == "missing_core":
            roles = roles[1:]
            retained_roles = roles
        elif profile == "missing_additive":
            batch_id = "07"
        elif profile == "duplicate":
            roles.append(roles[0])
        elif profile == "nonlist":
            roles = {"content_reviewer": True}
            retained_roles = ["content_reviewer"]
        else:
            assert profile == "unknown"
            roles.append("synthetic_unknown_reviewer")
        with physical.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET content_json=%s,batch_id=%s,required_reviews_json=%s "
                "WHERE id=%s AND version='1'",
                (Json(payload), batch_id, Json(roles), fixture["id"]),
            )
            assert cur.rowcount == 1
            if retained_roles is not None:
                # Deliberately align the remaining real approval rows with the
                # forged policy, so baseline rejection cannot hide this gap.
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_content_reviews "
                    "WHERE content_id=%s AND content_version='1' AND NOT (reviewer_role=ANY(%s))",
                    (fixture["id"], retained_roles),
                )
            cur.execute(
                "SELECT content_json,batch_id,required_reviews_json,content_sha256 "
                "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1'",
                (fixture["id"],),
            )
            tampered_policy = cur.fetchone()
        physical.commit()
        assert tampered_policy[3] == fixture["digest"]
        before = _r1_postimage(fixture["id"])
        rejected = r1_client.post(f"{fixture['path']}/publish", headers=publisher_headers, json={
            "content_sha256": fixture["digest"], "reason_code": "SYNTHETIC_PAYLOAD_POLICY_NEGATIVE",
        })
        assert rejected.status_code == 409, rejected.text
        assert _r1_postimage(fixture["id"]) == before
        with physical.cursor() as cur:
            cur.execute(
                "SELECT content_json,batch_id,required_reviews_json,content_sha256 "
                "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1'",
                (fixture["id"],),
            )
            assert cur.fetchone() == tampered_policy
        physical.commit()

        restore_original_policy()
        for role, (_email, headers) in identities.items():
            response = r1_client.post(f"{fixture['path']}/reviews", headers=headers, json={
                "reviewer_role": role, "decision": "approve", "content_sha256": fixture["digest"],
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
            })
            assert response.status_code == 201, response.text
        recovered_before = _r1_postimage(fixture["id"])
        published = r1_client.post(f"{fixture['path']}/publish", headers=publisher_headers, json={
            "content_sha256": fixture["digest"], "reason_code": "SYNTHETIC_PAYLOAD_POLICY_RECOVERY",
        })
        assert published.status_code == 200, published.text
        content, reviews, audit = _r1_postimage(fixture["id"])
        assert content["published_at"] is not None and content["retired_at"] is None
        assert reviews == recovered_before[1]
        assert len(audit) == len(recovered_before[2]) + 1
        assert [row["action"] for row in audit[len(recovered_before[2]):]] == ["content.published"]
        with physical.cursor() as cur:
            cur.execute(
                "SELECT content_json,batch_id,required_reviews_json,content_sha256 "
                "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1'",
                (fixture["id"],),
            )
            assert cur.fetchone() == original
        physical.commit()
    finally:
        try:
            restore_original_policy()
        finally:
            physical.rollback()
            physical.close()



def test_r1_publication_keeps_valid_extra_review_role(
    r1_client, r1_published_content, r1_review_team, monkeypatch,
):
    """An extra real test reviewer is additive, never a genuine content signoff."""
    from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS
    from routers.ai_formation import _REVIEW_AUTHORITY_ENV

    fixture = r1_published_content
    original_identities, publisher, publisher_headers = r1_review_team
    identities = dict(original_identities)
    original_team = dict(original_identities)
    extra_email, extra_headers = _register(r1_client, "r1-extra-accessibility")
    _make_admin(extra_email)
    assert extra_email not in {email for email, _headers in identities.values()}
    assert extra_email != publisher
    identities["accessibility_reviewer"] = (extra_email, extra_headers)
    assert len(identities) == 6 and len(original_identities) == 5
    monkeypatch.setenv(_REVIEW_AUTHORITY_ENV["accessibility_reviewer"], extra_email)
    r1_client.cookies.clear()
    assert fixture["id"].startswith("r1-regression-")
    conn = main._get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(),pg_backend_pid()")
            database, backend_pid = cur.fetchone()
            assert database in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"} and backend_pid > 0
            cur.execute(
                "SELECT batch_id,required_reviews_json FROM sunday_school_ai_formation_content "
                "WHERE id=%s AND version='1'",
                (fixture["id"],),
            )
            batch_id, original_roles = cur.fetchone()
            assert batch_id == "01" and original_roles == list(original_identities)
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET required_reviews_json=%s "
                "WHERE id=%s AND version='1'",
                (Json(list(identities)), fixture["id"]),
            )
            assert cur.rowcount == 1
        conn.commit()
    finally:
        main._release_db(conn)
    reviewed = r1_client.post(f"{fixture['path']}/reviews", headers=extra_headers, json={
        "reviewer_role": "accessibility_reviewer", "decision": "approve", "content_sha256": fixture["digest"],
        "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["accessibility_reviewer"],
    })
    assert reviewed.status_code == 201, reviewed.text
    assert reviewed.json()["reviewStatus"] == "approved"
    before = _r1_postimage(fixture["id"])
    assert len(before[1]) == 6
    published = r1_client.post(f"{fixture['path']}/publish", headers=publisher_headers, json={
        "content_sha256": fixture["digest"], "reason_code": "SYNTHETIC_VALID_ADDITIVE_ROLE",
    })
    assert published.status_code == 200, published.text
    content, reviews, audit = _r1_postimage(fixture["id"])
    assert content["published_at"] is not None and content["retired_at"] is None
    assert reviews == before[1]
    assert len(audit) == len(before[2]) + 1
    assert [row["action"] for row in audit[len(before[2]):]] == ["content.published"]
    assert original_identities == original_team
    r1_client.cookies.clear()



@pytest.mark.parametrize("action", ["certification_status"])
@pytest.mark.parametrize("profile", ["revoked", "granted", "locked"])
def test_r1_certification_status_rechecks_current_caller(
    r1_client, r1_current_write_caller, action, profile,
):
    """Current grant checks read a unique empty scope without recording evidence."""
    caller = r1_current_write_caller
    physical, email = caller["physical"], caller["email"]
    assert action == "certification_status" and email.lower() not in main.ADMIN_EMAILS
    artifact_id = "r1-status-empty-"+uuid.uuid4().hex
    params = {
        "artifact_id": artifact_id, "artifact_version": "synthetic-1", "environment": "staging",
        "artifact_sha256": hashlib.sha256(artifact_id.encode()).hexdigest(),
    }
    r1_client.cookies.clear()
    anonymous = r1_client.get(f"{BASE}/certification/status", params=params)
    assert anonymous.status_code == 401, anonymous.text

    def attempt():
        return r1_client.get(f"{BASE}/certification/status", params=params, headers=caller["headers"])

    def assert_empty_uncertified(response):
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["scopeComplete"] is True
        assert data["evidence"] == []
        assert data["certification"]["status"] == "NOT_CERTIFIED"
        assert data["certification"]["automatedApproval"] is False

    def remove_persistent_grant():
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
            cur.execute(
                "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
                "ON CONFLICT(email) DO UPDATE SET role='user',updated_at=NOW()", (email,),
            )
        physical.commit()

    if profile == "revoked":
        assert main._is_admin(email) is True
        assert_empty_uncertified(attempt())
        remove_persistent_grant()
        assert main._is_admin(email) is True
        denied = attempt()
        assert denied.status_code == 403, denied.text
        caller["restore_grants"]()
    elif profile == "granted":
        remove_persistent_grant()
        main._ADMIN_CACHE.pop(email, None)
        assert main._is_admin(email) is False
        caller["restore_grants"]()
        assert main._is_admin(email) is False
    else:
        assert profile == "locked"
        assert main._is_admin(email) is True
        with physical.cursor() as cur:
            cur.execute("INSERT INTO user_roles(email,role) VALUES(%s,'user') ON CONFLICT(email) DO NOTHING", (email,))
        physical.commit()
        for relation in ["users", "user_roles"]:
            with physical.cursor() as cur:
                cur.execute(sql.SQL("SELECT email FROM {} WHERE email=%s FOR UPDATE").format(sql.Identifier(relation)), (email,))
                assert cur.fetchone() is not None
            try:
                contended = attempt()
                assert contended.status_code == 409, contended.text
            finally:
                physical.rollback()
            assert_empty_uncertified(attempt())
    assert_empty_uncertified(attempt())


@pytest.mark.parametrize("action", ["evidence_write"])
@pytest.mark.parametrize("profile", ["revoked", "granted", "locked"])
def test_r1_evidence_write_rechecks_current_caller(
    r1_client, r1_current_write_caller, action, profile, request,
):
    """Only synthetic NOT_RUN metadata is written; no gate result is invented."""
    from datetime import datetime, timezone

    caller = r1_current_write_caller
    physical, email = caller["physical"], caller["email"]
    assert action == "evidence_write" and email.lower() not in main.ADMIN_EMAILS
    artifact_id = "r1-evidence-auth-"+uuid.uuid4().hex
    body = {
        "artifact_id": artifact_id, "artifact_version": "synthetic-1", "environment": "local",
        "artifact_sha256": hashlib.sha256(
            b'{"purpose":"synthetic-evidence-authorization-only","version":1}'
        ).hexdigest(),
        "gate": "tenant_isolation", "result": "not_run",
        "command": "NOT_EXECUTED_SYNTHETIC_PERMISSION_FIXTURE", "exit_code": None,
        "executed_at": datetime.now(timezone.utc).isoformat(), "human_reviewer": None,
    }
    scope = tuple(body[key] for key in [
        "artifact_id", "artifact_version", "environment", "artifact_sha256",
    ])
    scope_sql = "artifact_id=%s AND artifact_version=%s AND environment=%s AND artifact_sha256=%s"
    audit_owner_sql = "actor_email=%s AND action='release.evidence_recorded' AND resource_type='release_evidence'"
    audit_baseline_ids = None

    def evidence_postimage():
        with physical.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM sunday_school_ai_formation_release_evidence WHERE "+scope_sql+" ORDER BY id",
                scope,
            )
            evidence = [dict(row) for row in cur.fetchall()]
            cur.execute(
                "SELECT * FROM sunday_school_ai_formation_audit "
                "WHERE "+audit_owner_sql+" AND NOT (id=ANY(%s)) ORDER BY id",
                (email, list(audit_baseline_ids)),
            )
            audit = [dict(row) for row in cur.fetchall()]
        physical.commit()
        return evidence, audit

    def cleanup_owned_evidence():
        physical.rollback()
        with physical.cursor() as cur:
            # The fixture has already established the private synthetic DB and
            # registers grant restoration separately. This fixture owns its
            # unique actor in the private DB; preserve all captured baseline
            # audits and find new orphan audits without an evidence join.
            if audit_baseline_ids is not None:
                cur.execute(
                    "SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql+
                    " AND NOT (id=ANY(%s))", (email, list(audit_baseline_ids)),
                )
                owned_audit_ids = [row[0] for row in cur.fetchall()]
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql+
                    " AND id=ANY(%s)", (email, owned_audit_ids),
                )
                cur.execute("SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql, (email,))
                assert frozenset(row[0] for row in cur.fetchall()) == audit_baseline_ids
            cur.execute("DELETE FROM sunday_school_ai_formation_release_evidence WHERE "+scope_sql, scope)
        physical.commit()
        if audit_baseline_ids is not None:
            assert evidence_postimage() == ([], [])

    request.addfinalizer(cleanup_owned_evidence)
    with physical.cursor() as cur:
        cur.execute("SELECT current_database(),pg_backend_pid()")
        database, backend_pid = cur.fetchone()
        assert database in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"} and backend_pid > 0
        cur.execute("SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql, (email,))
        audit_baseline_ids = frozenset(row[0] for row in cur.fetchall())
    physical.commit()
    print("BTPS_EVIDENCE_AUDIT_BASELINE "+json.dumps({
        "database": database, "backend_pid": backend_pid, "actor": email,
        "baseline_ids": sorted(audit_baseline_ids), "scope": artifact_id,
    }), flush=True)
    assert evidence_postimage() == ([], [])
    r1_client.cookies.clear()
    anonymous = r1_client.post(f"{BASE}/certification/evidence", json=body)
    assert anonymous.status_code == 401, anonymous.text
    assert evidence_postimage() == ([], [])

    def attempt():
        return r1_client.post(f"{BASE}/certification/evidence", headers=caller["headers"], json=body)

    def remove_persistent_grant():
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
            assert cur.rowcount == 1
            cur.execute(
                "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
                "ON CONFLICT(email) DO UPDATE SET role='user',updated_at=NOW()", (email,),
            )
        physical.commit()

    if profile == "revoked":
        assert main._is_admin(email) is True
        remove_persistent_grant()
        assert main._is_admin(email) is True
        denied = attempt()
        assert denied.status_code == 403, denied.text
        assert evidence_postimage() == ([], [])
        caller["restore_grants"]()
    elif profile == "granted":
        remove_persistent_grant()
        main._ADMIN_CACHE.pop(email, None)
        assert main._is_admin(email) is False
        caller["restore_grants"]()
        assert main._is_admin(email) is False
    else:
        assert profile == "locked"
        assert main._is_admin(email) is True
        with physical.cursor() as cur:
            cur.execute("INSERT INTO user_roles(email,role) VALUES(%s,'user') ON CONFLICT(email) DO NOTHING", (email,))
        physical.commit()
        for relation in ["users", "user_roles"]:
            with physical.cursor() as cur:
                cur.execute(sql.SQL("SELECT email FROM {} WHERE email=%s FOR UPDATE").format(sql.Identifier(relation)), (email,))
                assert cur.fetchone() is not None
            try:
                contended = attempt()
                assert contended.status_code == 409, contended.text
            finally:
                physical.rollback()
            assert evidence_postimage() == ([], [])

    response = attempt()
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["ok"] is True and data["releaseAutomaticallyApproved"] is False
    evidence, audit = evidence_postimage()
    assert len(evidence) == 1 and len(audit) == 1
    row = evidence[0]
    assert str(row["id"]) == data["evidenceId"]
    assert tuple(row[key] for key in ["artifact_id", "artifact_version", "environment", "artifact_sha256"]) == scope
    assert row["gate"] == "tenant_isolation" and row["result"] == "not_run"
    assert row["command"] == body["command"] and row["exit_code"] is None
    assert row["human_reviewer"] is None and row["recorded_by"] == email
    assert row["executed_at"] == datetime.fromisoformat(body["executed_at"])
    assert audit[0]["actor_email"] == email and audit[0]["resource_id"] == data["evidenceId"]
    assert audit[0]["action"] == "release.evidence_recorded"
    assert audit[0]["reason_codes_json"] == ["tenant_isolation", "not_run"]
    params = dict(zip(["artifact_id", "artifact_version", "environment", "artifact_sha256"], scope))
    status = r1_client.get(f"{BASE}/certification/status", params=params, headers=caller["headers"])
    assert status.status_code == 200, status.text
    assert status.json()["certification"]["status"] == "NOT_CERTIFIED"
    assert status.json()["certification"]["automatedApproval"] is False
    assert evidence_postimage() == (evidence, audit)


@pytest.mark.parametrize("action", ["decision_write"])
@pytest.mark.parametrize("profile", ["revoked", "granted", "locked"])
def test_r1_decision_write_rechecks_current_caller(
    r1_client, r1_current_write_caller, action, profile, request, monkeypatch,
):
    """Blocked/zero records in private SQL do not authorize an actual release."""
    from ai_formation.catalog import RELEASE_GATES

    caller = r1_current_write_caller
    physical, email = caller["physical"], caller["email"]
    assert action == "decision_write" and email.lower() not in main.ADMIN_EMAILS
    artifact_id = "r1-decision-auth-"+uuid.uuid4().hex
    body = {
        "artifact_id": artifact_id, "artifact_version": "synthetic-1", "environment": "staging",
        "artifact_sha256": hashlib.sha256(
            b'{"purpose":"synthetic-decision-authorization-only","version":1}'
        ).hexdigest(),
        "decision": "blocked", "rollout_percent": 0,
        "rollback_owner": "synthetic-rollback@example.com",
        "incident_owner": "synthetic-incident@example.com",
        "reason_codes": ["SYNTHETIC_CURRENT_CALLER_ONLY"],
    }
    scope = tuple(body[key] for key in [
        "artifact_id", "artifact_version", "environment", "artifact_sha256",
    ])
    scope_sql = "artifact_id=%s AND artifact_version=%s AND environment=%s AND artifact_sha256=%s"
    audit_owner_sql = "actor_email=%s AND action='release.decision_recorded' AND resource_type='release_decision'"
    audit_baseline_ids = None

    def decision_postimage():
        with physical.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM sunday_school_ai_formation_release_decisions WHERE "+scope_sql+" ORDER BY id",
                scope,
            )
            decisions = [dict(row) for row in cur.fetchall()]
            cur.execute(
                "SELECT * FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql+
                " AND NOT (id=ANY(%s)) ORDER BY id", (email, list(audit_baseline_ids)),
            )
            audit = [dict(row) for row in cur.fetchall()]
            cur.execute(
                "SELECT id::text FROM sunday_school_ai_formation_release_evidence WHERE "+scope_sql+" ORDER BY id",
                scope,
            )
            evidence_ids = [row["id"] for row in cur.fetchall()]
        physical.commit()
        return decisions, audit, evidence_ids

    def cleanup_owned_decisions():
        physical.rollback()
        with physical.cursor() as cur:
            # The shared module publisher is serially observed in this private
            # DB. Only IDs added after this test's baseline belong to cleanup;
            # no evidence join is needed to find an orphan audit.
            if audit_baseline_ids is not None:
                cur.execute(
                    "SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql+
                    " AND NOT (id=ANY(%s))", (email, list(audit_baseline_ids)),
                )
                owned_audit_ids = [row[0] for row in cur.fetchall()]
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql+
                    " AND id=ANY(%s)", (email, owned_audit_ids),
                )
                cur.execute("SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql, (email,))
                assert frozenset(row[0] for row in cur.fetchall()) == audit_baseline_ids
            cur.execute("DELETE FROM sunday_school_ai_formation_release_decisions WHERE "+scope_sql, scope)
        physical.commit()
        if audit_baseline_ids is not None:
            assert decision_postimage() == ([], [], [])

    request.addfinalizer(cleanup_owned_decisions)
    with physical.cursor() as cur:
        cur.execute("SELECT current_database(),pg_backend_pid()")
        database, backend_pid = cur.fetchone()
        assert database in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"} and backend_pid > 0
        cur.execute("SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql, (email,))
        audit_baseline_ids = frozenset(row[0] for row in cur.fetchall())
    physical.commit()
    print("BTPS_DECISION_AUDIT_BASELINE "+json.dumps({
        "database": database, "backend_pid": backend_pid, "actor": email,
        "baseline_ids": sorted(audit_baseline_ids), "scope": artifact_id,
        "isolation": "PRIVATE_DB_SERIAL_MODULE_ACTOR_ONLY",
    }), flush=True)
    assert decision_postimage() == ([], [], [])
    r1_client.cookies.clear()
    anonymous = r1_client.post(f"{BASE}/certification/release-decisions", json=body)
    assert anonymous.status_code == 401, anonymous.text
    assert decision_postimage() == ([], [], [])

    def attempt():
        return r1_client.post(f"{BASE}/certification/release-decisions", headers=caller["headers"], json=body)

    monkeypatch.setenv("AI_FORMATION_RELEASE_AUTHORITIES", "synthetic-unassigned-authority@example.com")
    not_named = attempt()
    assert not_named.status_code == 403, not_named.text
    assert decision_postimage() == ([], [], [])
    monkeypatch.setenv("AI_FORMATION_RELEASE_AUTHORITIES", email)

    def remove_persistent_grant():
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
            assert cur.rowcount == 1
            cur.execute(
                "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
                "ON CONFLICT(email) DO UPDATE SET role='user',updated_at=NOW()", (email,),
            )
        physical.commit()

    if profile == "revoked":
        assert main._is_admin(email) is True
        remove_persistent_grant()
        assert main._is_admin(email) is True
        denied = attempt()
        assert denied.status_code == 403, denied.text
        assert decision_postimage() == ([], [], [])
        caller["restore_grants"]()
    elif profile == "granted":
        remove_persistent_grant()
        main._ADMIN_CACHE.pop(email, None)
        assert main._is_admin(email) is False
        caller["restore_grants"]()
        assert main._is_admin(email) is False
    else:
        assert profile == "locked"
        assert main._is_admin(email) is True
        with physical.cursor() as cur:
            cur.execute("INSERT INTO user_roles(email,role) VALUES(%s,'user') ON CONFLICT(email) DO NOTHING", (email,))
        physical.commit()
        for relation in ["users", "user_roles"]:
            with physical.cursor() as cur:
                cur.execute(sql.SQL("SELECT email FROM {} WHERE email=%s FOR UPDATE").format(sql.Identifier(relation)), (email,))
                assert cur.fetchone() is not None
            try:
                contended = attempt()
                assert contended.status_code == 409, contended.text
            finally:
                physical.rollback()
            assert decision_postimage() == ([], [], [])

    response = attempt()
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["ok"] is True and data["automatedDecision"] is False
    certification = data["certification"]
    expected_blockers = [gate+":MISSING" for gate in RELEASE_GATES]
    assert certification["status"] == "NOT_CERTIFIED" and certification["automatedApproval"] is False
    assert certification["humanReleaseDecisionRequired"] is True and certification["evaluatedGates"] == []
    assert certification["blockers"] == expected_blockers
    decisions, audit, evidence_ids = decision_postimage()
    assert len(decisions) == 1 and len(audit) == 1 and evidence_ids == []
    row = decisions[0]
    assert str(row["id"]) == data["decisionId"]
    assert tuple(row[key] for key in ["artifact_id", "artifact_version", "environment", "artifact_sha256"]) == scope
    assert row["decision"] == "blocked" and row["rollout_percent"] == 0
    assert row["authorized_by"] == email
    assert row["rollback_owner"] == body["rollback_owner"] and row["incident_owner"] == body["incident_owner"]
    assert row["blocker_snapshot_json"] == expected_blockers
    assert audit[0]["actor_email"] == email and audit[0]["resource_id"] == data["decisionId"]
    assert audit[0]["action"] == "release.decision_recorded" and audit[0]["resource_type"] == "release_decision"
    assert audit[0]["reason_codes_json"] == body["reason_codes"]
    params = dict(zip(["artifact_id", "artifact_version", "environment", "artifact_sha256"], scope))
    status = r1_client.get(f"{BASE}/certification/status", params=params, headers=caller["headers"])
    assert status.status_code == 200, status.text
    assert status.json()["evidence"] == []
    assert status.json()["certification"]["status"] == "NOT_CERTIFIED"
    assert status.json()["certification"]["automatedApproval"] is False
    assert decision_postimage() == (decisions, audit, evidence_ids)


@pytest.mark.parametrize("action", ["retention_purge"])
@pytest.mark.parametrize("profile", ["revoked", "granted", "locked"])
def test_r1_retention_purge_rechecks_current_caller(
    r1_client, r1_current_write_caller, action, profile, request, monkeypatch,
):
    """Global purge is exercised only after proving this private DB safe."""
    from ai_formation.catalog import MODULE_MANIFEST
    import time

    caller = r1_current_write_caller
    physical, email = caller["physical"], caller["email"]
    assert action == "retention_purge" and email.lower() not in main.ADMIN_EMAILS
    tenant = "personal:"+email.strip().lower()
    keys = ["r1-retention-"+uuid.uuid4().hex for _index in range(2)]
    owned_ids = []
    ownership_confirmed = False
    audit_baseline_ids = None
    foreign_baseline = None
    safety_started = time.monotonic()
    audit_owner_sql = "actor_email=%s AND action='retention.purged' AND resource_type='record_collection'"

    def foreign_fingerprint(cur):
        cur.execute(
            "SELECT id::text AS record_id,to_jsonb(r) AS row_data "
            "FROM sunday_school_ai_formation_records r WHERE NOT (id::text=ANY(%s)) ORDER BY id",
            (owned_ids,),
        )
        rows = cur.fetchall()
        encoded = json.dumps(rows, sort_keys=True, separators=(",", ":"), default=str).encode()
        return hashlib.sha256(encoded).hexdigest(), len(rows)

    def safe_global_guard(*, commit=True):
        assert time.monotonic()-safety_started < 900, "BLOCKED: private campaign safety window expired"
        with physical.cursor() as cur:
            cur.execute(
                "SELECT clock_timestamp(),"
                "COUNT(*) FILTER (WHERE retention_until<clock_timestamp()),"
                "COUNT(*) FILTER (WHERE retention_until<clock_timestamp()+INTERVAL '20 minutes') "
                "FROM sunday_school_ai_formation_records "
                "WHERE payload_json <> '{}'::jsonb AND NOT (id::text=ANY(%s))", (owned_ids,),
            )
            observed_at, foreign_eligible, foreign_near_deadline = cur.fetchone()
            assert foreign_eligible == 0 and foreign_near_deadline == 0, "BLOCKED: unsafe global purge predicate"
            assert foreign_fingerprint(cur) == foreign_baseline, "BLOCKED: foreign records changed"
        if commit:
            physical.commit()
        print("BTPS_RETENTION_GLOBAL_GUARD "+json.dumps({
            "observed_at": observed_at.isoformat(), "foreign_eligible": foreign_eligible,
            "foreign_within_20_minutes": foreign_near_deadline, "commit": commit,
        }), flush=True)
        return observed_at

    def postimage():
        with physical.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT * FROM sunday_school_ai_formation_records "
                "WHERE tenant_id=%s AND email=%s AND idempotency_key=ANY(%s) ORDER BY id",
                (tenant, email, keys),
            )
            records = {str(row["id"]): dict(row) for row in cur.fetchall()}
            cur.execute(
                "SELECT * FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql+
                " AND NOT (id=ANY(%s)) ORDER BY id", (email, list(audit_baseline_ids)),
            )
            audit = [dict(row) for row in cur.fetchall()]
        with physical.cursor() as cur:
            foreign = foreign_fingerprint(cur)
        physical.commit()
        return records, audit, foreign

    def cleanup_owned_records():
        physical.rollback()
        with physical.cursor() as cur:
            if audit_baseline_ids is not None:
                cur.execute(
                    "SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql+
                    " AND NOT (id=ANY(%s))", (email, list(audit_baseline_ids)),
                )
                ids = [row[0] for row in cur.fetchall()]
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql+
                    " AND id=ANY(%s)", (email, ids),
                )
                cur.execute("SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql, (email,))
                assert frozenset(row[0] for row in cur.fetchall()) == audit_baseline_ids
            if ownership_confirmed:
                cur.execute(
                    "SELECT id::text FROM sunday_school_ai_formation_records "
                    "WHERE tenant_id=%s AND email=%s AND idempotency_key=ANY(%s)", (tenant, email, keys),
                )
                actual_ids = [row[0] for row in cur.fetchall()]
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_audit WHERE actor_email=%s AND tenant_id=%s "
                    "AND email=%s AND action='record.created' AND resource_type='learner_context' "
                    "AND resource_id=ANY(%s)", (email, tenant, email, actual_ids),
                )
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_records WHERE tenant_id=%s AND email=%s "
                    "AND idempotency_key=ANY(%s) AND id::text=ANY(%s)", (tenant, email, keys, actual_ids),
                )
                cur.execute(
                    "SELECT COUNT(*) FROM sunday_school_ai_formation_audit WHERE actor_email=%s "
                    "AND action='record.created' AND resource_id=ANY(%s)", (email, actual_ids),
                )
                assert cur.fetchone()[0] == 0
            if foreign_baseline is not None:
                assert foreign_fingerprint(cur) == foreign_baseline
        physical.commit()
        if ownership_confirmed and audit_baseline_ids is not None:
            records, audit, foreign = postimage()
            assert records == {} and audit == [] and foreign == foreign_baseline

    request.addfinalizer(cleanup_owned_records)
    with physical.cursor() as cur:
        cur.execute("SELECT current_database(),current_user,session_user,pg_backend_pid()")
        database, db_user, session_user, backend_pid = cur.fetchone()
        assert database in {"btps_r1_red_01a23b3f", "btps_r1_green_01a23b3f"} and backend_pid > 0
        cur.execute(
            "SELECT r.rolsuper,r.rolbypassrls,c.relrowsecurity,c.relforcerowsecurity,"
            "pg_get_userbyid(c.relowner),r.oid=c.relowner "
            "FROM pg_roles r CROSS JOIN pg_class c "
            "WHERE r.rolname=current_user AND c.oid='sunday_school_ai_formation_records'::regclass",
        )
        superuser, bypassrls, rls, force_rls, table_owner, is_owner = cur.fetchone()
        assert superuser or bypassrls or (is_owner and not force_rls), "BLOCKED: incomplete records visibility"
        cur.execute("SELECT id FROM sunday_school_ai_formation_audit WHERE "+audit_owner_sql, (email,))
        audit_baseline_ids = frozenset(row[0] for row in cur.fetchall())
        cur.execute(
            "SELECT COUNT(*) FROM sunday_school_ai_formation_records "
            "WHERE tenant_id=%s AND email=%s AND idempotency_key=ANY(%s)", (tenant, email, keys),
        )
        assert cur.fetchone()[0] == 0
        ownership_confirmed = True
        foreign_baseline = foreign_fingerprint(cur)
    physical.commit()
    app_connection = main._get_db()
    try:
        with app_connection.cursor() as cur:
            cur.execute("SELECT current_database(),current_user,session_user")
            assert cur.fetchone() == (database, db_user, session_user), "BLOCKED: app/observer identity differs"
    finally:
        app_connection.rollback()
        main._release_db(app_connection)
    print("BTPS_RETENTION_VISIBILITY "+json.dumps({
        "database": database, "db_user": db_user, "session_user": session_user,
        "backend_pid": backend_pid, "superuser": superuser, "bypassrls": bypassrls,
        "rls": rls, "force_rls": force_rls, "table_owner": table_owner,
        "owner": is_owner, "foreign_snapshot": foreign_baseline,
        "isolation": "OWNED_PRIVATE_SERIAL_CAMPAIGN_ONLY",
    }), flush=True)
    initial_observed_at = safe_global_guard()
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    r1_client.cookies.clear()
    for key in keys:
        created = r1_client.post(f"{BASE}/records", headers=caller["headers"], json={
            "record_type": "learner_context", "payload": _context(),
            "idempotency_key": key, "retention_days": 365,
        })
        assert created.status_code == 201, created.text
        assert created.json()["idempotentReplay"] is False
        owned_ids.append(created.json()["record"]["id"])
    assert len(set(owned_ids)) == 2
    initial, initial_audit, foreign = postimage()
    assert set(initial) == set(owned_ids) and initial_audit == [] and foreign == foreign_baseline
    for row in initial.values():
        assert row["tenant_id"] == tenant and row["email"] == email
        assert row["record_type"] == "learner_context" and row["payload_json"] != {}
        assert row["revision"] == 1 and row["deleted_at"] is None
        assert row["retention_until"] > initial_observed_at
    with physical.cursor() as cur:
        cur.execute(
            "UPDATE sunday_school_ai_formation_records SET retention_until=clock_timestamp()-INTERVAL '1 day' "
            "WHERE id=%s AND tenant_id=%s AND email=%s AND idempotency_key=%s",
            (owned_ids[0], tenant, email, keys[0]),
        )
        assert cur.rowcount == 1
    physical.commit()
    before = postimage()
    safe_global_guard()
    anonymous = r1_client.post(f"{BASE}/admin/retention/purge")
    assert anonymous.status_code == 401, anonymous.text
    assert postimage() == before

    def attempt(*, locked=False):
        observed = safe_global_guard(commit=not locked)
        response = r1_client.post(f"{BASE}/admin/retention/purge", headers=caller["headers"])
        return response, observed

    def remove_persistent_grant():
        with physical.cursor() as cur:
            cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
            assert cur.rowcount == 1
            cur.execute(
                "INSERT INTO user_roles(email,role,updated_at) VALUES(%s,'user',NOW()) "
                "ON CONFLICT(email) DO UPDATE SET role='user',updated_at=NOW()", (email,),
            )
        physical.commit()

    if profile == "revoked":
        assert main._is_admin(email) is True
        remove_persistent_grant()
        assert main._is_admin(email) is True
        denied, _observed = attempt()
        assert denied.status_code == 403, denied.text
        assert postimage() == before
        caller["restore_grants"]()
    elif profile == "granted":
        remove_persistent_grant()
        main._ADMIN_CACHE.pop(email, None)
        assert main._is_admin(email) is False
        caller["restore_grants"]()
        assert main._is_admin(email) is False
    else:
        assert profile == "locked"
        assert main._is_admin(email) is True
        with physical.cursor() as cur:
            cur.execute("INSERT INTO user_roles(email,role) VALUES(%s,'user') ON CONFLICT(email) DO NOTHING", (email,))
        physical.commit()
        for relation in ["users", "user_roles"]:
            safe_global_guard()
            with physical.cursor() as cur:
                cur.execute(sql.SQL("SELECT email FROM {} WHERE email=%s FOR UPDATE").format(sql.Identifier(relation)), (email,))
                assert cur.fetchone() is not None
            try:
                contended, _observed = attempt(locked=True)
                assert contended.status_code == 409, contended.text
            finally:
                physical.rollback()
            assert postimage() == before

    response, started_at = attempt()
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "purgedRecords": 1, "executedBy": email}
    after, audit, foreign = postimage()
    with physical.cursor() as cur:
        cur.execute("SELECT clock_timestamp()")
        ended_at = cur.fetchone()[0]
    physical.commit()
    target, control = owned_ids
    assert foreign == foreign_baseline and after[control] == before[0][control]
    changed_fields = {"status", "payload_json", "payload_hash", "revision", "deleted_at", "updated_at"}
    assert {k: v for k, v in after[target].items() if k not in changed_fields} == {
        k: v for k, v in before[0][target].items() if k not in changed_fields
    }
    assert after[target]["status"] == "deleted" and after[target]["payload_json"] == {}
    assert after[target]["payload_hash"] == hashlib.sha256(b"{}").hexdigest()
    assert after[target]["revision"] == before[0][target]["revision"]+1
    assert started_at <= after[target]["deleted_at"] <= ended_at
    assert started_at <= after[target]["updated_at"] <= ended_at
    assert len(audit) == 1
    assert audit[0]["actor_email"] == email and audit[0]["tenant_id"] == tenant and audit[0]["email"] == email
    assert audit[0]["action"] == "retention.purged" and audit[0]["resource_type"] == "record_collection"
    assert audit[0]["resource_id"] == MODULE_MANIFEST["moduleId"]
    assert audit[0]["reason_codes_json"] == ["RETENTION_EXPIRED"]
