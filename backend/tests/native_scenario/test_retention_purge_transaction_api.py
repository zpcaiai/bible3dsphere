"""Private PostgreSQL maintenance transactions; no production retention effects."""
from contextlib import closing, contextmanager
import hashlib
import json
import uuid

from psycopg2 import sql
from psycopg2.extras import RealDictCursor
import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_choice_boundary import payload
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env

RECORDS = 'sunday_school_ai_formation_records'
AUDIT = 'sunday_school_ai_formation_audit'


def snapshot(database):
    with closing(database()) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute('SELECT pg_backend_pid() AS pid')
        pid = cur.fetchone()['pid']
        rows, images = {}, {}
        for table in (RECORDS, AUDIT):
            cur.execute(sql.SQL('SELECT * FROM public.{} ORDER BY id').format(sql.Identifier(table)))
            rows[table] = [dict(row) for row in cur.fetchall()]
            images[table] = {'rows': len(rows[table]), 'sha256': hashlib.sha256(
                json.dumps(rows[table], default=str, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}
    assert pid > 0
    print('RETENTION_PURGE_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'images': images}), flush=True)
    return rows, images


def prepare(svc, actors):
    ids = []
    maintenance = {**svc, 'runtime_db': svc['operator_db']}
    with _bound_runtime_pool(maintenance):
        for role in ('author_account', 'blind_rater_1', 'author_account'):
            response = svc['client'].post(BASE + '/records', headers=actors[role][1], json={
                'record_type': 'scenario_session', 'payload': payload(['observe']),
                'idempotency_key': 'owned-purge-tx-' + uuid.uuid4().hex, 'retention_days': 1})
            assert response.status_code == 201, response.text
            ids.append(response.json()['record']['id'])
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute("UPDATE public.sunday_school_ai_formation_records SET retention_until=NOW()-INTERVAL '1 day' "
                    'WHERE id=ANY(%s::uuid[])', (ids[:2],))
        assert cur.rowcount == 2
        cur.execute('SELECT count(DISTINCT email) FROM public.sunday_school_ai_formation_records '
                    'WHERE id=ANY(%s::uuid[])', (ids[:2],))
        assert cur.fetchone()[0] == 2
        conn.commit()
    return ids


@contextmanager
def reject_owned_audit(database):
    name = 'owned_retention_audit_' + uuid.uuid4().hex[:10]
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='retention.purged' THEN "
                            "RAISE EXCEPTION 'Owned synthetic retention audit rejection' USING ERRCODE='23514'; "
                            'END IF; RETURN NEW; END; $body$').format(sql.Identifier(name)))
        cur.execute(sql.SQL('CREATE TRIGGER {} BEFORE INSERT ON public.sunday_school_ai_formation_audit '
                            'FOR EACH ROW EXECUTE FUNCTION public.{}()').format(sql.Identifier(name), sql.Identifier(name)))
        conn.commit()
    try:
        yield
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(sql.SQL('DROP TRIGGER {} ON public.sunday_school_ai_formation_audit').format(sql.Identifier(name)))
            cur.execute(sql.SQL('DROP FUNCTION public.{}()').format(sql.Identifier(name)))
            conn.commit()


def purge(svc, headers):
    return svc['client'].post(BASE + '/admin/retention/purge', headers=headers)


def assert_purged(before, after, ids, actor, response):
    assert response.status_code == 200 and response.json() == {'ok': True, 'purgedRecords': 2, 'executedBy': actor}
    old = {str(row['id']): row for row in before[RECORDS]}
    new = {str(row['id']): row for row in after[RECORDS]}
    assert old.keys() == new.keys()
    changed = {'payload_json', 'payload_hash', 'status', 'revision', 'deleted_at', 'updated_at'}
    for key, row in old.items():
        if key in ids[:2]:
            post = new[key]
            assert post['payload_json'] == {} and post['payload_hash'] == hashlib.sha256(b'{}').hexdigest()
            assert post['status'] == 'deleted' and post['revision'] == row['revision'] + 1
            assert post['deleted_at'] is not None and post['updated_at'] >= row['updated_at']
            assert {k: v for k, v in post.items() if k not in changed} == {k: v for k, v in row.items() if k not in changed}
        else:
            assert new[key] == row
    previous = {str(row['id']): row for row in before[AUDIT]}
    current = {str(row['id']): row for row in after[AUDIT]}
    assert all(current[key] == row for key, row in previous.items())
    added = [row for key, row in current.items() if key not in previous]
    assert len(added) == 1 and added[0]['actor_email'] == actor
    assert added[0]['action'] == 'retention.purged' and added[0]['resource_type'] == 'record_collection'
    assert added[0]['reason_codes_json'] == ['RETENTION_EXPIRED']


@pytest.mark.parametrize('shape', ['valid', 'audit-reject'])
def test_autocommit_purge_cannot_commit_without_transaction(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    ids = prepare(svc, actors)
    before, image = snapshot(svc['operator_db'])
    observed = []

    def autocommit_factory():
        conn = svc['operator_db']()
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute('SELECT pg_backend_pid(),rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user')
            pid, superuser, bypass = cur.fetchone()
        row = {'backend_pid': pid, 'autocommit': conn.autocommit, 'superuser': superuser, 'bypassrls': bypass}
        assert pid > 0 and superuser is True and conn.autocommit is True
        observed.append(row)
        print('RETENTION_PURGE_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return purge(svc, actors['publisher'][1])

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    _, after = snapshot(svc['operator_db'])
    print('RETENTION_PURGE_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape,
          'connections': observed, 'http_status': rejected.status_code, 'before': image, 'after': after}), flush=True)
    assert observed and after == image
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Retention purge requires an explicit database transaction'
    with _bound_runtime_pool({**svc, 'runtime_db': svc['operator_db']}):
        recovered = purge(svc, actors['publisher'][1])
    final, _ = snapshot(svc['operator_db'])
    assert_purged(before, final, ids, actors['publisher'][0], recovered)


def test_transactional_purge_rolls_back_and_preserves_authority_locks_and_replay(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    ids = prepare(svc, actors)
    before, image = snapshot(svc['operator_db'])
    maintenance = {**svc, 'runtime_db': svc['operator_db']}
    with _bound_runtime_pool(svc):
        runtime_denied = purge(svc, actors['publisher'][1])
    assert runtime_denied.status_code == 403
    assert runtime_denied.json()['detail'] == 'Retention purge requires maintenance database role authority'
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE users SET is_admin=FALSE WHERE email=%s', (actors['blind_rater_2'][0],))
        conn.commit()
    try:
        with _bound_runtime_pool(maintenance):
            anonymous = purge(svc, {})
            unauthorized = purge(svc, actors['blind_rater_2'][1])
        assert anonymous.status_code == 401 and unauthorized.status_code == 403
    finally:
        with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
            cur.execute('UPDATE users SET is_admin=TRUE WHERE email=%s', (actors['blind_rater_2'][0],))
            conn.commit()
    owners = sorted((actors['author_account'][0], actors['blind_rater_1'][0]))
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        key = json.dumps(['btps-ai-formation-context/v1', 'personal:' + owners[1], owners[1]], separators=(',', ':'))
        cur.execute('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))', (key,))
        cur.execute('SELECT pg_backend_pid()')
        lock_pid = cur.fetchone()[0]
        with _bound_runtime_pool(maintenance):
            busy = purge(svc, actors['publisher'][1])
        assert busy.status_code == 409 and busy.json()['detail'] == 'Learner records are busy; retry the operation'
        assert snapshot(svc['operator_db'])[1] == image
        # The earlier owner's acquired transaction lease must already be released.
        with closing(svc['operator_db']()) as probe, probe.cursor() as cursor:
            first_key = json.dumps(['btps-ai-formation-context/v1', 'personal:' + owners[0], owners[0]], separators=(',', ':'))
            cursor.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))', (first_key,))
            assert cursor.fetchone()[0] is True
            probe.rollback()
        conn.rollback()
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(maintenance):
            rejected = purge(svc, actors['publisher'][1])
        _, after = snapshot(svc['operator_db'])
        assert rejected.status_code == 500 and after == image
    with _bound_runtime_pool(maintenance):
        recovered = purge(svc, actors['publisher'][1])
    final, final_image = snapshot(svc['operator_db'])
    assert_purged(before, final, ids, actors['publisher'][0], recovered)
    with _bound_runtime_pool(maintenance):
        replay = purge(svc, actors['publisher'][1])
    replay_rows, replay_image = snapshot(svc['operator_db'])
    assert replay.status_code == 200 and replay.json()['purgedRecords'] == 0
    assert replay_rows[RECORDS] == final[RECORDS] and replay_image[AUDIT]['rows'] == final_image[AUDIT]['rows'] + 1
    print('RETENTION_PURGE_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'replay_status': replay.status_code, 'replay_purged': 0,
          'runtime_denied_status': runtime_denied.status_code, 'anonymous_status': anonymous.status_code,
          'unauthorized_status': unauthorized.status_code, 'lock_status': busy.status_code, 'lock_backend_pid': lock_pid,
          'before': image, 'after': after, 'final': final_image, 'replay': replay_image}), flush=True)
