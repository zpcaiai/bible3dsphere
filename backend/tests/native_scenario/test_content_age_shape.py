"""Candidate native HTTP/PG age-shape checks; synthetic activation is not approval."""
from contextlib import closing
from datetime import datetime

import pytest
from psycopg2.extras import Json

from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import prepared, context, save, image

DETAIL = "Published content age metadata requires correction"
INVALID = [
    pytest.param(None, id="null"),
    pytest.param("adult", id="scalar-string"),
    pytest.param({"adult": True}, id="object-key"),
    pytest.param(True, id="boolean"),
    pytest.param(42, id="integer"),
    pytest.param(["adult", False], id="mixed-boolean"),
    pytest.param(["adult", "unknown-synthetic-age"], id="unknown-string"),
    pytest.param(["adult", 42], id="mixed-integer"),
]




def assert_same_timestamp(actual, expected):
    assert isinstance(actual, str) and isinstance(expected, str)
    observed = datetime.fromisoformat(actual)
    persisted = datetime.fromisoformat(expected)
    assert observed.tzinfo is not None and observed.utcoffset() is not None
    assert persisted.tzinfo is not None and persisted.utcoffset() is not None
    assert observed == persisted

def set_ages(values, ages, *, state="active"):
    _, database, _, _, _, content_id = values
    assert state in {"active", "unpublished", "retired", "draft"}
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE sunday_school_ai_formation_content SET age_bands_json=%s,"
            "published_at=CASE WHEN %s THEN NULL ELSE published_at END,"
            "retired_at=CASE WHEN %s THEN NOW() ELSE retired_at END,"
            "review_status=CASE WHEN %s THEN 'draft' ELSE review_status END "
            "WHERE id=%s AND version='1.0.0'",
            (Json(ages), state in {"unpublished", "draft"}, state == "retired", state == "draft", content_id),
        )
        assert cur.rowcount == 1
        conn.commit()


@pytest.fixture
def viewer(prepared):
    client, _, _, headers, _, _ = prepared
    save(client, headers, context("adult"))
    return prepared


@pytest.mark.parametrize("ages", INVALID)
def test_invalid_age_metadata_is_rejected_without_projection(viewer, ages):
    client, database, email, headers, _, content_id = viewer
    set_ages(viewer, ages)
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    after = image(database, email)
    assert response.status_code == 409
    assert response.json() == {"detail": DETAIL}
    assert content_id not in response.text and "unknown-synthetic-age" not in response.text
    assert after == before


@pytest.mark.parametrize("ages,visible", [
    pytest.param([], False, id="empty"),
    pytest.param(["7_12"], False, id="excluded"),
    pytest.param(["adult"], True, id="exact"),
    pytest.param(["7_12", "adult"], True, id="multiple"),
    pytest.param(["adult", "adult"], True, id="duplicate"),
])
def test_valid_age_membership_preserves_the_content_envelope(viewer, ages, visible):
    client, database, email, headers, _, content_id = viewer
    set_ages(viewer, ages)
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    after = image(database, email)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"ok", "content", "contextRequired", "ageBand"}
    assert body["ok"] is True and body["contextRequired"] is False and body["ageBand"] == "adult"
    assert [r["id"] for r in body["content"]] == ([content_id] if visible else [])
    if visible:
        expected = next(r for r in before[2] if r["id"] == content_id)
        assert len(body["content"]) == 1
        actual = body["content"][0]
        assert set(actual) == {
            "id", "batch_id", "content_kind", "version", "content_sha256",
            "authority_level", "age_bands_json", "content_json", "published_at",
        }
        for key in actual:
            if key == "published_at":
                assert_same_timestamp(actual[key], expected[key])
            else:
                assert actual[key] == expected[key]
    assert after == before


@pytest.mark.parametrize("state", ["unpublished", "retired", "draft"])
def test_inactive_malformed_rows_do_not_enter_the_read_path(viewer, state):
    client, database, email, headers, _, _ = viewer
    set_ages(viewer, {"adult": True}, state=state)
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "content": [], "contextRequired": False, "ageBand": "adult"}
    assert image(database, email) == before


def test_other_batch_malformed_metadata_is_not_read(viewer):
    client, database, email, headers, _, _ = viewer
    set_ages(viewer, {"adult": True})
    before = image(database, email)
    response = client.get(BASE + "/content?batch_id=09", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "content": [], "contextRequired": False, "ageBand": "adult"}
    assert image(database, email) == before


def test_missing_context_stays_empty_before_content_read(prepared):
    client, database, email, headers, _, _ = prepared
    set_ages(prepared, {"adult": True})
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "content": [], "contextRequired": True}
    assert image(database, email) == before


def test_caller_age_override_is_still_denied(viewer):
    client, database, email, headers, _, _ = viewer
    set_ages(viewer, {"adult": True})
    before = image(database, email)
    response = client.get(BASE + "/content?age_band=7_12", headers=headers)
    assert response.status_code == 403
    assert response.json() == {"detail": "Requested age band does not match the saved learner context"}
    assert image(database, email) == before


def test_malformed_later_row_never_returns_a_partial_projection(viewer):
    client, database, email, headers, _, content_id = viewer
    extra = content_id + "-zz-invalid"
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
            "content_json,content_sha256,created_by,published_at) "
            "SELECT %s,batch_id,content_kind,version,authority_level,review_status,%s,"
            "content_json,content_sha256,created_by,published_at "
            "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1.0.0'",
            (extra, Json(["adult", False]), content_id),
        )
        assert cur.rowcount == 1
        conn.commit()
    try:
        before = image(database, email)
        response = client.get(BASE + "/content", headers=headers)
        assert response.status_code == 409
        assert response.json() == {"detail": DETAIL}
        assert content_id not in response.text and extra not in response.text
        assert image(database, email) == before
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s AND version='1.0.0'", (extra,))
            assert cur.rowcount == 1
            conn.commit()
