"""Real PG17 transactions for the separately administered BTPS reviewer registry."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
from pathlib import Path
import uuid

import psycopg2
from psycopg2 import errors, sql
import pytest

from test_btps_review_epoch_migration import _apply, _approve, cluster


SQL = Path(__file__).resolve().parents[2] / "scripts" / "btps_review_policy"
UP = SQL / "install.sql"
DOWN = SQL / "uninstall_unused.sql"
ROLE = "theology_reviewer"
OTHER = "pastoral_reviewer"


def _rotate(cur, parent=None, *, role=ROLE, enabled=True, revision=None):
    revision = revision or str(uuid.uuid4())
    cur.execute(
        "INSERT INTO btps_authority.reviewer_history "
        "(reviewer_role,revision,previous_revision,enabled,change_reference) "
        "VALUES (%s,%s,%s,%s,'R1-04-LOCAL') "
        "RETURNING revision::text,recorded_by=session_user,recorded_at IS NOT NULL",
        (role, revision, parent, enabled),
    )
    assert cur.fetchone() == (revision, True, True)
    return revision


def _active(cur):
    cur.execute("SELECT role_name,generation::text FROM btps_authority.current_revisions()")
    rows = cur.fetchall()
    assert len(rows) == len(dict(rows))
    return dict(rows)


def _state(cur):
    cur.execute("SELECT pg_backend_pid(),current_database(),"
                "(SELECT jsonb_agg(to_jsonb(h) ORDER BY revision) FROM btps_authority.reviewer_history h),"
                "(SELECT jsonb_agg(to_jsonb(r) ORDER BY event_seq) FROM sunday_school_ai_formation_content_reviews r),"
                "(SELECT review_event_seq_counter FROM sunday_school_ai_formation_content WHERE id='case')")
    pid, db, *image = cur.fetchone()
    assert pid > 0 and db.startswith("btps_epoch_")
    digest = hashlib.sha256(json.dumps(image, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    print("REVIEWER_POLICY_POSTIMAGE", pid, digest)
    return digest


@pytest.fixture
def installed(cluster):
    _apply(cluster)
    dsn = cluster[0]
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        cur.execute(UP.read_text())
        conn.commit()
        assert _active(cur) == {}
        conn.commit()
        yield dsn, conn, cur


def test_owner_only_discovery_and_unused_return_path(installed):
    _, conn, cur = installed
    before = _state(cur)
    with pytest.raises(errors.DuplicateSchema):
        cur.execute(UP.read_text())
    conn.rollback()
    cur.execute(DOWN.read_text())
    conn.commit()
    cur.execute("SELECT to_regnamespace('btps_authority'),count(*) FROM pg_trigger "
                "WHERE tgrelid='sunday_school_ai_formation_content_reviews'::regclass "
                "AND tgname='btps_r1_shared_revision'")
    assert cur.fetchone() == (None, 0)
    cur.execute(UP.read_text())
    conn.commit()
    assert _state(cur) == before and _active(cur) == {}
    _rotate(cur)
    conn.commit()
    before = _state(cur)
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        cur.execute(DOWN.read_text())
    conn.rollback()
    assert _state(cur) == before


def test_owner_must_rotate_before_historical_approval_can_be_replaced(cluster):
    _apply(cluster)
    with closing(psycopg2.connect(cluster[0])) as conn, conn.cursor() as cur:
        prior = str(uuid.uuid4())
        _approve(cur, policy=prior)
        conn.commit()
        cur.execute(UP.read_text())
        conn.commit()
        before = _state(cur)
        with pytest.raises(errors.CheckViolation):
            _rotate(cur, revision=prior)
        conn.rollback()
        assert _state(cur) == before and _active(cur) == {}
        fresh = _rotate(cur)
        assert _approve(cur, policy=fresh)[2] == 2


def test_chain_rejects_aba_forks_and_cross_role_parents(installed):
    _, conn, cur = installed
    root = _rotate(cur)
    other = _rotate(cur, role=OTHER)
    off = _rotate(cur, root, enabled=False)
    assert _active(cur) == {OTHER: other}
    live = _rotate(cur, off)
    conn.commit()
    before = _state(cur)
    for parent, revision in ((None, None), (root, None), (other, None),
                             (live, root), (str(uuid.uuid4()), None), (live, other)):
        with pytest.raises((errors.CheckViolation, errors.UniqueViolation)):
            _rotate(cur, parent, revision=revision)
        conn.rollback()
        assert _state(cur) == before and _active(cur) == {ROLE: live, OTHER: other}


def test_explicit_activation_stale_vote_rejection_and_rollback(installed):
    _, conn, cur = installed
    first = str(uuid.uuid4())
    disabled = _rotate(cur, enabled=False)
    conn.commit()
    for invalid in (first, disabled):
        with pytest.raises(errors.CheckViolation):
            _approve(cur, policy=invalid)
        conn.rollback()
    _rotate(cur, disabled, revision=first)
    assert _approve(cur, policy=first)[2] == 1
    live = _rotate(cur, first)
    conn.commit()
    before = _state(cur)
    with pytest.raises(errors.CheckViolation):
        _approve(cur, policy=first)
    conn.rollback()
    assert _state(cur) == before and _active(cur) == {ROLE: live}
    assert _approve(cur, policy=live)[2] == 2
    conn.commit()
    assert _state(cur) != before


@pytest.mark.parametrize("statement", [
    "UPDATE btps_authority.reviewer_history SET enabled=false",
    "DELETE FROM btps_authority.reviewer_history",
    "TRUNCATE btps_authority.reviewer_history",
])
def test_no_mutable_history(installed, statement):
    _, conn, cur = installed
    active = _rotate(cur)
    conn.commit()
    before = _state(cur)
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        cur.execute(statement)
    conn.rollback()
    assert _state(cur) == before and _active(cur) == {ROLE: active}


def test_invalid_activations_do_not_enter_the_chain(installed):
    _, conn, cur = installed
    for role, revision in (("publisher", None), (ROLE.upper(), None), (ROLE, str(uuid.UUID(int=0)))):
        with pytest.raises(errors.CheckViolation):
            _rotate(cur, role=role, revision=revision)
        conn.rollback()
    with pytest.raises(errors.CheckViolation):
        cur.execute("INSERT INTO btps_authority.reviewer_history "
                    "(reviewer_role,revision,enabled,change_reference) "
                    "VALUES ('theology_reviewer',gen_random_uuid(),true,' ')")
    conn.rollback()
    assert _active(cur) == {}


def test_cutover_excludes_a_concurrent_decision_until_commit_or_rollback(installed):
    dsn, conn, cur = installed
    first = _rotate(cur)
    conn.commit()
    with closing(psycopg2.connect(dsn)) as peer, peer.cursor() as reader:
        assert conn.get_backend_pid() != peer.get_backend_pid()
        assert _active(reader) == {ROLE: first}
        with pytest.raises(errors.LockNotAvailable):
            _rotate(cur, first)
        conn.rollback()
        peer.commit()
        _rotate(cur, first, enabled=False)
        with pytest.raises(errors.LockNotAvailable):
            _active(reader)
        peer.rollback()
        conn.rollback()
        assert _active(reader) == {ROLE: first}
        peer.commit()
        _rotate(cur, first, enabled=False)
        conn.commit()
        assert _active(reader) == {}
        _state(reader)


def test_readers_cannot_choose_an_old_snapshot(installed):
    _, conn, cur = installed
    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        _active(cur)
    conn.rollback()
    conn.autocommit = True
    assert _active(cur) == {}


def test_unprivileged_consumer_may_read_but_never_rotate(installed):
    _, conn, cur = installed
    first = _rotate(cur)
    conn.commit()
    name = sql.Identifier("btps_reader_" + uuid.uuid4().hex[:12])
    cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(name))
    cur.execute(sql.SQL("SET LOCAL ROLE {}").format(name))
    with pytest.raises(errors.InsufficientPrivilege):
        _active(cur)
    conn.rollback()
    cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(name))
    for grant in (
        "GRANT SELECT (email,btps_reviewer_epoch,is_banned),UPDATE (updated_at) ON users TO {}",
        "GRANT SELECT,UPDATE (review_event_seq_counter) ON sunday_school_ai_formation_content TO {}",
        "GRANT SELECT,INSERT ON sunday_school_ai_formation_content_reviews TO {}",
        "GRANT USAGE ON SCHEMA btps_authority TO {}",
        "GRANT EXECUTE ON FUNCTION btps_authority.current_revisions() TO {}",
        "GRANT SELECT (reviewer_role,revision,previous_revision,enabled) "
        "ON btps_authority.reviewer_history TO {}",
    ):
        cur.execute(sql.SQL(grant).format(name))
    cur.execute(sql.SQL("SET LOCAL ROLE {}").format(name))
    assert _active(cur) == {ROLE: first}
    assert _approve(cur, policy=first)[2] == 1
    with pytest.raises(errors.InsufficientPrivilege):
        _rotate(cur, first)
    conn.rollback()
    assert _active(cur) == {ROLE: first}
    _state(cur)


@pytest.mark.parametrize("drift", [
    "ALTER TABLE btps_authority.reviewer_history ADD COLUMN owner_extension text",
    "ALTER TABLE btps_authority.reviewer_history ALTER COLUMN recorded_by TYPE text",
    "ALTER TABLE btps_authority.reviewer_history DISABLE TRIGGER preserve_policy_history",
    "ALTER TABLE btps_authority.reviewer_history DISABLE TRIGGER record_policy_rotation",
    "ALTER TABLE sunday_school_ai_formation_content_reviews DISABLE TRIGGER btps_r1_shared_revision",
])
def test_unused_policy_removal_refuses_schema_or_trigger_drift(installed, drift):
    _, conn, cur = installed
    cur.execute(drift)
    conn.commit()
    with pytest.raises(errors.ObjectNotInPrerequisiteState):
        cur.execute(DOWN.read_text())
    conn.rollback()
    assert _active(cur) == {}
    cur.execute("SELECT count(*) FROM pg_trigger WHERE tgname='btps_r1_shared_revision'")
    assert cur.fetchone() == (1,)
