"""Real HTTP/private-PG17.5 GOV-03 least-privilege runtime role & GOV-05 concurrency checks.

Exercises overlapping multi-connection lock contention (review/review, review/publish,
negative-review/publish, retire/retire, authority-revocation/publish) on live Uvicorn
loopback HTTP + PostgreSQL 17.5, plus non-superuser NOBYPASSRLS runtime pool role
enforcement (SQLSTATE 42501 negative probes, RLS isolation, and full controlled API workflows).
"""
from __future__ import annotations

import ast
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import threading
import time
import uuid

import httpx
import psycopg2
from psycopg2 import sql
from psycopg2.errors import InsufficientPrivilege, LockNotAvailable
from psycopg2.extras import Json
import pytest

from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS, required_reviews
from backend.routers import main_extracted_auth_email as auth
import routers.ai_formation as formation
from routers.ai_formation import _REVIEW_AUTHORITY_ENV
from test_choice_boundary import BASE, isolated_rate_limits, register, scenario_service, service
from test_context_projection import context as build_context


def _digest(payload: object) -> str:
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _apply_review_order_sql(cur, sql_path: Path) -> None:
    cur.execute("SELECT current_schema()")
    schema = cur.fetchone()[0]
    raw_sql = sql_path.read_text(encoding="utf-8")
    if schema != "public":
        raw_sql = raw_sql.replace("public.", f"{schema}.").replace("'public'::regnamespace", f"'{schema}'::regnamespace")
    cur.execute(raw_sql)


@pytest.fixture(scope="module")
def gov03_gov05_service(service, scenario_service):
    client, database, namespace = service
    os.environ["SUNDAY_SCHOOL_AI_FORMATION_ENABLED"] = "true"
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
    up_path = sorted((root / "migrations").glob("*_btps_r1_review_order.sql"))[0]

    role_name = f"btps_app_runtime_{secrets.token_hex(4)}"
    role_pw = secrets.token_hex(24)
    with closing(database()) as conn:
        info = conn.info
        pg_host = info.host
        pg_dbname = info.dbname
        with conn.cursor() as cur:
            cur.execute("SELECT current_schema(), current_user")
            schema, owner_user = cur.fetchone()
            cur.execute((root / "migrations/0241_ai_formation_five_role_content_review.sql").read_text())
            _apply_review_order_sql(cur, up_path)
            cur.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD %s NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(role_name)),
                (role_pw,),
            )
            cur.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(pg_dbname), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            # Controlled least-privilege table grants:
            # - records: SELECT, INSERT, UPDATE only (soft-delete via UPDATE; NO DELETE/TRUNCATE/DDL)
            # - audit: SELECT, INSERT only + sequence USAGE,SELECT (append-only; NO UPDATE/DELETE/TRUNCATE)
            # - content: SELECT + column-minimal UPDATE(review_status,published_at,retired_at,updated_at,review_event_seq_counter)
            # - reviews, release_evidence, release_decisions: SELECT, INSERT only (append-only; NO UPDATE/DELETE/TRUNCATE)
            # - auth tables: SELECT + column-minimal UPDATE(id/email) solely for FOR SHARE NOWAIT locking
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE ON {}.sunday_school_ai_formation_records TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT ON {}.sunday_school_ai_formation_audit TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL(
                    "GRANT USAGE, SELECT ON SEQUENCE {}.sunday_school_ai_formation_audit_id_seq TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(role_name))
            )
            cur.execute(
                sql.SQL(
                    "GRANT SELECT, UPDATE (review_status, published_at, retired_at, updated_at, review_event_seq_counter) "
                    "ON {}.sunday_school_ai_formation_content TO {}"
                ).format(sql.Identifier(schema), sql.Identifier(role_name))
            )
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT ON {}.sunday_school_ai_formation_content_reviews TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT ON {}.sunday_school_ai_formation_release_evidence TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, INSERT ON {}.sunday_school_ai_formation_release_decisions TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, UPDATE (id) ON {}.users TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, UPDATE (id) ON {}.account_deletion_requests TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT, UPDATE (email) ON {}.user_roles TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
            cur.execute(
                sql.SQL("GRANT SELECT ON {}.user_tokens TO {}").format(
                    sql.Identifier(schema), sql.Identifier(role_name)
                )
            )
        conn.commit()

    def runtime_database():
        rconn = psycopg2.connect(
            host=pg_host,
            dbname=pg_dbname,
            user=role_name,
            password=role_pw,
            connect_timeout=5,
        )
        with rconn.cursor() as rcur:
            rcur.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            rcur.execute("SET statement_timeout = '10s'")
        rconn.commit()
        return rconn

    try:
        yield {
            "client": client,
            "base_url": str(client.base_url),
            "operator_db": database,
            "runtime_db": runtime_database,
            "namespace": namespace,
            "schema": schema,
            "owner_user": owner_user,
            "runtime_role": role_name,
        }
    finally:
        formation.init_ai_formation_router(
            get_db=database,
            release_db=lambda conn: conn.close(),
            get_session_user=namespace["_get_session_user"],
            is_admin=namespace["_is_admin"],
        )


@pytest.fixture(scope="module")
def actors(gov03_gov05_service):
    client = gov03_gov05_service["client"]
    operator_db = gov03_gov05_service["operator_db"]
    roles = required_reviews("10")
    team: dict[str, tuple[str, dict[str, str]]] = {}
    for role in roles:
        auth.limiter._storage.reset()
        resp, acc = register(client, "bearer")
        assert resp.status_code == 200
        team[role] = (acc["email"], {"Authorization": "Bearer " + resp.json()["token"]})
    auth.limiter._storage.reset()
    pub_resp, pub_acc = register(client, "bearer")
    assert pub_resp.status_code == 200
    publisher = (pub_acc["email"], {"Authorization": "Bearer " + pub_resp.json()["token"]})

    learners: dict[str, tuple[str, dict[str, str]]] = {}
    for key in ("learner_a", "learner_b"):
        auth.limiter._storage.reset()
        lresp, lacc = register(client, "bearer")
        assert lresp.status_code == 200
        learners[key] = (lacc["email"], {"Authorization": "Bearer " + lresp.json()["token"]})

    with closing(operator_db()) as conn, conn.cursor() as cur:
        for email, _ in [*team.values(), publisher]:
            cur.execute("UPDATE users SET is_admin=TRUE,is_banned=FALSE WHERE email=%s", (email,))
        conn.commit()
    client.cookies.clear()
    return team, publisher, learners


def _configure_env(monkeypatch, team: dict[str, tuple[str, dict[str, str]]], publisher_email: str) -> None:
    monkeypatch.setenv("SUNDAY_SCHOOL_AI_FORMATION_ENABLED", "true")
    for role, (email, _) in team.items():
        monkeypatch.setenv(_REVIEW_AUTHORITY_ENV[role], email)
    monkeypatch.setenv("AI_FORMATION_PUBLISHERS", publisher_email)


def _emit_postimage(operator_db, label: str, extra: dict) -> None:
    with closing(operator_db()) as conn, conn.cursor() as cur:
        cur.execute("SELECT pg_backend_pid()")
        pid = cur.fetchone()[0]
    payload = {"label": label, "observer_pid": pid, **extra, "sha256": _digest(extra)}
    print("GOV03_GOV05_POSTIMAGE " + json.dumps(payload, sort_keys=True), flush=True)


@contextmanager
def _seeded_content(
    operator_db,
    *,
    batch_id: str = "01",
    content_kind: str = "gov05-fixture",
    payload: dict | None = None,
    review_status: str = "theology_review",
    published: bool = False,
):
    cid = f"gov05.synthetic.{uuid.uuid4().hex[:10]}"
    body = payload or {"title": f"GOV05-{cid}", "summary": "Multi-connection concurrency fixture"}
    digest = _digest(body)
    prov = [{"kind": "synthetic_test", "qualification_only": False, "publication_allowed": True}]
    with closing(operator_db()) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sunday_school_ai_formation_content"
            "(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,"
            "required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by,published_at) "
            "VALUES(%s,%s,%s,'1.0.0',%s,'PRODUCT_DEFAULT',%s,%s,'[\"adult\"]'::jsonb,%s,%s,'author@example.invalid',"
            "CASE WHEN %s THEN NOW() ELSE NULL END)",
            (
                cid,
                batch_id,
                content_kind,
                digest,
                review_status,
                Json(required_reviews(batch_id)),
                Json(body),
                Json(prov),
                published,
            ),
        )
        conn.commit()
    try:
        yield cid, f"{BASE}/content/{cid}/versions/1.0.0", digest
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s", (f"{cid}@1.0.0",))
            cur.execute("DELETE FROM sunday_school_ai_formation_content_reviews WHERE content_id=%s", (cid,))
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s", (cid,))
            conn.commit()


@contextmanager
def _bound_runtime_pool(env_bundle):
    operator_db = env_bundle["operator_db"]
    runtime_db = env_bundle["runtime_db"]
    ns = env_bundle["namespace"]
    formation.init_ai_formation_router(
        get_db=runtime_db,
        release_db=lambda conn: conn.close(),
        get_session_user=ns["_get_session_user"],
        is_admin=ns["_is_admin"],
    )
    try:
        yield
    finally:
        formation.init_ai_formation_router(
            get_db=operator_db,
            release_db=lambda conn: conn.close(),
            get_session_user=ns["_get_session_user"],
            is_admin=ns["_is_admin"],
        )


def test_overlapping_review_row_lock_nowait_rejects_second_reviewer_and_recovers(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    client = gov03_gov05_service["client"]
    operator_db = gov03_gov05_service["operator_db"]
    team, (pub_email, _), _ = actors
    _configure_env(monkeypatch, team, pub_email)
    _, pastoral_headers = team["pastoral_reviewer"]

    with _seeded_content(operator_db) as (cid, path, digest):
        lock_conn = operator_db()
        lock_conn.autocommit = False
        try:
            with lock_conn.cursor() as lcur:
                lcur.execute("SELECT pg_backend_pid()")
                holder_pid = lcur.fetchone()[0]
                lcur.execute(
                    "SELECT id FROM sunday_school_ai_formation_content WHERE id=%s AND version='1.0.0' FOR UPDATE NOWAIT",
                    (cid,),
                )
                assert lcur.fetchone()[0] == cid
                lcur.execute(
                    "SELECT COUNT(*) FROM pg_locks WHERE pid=%s AND locktype='tuple' OR (pid=%s AND mode='RowShareLock')",
                    (holder_pid, holder_pid),
                )
                assert lcur.fetchone()[0] >= 1

                contender = client.post(
                    f"{path}/reviews",
                    headers=pastoral_headers,
                    json={
                        "reviewer_role": "pastoral_reviewer",
                        "decision": "approve",
                        "content_sha256": digest,
                        "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["pastoral_reviewer"],
                        "note": "blocked-by-nowait",
                    },
                )
                assert contender.status_code == 409, contender.text
                assert contender.json()["detail"] == "Content or reviewer authority is being changed"
            lock_conn.rollback()
        finally:
            lock_conn.close()

        recovered = client.post(
            f"{path}/reviews",
            headers=pastoral_headers,
            json={
                "reviewer_role": "pastoral_reviewer",
                "decision": "approve",
                "content_sha256": digest,
                "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["pastoral_reviewer"],
                "note": "after-lock-release",
            },
        )
        assert recovered.status_code == 201, recovered.text
        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_backend_pid()")
            verifier_pid = cur.fetchone()[0]
            assert verifier_pid != holder_pid
            cur.execute("SELECT event_seq FROM sunday_school_ai_formation_content_reviews WHERE content_id=%s", (cid,))
            seqs = [r[0] for r in cur.fetchall()]
            assert seqs == [1]
        _emit_postimage(operator_db, "review_nowait_overlap", {"holder_pid": holder_pid, "verifier_pid": verifier_pid, "seqs": seqs})


def test_barrier_concurrent_dual_http_reviews_preserve_monotonic_event_seq_and_audit(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    base_url = gov03_gov05_service["base_url"]
    operator_db = gov03_gov05_service["operator_db"]
    team, (pub_email, _), _ = actors
    _configure_env(monkeypatch, team, pub_email)

    with _seeded_content(operator_db) as (cid, path, digest):
        barrier = threading.Barrier(2)
        outcomes: dict[str, int] = {}

        def _worker(role: str) -> None:
            _, headers = team[role]
            with httpx.Client(base_url=base_url, timeout=5.0) as hc:
                barrier.wait(timeout=5.0)
                resp = hc.post(
                    f"{path}/reviews",
                    headers=headers,
                    json={
                        "reviewer_role": role,
                        "decision": "approve",
                        "content_sha256": digest,
                        "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                        "note": f"concurrent-{role}",
                    },
                )
                outcomes[role] = resp.status_code
                if resp.status_code == 409:
                    retry = hc.post(
                        f"{path}/reviews",
                        headers=headers,
                        json={
                            "reviewer_role": role,
                            "decision": "approve",
                            "content_sha256": digest,
                            "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                            "note": f"retry-{role}",
                        },
                    )
                    assert retry.status_code == 201, retry.text

        t1 = threading.Thread(target=_worker, args=("theology_reviewer",), daemon=True)
        t2 = threading.Thread(target=_worker, args=("pastoral_reviewer",), daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert not t1.is_alive() and not t2.is_alive()
        assert set(outcomes.values()).issubset({201, 409})
        assert 201 in outcomes.values()

        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT reviewer_role,event_seq FROM sunday_school_ai_formation_content_reviews "
                "WHERE content_id=%s ORDER BY event_seq",
                (cid,),
            )
            rows = cur.fetchall()
            assert [r[1] for r in rows] == [1, 2]
            assert {r[0] for r in rows} == {"theology_reviewer", "pastoral_reviewer"}
            cur.execute(
                "SELECT COUNT(*) FROM sunday_school_ai_formation_audit WHERE resource_id=%s AND action='content.reviewed'",
                (f"{cid}@1.0.0",),
            )
            assert cur.fetchone()[0] == 2
        _emit_postimage(operator_db, "dual_http_reviews", {"initial_outcomes": outcomes, "event_seqs": [1, 2]})


def test_overlapping_negative_review_and_publish_never_leaves_rejected_content_published(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    client = gov03_gov05_service["client"]
    base_url = gov03_gov05_service["base_url"]
    operator_db = gov03_gov05_service["operator_db"]
    team, (pub_email, pub_headers), _ = actors
    _configure_env(monkeypatch, team, pub_email)
    roles = required_reviews("01")

    with _seeded_content(operator_db) as (cid, path, digest):
        for role in roles:
            _, rheaders = team[role]
            r = client.post(
                f"{path}/reviews",
                headers=rheaders,
                json={
                    "reviewer_role": role,
                    "decision": "approve",
                    "content_sha256": digest,
                    "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                },
            )
            assert r.status_code == 201

        # Part A: deterministic in-flight lock overlap between negative review tx and HTTP publish
        lock_conn = operator_db()
        lock_conn.autocommit = False
        try:
            with lock_conn.cursor() as lcur:
                lcur.execute("SELECT pg_backend_pid()")
                lock_pid = lcur.fetchone()[0]
                lcur.execute(
                    "SELECT id FROM sunday_school_ai_formation_content WHERE id=%s AND version='1.0.0' FOR UPDATE NOWAIT",
                    (cid,),
                )
                pub_conflict = client.post(
                    f"{path}/publish",
                    headers=pub_headers,
                    json={"content_sha256": digest, "reason_code": "CONTENDED_PUBLISH"},
                )
                assert pub_conflict.status_code == 409
                assert pub_conflict.json()["detail"] == "Publication or authority is being changed"
            lock_conn.rollback()
        finally:
            lock_conn.close()

        # Part B: barrier-synchronized concurrent HTTP negative review vs HTTP publish
        barrier = threading.Barrier(2)
        codes: dict[str, int] = {}

        def _neg_review() -> None:
            _, theol_headers = team["theology_reviewer"]
            with httpx.Client(base_url=base_url, timeout=5.0) as hc:
                barrier.wait(timeout=5.0)
                resp = hc.post(
                    f"{path}/reviews",
                    headers=theol_headers,
                    json={
                        "reviewer_role": "theology_reviewer",
                        "decision": "reject",
                        "content_sha256": digest,
                        "reason_codes": ["CONCURRENT_SAFETY_HOLD"],
                        "note": "concurrent-reject",
                    },
                )
                codes["neg_review"] = resp.status_code
                if resp.status_code == 409:
                    retry = hc.post(
                        f"{path}/reviews",
                        headers=theol_headers,
                        json={
                            "reviewer_role": "theology_reviewer",
                            "decision": "reject",
                            "content_sha256": digest,
                            "reason_codes": ["CONCURRENT_SAFETY_HOLD"],
                            "note": "retry-reject",
                        },
                    )
                    assert retry.status_code == 201

        def _publish() -> None:
            with httpx.Client(base_url=base_url, timeout=5.0) as hc:
                barrier.wait(timeout=5.0)
                resp = hc.post(
                    f"{path}/publish",
                    headers=pub_headers,
                    json={"content_sha256": digest, "reason_code": "CONCURRENT_PUBLISH"},
                )
                codes["publish"] = resp.status_code

        t_neg = threading.Thread(target=_neg_review, daemon=True)
        t_pub = threading.Thread(target=_publish, daemon=True)
        t_neg.start()
        t_pub.start()
        t_neg.join(timeout=10)
        t_pub.join(timeout=10)
        assert not t_neg.is_alive() and not t_pub.is_alive()

        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT review_status,published_at,retired_at FROM sunday_school_ai_formation_content WHERE id=%s",
                (cid,),
            )
            status, published_at, retired_at = cur.fetchone()
            assert status == "pastoral_review"
            assert published_at is None
            if codes["publish"] == 200:
                assert retired_at is not None
        _emit_postimage(operator_db, "neg_review_vs_publish", {"lock_pid": lock_pid, "codes": codes, "published_at": None})


def test_barrier_concurrent_dual_retire_allows_at_most_one_winner_and_single_audit(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    base_url = gov03_gov05_service["base_url"]
    operator_db = gov03_gov05_service["operator_db"]
    team, (pub_email, _), _ = actors
    _configure_env(monkeypatch, team, pub_email)

    with _seeded_content(operator_db, review_status="approved", published=True) as (cid, path, _digest):
        barrier = threading.Barrier(2)
        statuses: list[int] = []
        lock = threading.Lock()

        def _retire_worker(role: str) -> None:
            _, headers = team[role]
            with httpx.Client(base_url=base_url, timeout=5.0) as hc:
                barrier.wait(timeout=5.0)
                resp = hc.post(f"{path}/retire", headers=headers)
                with lock:
                    statuses.append(resp.status_code)

        t1 = threading.Thread(target=_retire_worker, args=("theology_reviewer",), daemon=True)
        t2 = threading.Thread(target=_retire_worker, args=("pastoral_reviewer",), daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)
        assert sorted(statuses) == [200, 409]

        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT retired_at IS NOT NULL FROM sunday_school_ai_formation_content WHERE id=%s",
                (cid,),
            )
            assert cur.fetchone()[0] is True
            cur.execute(
                "SELECT COUNT(*) FROM sunday_school_ai_formation_audit WHERE resource_id=%s AND action='content.retired'",
                (f"{cid}@1.0.0",),
            )
            assert cur.fetchone()[0] == 1
        _emit_postimage(operator_db, "dual_retire_single_winner", {"statuses": sorted(statuses)})


def test_overlapping_reviewer_revocation_blocks_concurrent_publish_and_review_via_for_share_nowait(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    client = gov03_gov05_service["client"]
    operator_db = gov03_gov05_service["operator_db"]
    team, (pub_email, pub_headers), _ = actors
    _configure_env(monkeypatch, team, pub_email)
    roles = required_reviews("01")
    pastoral_email, _ = team["pastoral_reviewer"]
    _, theology_headers = team["theology_reviewer"]

    with _seeded_content(operator_db) as (cid, path, digest):
        for role in roles:
            _, rheaders = team[role]
            assert (
                client.post(
                    f"{path}/reviews",
                    headers=rheaders,
                    json={
                        "reviewer_role": role,
                        "decision": "approve",
                        "content_sha256": digest,
                        "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                    },
                ).status_code
                == 201
            )

        revoke_conn = operator_db()
        revoke_conn.autocommit = False
        try:
            with revoke_conn.cursor() as rcur:
                rcur.execute("SELECT pg_backend_pid()")
                revoke_pid = rcur.fetchone()[0]
                rcur.execute("UPDATE users SET is_admin=FALSE WHERE email=%s", (pastoral_email,))
                assert rcur.rowcount == 1

                # While revocation tx holds row lock on users, concurrent publish & review fail closed via FOR SHARE NOWAIT!
                pub_during_lock = client.post(
                    f"{path}/publish",
                    headers=pub_headers,
                    json={"content_sha256": digest, "reason_code": "DURING_REVOKE_LOCK"},
                )
                assert pub_during_lock.status_code == 409
                rev_during_lock = client.post(
                    f"{path}/reviews",
                    headers=theology_headers,
                    json={
                        "reviewer_role": "theology_reviewer",
                        "decision": "approve",
                        "content_sha256": digest,
                        "reason_codes": REQUIRED_REVIEW_ATTESTATIONS["theology_reviewer"],
                    },
                )
                assert rev_during_lock.status_code == 409
            revoke_conn.commit()

            pub_after_revoke = client.post(
                f"{path}/publish",
                headers=pub_headers,
                json={"content_sha256": digest, "reason_code": "AFTER_REVOKE_COMMIT"},
            )
            assert pub_after_revoke.status_code == 409
            assert pub_after_revoke.json()["detail"] == "Required exact-hash approvals are incomplete or not independent"
        finally:
            revoke_conn.close()
            with closing(operator_db()) as conn, conn.cursor() as cur:
                cur.execute("UPDATE users SET is_admin=TRUE WHERE email=%s", (pastoral_email,))
                conn.commit()
        _emit_postimage(operator_db, "revocation_vs_publish_nowait", {"revoke_pid": revoke_pid})


def test_runtime_pool_role_catalog_attributes_enforce_nosuperuser_nobypassrls_nonowner(gov03_gov05_service):
    runtime_db = gov03_gov05_service["runtime_db"]
    operator_db = gov03_gov05_service["operator_db"]
    role_name = gov03_gov05_service["runtime_role"]
    owner_user = gov03_gov05_service["owner_user"]

    with closing(runtime_db()) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT current_user, r.rolsuper, r.rolbypassrls, r.rolcreatedb, r.rolcreaterole "
            "FROM pg_roles r WHERE r.rolname = current_user"
        )
        curr, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole = cur.fetchone()
        assert curr == role_name and curr != owner_user
        assert (rolsuper, rolbypassrls, rolcreatedb, rolcreaterole) == (False, False, False, False)

        cur.execute(
            "SELECT c.relname, pg_get_userbyid(c.relowner), c.relrowsecurity "
            "FROM pg_class c WHERE c.oid IN ("
            "to_regclass('sunday_school_ai_formation_records'),"
            "to_regclass('sunday_school_ai_formation_audit')"
            ") ORDER BY c.relname"
        )
        rls_tables = cur.fetchall()
        assert rls_tables == [
            ("sunday_school_ai_formation_audit", owner_user, True),
            ("sunday_school_ai_formation_records", owner_user, True),
        ]
    _emit_postimage(operator_db, "runtime_role_catalog", {"runtime_role": role_name, "owner": owner_user})


def test_runtime_pool_role_denies_audit_mutation_hard_deletes_and_ddl_with_sqlstate_42501(gov03_gov05_service):
    runtime_db = gov03_gov05_service["runtime_db"]
    operator_db = gov03_gov05_service["operator_db"]

    forbidden_statements = [
        ("audit_update", "UPDATE sunday_school_ai_formation_audit SET action='forged'"),
        ("audit_delete", "DELETE FROM sunday_school_ai_formation_audit"),
        ("records_delete", "DELETE FROM sunday_school_ai_formation_records"),
        ("reviews_delete", "DELETE FROM sunday_school_ai_formation_content_reviews"),
        ("content_delete", "DELETE FROM sunday_school_ai_formation_content"),
        ("content_json_update", "UPDATE sunday_school_ai_formation_content SET content_json='{}'::jsonb"),
        ("content_sha_update", "UPDATE sunday_school_ai_formation_content SET content_sha256=repeat('0', 64)"),
        ("content_provenance_update", "UPDATE sunday_school_ai_formation_content SET source_provenance_json='[]'::jsonb"),
        ("content_roles_update", "UPDATE sunday_school_ai_formation_content SET required_reviews_json='[]'::jsonb"),
        ("content_author_update", "UPDATE sunday_school_ai_formation_content SET created_by='forged@example.test'"),
        ("evidence_update", "UPDATE sunday_school_ai_formation_release_evidence SET result='pass'"),
        ("evidence_delete", "DELETE FROM sunday_school_ai_formation_release_evidence"),
        ("decisions_update", "UPDATE sunday_school_ai_formation_release_decisions SET decision='approved'"),
        ("decisions_delete", "DELETE FROM sunday_school_ai_formation_release_decisions"),
        ("audit_truncate", "TRUNCATE sunday_school_ai_formation_audit"),
        ("disable_rls", "ALTER TABLE sunday_school_ai_formation_records DISABLE ROW LEVEL SECURITY"),
        ("drop_audit", "DROP TABLE sunday_school_ai_formation_audit"),
    ]
    observed_codes: dict[str, str] = {}
    with closing(runtime_db()) as conn:
        conn.autocommit = False
        for name, stmt in forbidden_statements:
            with pytest.raises(InsufficientPrivilege) as exc_info:
                with conn.cursor() as cur:
                    cur.execute(stmt)
            assert exc_info.value.pgcode == "42501"
            observed_codes[name] = exc_info.value.pgcode
            conn.rollback()
    _emit_postimage(operator_db, "runtime_role_42501_denials", observed_codes)


def test_runtime_pool_role_rls_isolates_cross_learner_records_and_audit_rows(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    client = gov03_gov05_service["client"]
    operator_db = gov03_gov05_service["operator_db"]
    runtime_db = gov03_gov05_service["runtime_db"]
    team, (pub_email, _), learners = actors
    _configure_env(monkeypatch, team, pub_email)
    email_a, headers_a = learners["learner_a"]
    email_b, headers_b = learners["learner_b"]

    created_ids: list[tuple[str, str]] = []
    try:
        with _bound_runtime_pool(gov03_gov05_service):
            for email, headers, tag in ((email_a, headers_a, "a"), (email_b, headers_b, "b")):
                resp = client.post(
                    f"{BASE}/records",
                    headers=headers,
                    json={
                        "record_type": "learner_context",
                        "payload": build_context("adult"),
                        "idempotency_key": f"rls-{tag}-{uuid.uuid4().hex[:8]}",
                        "retention_days": 30,
                    },
                )
                assert resp.status_code == 201, resp.text
                created_ids.append((resp.json()["record"]["id"], email))

        rec_a_id = created_ids[0][0]
        with closing(runtime_db()) as rconn:
            rconn.autocommit = False
            with rconn.cursor() as rcur:
                # Without app.current_user_email set, RLS hides 100% of records and audit rows!
                rcur.execute("SELECT COUNT(*) FROM sunday_school_ai_formation_records")
                assert rcur.fetchone()[0] == 0
                rcur.execute("SELECT COUNT(*) FROM sunday_school_ai_formation_audit")
                assert rcur.fetchone()[0] == 0

                # Scoped as learner_b: sees ONLY learner_b rows; cannot read, update, or insert for learner_a!
                rcur.execute("SELECT set_config('app.current_user_email', %s, true)", (email_b,))
                rcur.execute("SELECT DISTINCT email FROM sunday_school_ai_formation_records")
                assert [r[0] for r in rcur.fetchall()] == [email_b]
                rcur.execute(
                    "UPDATE sunday_school_ai_formation_records SET status='paused' WHERE id=%s",
                    (rec_a_id,),
                )
                assert rcur.rowcount == 0

                with pytest.raises(InsufficientPrivilege) as rls_rec_exc:
                    rcur.execute(
                        "INSERT INTO sunday_school_ai_formation_records"
                        "(id,tenant_id,email,record_type,schema_version,payload_json,payload_hash,status,idempotency_key,retention_until) "
                        "VALUES(%s,'default',%s,'learner_context','1.0.0','{}'::jsonb,%s,'active',%s,NOW()+INTERVAL '1 day')",
                        (str(uuid.uuid4()), email_a, hashlib.sha256(b"{}").hexdigest(), f"forged-{uuid.uuid4().hex}"),
                    )
                assert rls_rec_exc.value.pgcode == "42501"
                rconn.rollback()

                rcur.execute("SELECT set_config('app.current_user_email', %s, true)", (email_b,))
                with pytest.raises(InsufficientPrivilege) as rls_aud_exc:
                    rcur.execute(
                        "INSERT INTO sunday_school_ai_formation_audit"
                        "(tenant_id,email,actor_email,action,resource_type,resource_id) "
                        "VALUES('default',%s,%s,'forged.cross_tenant','record','x')",
                        (email_a, email_b),
                    )
                assert rls_aud_exc.value.pgcode == "42501"
                rconn.rollback()
        _emit_postimage(operator_db, "runtime_role_rls_isolation", {"learner_a": email_a, "learner_b": email_b})
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            for rid, em in created_ids:
                cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE actor_email=%s", (em,))
                cur.execute("DELETE FROM sunday_school_ai_formation_records WHERE id=%s", (rid,))
            conn.commit()


def test_controlled_learner_and_data_rights_workflow_succeeds_under_nobypassrls_runtime_role(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    client = gov03_gov05_service["client"]
    operator_db = gov03_gov05_service["operator_db"]
    team, (pub_email, _), learners = actors
    _configure_env(monkeypatch, team, pub_email)
    email_a, headers_a = learners["learner_a"]
    email_b, headers_b = learners["learner_b"]

    try:
        with _bound_runtime_pool(gov03_gov05_service):
            assert formation._state["get_db"] is gov03_gov05_service["runtime_db"]
            c_a = client.post(
                f"{BASE}/records",
                headers=headers_a,
                json={
                    "record_type": "learner_context",
                    "payload": build_context("adult"),
                    "idempotency_key": f"wf-a-{uuid.uuid4().hex[:8]}",
                    "retention_days": 30,
                },
            )
            assert c_a.status_code == 201, c_a.text
            c_b = client.post(
                f"{BASE}/records",
                headers=headers_b,
                json={
                    "record_type": "learner_context",
                    "payload": build_context("adult"),
                    "idempotency_key": f"wf-b-{uuid.uuid4().hex[:8]}",
                    "retention_days": 30,
                },
            )
            assert c_b.status_code == 201, c_b.text

            list_a = client.get(f"{BASE}/records", headers=headers_a)
            assert list_a.status_code == 200 and len(list_a.json()["records"]) == 1

            del_a = client.delete(f"{BASE}/data-rights/records", headers=headers_a)
            assert del_a.status_code == 200, del_a.text
            assert del_a.json()["deletedRecords"] == 1

            # Learner B's record remains untouched after Learner A exercises data-rights soft deletion
            list_b = client.get(f"{BASE}/records", headers=headers_b)
            assert list_b.status_code == 200 and len(list_b.json()["records"]) == 1
        _emit_postimage(operator_db, "controlled_learner_workflow_nobypassrls", {"deleted_a": 1, "remaining_b": 1})
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            for em in (email_a, email_b):
                cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE actor_email=%s", (em,))
                cur.execute("DELETE FROM sunday_school_ai_formation_records WHERE email=%s", (em,))
            conn.commit()


def test_controlled_five_role_governance_workflow_succeeds_under_nobypassrls_runtime_role(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    client = gov03_gov05_service["client"]
    operator_db = gov03_gov05_service["operator_db"]
    team, (pub_email, pub_headers), _ = actors
    _configure_env(monkeypatch, team, pub_email)
    roles = required_reviews("01")
    _, theology_headers = team["theology_reviewer"]

    with _seeded_content(operator_db) as (cid, path, digest):
        with _bound_runtime_pool(gov03_gov05_service):
            q_resp = client.get(f"{BASE}/content/review-queue?batch_id=01", headers=theology_headers)
            assert q_resp.status_code == 200, q_resp.text
            assert any(item["id"] == cid for item in q_resp.json()["content"])

            for role in roles:
                _, rheaders = team[role]
                rresp = client.post(
                    f"{path}/reviews",
                    headers=rheaders,
                    json={
                        "reviewer_role": role,
                        "decision": "approve",
                        "content_sha256": digest,
                        "reason_codes": REQUIRED_REVIEW_ATTESTATIONS[role],
                        "note": f"nobypassrls-{role}",
                    },
                )
                assert rresp.status_code == 201, rresp.text

            detail = client.get(path, headers=theology_headers)
            assert detail.status_code == 200, detail.text
            assert [r["event_seq"] for r in detail.json()["reviews"]] == [5, 4, 3, 2, 1]

            pub = client.post(
                f"{path}/publish",
                headers=pub_headers,
                json={"content_sha256": digest, "reason_code": "NOBYPASSRLS_PUBLISH"},
            )
            assert pub.status_code == 200, pub.text

            ret = client.post(f"{path}/retire", headers=theology_headers)
            assert ret.status_code == 200, ret.text

            cert = client.get(f"{BASE}/certification/status", headers=theology_headers)
            assert cert.status_code == 200, cert.text
            assert cert.json()["certification"]["status"] == "NOT_CERTIFIED"
            assert cert.json()["certification"]["automatedApproval"] is False
        _emit_postimage(operator_db, "controlled_governance_nobypassrls", {"cid": cid, "event_seqs": [1, 2, 3, 4, 5]})


def test_retention_purge_under_nobypassrls_runtime_role_fails_closed_without_false_audit_receipt(
    gov03_gov05_service, actors, isolated_rate_limits, monkeypatch
):
    client = gov03_gov05_service["client"]
    operator_db = gov03_gov05_service["operator_db"]
    team, (pub_email, _), learners = actors
    _configure_env(monkeypatch, team, pub_email)
    email_a, headers_a = learners["learner_a"]
    admin_email, admin_headers = team["theology_reviewer"]

    rec_id = None
    try:
        with _bound_runtime_pool(gov03_gov05_service):
            created = client.post(
                f"{BASE}/records",
                headers=headers_a,
                json={
                    "record_type": "learner_context",
                    "payload": build_context("adult"),
                    "idempotency_key": f"exp-{uuid.uuid4().hex[:8]}",
                    "retention_days": 1,
                },
            )
            assert created.status_code == 201, created.text
            rec_id = created.json()["record"]["id"]

        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sunday_school_ai_formation_records SET retention_until = NOW() - INTERVAL '2 hours' WHERE id=%s",
                (rec_id,),
            )
            assert cur.rowcount == 1
            conn.commit()

        with _bound_runtime_pool(gov03_gov05_service):
            denied_purge = client.post(f"{BASE}/admin/retention/purge", headers=admin_headers)
            assert denied_purge.status_code == 403, denied_purge.text
            assert denied_purge.json() == {"detail": "Retention purge requires maintenance database role authority"}

        with closing(operator_db()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT status, payload_json <> '{}'::jsonb FROM sunday_school_ai_formation_records WHERE id=%s",
                (rec_id,),
            )
            status_after_denial, payload_still_present = cur.fetchone()
            assert status_after_denial == "active" and payload_still_present is True
            cur.execute(
                "SELECT COUNT(*) FROM sunday_school_ai_formation_audit WHERE actor_email=%s AND action='retention.purged'",
                (admin_email,),
            )
            assert cur.fetchone()[0] == 0

        # Over the maintenance/table-owner pool, retention purge actually sees and scrubs expired rows
        ok_purge = client.post(f"{BASE}/admin/retention/purge", headers=admin_headers)
        assert ok_purge.status_code == 200, ok_purge.text
        assert ok_purge.json()["purgedRecords"] >= 1
        _emit_postimage(operator_db, "retention_purge_nobypassrls_fail_closed", {"record_id": rec_id})
    finally:
        with closing(operator_db()) as conn, conn.cursor() as cur:
            if rec_id:
                cur.execute("DELETE FROM sunday_school_ai_formation_records WHERE id=%s", (rec_id,))
            cur.execute("DELETE FROM sunday_school_ai_formation_audit WHERE actor_email IN (%s, %s)", (email_a, admin_email))
            conn.commit()
