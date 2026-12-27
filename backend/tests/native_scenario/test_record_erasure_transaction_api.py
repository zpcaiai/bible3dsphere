"""Owned synthetic user erasure on private PG; no production data or RLS claim."""
from contextlib import closing, contextmanager
import hashlib
import json
import uuid

from psycopg2 import sql
from psycopg2.extras import RealDictCursor
import pytest

from ai_formation.qualification_engine import FIVE_CORE_ROLES
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_choice_boundary import payload
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool

RECORDS = 'sunday_school_ai_formation_records'
AUDIT = 'sunday_school_ai_formation_audit'
ROLES = (*FIVE_CORE_ROLES, 'author_account', 'protocol_creator', 'committee_chair',
         'blind_author', 'blind_rater_1', 'blind_rater_2', 'publisher')
CASE_INDEX = {('single', 'valid'): 0, ('single', 'audit-reject'): 1,
              ('all', 'valid'): 2, ('all', 'audit-reject'): 3,
              ('single', 'transactional'): 4, ('all', 'transactional'): 5}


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
    print('RECORD_ERASURE_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'images': images}), flush=True)
    return rows, images


def prepare(svc, actors, route, shape):
    assert len(ROLES) == len(set(ROLES)) == 12 and len(set(CASE_INDEX.values())) == 6
    index = CASE_INDEX[route, shape]
    owner, foreign = (actors[ROLES[2 * index + offset]] for offset in (0, 1))
    assert owner[0] != foreign[0]
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE users SET is_admin=FALSE WHERE email=ANY(%s)', ([owner[0], foreign[0]],))
        assert cur.rowcount == 2
        cur.execute('SELECT email,is_admin FROM users WHERE email=ANY(%s) ORDER BY email', ([owner[0], foreign[0]],))
        assert cur.fetchall() == [(email, False) for email in sorted((owner[0], foreign[0]))]
        conn.commit()
    ids = []
    with _bound_runtime_pool({**svc, 'runtime_db': svc['operator_db']}):
        for account in (owner, owner, foreign):
            response = svc['client'].post(BASE + '/records', headers=account[1], json={
                'record_type': 'scenario_session', 'payload': payload(['observe']),
                'idempotency_key': 'owned-erasure-tx-' + uuid.uuid4().hex, 'retention_days': 1})
            assert response.status_code == 201, response.text
            ids.append(response.json()['record']['id'])
    print('RECORD_ERASURE_TX_OWNER_PAIR ' + json.dumps({'route': route, 'shape': shape,
          'case_index': index, 'owner': owner[0], 'foreign': foreign[0], 'both_nonadmin': True}), flush=True)
    return owner, foreign, ids


def erase(svc, headers, route, record_id):
    assert route in {'single', 'all'}
    return svc['client'].delete(BASE + ('/records/' + record_id if route == 'single' else '/data-rights/records'), headers=headers)


def audit_action(route):
    return 'record.deleted' if route == 'single' else 'records.deleted_all'


@contextmanager
def reject_owned_audit(database, route):
    name = 'owned_erasure_audit_' + uuid.uuid4().hex[:10]
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL('CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ '
                            'BEGIN IF NEW.action={} THEN '
                            "RAISE EXCEPTION 'Owned synthetic erasure audit rejection' USING ERRCODE='23514'; "
                            'END IF; RETURN NEW; END; $body$').format(sql.Identifier(name), sql.Literal(audit_action(route))))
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


def assert_erased(before, after, ids, route, owner, response):
    expected = ({'ok': True, 'status': 'deleted'} if route == 'single' else
                {'ok': True, 'deletedRecords': 2, 'auditMetadataRetained': True})
    assert response.status_code == 200 and response.json() == expected
    selected = set(ids[:1] if route == 'single' else ids[:2])
    old = {str(row['id']): row for row in before[RECORDS]}
    new = {str(row['id']): row for row in after[RECORDS]}
    assert old.keys() == new.keys()
    changes = {'payload_json', 'payload_hash', 'status', 'revision', 'deleted_at', 'updated_at'}
    for key, row in old.items():
        if key in selected:
            post = new[key]
            assert row['email'] == post['email'] == owner and post['tenant_id'] == 'personal:' + owner
            assert post['payload_json'] == {} and post['payload_hash'] == hashlib.sha256(b'{}').hexdigest()
            assert post['status'] == 'deleted' and post['revision'] == row['revision'] + 1
            assert row['deleted_at'] is None and post['deleted_at'] is not None and post['updated_at'] >= row['updated_at']
            assert {k: v for k, v in post.items() if k not in changes} == {k: v for k, v in row.items() if k not in changes}
        else:
            assert new[key] == row
    previous = {str(row['id']): row for row in before[AUDIT]}
    current = {str(row['id']): row for row in after[AUDIT]}
    assert all(current[key] == row for key, row in previous.items())
    added = [row for key, row in current.items() if key not in previous]
    assert len(added) == 1 and added[0]['actor_email'] == added[0]['email'] == owner
    assert added[0]['tenant_id'] == 'personal:' + owner and added[0]['action'] == audit_action(route)
    assert added[0]['resource_type'] == ('record' if route == 'single' else 'record_collection')
    if route == 'single':
        assert added[0]['resource_id'] == ids[0]
    else:
        assert added[0]['resource_id'] == 'sunday_school.ai_formation'
    assert added[0]['reason_codes_json'] == ['USER_DATA_RIGHT_EXERCISED']


@pytest.mark.parametrize('route,shape', list(CASE_INDEX)[:4], ids=[route + '-' + shape for route, shape in list(CASE_INDEX)[:4]])
def test_autocommit_erasure_cannot_commit_without_transaction(
    qualification_index, actors, isolated_rate_limits, monkeypatch, route, shape,
):
    svc = qualification_index
    monkeypatch.setenv('SUNDAY_SCHOOL_AI_FORMATION_ENABLED', 'true')
    owner, _, ids = prepare(svc, actors, route, shape)
    before, image = snapshot(svc['operator_db'])
    observed = []

    def autocommit_factory():
        conn = svc['operator_db']()
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute('SELECT pg_backend_pid(),rolsuper FROM pg_roles WHERE rolname=current_user')
            pid, superuser = cur.fetchone()
        row = {'backend_pid': pid, 'autocommit': conn.autocommit, 'superuser': superuser}
        assert pid > 0 and conn.autocommit is True and superuser is True
        observed.append(row)
        print('RECORD_ERASURE_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return erase(svc, owner[1], route, ids[0])

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db'], route):
            rejected = attempt()
    else:
        rejected = attempt()
    _, after = snapshot(svc['operator_db'])
    print('RECORD_ERASURE_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'route': route, 'shape': shape,
          'connections': observed, 'http_status': rejected.status_code, 'before': image, 'after': after}), flush=True)
    assert observed and after == image
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Record erasure requires an explicit database transaction'
    with _bound_runtime_pool({**svc, 'runtime_db': svc['operator_db']}):
        recovered = erase(svc, owner[1], route, ids[0])
    final, _ = snapshot(svc['operator_db'])
    assert_erased(before, final, ids, route, owner[0], recovered)


@pytest.mark.parametrize('route', ['single', 'all'])
def test_transactional_erasure_preserves_ownership_locks_and_replay(
    qualification_index, actors, isolated_rate_limits, monkeypatch, route,
):
    svc = qualification_index
    monkeypatch.setenv('SUNDAY_SCHOOL_AI_FORMATION_ENABLED', 'true')
    owner, foreign, ids = prepare(svc, actors, route, 'transactional')
    before, image = snapshot(svc['operator_db'])
    maintenance = {**svc, 'runtime_db': svc['operator_db']}
    with _bound_runtime_pool(maintenance):
        anonymous = erase(svc, {}, route, ids[0])
        cross_owner = erase(svc, owner[1], 'single', ids[2])
        with monkeypatch.context() as disabled:
            disabled.setenv('SUNDAY_SCHOOL_AI_FORMATION_ENABLED', 'false')
            unavailable = erase(svc, owner[1], route, ids[0])
    assert anonymous.status_code == 401 and cross_owner.status_code == unavailable.status_code == 404
    assert snapshot(svc['operator_db'])[1] == image
    key = json.dumps(['btps-ai-formation-context/v1', 'personal:' + owner[0], owner[0]], separators=(',', ':'))
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))', (key,))
        cur.execute('SELECT pg_backend_pid()')
        lock_pid = cur.fetchone()[0]
        assert lock_pid > 0
        with _bound_runtime_pool(maintenance):
            busy = erase(svc, owner[1], route, ids[0])
        assert busy.status_code == 409 and busy.json()['detail'] == 'Learner records are busy; retry the operation'
        assert snapshot(svc['operator_db'])[1] == image
        conn.rollback()
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))', (key,))
        assert cur.fetchone()[0] is True
        conn.rollback()
    with reject_owned_audit(svc['operator_db'], route):
        with _bound_runtime_pool(maintenance):
            rejected = erase(svc, owner[1], route, ids[0])
        _, after = snapshot(svc['operator_db'])
        assert rejected.status_code == 500 and after == image
    with _bound_runtime_pool(maintenance):
        recovered = erase(svc, owner[1], route, ids[0])
    final, final_image = snapshot(svc['operator_db'])
    assert_erased(before, final, ids, route, owner[0], recovered)
    with _bound_runtime_pool(maintenance):
        replay = erase(svc, owner[1], route, ids[0])
    replay_rows, replay_image = snapshot(svc['operator_db'])
    assert replay_rows[RECORDS] == final[RECORDS]
    if route == 'single':
        assert replay.status_code == 404 and replay_image == final_image
    else:
        assert replay.status_code == 200 and replay.json() == {'ok': True, 'deletedRecords': 0, 'auditMetadataRetained': True}
        assert replay_image[AUDIT]['rows'] == final_image[AUDIT]['rows'] + 1
    print('RECORD_ERASURE_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'route': route,
          'http_status': rejected.status_code, 'recovery_status': recovered.status_code,
          'anonymous_status': anonymous.status_code, 'foreign_status': cross_owner.status_code,
          'feature_status': unavailable.status_code, 'lock_status': busy.status_code, 'lock_backend_pid': lock_pid,
          'replay_status': replay.status_code, 'foreign_owner': foreign[0], 'before': image, 'after': after,
          'final': final_image, 'replay': replay_image}), flush=True)
