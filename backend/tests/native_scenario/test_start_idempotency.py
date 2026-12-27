"""Actual scenario-start HTTP/PG arbitration on explicitly synthetic fixture content."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import time
import uuid

import httpx
import pytest
from psycopg2.extras import Json

from test_record_idempotency import insertion_gate, image
from test_choice_boundary import (
    BASE, actor, isolated_rate_limits, register, scenario_service, service,
)


@pytest.fixture
def prepared(actor):
    client, database, email, headers = actor
    context = {'role': 'learner', 'age_band': 'adult', 'locale': 'zh-CN',
               'goals': ['ai_discernment'], 'accessibility_needs': [],
               'device_context': 'prefer_not_to_say',
               'consent': {'data_minimization_accepted': True,
                           'guardian_confirmed': None, 'pastoral_followup_allowed': False}}
    saved = client.post(BASE+'/records', headers=headers, json={
        'record_type': 'learner_context', 'payload': context,
        'idempotency_key': 'start-context-'+uuid.uuid4().hex, 'retention_days': 1})
    assert saved.status_code == 201
    nonce = uuid.uuid4().hex
    scenarios = [{'id': 'synthetic-'+nonce+'-'+str(i), 'title': 'Synthetic concurrency fixture',
                  'trigger': 'Synthetic test only', 'formation_tension': 'Synthetic test only',
                  'safe_outcomes': ['observe'], 'audience': ['adult']} for i in range(2)]
    content = {'scenarios': scenarios}
    canonical = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256(canonical.encode('utf-8')).hexdigest()
    content_id = 'synthetic-start-'+nonce
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('INSERT INTO sunday_school_ai_formation_content '
                    '(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,'
                    'content_json,content_sha256,created_by,published_at) '
                    "VALUES(%s,'10','scenario-runtime-scenarios.seed','1.0.0','PRODUCT_DEFAULT',"
                    "'approved',%s,%s,%s,%s,NOW())",
                    (content_id, Json(['adult']), Json(content), digest, email))
        conn.commit()
    try:
        # The fixture flag is not human approval or source-content qualification.
        available = client.get(BASE+'/scenarios', headers=headers)
        assert available.status_code == 200
        assert {x['id'] for x in available.json()['scenarios']} == {s['id'] for s in scenarios}
        yield client, database, email, headers, [s['id'] for s in scenarios]
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('DELETE FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s',
                        (content_id, '1.0.0'))
            conn.commit()


def start_body(key, scenario):
    return {'scenario_id': scenario, 'idempotency_key': key, 'retention_days': 1}


@pytest.mark.parametrize('same_scenario', [True, False])
def test_overlapping_scenario_starts_use_one_record_and_audit(prepared, same_scenario):
    client, database, email, headers, scenarios = prepared
    key = 'start-race-'+uuid.uuid4().hex
    before = image(database, email, key)
    url = client.base_url
    assert url.host == '127.0.0.1' and url.port > 0 and url.scheme == 'http'

    def submit(scenario):
        with httpx.Client(base_url=str(url), timeout=5) as independent:
            return independent.post(BASE+'/scenarios/sessions', headers=headers,
                                    json=start_body(key, scenario))

    with insertion_gate(database, email, key) as (connection, blocker, release):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, scenarios[0]),
                       pool.submit(submit, scenarios[0] if same_scenario else scenarios[1])]
            try:
                deadline = time.monotonic()+2
                waiting = []
                while time.monotonic() < deadline:
                    with connection.cursor() as cur:
                        cur.execute("SELECT DISTINCT w.pid FROM pg_locks w JOIN pg_locks b "
                                    "ON w.locktype=b.locktype AND w.database IS NOT DISTINCT FROM b.database "
                                    "AND w.classid IS NOT DISTINCT FROM b.classid "
                                    "AND w.objid IS NOT DISTINCT FROM b.objid "
                                    "AND w.objsubid IS NOT DISTINCT FROM b.objsubid "
                                    "WHERE b.pid=%s AND b.locktype='advisory' AND b.granted "
                                    "AND NOT w.granted AND w.pid<>b.pid ORDER BY w.pid", (blocker,))
                        waiting = [r[0] for r in cur.fetchall()]
                    if len(waiting) == 2:
                        break
                    time.sleep(.01)
                assert len(waiting) == len(set(waiting)) == 2 and all(p > 0 and p != blocker for p in waiting)
                print('START_IDEMPOTENCY_OVERLAP '+json.dumps({'blocker_pid': blocker,
                      'waiting_backend_pids': waiting}), flush=True)
            finally:
                release()
            responses = [future.result(timeout=5) for future in futures]
    after = image(database, email, key)
    assert sorted(r.status_code for r in responses) == ([201, 201] if same_scenario else [201, 409])
    assert len(after[0]) == 1 and after[0][0][4:] == ('active', 1, None)
    assert after[1][:len(before[1])] == before[1] and len(after[1]) == len(before[1])+1
    assert after[1][-1][1:] == ('scenario.started', after[0][0][0])
    created = next(r for r in responses if r.status_code == 201 and not r.json()['idempotentReplay'])
    assert created.json()['session']['id'] == after[0][0][0]
    assert created.json()['session']['payload_json'] == after[0][0][2]
    if same_scenario:
        assert sorted(r.json()['idempotentReplay'] for r in responses) == [False, True]
        assert {r.json()['session']['id'] for r in responses} == {after[0][0][0]}


@pytest.mark.parametrize('same_scenario', [True, False])
def test_deleted_scenario_key_remains_consumed(prepared, same_scenario):
    client, database, email, headers, scenarios = prepared
    key = 'start-deleted-'+uuid.uuid4().hex
    created = client.post(BASE+'/scenarios/sessions', headers=headers, json=start_body(key, scenarios[0]))
    assert created.status_code == 201
    removed = client.delete(BASE+'/records/'+created.json()['session']['id'], headers=headers)
    assert removed.status_code == 200
    before = image(database, email, key)
    response = client.post(BASE+'/scenarios/sessions', headers=headers,
                           json=start_body(key, scenarios[0] if same_scenario else scenarios[1]))
    assert response.status_code == 409
    assert response.json()['detail'] == 'Idempotency key is unavailable'
    assert image(database, email, key) == before


@pytest.mark.parametrize('same_scenario', [True, False])
def test_serial_scenario_start_replay_or_conflict_preserves_state(prepared, same_scenario):
    client, database, email, headers, scenarios = prepared
    key = 'start-serial-'+uuid.uuid4().hex
    created = client.post(BASE+'/scenarios/sessions', headers=headers, json=start_body(key, scenarios[0]))
    assert created.status_code == 201
    before = image(database, email, key)
    response = client.post(BASE+'/scenarios/sessions', headers=headers,
                           json=start_body(key, scenarios[0] if same_scenario else scenarios[1]))
    assert response.status_code == (201 if same_scenario else 409)
    if same_scenario:
        assert response.json()['idempotentReplay'] is True
        assert response.json()['session']['id'] == created.json()['session']['id']
    assert image(database, email, key) == before
