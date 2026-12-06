"""Real HTTP/private-PG GOV-02 effective-approval revalidation and withdrawal checks.

Synthetic reviewer accounts exercise deterministic runtime authority gates only;
they never substitute for genuine human approvals or authorize BTPS publication.
"""
from __future__ import annotations

import ast
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import uuid

from psycopg2.errors import LockNotAvailable
from psycopg2.extras import Json
import pytest

from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS, required_reviews
from backend.routers import main_extracted_auth_email as auth
from routers.ai_formation import _REVIEW_AUTHORITY_ENV
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service

POLICY_DENIED = "Stored required reviews do not satisfy the canonical batch policy"
INCOMPLETE_APPROVALS = "Required exact-hash approvals are incomplete or not independent"


def _digest(payload: dict) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


@pytest.fixture(scope="module")
def governance_service(service, scenario_service):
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
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute((root / "migrations/0241_ai_formation_five_role_content_review.sql").read_text())
        conn.commit()
    return client, database, namespace


@pytest.fixture(scope="module")
def review_team(governance_service):
    client, database, _namespace = governance_service
    roles = [*required_reviews("01"), "accessibility_reviewer"]
    team: dict[str, tuple[str, dict[str, str]]] = {}
    for role in roles:
        auth.limiter._storage.reset()
        resp, account = register(client, "bearer")
        assert resp.status_code == 200
        headers = {"Authorization": "Bearer " + resp.json()["token"]}
        team[role] = (account["email"], headers)
    auth.limiter._storage.reset()
    pub_resp, pub_account = register(client, "bearer")
    assert pub_resp.status_code == 200
    publisher = (pub_account["email"], {"Authorization": "Bearer " + pub_resp.json()["token"]})
    with closing(database()) as conn, conn.cursor() as cur:
        for email, _ in [*team.values(), publisher]:
            cur.execute("UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s", (email,))
        conn.commit()
    client.cookies.clear()
    return team, publisher


def _configure_authorities(monkeypatch, team: dict[str, tuple[str, dict[str, str]]], publisher_email: str) -> None:
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    for role, (email, _) in team.items():
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role], email)
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", publisher_email)


def _postimage(database, content_id: str, version: str = "1.0.0") -> tuple[dict, list[dict], list[dict]]:
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        cur.execute(
            "SELECT review_status,published_at::text,retired_at::text,content_sha256 "
            "FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s",
            (content_id, version),
        )
        row = cur.fetchone()
        content_state = {
            "review_status": row[0],
            "published_at": row[1],
            "retired_at": row[2],
            "content_sha256": row[3],
        }
        cur.execute(
            "SELECT reviewer_role,reviewer_email,decision,reason_codes_json "
            "FROM sunday_school_ai_formation_content_reviews "
            "WHERE content_id=%s AND content_version=%s ORDER BY id",
            (content_id, version),
        )
        reviews = [
            {"role": r[0], "email": r[1], "decision": r[2], "reasons": r[3]}
            for r in cur.fetchall()
        ]
        cur.execute(
            "SELECT action,reason_codes_json FROM sunday_school_ai_formation_audit "
            "WHERE resource_id=%s ORDER BY id",
            (f"{content_id}@{version}",),
        )
        audits = [{"action": r[0], "reasons": r[1]} for r in cur.fetchall()]
    assert pid > 0
    snap_sha = _digest({"content": content_state, "reviews": reviews, "audits": audits})
    print(
        "GOV02_EFFECTIVE_POSTIMAGE "
        + json.dumps({"backend_pid": pid, "sha256": snap_sha, "reviews": len(reviews), "audits": len(audits)}),
        flush=True,
    )
    return content_state, reviews, audits


@contextmanager
def _seeded_content(
    database,
    *,
    batch_id: str = "01",
    roles: object | None = None,
    created_by: str = "synthetic-gov02-author@example.test",
    review_status: str = "theology_review",
):
    content_id = "synthetic-gov02." + uuid.uuid4().hex[:12]
    payload = {"title": "Synthetic GOV-02 effective approval fixture", "id": content_id}
    digest = _digest(payload)
    stored_roles = required_reviews(batch_id) if roles is None else roles
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
            "content_json,source_provenance_json,content_sha256,required_reviews_json,created_by) "
            "VALUES(%s,%s,'gov02-fixture','1.0.0','PRODUCT_DEFAULT',%s,%s,%s,'[]'::jsonb,%s,%s,%s)",
            (content_id, batch_id, review_status, Json(["adult"]), Json(payload), digest, Json(stored_roles), created_by),
        )
        conn.commit()
    try:
        yield content_id, f"{BASE}/content/{content_id}/versions/1.0.0", digest
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (f"{content_id}@1.0.0",))
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (content_id,))
            conn.commit()


@contextmanager
def _revoke_reviewer_authority(database, namespace, monkeypatch, mode: str, role: str, email: str):
    env_name = _REVIEW_AUTHORITY_ENV[role]
    # Populate stale positive cache so any non-cursor _is_admin(email) call would falsely pass.
    namespace["_ADMIN_CACHE"][email] = (True, 10**12)
    try:
        if mode == "admin_revoked":
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (email,))
                cur.execute("DELETE FROM user_roles WHERE LOWER(email)=LOWER(%s)", (email,))
                conn.commit()
        elif mode == "user_banned":
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute("UPDATE users SET is_banned=TRUE WHERE email=%s", (email,))
                conn.commit()
        elif mode == "account_deleting":
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO account_deletion_requests(user_id,status) "
                    "SELECT id,'processing' FROM users WHERE email=%s",
                    (email,),
                )
                conn.commit()
        else:
            assert mode == "env_role_removed"
            monkeypatch.setenv(env_name, "other-authorized@example.test")
        yield
    finally:
        namespace["_ADMIN_CACHE"].clear()
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM account_deletion_requests WHERE user_id IN (SELECT id FROM users WHERE email=%s)",
                (email,),
            )
            cur.execute("UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s", (email,))
            conn.commit()


@pytest.mark.parametrize("mode", ["admin_revoked", "user_banned", "account_deleting", "env_role_removed"])
def test_prior_reviewer_revocation_blocks_fifth_review_approval_and_syncs_detail_summary(
    governance_service, review_team, monkeypatch, mode
):
    client, database, namespace = governance_service
    team, (publisher_email, _publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    roles = required_reviews("01")
    with _seeded_content(database) as (content_id, path, digest):
        for role in roles[:-1]:
            _email, headers = team[role]
            resp = client.post(
                f"{path}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert resp.status_code == 201, resp.text
        revoked_email, _ = team["theology_reviewer"]
        _, final_headers = team[roles[-1]]
        with _revoke_reviewer_authority(database, namespace, monkeypatch, mode, "theology_reviewer", revoked_email):
            detail = client.get(path, headers=final_headers)
            assert detail.status_code == 200, detail.text
            summary = detail.json()["reviewSummary"]
            assert "theology_reviewer" not in summary["approvedRoles"]
            assert "theology_reviewer" in summary["pendingRoles"]

            final_resp = client.post(
                f"{path}/reviews",
                headers=final_headers,
                json={
                    "reviewer_role": roles[-1],
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[roles[-1]],
                },
            )
            assert final_resp.status_code == 201, final_resp.text
            body = final_resp.json()
            assert body["reviewStatus"] == "pastoral_review"
            assert body["publishable"] is False

            detail_after = client.get(path, headers=final_headers)
            assert detail_after.status_code == 200, detail_after.text
            summary_after = detail_after.json()["reviewSummary"]
            assert summary_after["approvedRoles"] == sorted(roles[1:])
            assert summary_after["pendingRoles"] == ["theology_reviewer"]

        state, reviews, _audits = _postimage(database, content_id)
        assert state["review_status"] == "pastoral_review"
        assert state["published_at"] is None
        assert len(reviews) == 5


@pytest.mark.parametrize("mode", ["admin_revoked", "user_banned", "account_deleting", "env_role_removed"])
def test_rereview_auto_retires_published_content_when_earlier_reviewer_authority_was_lost(
    governance_service, review_team, monkeypatch, mode
):
    client, database, namespace = governance_service
    team, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    roles = required_reviews("01")
    with _seeded_content(database) as (content_id, path, digest):
        for role in roles:
            _email, headers = team[role]
            resp = client.post(
                f"{path}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert resp.status_code == 201, resp.text
        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "SYNTHETIC_GOV02_INITIAL_PUBLISH"},
        )
        assert pub.status_code == 200, pub.text
        before_state, _, _ = _postimage(database, content_id)
        assert before_state["published_at"] is not None
        assert before_state["retired_at"] is None

        pastoral_email, _ = team["pastoral_reviewer"]
        _, theology_headers = team["theology_reviewer"]
        with _revoke_reviewer_authority(database, namespace, monkeypatch, mode, "pastoral_reviewer", pastoral_email):
            reaffirm = client.post(
                f"{path}/reviews",
                headers=theology_headers,
                json={
                    "reviewer_role": "theology_reviewer",
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
                },
            )
            assert reaffirm.status_code == 201, reaffirm.text
            body = reaffirm.json()
            assert body["reviewStatus"] == "pastoral_review"
            assert body["publishable"] is False

        after_state, reviews, audits = _postimage(database, content_id)
        assert after_state["review_status"] == "pastoral_review"
        assert after_state["published_at"] is None
        assert after_state["retired_at"] is not None
        assert len(reviews) == 6
        retired_audits = [a for a in audits if a["action"] == "content.auto_retired"]
        assert len(retired_audits) == 1
        assert "REVIEW_APPROVAL_LOST" in retired_audits[0]["reasons"]
        assert f"REVIEW_ID:{body['reviewId']}" in retired_audits[0]["reasons"]


@pytest.mark.parametrize(
    "defect",
    [
        "missing_attestation",
        "malformed_reason_codes_object",
        "malformed_reason_codes_nonstring",
        "historical_author_casefold_whitespace",
    ],
)
def test_historical_review_defects_fail_closed_across_detail_review_and_publish(
    governance_service, review_team, monkeypatch, defect
):
    client, database, _namespace = governance_service
    team, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    roles = required_reviews("01")
    theology_email, _ = team["theology_reviewer"]
    author = f"  {theology_email.upper()}  " if defect == "historical_author_casefold_whitespace" else "gov02-author@example.test"
    with _seeded_content(database, created_by=author) as (content_id, path, digest):
        bad_reasons: object = REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"]
        if defect == "missing_attestation":
            bad_reasons = [REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"][0]]
        elif defect == "malformed_reason_codes_object":
            bad_reasons = {"attestation": True}
        elif defect == "malformed_reason_codes_nonstring":
            bad_reasons = [*REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"], 99]
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content_reviews"
                "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note) "
                "VALUES(%s,'1.0.0',%s,%s,'theology_reviewer','approve',%s,'seeded historical defect')",
                (content_id, digest, theology_email, Json(bad_reasons)),
            )
            conn.commit()
        for role in roles[1:]:
            _email, headers = team[role]
            resp = client.post(
                f"{path}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert resp.status_code == 201, resp.text
        assert resp.json()["reviewStatus"] == "pastoral_review"
        assert resp.json()["publishable"] is False

        _, content_headers = team["content_reviewer"]
        detail = client.get(path, headers=content_headers)
        assert detail.status_code == 200, detail.text
        summary = detail.json()["reviewSummary"]
        assert "theology_reviewer" not in summary["approvedRoles"]
        assert summary["pendingRoles"] == ["theology_reviewer"]

        # Force review_status='approved' in DB to prove publish_content independently enforces _effective_approvals.
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET review_status='approved' WHERE id=%s AND version='1.0.0'",
                (content_id,),
            )
            conn.commit()
        before = _postimage(database, content_id)
        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "SYNTHETIC_GOV02_DEFECT_PUBLISH"},
        )
        assert pub.status_code == 409, pub.text
        assert pub.json()["detail"] == INCOMPLETE_APPROVALS
        assert _postimage(database, content_id) == before


def test_whitespace_casefold_author_and_publisher_separation_on_live_review_and_publish(
    governance_service, review_team, monkeypatch
):
    client, database, _namespace = governance_service
    team, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    roles = required_reviews("01")
    theology_email, theology_headers = team["theology_reviewer"]

    with _seeded_content(database, created_by=f"  {theology_email.upper()}\n") as (cid_rev, path_rev, digest_rev):
        before_rev = _postimage(database, cid_rev)
        self_rev = client.post(
            f"{path_rev}/reviews",
            headers=theology_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest_rev,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
            },
        )
        assert self_rev.status_code == 409, self_rev.text
        assert self_rev.json()["detail"] == "Author cannot review the same content version"
        assert _postimage(database, cid_rev) == before_rev

    with _seeded_content(database, created_by=f"\t{publisher_email.upper()} ") as (cid_pub, path_pub, digest_pub):
        for role in roles:
            _email, headers = team[role]
            resp = client.post(
                f"{path_pub}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest_pub,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert resp.status_code == 201, resp.text
        assert resp.json()["reviewStatus"] == "approved"
        before_pub = _postimage(database, cid_pub)
        self_pub = client.post(
            f"{path_pub}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest_pub, "reason_code": "SYNTHETIC_GOV02_AUTHOR_PUB"},
        )
        assert self_pub.status_code == 409, self_pub.text
        assert self_pub.json()["detail"] == "Publisher must be separate from author and reviewers"
        assert _postimage(database, cid_pub) == before_pub


@pytest.mark.parametrize("dup_mode", ["live_unpadded_http", "historical_padded_uppercase"])
def test_duplicate_reviewer_identity_cannot_satisfy_distinct_roles_across_detail_review_and_publish(
    governance_service, review_team, monkeypatch, dup_mode
):
    client, database, _namespace = governance_service
    team, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    roles = required_reviews("01")
    theology_email, theology_headers = team["theology_reviewer"]
    pastoral_email, _ = team["pastoral_reviewer"]
    monkeypatch.setenv(_REVIEW_AUTHORITY_ENV["pastoral_reviewer"], f"{pastoral_email},{theology_email}")

    with _seeded_content(database) as (content_id, path, digest):
        if dup_mode == "live_unpadded_http":
            dup_resp = client.post(
                f"{path}/reviews",
                headers=theology_headers,
                json={
                    "reviewer_role": "pastoral_reviewer",
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["pastoral_reviewer"],
                },
            )
            assert dup_resp.status_code == 201, dup_resp.text
        else:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content_reviews"
                    "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note) "
                    "VALUES(%s,'1.0.0',%s,%s,'pastoral_reviewer','approve',%s,'padded duplicate identity')",
                    (
                        content_id,
                        digest,
                        f"  {theology_email.upper()}  ",
                        Json(REQUIRED_REVIEW_ATTESTATIONS["pastoral_reviewer"]),
                    ),
                )
                conn.commit()
        for role in [r for r in roles if r != "pastoral_reviewer"]:
            _email, headers = team[role]
            resp = client.post(
                f"{path}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert resp.status_code == 201, resp.text
        assert resp.json()["reviewStatus"] == "pastoral_review"
        assert resp.json()["publishable"] is False

        _, content_headers = team["content_reviewer"]
        detail = client.get(path, headers=content_headers)
        assert detail.status_code == 200, detail.text
        summary = detail.json()["reviewSummary"]
        assert summary["approvedRoles"] == sorted(r for r in roles if r not in {"theology_reviewer", "pastoral_reviewer"})
        assert summary["pendingRoles"] == ["theology_reviewer", "pastoral_reviewer"]

        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_content SET review_status='approved' WHERE id=%s AND version='1.0.0'",
                (content_id,),
            )
            conn.commit()
        before = _postimage(database, content_id)
        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "SYNTHETIC_GOV02_DUP_IDENTITY"},
        )
        assert pub.status_code == 409, pub.text
        assert pub.json()["detail"] == INCOMPLETE_APPROVALS
        assert _postimage(database, content_id) == before


@pytest.mark.parametrize(
    "bad_roles",
    [
        pytest.param({"theology_reviewer": True}, id="nonlist-dict"),
        pytest.param(["theology_reviewer", "unknown_synthetic_role"], id="unknown-role"),
        pytest.param(["theology_reviewer", "theology_reviewer"], id="duplicate-role"),
    ],
)
def test_malformed_stored_required_reviews_fail_closed_on_detail_and_review(
    governance_service, review_team, monkeypatch, bad_roles
):
    client, database, _namespace = governance_service
    team, (publisher_email, _publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    _, theology_headers = team["theology_reviewer"]
    with _seeded_content(database, roles=bad_roles) as (content_id, path, digest):
        before = _postimage(database, content_id)
        detail = client.get(path, headers=theology_headers)
        assert detail.status_code == 409, detail.text
        assert detail.json()["detail"] == POLICY_DENIED

        rev = client.post(
            f"{path}/reviews",
            headers=theology_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
            },
        )
        assert rev.status_code == 409, rev.text
        assert rev.json()["detail"] == POLICY_DENIED
        assert _postimage(database, content_id) == before


def test_subset_stored_required_reviews_cannot_mark_content_approved_in_review(
    governance_service, review_team, monkeypatch
):
    client, database, _namespace = governance_service
    team, (publisher_email, _publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    _, theology_headers = team["theology_reviewer"]
    with _seeded_content(database, roles=["theology_reviewer"]) as (content_id, path, digest):
        rev = client.post(
            f"{path}/reviews",
            headers=theology_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
            },
        )
        assert rev.status_code == 201, rev.text
        body = rev.json()
        assert body["reviewStatus"] == "pastoral_review"
        assert body["publishable"] is False
        state, _, _ = _postimage(database, content_id)
        assert state["review_status"] == "pastoral_review"


def test_empty_draft_detail_and_additive_sixth_role_remain_compatible(
    governance_service, review_team, monkeypatch
):
    client, database, _namespace = governance_service
    team, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    _, theology_headers = team["theology_reviewer"]

    with _seeded_content(database, roles=[], review_status="draft") as (draft_id, draft_path, draft_digest):
        detail = client.get(draft_path, headers=theology_headers)
        assert detail.status_code == 200, detail.text
        assert detail.json()["reviewSummary"] == {
            "approvedRoles": [],
            "pendingRoles": [],
            "requiredAttestations": {},
        }
        rev = client.post(
            f"{draft_path}/reviews",
            headers=theology_headers,
            json={
                "reviewer_role": "theology_reviewer",
                "decision": "approve",
                "content_sha256": draft_digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
            },
        )
        assert rev.status_code == 422, rev.text
        state, _, _ = _postimage(database, draft_id)
        assert state["review_status"] == "draft"

    six_roles = [*required_reviews("01"), "accessibility_reviewer"]
    with _seeded_content(database, roles=six_roles) as (six_id, six_path, six_digest):
        for role in six_roles:
            _email, headers = team[role]
            resp = client.post(
                f"{six_path}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": six_digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert resp.status_code == 201, resp.text
        assert resp.json()["reviewStatus"] == "approved"
        assert resp.json()["publishable"] is True

        detail6 = client.get(six_path, headers=theology_headers)
        assert detail6.status_code == 200, detail6.text
        assert detail6.json()["reviewSummary"]["approvedRoles"] == sorted(six_roles)
        assert detail6.json()["reviewSummary"]["pendingRoles"] == []

        pub6 = client.post(
            f"{six_path}/publish",
            headers=publisher_headers,
            json={"content_sha256": six_digest, "reason_code": "SYNTHETIC_GOV02_SIX_ROLE_PUBLISH"},
        )
        assert pub6.status_code == 200, pub6.text
        state6, reviews6, _ = _postimage(database, six_id)
        assert state6["published_at"] is not None
        assert len(reviews6) == 6


@pytest.mark.parametrize("endpoint", ["detail", "review", "publish"])
def test_prior_reviewer_row_lock_contention_fails_closed_with_409(
    governance_service, review_team, monkeypatch, endpoint
):
    client, database, _namespace = governance_service
    team, (publisher_email, publisher_headers) = review_team
    _configure_authorities(monkeypatch, team, publisher_email)
    roles = required_reviews("01")
    theology_email, _ = team["theology_reviewer"]
    _, content_headers = team["content_reviewer"]

    with _seeded_content(database) as (content_id, path, digest):
        target_roles = roles[:-1] if endpoint == "review" else roles
        for role in target_roles:
            _email, headers = team[role]
            resp = client.post(
                f"{path}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert resp.status_code == 201, resp.text
        before = _postimage(database, content_id)

        lock_conn = database()
        try:
            with lock_conn.cursor() as lock_cur:
                lock_cur.execute("SELECT id FROM users WHERE email=%s FOR UPDATE", (theology_email,))
                assert lock_cur.fetchone() is not None

                if endpoint == "detail":
                    contested = client.get(path, headers=content_headers)
                elif endpoint == "review":
                    contested = client.post(
                        f"{path}/reviews",
                        headers=content_headers,
                        json={
                            "reviewer_role": "content_reviewer",
                            "decision": "approve",
                            "content_sha256": digest,
                            "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["content_reviewer"],
                        },
                    )
                else:
                    contested = client.post(
                        f"{path}/publish",
                        headers=publisher_headers,
                        json={"content_sha256": digest, "reason_code": "SYNTHETIC_GOV02_CONTENTION"},
                    )
                assert contested.status_code == 409, contested.text
        finally:
            lock_conn.rollback()
            lock_conn.close()

        assert _postimage(database, content_id) == before
