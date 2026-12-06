"""Real HTTP/private-PG GOV-04 qualification namespace and provenance isolation checks.

Synthetic five-role test accounts verify deterministic runtime gates only; they never
represent genuine human approvals or authorize BTPS asset publication.
"""
from __future__ import annotations

import ast
from contextlib import closing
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
from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import context, image, prepared, save
from test_managed_eligibility import UNAVAILABLE, assert_progress, choose, managed

PUBLISH_DENIED = "Qualification-only content cannot publish"
CONTENT_DENIED = "Qualification-only content is not available for learners"
SENTINEL = "btps-qualification-private-sentinel"

BLOCKED_PROFILES = [
    pytest.param("namespace-empty-provenance", True, [], id="btps-namespace-cleared-flags"),
    pytest.param("namespace-uppercase", True, [{"publication_allowed": True}], id="btps-namespace-casefold"),
    pytest.param("flag-qualification-only", False, [{"qualification_only": True}], id="qualification-only-true"),
    pytest.param("flag-publication-disallowed", False, [{"publication_allowed": False}], id="publication-allowed-false"),
    pytest.param("malformed-provenance-object", False, {"qualification_only": False}, id="provenance-not-list"),
    pytest.param("malformed-provenance-entry", False, ["not-a-dict"], id="provenance-entry-not-dict"),
    pytest.param("malformed-flag-type", False, [{"qualification_only": "false"}], id="qualification-flag-non-bool"),
]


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
    return client, database


@pytest.fixture(scope="module")
def review_team(governance_service):
    client, database = governance_service
    roles = required_reviews("01")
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
            cur.execute("UPDATE users SET is_admin=TRUE WHERE email=%s", (email,))
        conn.commit()
    client.cookies.clear()
    return team, publisher


def _governance_postimage(database, content_id: str) -> tuple[dict, list[dict], list[dict]]:
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
        cur.execute(
            "SELECT review_status,published_at::text,retired_at::text,content_sha256 "
            "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1.0.0'",
            (content_id,),
        )
        row = cur.fetchone()
        content_state = {
            "review_status": row[0],
            "published_at": row[1],
            "retired_at": row[2],
            "content_sha256": row[3],
        }
        cur.execute(
            "SELECT reviewer_role,decision,content_sha256 FROM sunday_school_ai_formation_content_reviews "
            "WHERE content_id=%s AND content_version='1.0.0' ORDER BY id",
            (content_id,),
        )
        reviews = [{"role": r[0], "decision": r[1], "sha256": r[2]} for r in cur.fetchall()]
        cur.execute(
            "SELECT action,reason_codes_json FROM sunday_school_ai_formation_audit "
            "WHERE resource_id=%s ORDER BY id",
            (f"{content_id}@1.0.0",),
        )
        audits = [{"action": r[0], "reasons": r[1]} for r in cur.fetchall()]
    assert pid > 0
    snap_sha = _digest({"content": content_state, "reviews": reviews, "audits": audits})
    print(
        "GOV04_GOVERNANCE_POSTIMAGE "
        + json.dumps({"backend_pid": pid, "sha256": snap_sha, "reviews": len(reviews), "audits": len(audits)}),
        flush=True,
    )
    return content_state, reviews, audits


@pytest.mark.parametrize("kind,use_btps_prefix,provenance", BLOCKED_PROFILES)
def test_qualification_blocked_assets_report_non_publishable_and_refuse_publication(
    governance_service, review_team, monkeypatch, kind, use_btps_prefix, provenance
):
    client, database = governance_service
    team, (publisher_email, publisher_headers) = review_team
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    for role, (email, _) in team.items():
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role], email)
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", publisher_email)
    nonce = uuid.uuid4().hex[:12]
    prefix = "BTPS-KAE." if kind == "namespace-uppercase" else "btps-kae."
    content_id = (prefix if use_btps_prefix else "synthetic-gov04.") + nonce
    payload = {"title": "Synthetic qualification gate fixture", "marker": SENTINEL}
    digest = _digest(payload)
    roles = required_reviews("01")
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
            "content_json,source_provenance_json,content_sha256,required_reviews_json,created_by) "
            "VALUES(%s,'01','gov04-fixture','1.0.0','PRODUCT_DEFAULT','theology_review',%s,%s,%s,%s,%s,%s)",
            (
                content_id,
                Json(["adult"]),
                Json(payload),
                Json(provenance),
                digest,
                Json(roles),
                "synthetic-author@example.test",
            ),
        )
        conn.commit()
    try:
        path = f"{BASE}/content/{content_id}/versions/1.0.0"
        last_review = None
        for role in roles:
            _, headers = team[role]
            last_review = client.post(
                f"{path}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert last_review.status_code == 201, last_review.text
        assert last_review is not None
        body = last_review.json()
        assert body["reviewStatus"] == "approved"
        assert body["publishable"] is False

        before = _governance_postimage(database, content_id)
        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "SYNTHETIC_QUALIFICATION_CHECK"},
        )
        after = _governance_postimage(database, content_id)
        assert pub.status_code == 409
        assert pub.json() == {"detail": PUBLISH_DENIED}
        assert SENTINEL not in pub.text
        assert after == before
        assert after[0]["published_at"] is None
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (content_id,))
            cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (f"{content_id}@1.0.0",))
            conn.commit()


def test_permitted_provenance_remains_publishable_and_readable(governance_service, review_team, actor, monkeypatch):
    client, database = governance_service
    _, _, learner_email, learner_headers = actor
    save(client, learner_headers, context("adult"))
    team, (publisher_email, publisher_headers) = review_team
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    for role, (email, _) in team.items():
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role], email)
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", publisher_email)
    content_id = "synthetic-permitted." + uuid.uuid4().hex[:12]
    payload = {"title": "Synthetic permitted fixture"}
    digest = _digest(payload)
    roles = required_reviews("01")
    provenance = [{"source": "synthetic/spec.yaml", "qualification_only": False, "publication_allowed": True}]
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
            "content_json,source_provenance_json,content_sha256,required_reviews_json,created_by) "
            "VALUES(%s,'01','gov04-permitted','1.0.0','PRODUCT_DEFAULT','theology_review',%s,%s,%s,%s,%s,%s)",
            (content_id, Json(["adult"]), Json(payload), Json(provenance), digest, Json(roles), learner_email),
        )
        conn.commit()
    try:
        path = f"{BASE}/content/{content_id}/versions/1.0.0"
        last_review = None
        for role in roles:
            _, headers = team[role]
            last_review = client.post(
                f"{path}/reviews",
                headers=headers,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert last_review.status_code == 201
        assert last_review is not None and last_review.json()["publishable"] is True
        pub = client.post(
            f"{path}/publish",
            headers=publisher_headers,
            json={"content_sha256": digest, "reason_code": "SYNTHETIC_PERMITTED_PUBLISH"},
        )
        assert pub.status_code == 200
        before = image(database, learner_email)
        read_resp = client.get(BASE + "/content?batch_id=01", headers=learner_headers)
        after = image(database, learner_email)
        assert read_resp.status_code == 200
        items = [row for row in read_resp.json()["content"] if row["id"] == content_id]
        assert len(items) == 1
        assert set(items[0]) == {
            "id",
            "batch_id",
            "content_kind",
            "version",
            "content_sha256",
            "authority_level",
            "age_bands_json",
            "content_json",
            "published_at",
        }
        assert after == before
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (content_id,))
            cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (f"{content_id}@1.0.0",))
            conn.commit()


@pytest.mark.parametrize(
    "use_btps_prefix,provenance",
    [
        pytest.param(True, [], id="content-read-btps-namespace"),
        pytest.param(False, [{"qualification_only": True}], id="content-read-qualification-only"),
        pytest.param(False, [{"publication_allowed": False}], id="content-read-publication-false"),
        pytest.param(False, {"malformed": True}, id="content-read-malformed-provenance"),
    ],
)
def test_learner_content_read_blocks_qualification_namespace_or_provenance_without_partial_leak(
    prepared, use_btps_prefix, provenance
):
    client, database, email, headers, _, valid_id = prepared
    save(client, headers, context("adult"))
    extra_id = ("btps-kae.zz-" if use_btps_prefix else "zz-blocked-gov04-") + uuid.uuid4().hex[:10]
    payload = {"title": "Hidden qualification row", "secret": SENTINEL}
    digest = _digest(payload)
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
            "content_json,source_provenance_json,content_sha256,created_by,published_at) "
            "VALUES(%s,'10','gov04-read-probe','1.0.0','PRODUCT_DEFAULT','approved',%s,%s,%s,%s,%s,NOW())",
            (extra_id, Json(["adult"]), Json(payload), Json(provenance), digest, email),
        )
        assert cur.rowcount == 1
        conn.commit()
    try:
        before = image(database, email)
        resp = client.get(BASE + "/content", headers=headers)
        after = image(database, email)
        assert resp.status_code == 409
        assert resp.json() == {"detail": CONTENT_DENIED}
        assert valid_id not in resp.text and extra_id not in resp.text and SENTINEL not in resp.text
        assert after == before
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (extra_id,))
            conn.commit()


def test_inactive_or_other_batch_qualification_rows_do_not_break_valid_learner_reads(prepared):
    client, database, email, headers, _, valid_id = prepared
    save(client, headers, context("adult"))
    draft_id = "btps-kae.draft-" + uuid.uuid4().hex[:10]
    other_batch_id = "btps-kae.batch09-" + uuid.uuid4().hex[:10]
    payload = {"title": "Unpublished BTPS qualification asset"}
    digest = _digest(payload)
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
            "content_json,source_provenance_json,content_sha256,created_by,published_at) "
            "VALUES(%s,'10','gov04-draft','1.0.0','PRODUCT_DEFAULT','theology_review',%s,%s,%s,%s,%s,NULL),"
            "(%s,'09','gov04-other','1.0.0','PRODUCT_DEFAULT','approved',%s,%s,%s,%s,%s,NOW())",
            (
                draft_id,
                Json(["adult"]),
                Json(payload),
                Json([{"qualification_only": True}]),
                digest,
                email,
                other_batch_id,
                Json(["adult"]),
                Json(payload),
                Json([{"qualification_only": True}]),
                digest,
                email,
            ),
        )
        conn.commit()
    try:
        before = image(database, email)
        resp = client.get(BASE + "/content?batch_id=10", headers=headers)
        after = image(database, email)
        assert resp.status_code == 200
        ids = [row["id"] for row in resp.json()["content"]]
        assert ids == [valid_id]
        assert after == before
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM sunday_school_ai_formation_content WHERE id IN (%s,%s)",
                (draft_id, other_batch_id),
            )
            conn.commit()


@pytest.mark.parametrize("route", ["list", "start", "choice"])
@pytest.mark.parametrize(
    "mode",
    [
        pytest.param("qualification-only", id="scenario-qualification-only"),
        pytest.param("btps-namespace", id="scenario-btps-namespace"),
    ],
)
def test_scenario_consumers_block_qualification_namespace_and_provenance(managed, route, mode):
    client, database, email, headers, ids, content_id, _, _ = managed
    extra_btps_id = None
    try:
        with closing(database()) as conn, conn.cursor() as cur:
            if mode == "qualification-only":
                cur.execute(
                    "UPDATE sunday_school_ai_formation_content SET source_provenance_json=%s "
                    "WHERE id=%s AND version='1.0.0'",
                    (Json([{"qualification_only": True}]), content_id),
                )
                assert cur.rowcount == 1
            else:
                extra_btps_id = "btps-kae.case-" + uuid.uuid4().hex[:10]
                cur.execute(
                    "INSERT INTO sunday_school_ai_formation_content "
                    "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
                    "content_json,source_provenance_json,content_sha256,created_by,published_at) "
                    "SELECT %s,batch_id,content_kind,'1.0.0',authority_level,'approved',age_bands_json,"
                    "content_json,'[]'::jsonb,content_sha256,created_by,NOW() "
                    "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1.0.0'",
                    (extra_btps_id, content_id),
                )
                assert cur.rowcount == 1
            conn.commit()
        before = image(database, email)
        if route == "list":
            resp = client.get(BASE + "/scenarios", headers=headers)
        elif route == "start":
            resp = client.post(
                BASE + "/scenarios/sessions",
                headers=headers,
                json={
                    "scenario_id": ids["elementary"],
                    "idempotency_key": "gov04-" + uuid.uuid4().hex,
                    "retention_days": 1,
                },
            )
        else:
            resp = choose(managed, "observe")
        after = image(database, email)
        assert resp.status_code == 409
        assert resp.json() == {"detail": UNAVAILABLE}
        assert after == before
    finally:
        if extra_btps_id is not None:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (extra_btps_id,))
                conn.commit()


@pytest.mark.parametrize("choice", ["skip", "safety_interrupt"])
def test_explicit_stop_remains_available_when_scenario_becomes_qualification_blocked(managed, choice):
    _, database, email, _, _, content_id, _, _ = managed
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE sunday_school_ai_formation_content SET source_provenance_json=%s "
            "WHERE id=%s AND version='1.0.0'",
            (Json([{"qualification_only": True}]), content_id),
        )
        assert cur.rowcount == 1
        conn.commit()
    before = image(database, email)
    resp = choose(managed, choice)
    assert_progress(managed, resp, before, image(database, email), choice)
