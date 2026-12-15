"""Actual private-PG lock atomicity; local synthetic identities are not signoffs."""
from contextlib import closing, contextmanager
import hashlib
import json
import uuid

from psycopg2 import sql
import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_blind_protocol_bulk_insert_api import body
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env


def prepare(svc, actors):
    payload = body()
    with _bound_runtime_pool(svc):
        response = svc['client'].post(BASE + '/qualification/blind-eval/protocols',
                                      headers=actors['protocol_creator'][1], json=payload)
    assert response.status_code == 201, response.text
    assert response.json()['initializedSlots'] == 200 and response.json()['completedSlots'] == 0
    return payload['protocol_id']


def snapshot(database, protocol):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, key in [('sunday_school_ai_formation_blind_protocols', 'protocol_id'),
                           ('sunday_school_ai_formation_blind_slots', 'slot_id'),
                           ('sunday_school_ai_formation_audit', 'id')]:
            if table == 'sunday_school_ai_formation_audit':
                cur.execute(f'SELECT * FROM public.{table} WHERE resource_type=\'blind_protocol\' AND resource_id=%s ORDER BY {key}', (protocol,))
            else:
                cur.execute(f'SELECT * FROM public.{table} WHERE protocol_id=%s ORDER BY {key}', (protocol,))
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('LOCK_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'protocol': protocol, 'images': images}), flush=True)
    return images


def lock(svc, headers, protocol):
    return svc['client'].post(BASE + f'/qualification/blind-eval/protocols/{protocol}/lock', headers=headers,
                              json={'active_threshold_profile': 'strict_r1_candidate',
                                    'reason_code': 'LOCAL-SYNTHETIC-CHAIR-LOCK-NOT-REAL-SIGNOFF'})


def assert_locked(database, protocol, chair):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT committee_status,locked_by,locked_at FROM public.sunday_school_ai_formation_blind_protocols WHERE protocol_id=%s', (protocol,))
        state, person, timestamp = cur.fetchone()
        assert state == 'COMMITTEE_LOCKED' and person == chair and timestamp is not None
        cur.execute("SELECT count(*),count(*) FILTER (WHERE slot_status<>'NOT_AUTHORED') FROM public.sunday_school_ai_formation_blind_slots WHERE protocol_id=%s", (protocol,))
        assert cur.fetchone() == (200, 0)
        cur.execute('SELECT count(*) FROM public.sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s', (protocol,))
        assert cur.fetchone()[0] == 0


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_lock_audit_' + suffix, 'owned_lock_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='blind_eval.protocol_locked' THEN "
                            "RAISE EXCEPTION 'Owned synthetic audit rejection' USING ERRCODE='23514'; "
                            "END IF; RETURN NEW; END; $body$").format(sql.Identifier(function)))
        cur.execute(sql.SQL('CREATE TRIGGER {} BEFORE INSERT ON public.sunday_school_ai_formation_audit '
                            'FOR EACH ROW EXECUTE FUNCTION public.{}()').format(sql.Identifier(trigger), sql.Identifier(function)))
        conn.commit()
    try:
        yield
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(sql.SQL('DROP TRIGGER {} ON public.sunday_school_ai_formation_audit').format(sql.Identifier(trigger)))
            cur.execute(sql.SQL('DROP FUNCTION public.{}()').format(sql.Identifier(function)))
            conn.commit()


@pytest.mark.parametrize('shape', ['valid', 'audit-reject'])
def test_autocommit_lock_cannot_commit_state_without_audit(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    protocol = prepare(svc, actors)
    before = snapshot(svc['operator_db'], protocol)
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('LOCK_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return lock(svc, actors['committee_chair'][1], protocol)

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    after = snapshot(svc['operator_db'], protocol)
    print('LOCK_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape, 'protocol': protocol,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Blind protocol locking requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = lock(svc, actors['committee_chair'][1], protocol)
    assert recovered.status_code == 200, recovered.text
    final = snapshot(svc['operator_db'], protocol)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_locked(svc['operator_db'], protocol, actors['committee_chair'][0])


def test_transactional_lock_audit_failure_rolls_back_and_creator_cannot_self_lock(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    protocol = prepare(svc, actors)
    before = snapshot(svc['operator_db'], protocol)
    with _bound_runtime_pool(svc):
        self_lock = lock(svc, actors['protocol_creator'][1], protocol)
    assert self_lock.status_code == 409, self_lock.text
    assert self_lock.json()['detail'] == 'Committee lock authority must be independent from the protocol creator'
    assert snapshot(svc['operator_db'], protocol) == before
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(svc):
            rejected = lock(svc, actors['committee_chair'][1], protocol)
        after = snapshot(svc['operator_db'], protocol)
        assert rejected.status_code == 409, rejected.text
        assert after == before
    with _bound_runtime_pool(svc):
        recovered = lock(svc, actors['committee_chair'][1], protocol)
    final = snapshot(svc['operator_db'], protocol)
    print('LOCK_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'protocol': protocol,
          'self_lock_status': self_lock.status_code, 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'before': before, 'after': after, 'final': final}), flush=True)
    assert recovered.status_code == 200, recovered.text
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_locked(svc['operator_db'], protocol, actors['committee_chair'][0])
