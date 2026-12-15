"""Real private-PG atomicity; synthetic protocols are never human blind ratings."""
from contextlib import closing
import hashlib
import json

from psycopg2 import sql
import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_blind_protocol_bulk_insert_api import creator, body
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool


def snapshot(database):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, key in [('sunday_school_ai_formation_blind_protocols', 'protocol_id'),
                           ('sunday_school_ai_formation_blind_slots', 'protocol_id,slot_id'),
                           ('sunday_school_ai_formation_audit', 'id')]:
            cur.execute(f'SELECT * FROM public.{table} ORDER BY {key}')
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('BLIND_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'images': images}), flush=True)
    return images


def create(svc, headers, payload):
    return svc['client'].post(BASE + '/qualification/blind-eval/protocols', headers=headers, json=payload)


@pytest.fixture(autouse=True)
def clean_owned_protocols(qualification_index):
    yield
    with closing(qualification_index['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('DELETE FROM public.sunday_school_ai_formation_blind_slots')
        cur.execute('DELETE FROM public.sunday_school_ai_formation_blind_protocols')
        cur.execute('DELETE FROM public.sunday_school_ai_formation_audit')
        conn.commit()


@pytest.fixture
def reject_owned_slots(qualification_index):
    database = qualification_index['operator_db']
    name = 'owned_blind_tx_reject_topic'

    def change(add):
        with closing(database()) as conn, conn.cursor() as cur:
            if add:
                cur.execute(sql.SQL('ALTER TABLE public.sunday_school_ai_formation_blind_slots ADD CONSTRAINT {} '
                                    "CHECK (topic_id <> 'TOP-050') NOT VALID").format(sql.Identifier(name)))
            else:
                cur.execute(sql.SQL('ALTER TABLE public.sunday_school_ai_formation_blind_slots DROP CONSTRAINT {}').format(sql.Identifier(name)))
            conn.commit()

    return change


@pytest.mark.parametrize('shape', ['valid', 'reject-slots'])
def test_autocommit_protocol_creation_cannot_commit_orphan_rows(
    qualification_index, creator, isolated_rate_limits, monkeypatch, reject_owned_slots, shape,
):
    svc = qualification_index
    monkeypatch.setenv('SUNDAY_SCHOOL_AI_FORMATION_ENABLED', 'true')
    payload = body()
    before = snapshot(svc['operator_db'])
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('BLIND_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    if shape == 'reject-slots':
        reject_owned_slots(True)
    try:
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            rejected = create(svc, creator, payload)
        after = snapshot(svc['operator_db'])
        print('BLIND_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape,
              'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
        assert observed
        assert after == before
        assert rejected.status_code == 409
        assert rejected.json()['detail'] == 'Blind protocol creation requires an explicit database transaction'
    finally:
        if shape == 'reject-slots':
            reject_owned_slots(False)
    with _bound_runtime_pool(svc):
        recovered = create(svc, creator, payload)
    assert recovered.status_code == 201, recovered.text
    final = snapshot(svc['operator_db'])
    for table, count in [('sunday_school_ai_formation_blind_protocols', 1),
                         ('sunday_school_ai_formation_blind_slots', 200),
                         ('sunday_school_ai_formation_audit', 1)]:
        assert final[table]['rows'] == before[table]['rows'] + count
    assert recovered.json()['completedSlots'] == 0


def test_explicit_transaction_protocol_rolls_back_slots_failure_and_recovers(
    qualification_index, creator, isolated_rate_limits, monkeypatch, reject_owned_slots,
):
    svc = qualification_index
    monkeypatch.setenv('SUNDAY_SCHOOL_AI_FORMATION_ENABLED', 'true')
    payload = body()
    before = snapshot(svc['operator_db'])
    reject_owned_slots(True)
    try:
        with _bound_runtime_pool(svc):
            rejected = create(svc, creator, payload)
        after = snapshot(svc['operator_db'])
        assert rejected.status_code == 409, rejected.text
        assert after == before
    finally:
        reject_owned_slots(False)
    with _bound_runtime_pool(svc):
        recovered = create(svc, creator, payload)
    final = snapshot(svc['operator_db'])
    print('BLIND_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'before': before, 'after': after, 'final': final}), flush=True)
    assert recovered.status_code == 201, recovered.text
    for table, count in [('sunday_school_ai_formation_blind_protocols', 1),
                         ('sunday_school_ai_formation_blind_slots', 200),
                         ('sunday_school_ai_formation_audit', 1)]:
        assert final[table]['rows'] == before[table]['rows'] + count
    assert recovered.json()['completedSlots'] == 0
