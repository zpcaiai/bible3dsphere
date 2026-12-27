"""Real publisher and learner requests on a non-owner PG17 public-schema host."""
from __future__ import annotations

import ast
from contextlib import closing, contextmanager
from pathlib import Path
import uuid

from psycopg2 import sql
import pytest

from ai_formation.content_audit import required_reviews
from public_qualification_support import (
    isolated_rate_limits, qual_api_service, qualification_index, scenario_service, service,
)
from routers import ai_formation as formation
from test_btps_case_runtime_adapter import (
    BASE, UNAVAILABLE, _configure_env, _inserted_case_row, _synthetic_approved_case, actors,
)
from test_btps_policy_ledger import UP, _rotate
from test_btps_review_epoch_http import (
    REVISION, ROLE, START, _assert_visibility, _image, _publish, _review,
)
from test_qualification_and_blind_eval_api import _bound_runtime_pool


ROOT = Path(__file__).resolve().parents[2]


def _host_options():
    calls = [
        node for node in ast.walk(ast.parse((ROOT / "main.py").read_bytes()))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id == "init_ai_formation_router"
    ]
    assert len(calls) == 1
    return {kw.arg: ast.literal_eval(kw.value) for kw in calls[0].keywords
            if kw.arg == "require_shared_policy"}


def test_canonical_host_demands_shared_policy():
    assert _host_options() == {"require_shared_policy": True}


@pytest.fixture(scope="module")
def case_runtime_service(qualification_index):
    host = qualification_index
    with closing(host["runtime_db"]()) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database(),current_user,rolsuper,rolbypassrls "
                    "FROM pg_roles WHERE rolname=current_user")
        db, login, privileged, bypass = cur.fetchone()
        assert db.startswith("btps_public_") and login.startswith("btps_qual_rt_")
        assert not privileged and not bypass
    with closing(host["operator_db"]()) as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database(),current_schema()")
        assert cur.fetchone() == (db, "public")
        cur.execute((ROOT / "migrations/0254_btps_r1_reviewer_epoch.sql").read_text())
        cur.execute(UP.read_text())
        for grant in (
            "GRANT SELECT, INSERT, UPDATE ON sunday_school_ai_formation_records TO {}",
            "GRANT USAGE ON SCHEMA btps_authority TO {}",
            "GRANT EXECUTE ON FUNCTION btps_authority.current_revisions() TO {}",
            "GRANT SELECT (reviewer_role,revision,previous_revision,enabled) "
            "ON btps_authority.reviewer_history TO {}",
        ):
            cur.execute(sql.SQL(grant).format(sql.Identifier(login)))
        conn.commit()
    with closing(host["runtime_db"]()) as conn, conn.cursor() as cur:
        cur.execute("SELECT has_table_privilege('btps_authority.reviewer_history',"
                    "'INSERT,UPDATE,DELETE,TRUNCATE'), has_schema_privilege('btps_authority','CREATE')")
        assert cur.fetchone() == (False, False)
    return host["client"], host["operator_db"], host["namespace"], ROOT


def _activate(database, monkeypatch, role):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT h.revision FROM btps_authority.reviewer_history h "
                    "WHERE h.reviewer_role=%s AND NOT EXISTS (SELECT FROM btps_authority.reviewer_history n "
                    "WHERE n.previous_revision=h.revision)", (role,))
        rows = cur.fetchall()
        assert len(rows) <= 1
        revision = _rotate(cur, rows[0][0] if rows else None, role=role)
        conn.commit()
    monkeypatch.setenv(formation._REVIEW_AUTHORITY_ENV[role] + "_REVISION", revision)
    return revision


@pytest.fixture
def approved(actors, qualification_index, isolated_rate_limits, monkeypatch):
    host = qualification_index
    client, database = host["client"], host["operator_db"]
    team, (email, publisher), learners = actors
    _configure_env(monkeypatch, team, email)
    revisions = {role: _activate(database, monkeypatch, role) for role in team}
    case = "SYN-SHARED-" + uuid.uuid4().hex[:10].upper()
    cid = "curriculum.batch10.case." + case.lower()
    path = f"{BASE}/content/{cid}/versions/1"
    ns = host["namespace"]
    with _bound_runtime_pool(host), _inserted_case_row(
        database, content_id=cid, version="1", payload=_synthetic_approved_case(case),
    ) as (_, _, digest):
        formation.init_ai_formation_router(
            get_db=host["runtime_db"], release_db=lambda conn: conn.close(),
            get_session_user=ns["_get_session_user"], is_admin=ns["_is_admin"], **_host_options(),
        )
        for role in required_reviews("10"):
            vote = _review(client, path, team, digest, role)
            assert vote.status_code == 201, vote.text
        published = _publish(client, path, publisher, digest)
        assert published.status_code == 200, published.text
        headers = learners["adult_learner"][1]
        _assert_visibility(client, headers, cid, case.lower(), True)
        yield client, database, cid, path, digest, revisions[ROLE], team, publisher, headers, case.lower()


def _conflict(response):
    assert response.status_code == 409, response.text
    assert response.headers["cache-control"] == "no-store"
    assert "btps_authority" not in response.text


def test_old_worker_loses_all_governed_reads_until_new_votes_and_explicit_publication(approved, monkeypatch):
    client, database, cid, path, digest, revision, team, publisher, headers, scenario = approved
    start = {"scenario_id": scenario, "idempotency_key": "policy-" + uuid.uuid4().hex}
    opened = client.post(START, headers=headers, json=start)
    assert opened.status_code == 201, opened.text
    choice = f"{START}/{opened.json()['session']['id']}/choices"
    before = _image(database, cid)
    with closing(database()) as conn, conn.cursor() as cur:
        revoked = _rotate(cur, revision, enabled=False)
        conn.commit()
        for parent in (revoked, None):
            _assert_visibility(client, headers, cid, scenario, False)
            detail = client.get(path, headers=publisher)
            assert detail.status_code == 200, detail.text
            assert detail.json()["reviewSummary"]["pendingRoles"] == [ROLE]
            assert revision not in detail.text
            _conflict(_publish(client, path, publisher, digest))
            assert client.post(START, headers=headers, json=start).status_code == 404
            response = client.post(choice, headers=headers, json={"choice": "observe", "expected_revision": 1})
            _conflict(response)
            assert response.json()["detail"] == UNAVAILABLE
            assert _image(database, cid) == before
            if parent:
                fresh = _rotate(cur, parent)
                conn.commit()
    monkeypatch.setenv(REVISION, fresh)
    _assert_visibility(client, headers, cid, scenario, False)
    renewed = _review(client, path, team, digest)
    assert renewed.status_code == 201 and renewed.json()["publishable"] is True, renewed.text
    pending = _image(database, cid)
    assert pending[0] is None and pending[1] and pending[2:4] == [before[2] + 1, 1]
    assert pending[4][:-1] == before[4] and pending[4][-1][2] == fresh
    _assert_visibility(client, headers, cid, scenario, False)
    assert _publish(client, path, publisher, digest).status_code == 200
    _assert_visibility(client, headers, cid, scenario, True)
    monkeypatch.setenv(REVISION, revision)
    _assert_visibility(client, headers, cid, scenario, False)


@pytest.mark.parametrize("decision", ["approve", "reject", "request_changes"])
def test_stale_worker_cannot_write_any_vote(approved, decision):
    client, database, cid, path, digest, revision, team, *_ = approved
    before = _image(database, cid)
    with closing(database()) as conn, conn.cursor() as cur:
        _rotate(cur, revision)
        conn.commit()
    _conflict(_review(client, path, team, digest, decision=decision))
    assert _image(database, cid) == before


def test_rotation_in_progress_is_never_an_authorization(approved):
    client, database, cid, path, digest, revision, team, publisher, headers, scenario = approved
    before = _image(database, cid)
    with closing(database()) as conn, conn.cursor() as cur:
        _rotate(cur, revision, enabled=False)
        _conflict(client.get(path, headers=publisher))
        _conflict(client.get(f"{BASE}/content?batch_id=10", headers=headers))
        _conflict(_publish(client, path, publisher, digest))
        _conflict(_review(client, path, team, digest, decision="reject"))
        conn.rollback()
    assert _image(database, cid) == before
    _assert_visibility(client, headers, cid, scenario, True)


@contextmanager
def _catalog_change(database, apply, restore):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(apply)
        conn.commit()
        try:
            yield
        finally:
            cur.execute(restore)
            conn.commit()


@pytest.mark.parametrize("statement", [
    "ALTER SCHEMA {} RENAME TO {}",
    "ALTER TABLE sunday_school_ai_formation_content_reviews {} TRIGGER btps_r1_shared_revision",
    "ALTER TABLE btps_authority.reviewer_history {} TRIGGER record_policy_rotation",
    "ALTER TABLE btps_authority.reviewer_history {} TRIGGER preserve_policy_history",
    "ALTER FUNCTION btps_authority.current_revisions() SECURITY {}",
    "{} EXECUTE ON FUNCTION btps_authority.current_revisions() {} {}",
])
def test_mandatory_registry_absence_or_drift_returns_private_conflict(approved, qualification_index, statement):
    client, database, cid, path, digest, _, team, publisher, headers, scenario = approved
    if statement.startswith("ALTER SCHEMA"):
        operations = [statement.format("btps_authority", "suspended"), statement.format("suspended", "btps_authority")]
    elif statement.startswith("ALTER FUNCTION"):
        operations = [statement.format(s) for s in ("DEFINER", "INVOKER")]
    elif statement.startswith("ALTER TABLE"):
        operations = [statement.format(s) for s in ("DISABLE", "ENABLE")]
    else:
        with closing(qualification_index["runtime_db"]()) as conn:
            login = sql.Identifier(conn.info.user)
        operations = [sql.SQL(statement).format(sql.SQL(verb), sql.SQL(link), login)
                      for verb, link in (("REVOKE", "FROM"), ("GRANT", "TO"))]
    before = _image(database, cid)
    with _catalog_change(database, *operations):
        _conflict(client.get(path, headers=publisher))
        _conflict(client.get(f"{BASE}/content?batch_id=10", headers=headers))
        _conflict(_publish(client, path, publisher, digest))
        _conflict(_review(client, path, team, digest, decision="reject"))
    assert _image(database, cid) == before
    _assert_visibility(client, headers, cid, scenario, True)
