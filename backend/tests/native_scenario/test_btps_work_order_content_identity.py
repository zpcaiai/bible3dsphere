"""Check exact BTPS governance links and rollback on an owned PG17 public schema."""
from contextlib import closing
import uuid

from psycopg2.extras import Json
import pytest

from ai_formation.qualification_engine import FIVE_CORE_ROLES
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_qualification_and_blind_eval_api import _bound_runtime_pool, _configure_env, _sha
from test_work_order_sync_transaction_api import item, snapshot, sync


def _request():
    return dict(item("CASE-Mixed-" + uuid.uuid4().hex[:8]), roles=list(FIVE_CORE_ROLES))


def _content(database, entry, identity, version="2", digest=None, payload=None):
    with closing(database()) as db, db.cursor() as cur:
        cur.execute(
            "INSERT INTO public.sunday_school_ai_formation_content "
            "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
            "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) "
            "VALUES(%s,'10','cases',%s,%s,'PASTORAL_WISDOM','theology_review',%s,"
            "'[\"adult\"]'::jsonb,%s,'[{\"qualification_only\":true,\"publication_allowed\":false}]',"
            "'identity-fixture@example.invalid')",
            (identity, version, digest or entry["content_sha256"], Json(entry["roles"]),
             Json(entry["payload"] if payload is None else payload)),
        )
        db.commit()


@pytest.fixture
def runtime(qualification_index, actors, isolated_rate_limits, monkeypatch):
    _configure_env(monkeypatch, actors)
    with _bound_runtime_pool(qualification_index):
        yield qualification_index["operator_db"], lambda *rows: sync(qualification_index, actors, list(rows))


@pytest.mark.parametrize("style", ["exact", "historical", "pending", "previous-version"])
def test_sync_uses_only_current_stored_identity_and_replays_all_roles(runtime, style):
    database, post = runtime
    entry = _request()
    exact = "btps-kae.cases." + entry["asset_id"]
    expected = exact if style == "exact" else exact.lower()
    if style in {"exact", "historical"}:
        _content(database, entry, expected)
    elif style == "previous-version":
        _content(database, entry, exact, version="1", digest="a" * 64)
    for _ in range(2):
        result = post(entry)
        assert result.status_code == 200
        assert result.json()["processedSlots"] == len(FIVE_CORE_ROLES)
        assert result.json()["summary"]["humanApprovedSlots"] == 0
        with closing(database()) as db, db.cursor() as cur:
            cur.execute(
                "SELECT w.required_role,w.content_id,c.id,w.assignment_status,w.human_review_id "
                "FROM public.sunday_school_ai_formation_review_work_orders w "
                "LEFT JOIN public.sunday_school_ai_formation_content c ON c.id=w.content_id "
                "AND c.version=w.content_version AND c.content_sha256=w.content_sha256 "
                "WHERE w.asset_kind='cases' AND w.asset_id=%s AND w.content_version='2' "
                "AND w.content_sha256=%s ORDER BY w.required_role",
                (entry["asset_id"], entry["content_sha256"]),
            )
            match = expected if style in {"exact", "historical"} else None
            assert cur.fetchall() == [
                (role, expected, match, "PENDING_UNASSIGNED", None) for role in sorted(FIVE_CORE_ROLES)
            ]
    snapshot(database)


@pytest.mark.parametrize("fault", [
    "two-stored", "other-case", "stored-sha", "stored-json", "same-key-two-digests",
    "ambiguous-request", "padded-id", "preexisting-slot", "locked-content",
])
def test_conflicting_binding_never_commits_a_partial_sync(runtime, fault):
    database, post = runtime
    entry = _request()
    exact = "btps-kae.cases." + entry["asset_id"]
    batch = [_request(), entry]
    if fault == "two-stored":
        _content(database, entry, exact)
        _content(database, entry, exact.lower())
    elif fault == "other-case":
        _content(database, entry, exact.replace("Mixed", "MIXED"))
    elif fault == "stored-sha":
        _content(database, entry, exact, digest="b" * 64)
    elif fault == "stored-json":
        _content(database, entry, exact, payload=dict(entry["payload"], title="unbound"))
    elif fault == "same-key-two-digests":
        changed = dict(entry["payload"], title="alternate")
        batch.append(dict(entry, payload=changed, content_sha256=_sha(changed), roles=[FIVE_CORE_ROLES[1]]))
        entry["roles"] = [FIVE_CORE_ROLES[0]]
    elif fault == "ambiguous-request":
        batch.append(dict(entry, asset_id=entry["asset_id"].lower()))
    elif fault == "padded-id":
        entry["asset_id"] += " "
    elif fault == "preexisting-slot":
        assert post(entry).status_code == 200
        _content(database, entry, exact)
    else:
        assert fault == "locked-content"
        _content(database, entry, exact)
    with closing(database()) as holder, holder.cursor() as cur:
        if fault == "locked-content":
            cur.execute("SELECT id FROM public.sunday_school_ai_formation_content "
                        "WHERE id=%s AND version='2' FOR UPDATE", (exact,))
            assert cur.fetchone() == (exact,)
        before = snapshot(database)
        response = post(*batch)
        assert response.status_code == 409
        assert snapshot(database) == before
    if fault == "locked-content":
        assert post(*batch).status_code == 200
