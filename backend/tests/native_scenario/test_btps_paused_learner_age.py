"""A paused learner context can constrain a filter but can never grant access."""
from __future__ import annotations

import pytest

from test_context_projection import (
    BASE, actor, context, image, isolated_rate_limits, prepared, replace,
    save, scenario_service, service,
)


def _transition(client, headers, record_id, action, revision):
    reply = client.post(
        f"{BASE}/records/{record_id}/transition",
        headers=headers,
        json={"transition": action, "expected_revision": revision},
    )
    assert reply.status_code == 200, reply.text
    record = reply.json()["record"]
    assert record["revision"] == revision + 1
    return record["status"]


def _empty(response, key="content"):
    assert response.status_code == 200
    assert response.json() == {"ok": True, key: [], "contextRequired": True}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("saved,requested", [("adult", "13_15"), ("7_12", "adult")])
@pytest.mark.parametrize("alias", [False, True])
def test_pause_denies_override_without_granting_content(prepared, saved, requested, alias):
    client, database, email, headers, _, _ = prepared
    save(client, headers, context(requested))
    current = save(client, headers, context(saved))
    if alias:
        legacy = context(saved)
        legacy["ageBand"] = legacy.pop("age_band")
        replace(database, email, current, legacy, canonical_alias=True)
    assert _transition(client, headers, current, "pause", 1) == "paused"
    before = image(database, email)
    _empty(client.get(f"{BASE}/content", headers=headers))
    _empty(client.get(f"{BASE}/content?age_band={saved}", headers=headers))
    _empty(client.get(f"{BASE}/scenarios", headers=headers), "scenarios")
    denied = client.get(f"{BASE}/content?batch_id=10&age_band={requested}", headers=headers)
    assert image(database, email) == before
    assert denied.status_code == 403
    assert denied.json() == {"detail": "Requested age band does not match the saved learner context"}
    assert _transition(client, headers, current, "resume", 2) == "active"
    assert client.get(f"{BASE}/content?age_band={requested}", headers=headers).status_code == 403
    allowed = client.get(f"{BASE}/content?age_band={saved}", headers=headers)
    assert allowed.status_code == 200
    assert allowed.json()["contextRequired"] is False and allowed.json()["ageBand"] == saved


@pytest.mark.parametrize("action", ["archive", "complete"])
def test_no_context_or_terminal_record_is_never_an_age_authority(prepared, action):
    client, database, email, headers, _, _ = prepared
    path = f"{BASE}/content?age_band=7_12"
    _empty(client.get(path, headers=headers))
    current = save(client, headers, context("adult"))
    assert _transition(client, headers, current, "pause", 1) == "paused"
    assert _transition(client, headers, current, action, 2) == {"archive": "archived", "complete": "completed"}[action]
    before = image(database, email)
    _empty(client.get(path, headers=headers))
    assert image(database, email) == before
    erased = client.delete(f"{BASE}/data-rights/records", headers=headers)
    assert erased.status_code == 200 and erased.json()["deletedRecords"] == 1
    _empty(client.get(path, headers=headers))
