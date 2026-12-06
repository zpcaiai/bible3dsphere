"""Actual HTTP/private-PG digest checks; synthetic activation is not review."""
from contextlib import closing
import hashlib
import json

import pytest
from psycopg2.extras import Json

from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import prepared, context, save, image
from test_content_age_shape import assert_same_timestamp

DETAIL = "Published content payload integrity requires correction"


def digest(payload):
    return hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def change(values, mode):
    _, database, _, _, _, content_id = values
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT content_json,content_sha256 FROM sunday_school_ai_formation_content "
                    "WHERE id=%s AND version='1.0.0'", (content_id,))
        payload, stored = cur.fetchone()
        if mode == "zero-digest":
            stored = "0" * 64
        elif mode == "other-digest":
            stored = "f" * 64
        elif mode == "missing-digest":
            stored = None
        elif mode == "payload-edit":
            payload["synthetic_marker"] = "private drift must not project"
        elif mode == "nested-edit":
            payload["scenarios"][0]["title"] = "private changed synthetic title"
        elif mode == "json-null":
            payload = None
        else:
            raise ValueError("Unknown fixed integrity fixture mode")
        cur.execute("UPDATE sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s "
                    "WHERE id=%s AND version='1.0.0'", (Json(payload), stored, content_id))
        assert cur.rowcount == 1
        conn.commit()


@pytest.fixture
def viewer(prepared):
    save(prepared[0], prepared[3], context("adult"))
    return prepared


@pytest.mark.parametrize("mode", ["zero-digest", "other-digest", "missing-digest",
                                  "payload-edit", "nested-edit", "json-null"])
def test_selected_payload_or_digest_drift_is_rejected_without_writes(viewer, mode):
    client, database, email, headers, _, content_id = viewer
    change(viewer, mode)
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    after = image(database, email)
    assert response.status_code == 409
    assert response.json() == {"detail": DETAIL}
    assert content_id not in response.text and "private" not in response.text
    assert after == before


@pytest.mark.parametrize("payload", [
    pytest.param({"message": "属灵练习—synthetic", "value": 7}, id="unicode"),
    pytest.param({"z": 1, "a": 2}, id="key-order"),
    pytest.param({"nested": {"z": [True, None, 3], "a": "synthetic"}}, id="nested"),
    pytest.param({"scenarios": [], "explicit_empty": {}}, id="empty-containers"),
])
def test_matching_canonical_digest_preserves_the_exact_content_envelope(viewer, payload):
    client, database, email, headers, _, content_id = viewer
    expected_digest = digest(payload)
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("UPDATE sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s "
                    "WHERE id=%s AND version='1.0.0'", (Json(payload), expected_digest, content_id))
        assert cur.rowcount == 1
        conn.commit()
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    after = image(database, email)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"ok", "content", "contextRequired", "ageBand"}
    assert body["ok"] is True and body["contextRequired"] is False and body["ageBand"] == "adult"
    assert len(body["content"]) == 1
    actual = body["content"][0]
    expected = next(row for row in before[2] if row["id"] == content_id)
    assert set(actual) == {"id", "batch_id", "content_kind", "version", "content_sha256",
                           "authority_level", "age_bands_json", "content_json", "published_at"}
    for key in actual:
        if key == "published_at":
            assert_same_timestamp(actual[key], expected[key])
        else:
            assert actual[key] == expected[key]
    assert actual["content_json"] == payload and actual["content_sha256"] == expected_digest
    assert after == before


@pytest.mark.parametrize("state", ["unpublished", "retired", "draft"])
def test_inactive_integrity_drift_does_not_enter_the_read_path(viewer, state):
    client, database, email, headers, _, content_id = viewer
    change(viewer, "zero-digest")
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("UPDATE sunday_school_ai_formation_content SET "
                    "published_at=CASE WHEN %s THEN NULL ELSE published_at END,"
                    "retired_at=CASE WHEN %s THEN NOW() ELSE retired_at END,"
                    "review_status=CASE WHEN %s THEN 'draft' ELSE review_status END WHERE id=%s",
                    (state in {"unpublished", "draft"}, state == "retired", state == "draft", content_id))
        assert cur.rowcount == 1
        conn.commit()
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    after = image(database, email)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "content": [], "contextRequired": False, "ageBand": "adult"}
    assert after == before


def test_other_batch_integrity_drift_is_not_read(viewer):
    client, database, email, headers, _, _ = viewer
    change(viewer, "zero-digest")
    before = image(database, email)
    response = client.get(BASE + "/content?batch_id=09", headers=headers)
    after = image(database, email)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "content": [], "contextRequired": False, "ageBand": "adult"}
    assert after == before


def test_excluded_age_cannot_hide_selected_integrity_drift(viewer):
    client, database, email, headers, _, content_id = viewer
    change(viewer, "zero-digest")
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("UPDATE sunday_school_ai_formation_content SET age_bands_json=%s WHERE id=%s",
                    (Json(["7_12"]), content_id))
        assert cur.rowcount == 1
        conn.commit()
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    after = image(database, email)
    assert response.status_code == 409
    assert response.json() == {"detail": DETAIL}
    assert after == before


def test_later_integrity_drift_never_returns_a_partial_projection(viewer):
    client, database, email, headers, _, content_id = viewer
    extra = content_id + "-zz-invalid"
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("INSERT INTO sunday_school_ai_formation_content "
                    "(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
                    "content_json,content_sha256,created_by,published_at) "
                    "SELECT %s,batch_id,content_kind,version,authority_level,review_status,age_bands_json,"
                    "content_json,%s,created_by,published_at FROM sunday_school_ai_formation_content "
                    "WHERE id=%s AND version='1.0.0'", (extra, "0" * 64, content_id))
        assert cur.rowcount == 1
        conn.commit()
    try:
        before = image(database, email)
        response = client.get(BASE + "/content", headers=headers)
        after = image(database, email)
        assert response.status_code == 409
        assert response.json() == {"detail": DETAIL}
        assert content_id not in response.text and extra not in response.text
        assert after == before
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (extra,))
            assert cur.rowcount == 1
            conn.commit()


def test_missing_context_stays_empty_before_integrity_read(prepared):
    client, database, email, headers, _, _ = prepared
    change(prepared, "zero-digest")
    before = image(database, email)
    response = client.get(BASE + "/content", headers=headers)
    after = image(database, email)
    assert response.status_code == 200
    assert response.json() == {"ok": True, "content": [], "contextRequired": True}
    assert after == before


def test_caller_age_override_is_denied_before_integrity_read(viewer):
    client, database, email, headers, _, _ = viewer
    change(viewer, "zero-digest")
    before = image(database, email)
    response = client.get(BASE + "/content?age_band=7_12", headers=headers)
    after = image(database, email)
    assert response.status_code == 403
    assert response.json() == {"detail": "Requested age band does not match the saved learner context"}
    assert after == before
