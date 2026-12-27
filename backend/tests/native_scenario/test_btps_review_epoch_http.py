"""Authenticated Uvicorn and PostgreSQL regrant tests on synthetic accounts only."""
from __future__ import annotations

from contextlib import closing
import uuid

from psycopg2.extras import Json, RealDictCursor
import pytest

from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS, required_reviews
from routers import ai_formation as formation
from routers.ai_formation import _REVIEW_AUTHORITY_ENV
from test_btps_case_runtime_adapter import (
    BASE, UNAVAILABLE, _apply_review_order_sql, _configure_env, _digest,
    _inserted_case_row, _synthetic_approved_case, actors, case_runtime_service,
    isolated_rate_limits, scenario_service, service,
)
from test_effective_approvals import _revoke_reviewer_authority


ROLE = "theology_reviewer"
REVISION = _REVIEW_AUTHORITY_ENV[ROLE] + "_REVISION"
START = f"{BASE}/scenarios/sessions"


@pytest.fixture(scope="module")
def legacy_projection():
    return {}


@pytest.fixture(scope="module")
def migrated(case_runtime_service, actors, legacy_projection):
    client, database, namespace, root = case_runtime_service
    team, _, _ = actors
    case = "SYN-LEGACY-" + uuid.uuid4().hex[:10].upper()
    cid = "curriculum.batch10.case." + case.lower()
    with _inserted_case_row(database, content_id=cid, version="1",
                            payload=_synthetic_approved_case(case)) as (_, _, digest):
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sunday_school_ai_formation_content_reviews "
                "(content_id,content_version,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json) "
                "VALUES (%s,'1',%s,%s,%s,'approve',%s)",
                (cid, digest, team[ROLE][0], ROLE, Json(REQUIRED_REVIEW_ATTESTATIONS[ROLE])),
            )
            with conn.cursor(cursor_factory=RealDictCursor) as probe:
                [vote], ambiguous = formation._latest_reviews_state(probe, cid, "1", digest)
                unmarked = dict(vote)
                del unmarked["epoch_required"]
                legacy_projection.update(
                    enabled=formation._review_epochs_enabled(probe),
                    ambiguous=ambiguous,
                    role=vote["reviewer_role"],
                    required=vote["epoch_required"],
                    accepted=formation._review_epoch_current(probe, vote, {}),
                    unmarked=formation._review_epoch_current(probe, unmarked, {}),
                )
            _apply_review_order_sql(cur, root / "migrations/0254_btps_r1_reviewer_epoch.sql")
            conn.commit()
        yield client, database, namespace, cid


@pytest.fixture
def policy(migrated, actors, isolated_rate_limits, monkeypatch):
    team, (publisher, _), _ = actors
    _configure_env(monkeypatch, team, publisher)
    revisions = {role: str(uuid.uuid4()) for role in team}
    for role, revision in revisions.items():
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role] + "_REVISION", revision)
    return revisions


def _review(client, path, team, digest, role=ROLE, decision="approve"):
    return client.post(f"{path}/reviews", headers=team[role][1], json={
        "reviewer_role": role, "decision": decision, "content_sha256": digest,
        "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
    })


def _publish(client, path, publisher, digest):
    return client.post(f"{path}/publish", headers=publisher, json={
        "content_sha256": digest, "reason_code": "SYNTHETIC_REGRANT_CHECK",
    })


def _image(database, cid):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT pg_backend_pid(),c.published_at,c.retired_at,c.review_event_seq_counter,"
            "(SELECT count(*) FROM sunday_school_ai_formation_audit a WHERE a.resource_id=c.id||'@1' "
            "AND a.action='content.auto_retired'),"
            "(SELECT jsonb_agg(jsonb_build_array(r.event_seq,r.reviewer_epoch,r.reviewer_policy_revision) "
            "ORDER BY r.event_seq) FROM sunday_school_ai_formation_content_reviews r "
            "WHERE r.content_id=c.id AND r.content_version=c.version) "
            "FROM sunday_school_ai_formation_content c WHERE c.id=%s AND c.version='1'", (cid,),
        )
        pid, published, retired, seq, audits, votes = cur.fetchone()
    assert pid > 0
    result = [published.isoformat() if published else None, retired.isoformat() if retired else None,
              seq, audits, votes or []]
    print("REVIEW_EPOCH_READBACK", pid, _digest(result))
    return result


def _assert_visibility(client, headers, cid, scenario, visible):
    for route, key, expected in (("content?batch_id=10", "content", cid), ("scenarios", "scenarios", scenario)):
        response = client.get(f"{BASE}/{route}", headers=headers)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert any(row["id"] == expected for row in response.json()[key]) is visible


def test_legacy_projection_requires_explicit_pre_migration_marker(migrated, legacy_projection):
    assert legacy_projection["enabled"] is False
    assert legacy_projection["ambiguous"] == set()
    assert legacy_projection["role"] == ROLE
    assert legacy_projection["required"] is False
    assert legacy_projection["accepted"] is True
    assert legacy_projection["unmarked"] is False
    with closing(migrated[1]()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        assert formation._review_epochs_enabled(cur) is True


def test_legacy_approval_is_pending_without_rewriting_history(migrated, actors, policy):
    client, database, _, cid = migrated
    _, (_, publisher), _ = actors
    detail = client.get(f"{BASE}/content/{cid}/versions/1", headers=publisher)
    assert detail.status_code == 200, detail.text
    assert ROLE in detail.json()["reviewSummary"]["pendingRoles"]
    assert detail.json()["reviewSummary"]["approvedRoles"] == []
    assert _image(database, cid)[4] == [[1, None, None]]


@pytest.mark.parametrize("mode", ["admin_revoked", "user_banned", "account_deleting", "env_role_removed"])
def test_regrant_requires_fresh_review_and_explicit_republication(
    migrated, actors, policy, monkeypatch, mode,
):
    client, database, namespace, _ = migrated
    team, (publisher, publish_headers), learners = actors
    learner, headers, _ = learners["adult_learner"]
    case = "SYN-EPOCH-" + uuid.uuid4().hex[:10].upper()
    scenario = case.lower()
    cid = "curriculum.batch10.case." + scenario
    path = f"{BASE}/content/{cid}/versions/1"
    start = {"scenario_id": scenario, "idempotency_key": "epoch-" + uuid.uuid4().hex}
    fresh = dict(start, idempotency_key="new-" + uuid.uuid4().hex)
    with _inserted_case_row(database, content_id=cid, version="1",
                            payload=_synthetic_approved_case(case)) as (_, _, digest):
        for role in required_reviews("10"):
            vote = _review(client, path, team, digest, role)
            assert vote.status_code == 201, vote.text
        released = _publish(client, path, publish_headers, digest)
        assert released.status_code == 200, released.text
        _assert_visibility(client, headers, cid, scenario, True)
        before = _image(database, cid)
        assert before[0] and before[1] is None and before[3] == 0
        assert [row[2] for row in before[4]] == [policy[role] for role in required_reviews("10")]
        opened = client.post(START, headers=headers, json=start)
        assert opened.status_code == 201, opened.text
        choice_path = f"{START}/{opened.json()['session']['id']}/choices"
        try:
            with _revoke_reviewer_authority(database, namespace, monkeypatch, mode, ROLE, team[ROLE][0]):
                if mode == "env_role_removed":
                    monkeypatch.setenv(REVISION, str(uuid.uuid4()))
                _assert_visibility(client, headers, cid, scenario, False)
                assert client.post(START, headers=headers, json=fresh).status_code == 404
            _configure_env(monkeypatch, team, publisher)
            if mode == "env_role_removed":
                monkeypatch.setenv(REVISION, str(uuid.uuid4()))
            _assert_visibility(client, headers, cid, scenario, False)
            detail = client.get(path, headers=publish_headers)
            assert detail.status_code == 200, detail.text
            assert detail.json()["reviewSummary"]["pendingRoles"] == [ROLE]
            assert not any(key in detail.text for key in ("reviewer_epoch", "reviewer_policy_revision", policy[ROLE]))
            assert _publish(client, path, publish_headers, digest).status_code == 409
            assert client.post(START, headers=headers, json=start).status_code == 404
            attempt = {"choice": "observe", "expected_revision": 1}
            stale = client.post(choice_path, headers=headers, json=attempt)
            assert stale.status_code == 409 and stale.json()["detail"] == UNAVAILABLE
            assert _image(database, cid) == before
            renewed = _review(client, path, team, digest)
            assert renewed.status_code == 201 and renewed.json()["publishable"] is True, renewed.text
            pending = _image(database, cid)
            assert pending[0] is None and pending[1] and pending[2:4] == [before[2] + 1, 1]
            assert pending[4][:-1] == before[4]
            prior = next(v for v in before[4] if v[2] == policy[ROLE])
            assert pending[4][-1][1:] != prior[1:]
            _assert_visibility(client, headers, cid, scenario, False)
            assert _publish(client, path, publish_headers, digest).status_code == 200
            _assert_visibility(client, headers, cid, scenario, True)
            assert _image(database, cid)[0] > before[0]
            assert client.post(START, headers=headers, json=start).status_code == 409
            assert client.post(choice_path, headers=headers, json=attempt).status_code == 409
            assert client.post(START, headers=headers, json=fresh).status_code == 201
            escape = client.post(choice_path, headers=headers, json={"choice": "skip", "expected_revision": 1})
            assert escape.status_code == 200 and escape.json()["session"]["revision"] == 2
        finally:
            keys = [start["idempotency_key"], fresh["idempotency_key"]]
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id IN "
                            "(SELECT id::text FROM sunday_school_ai_formation_records "
                            "WHERE email=%s AND idempotency_key=ANY(%s))", (learner, keys))
                cur.execute("DELETE FROM sunday_school_ai_formation_records "
                            "WHERE email=%s AND idempotency_key=ANY(%s)", (learner, keys))
                conn.commit()


@pytest.mark.parametrize("setting", [None, "broken", str(uuid.UUID(int=0)), "1234567890abcdef1234567890abcdef"])
def test_invalid_operator_revision_rejects_approval_without_consuming_sequence(
    migrated, actors, policy, monkeypatch, setting,
):
    client, database, _, _ = migrated
    team, _, _ = actors
    case = "SYN-POLICY-" + uuid.uuid4().hex[:10].upper()
    cid = "curriculum.batch10.case." + case.lower()
    with _inserted_case_row(database, content_id=cid, version="1",
                            payload=_synthetic_approved_case(case)) as (_, _, digest):
        path = f"{BASE}/content/{cid}/versions/1"
        if setting is None:
            monkeypatch.delenv(REVISION)
        else:
            monkeypatch.setenv(REVISION, setting)
        result = _review(client, path, team, digest)
        assert result.status_code == 409 and "revision" in result.json()["detail"].lower()
        assert _image(database, cid)[2:] == [0, 0, []]
        negative = _review(client, path, team, digest, decision="reject")
        assert negative.status_code == 201, negative.text
        assert _image(database, cid)[4] == [[1, None, None]]


def test_schema_drift_blocks_reads_and_writes_then_recovers(migrated, actors, policy):
    client, database, _, cid = migrated
    team, (_, publisher), _ = actors
    path = f"{BASE}/content/{cid}/versions/1"
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT content_sha256 FROM sunday_school_ai_formation_content WHERE id=%s", (cid,))
        digest, = cur.fetchone()
        before = _image(database, cid)
        cur.execute("ALTER TABLE user_roles DISABLE TRIGGER btps_r1_role_epoch")
        conn.commit()
        try:
            assert client.get(path, headers=publisher).status_code == 409
            assert _review(client, path, team, digest).status_code == 409
            assert _image(database, cid) == before
        finally:
            cur.execute("ALTER TABLE user_roles ENABLE TRIGGER btps_r1_role_epoch")
            conn.commit()
        assert client.get(path, headers=publisher).status_code == 200


def test_positive_renewal_preserves_live_interval_and_conflicts_roll_back(migrated, actors, policy):
    client, database, _, _ = migrated
    team, (_, publisher), learners = actors
    _, learner, _ = learners["adult_learner"]
    case = "SYN-LOCK-" + uuid.uuid4().hex[:10].upper()
    cid = "curriculum.batch10.case." + case.lower()
    path = f"{BASE}/content/{cid}/versions/1"
    with _inserted_case_row(database, content_id=cid, version="1",
                            payload=_synthetic_approved_case(case)) as (_, _, digest):
        for role in required_reviews("10"):
            assert _review(client, path, team, digest, role).status_code == 201
        assert _publish(client, path, publisher, digest).status_code == 200
        before = _image(database, cid)
        with closing(database()) as other, other.cursor() as competing:
            competing.execute("UPDATE users SET is_admin=false WHERE email=%s", (team["pastoral_reviewer"][0],))
            assert competing.rowcount == 1
            assert client.get(path, headers=publisher).status_code == 409
            assert client.get(f"{BASE}/scenarios", headers=learner).status_code == 409
            assert _review(client, path, team, digest).status_code == 409
            assert _publish(client, path, publisher, digest).status_code == 409
            assert _image(database, cid) == before
            other.rollback()
        assert _review(client, path, team, digest).status_code == 201
        after = _image(database, cid)
        assert after[:2] == before[:2] and after[2] == before[2] + 1 and after[3] == 0
        assert after[4][:-1] == before[4]
        _assert_visibility(client, learner, cid, case.lower(), True)
