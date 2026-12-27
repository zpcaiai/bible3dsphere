"""Real PG transaction configuration: synthetic local work orders only."""
from contextlib import closing
import hashlib
import json
import uuid

from psycopg2.extras import Json
import pytest

from ai_formation.qualification_engine import compute_role_ai_precheck, make_btps_content_id
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_qualification_and_blind_eval_api import (
    BASE, _bound_runtime_pool, _configure_env, _sample_case_payload, _sha,
)


def item(asset, title=None):
    payload = _sample_case_payload(asset)
    if title is not None:
        payload['title'] = title
    return {'asset_kind': 'cases', 'asset_id': asset, 'version': '2',
            'content_sha256': _sha(payload), 'payload': payload, 'roles': ['theology_reviewer']}


def seed(database, body):
    packet = compute_role_ai_precheck(asset_kind='cases', asset_id=body['asset_id'], version='2',
                                     content_sha256=body['content_sha256'], payload=body['payload'],
                                     required_role='theology_reviewer')
    assert packet['hash_verified']
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('INSERT INTO public.sunday_school_ai_formation_review_work_orders '
                    '(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,'
                    'is_case_subset,ai_precheck_status,ai_precheck_flags_json,ai_precheck_sha256,ai_precheck_ran_at) '
                    'VALUES(%s,\'cases\',%s,%s,\'2\',%s,\'theology_reviewer\',TRUE,%s,%s,%s,NOW())',
                    (packet['slot_id'], body['asset_id'], make_btps_content_id('cases', body['asset_id']),
                     body['content_sha256'], packet['ai_precheck_status'], Json(packet['flags']),
                     packet['ai_precheck_sha256']))
        conn.commit()


def snapshot(database):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, key in [('sunday_school_ai_formation_review_work_orders', 'slot_id'),
                           ('sunday_school_ai_formation_audit', 'id')]:
            cur.execute(f'SELECT * FROM public.{table} ORDER BY {key}')
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('SYNC_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'images': images}), flush=True)
    return images


def sync(svc, actors, items):
    return svc['client'].post(BASE + '/qualification/work-orders/sync-and-precheck',
                              headers=actors['theology_reviewer'][1], json={'items': items})


@pytest.fixture(autouse=True)
def clean_owned_domain(qualification_index):
    yield
    with closing(qualification_index['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('DELETE FROM public.sunday_school_ai_formation_review_work_orders')
        cur.execute('DELETE FROM public.sunday_school_ai_formation_audit')
        conn.commit()


@pytest.mark.parametrize('shape', ['valid', 'partial-batch'])
def test_autocommit_sync_cannot_commit_work_order_or_audit_fragments(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    fresh = item('CASE-TX-NEW-' + uuid.uuid4().hex[:8].upper())
    items = [fresh]
    if shape == 'partial-batch':
        old = item('CASE-TX-OLD-' + uuid.uuid4().hex[:8].upper())
        seed(svc['operator_db'], old)
        items.append(item(old['asset_id'], 'Owned different payload'))
    before = snapshot(svc['operator_db'])
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('SYNC_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
        rejected = sync(svc, actors, items)
    after = snapshot(svc['operator_db'])
    print('SYNC_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Work-order sync requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = sync(svc, actors, [fresh])
    assert recovered.status_code == 200, recovered.text
    final = snapshot(svc['operator_db'])
    assert final['sunday_school_ai_formation_review_work_orders']['rows'] == before['sunday_school_ai_formation_review_work_orders']['rows'] + 1
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1


def test_explicit_transaction_sync_rolls_back_partial_batch_and_recovers(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    old = item('CASE-TX-OLD-' + uuid.uuid4().hex[:8].upper())
    fresh = item('CASE-TX-NEW-' + uuid.uuid4().hex[:8].upper())
    seed(svc['operator_db'], old)
    before = snapshot(svc['operator_db'])
    with _bound_runtime_pool(svc):
        rejected = sync(svc, actors, [fresh, item(old['asset_id'], 'Owned different payload')])
    after = snapshot(svc['operator_db'])
    assert rejected.status_code == 409, rejected.text
    assert after == before
    with _bound_runtime_pool(svc):
        recovered = sync(svc, actors, [fresh])
    final = snapshot(svc['operator_db'])
    print('SYNC_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'before': before, 'after': after, 'final': final}), flush=True)
    assert recovered.status_code == 200, recovered.text
    assert final['sunday_school_ai_formation_review_work_orders']['rows'] == before['sunday_school_ai_formation_review_work_orders']['rows'] + 1
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
