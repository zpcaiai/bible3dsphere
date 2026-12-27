"""Response cache boundaries through real Uvicorn and PostgreSQL."""
from __future__ import annotations

from contextlib import closing

import pytest

from test_btps_review_epoch_http import (
    BASE, ROLE, _publish, actors, case_runtime_service, isolated_rate_limits,
    legacy_projection, migrated, policy, scenario_service, service,
)
from test_qualification_and_blind_eval_api import _apply_schema_sql_in_current_schema


def _private(response, status: int) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers.get("cache-control") == "no-store"


@pytest.fixture(scope="module")
def review_queue(migrated, case_runtime_service):
    _, database, _, root = case_runtime_service
    with closing(database()) as conn, conn.cursor() as cur:
        _apply_schema_sql_in_current_schema(
            cur, root / "migrations/0252_btps_r1_human_qualification_and_blind_eval.sql",
        )
        conn.commit()
    return migrated


@pytest.mark.parametrize(("path", "field"), [
    ("/records", "records"),
    ("/data-rights/export", "records"),
    ("/scenarios", "scenarios"),
    ("/content", "content"),
])
def test_learner_read_is_private(migrated, actors, policy, path, field):
    client, _, _, _ = migrated
    _, _, learners = actors
    email, headers, own = learners["adult_learner"]
    response = client.get(BASE + path, headers=headers)
    body = response.json()
    assert body["ok"] and isinstance(body[field], list)
    if field == "records":
        ids = {item["id"] for item in body[field]}
        assert own in ids and learners["teen_learner"][2] not in ids
    if path == "/data-rights/export":
        assert body["owner"] == email and body["excludesOtherPeopleData"]
    _private(response, 200)


@pytest.mark.parametrize("view", ["queue", "detail", "orders"])
def test_governance_read_is_private(review_queue, actors, policy, view):
    client, _, _, cid = review_queue
    _, (_, publisher), _ = actors
    path = {
        "queue": "/content/review-queue?batch_id=10",
        "detail": f"/content/{cid}/versions/1",
        "orders": "/qualification/work-orders?limit=1",
    }[view]
    response = client.get(BASE + path, headers=publisher)
    body = response.json()
    assert body["ok"]
    if view == "queue":
        assert cid in {item["id"] for item in body["content"]}
    elif view == "detail":
        assert body["content"]["id"] == cid
        assert ROLE in body["reviewSummary"]["pendingRoles"]
    else:
        assert isinstance(body["workOrders"], list) and len(body["workOrders"]) <= 1
    _private(response, 200)


@pytest.mark.parametrize(("status", "path", "identity"), [
    (401, "/data-rights/export", "anonymous"),
    (403, "/content/review-queue", "learner"),
    (403, "/content/{cid}/versions/1", "learner"),
    (404, "/content/{cid}/versions/absent", "publisher"),
    (422, "/records?limit=0", "learner"),
])
def test_denied_read_is_private(migrated, actors, policy, status, path, identity):
    client, _, _, cid = migrated
    _, (_, publisher), learners = actors
    headers = {"anonymous": {}, "learner": learners["adult_learner"][1], "publisher": publisher}
    response = client.get(BASE + path.format(cid=cid), headers=headers[identity])
    assert response.json()["detail"] and "content_json" not in response.text
    _private(response, status)


def test_unapproved_publish_is_private_and_preserves_pending_approval(migrated, actors, policy):
    client, _, _, cid = migrated
    _, (_, publisher), _ = actors
    path = f"{BASE}/content/{cid}/versions/1"
    before = client.get(path, headers=publisher).json()
    denied = _publish(client, path, publisher, before["content"]["content_sha256"])
    assert denied.json()["detail"]
    after = client.get(path, headers=publisher).json()
    assert after["content"]["published_at"] is None
    assert after["reviewSummary"] == before["reviewSummary"]
    _private(denied, 409)


def test_unrelated_route_has_its_own_cache_policy(migrated):
    client, _, _, _ = migrated
    response = client.get("/unrelated-path-outside-formation")
    assert response.status_code == 404
    assert "cache-control" not in response.headers
