"""Bounded choice contracts and actual private PostgreSQL/loopback API checks.

These synthetic record tests do not publish content or qualify source scenarios.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import uuid

import pytest
from pydantic import ValidationError
from psycopg2.extras import Json

from ai_formation.contracts import (
    RecordType, ScenarioChoiceRequest, ScenarioSessionV1, validate_record_payload,
)
from backend.tests.native_auth.test_mobile_contract import (
    isolated_rate_limits, register, service,
)
from routers import ai_formation as formation


CHOICES = ('observe', 'pause', 'seek_help', 'repair', 'skip', 'complete', 'safety_interrupt')
SENTINEL = 'synthetic unstructured narrative must not become a choice'
BASE = '/api/v1/sunday-school/ai-formation'


def payload(history):
    return {'scenario_id': 'synthetic.choice.boundary', 'scenario_version': '1',
            'current_node_id': 'opening', 'choice_ids': history, 'status': 'active'}


@pytest.mark.parametrize('choice', CHOICES)
def test_existing_bounded_choices_keep_identical_record_and_request_values(choice):
    request = ScenarioChoiceRequest(choice=choice, expected_revision=1)
    normalized = validate_record_payload(RecordType.SCENARIO_SESSION, payload([choice]))
    assert request.choice == choice and normalized['choice_ids'] == [choice]
    assert normalized == ScenarioSessionV1.model_validate(payload([choice])).model_dump(mode='json')
    assert normalized['raw_free_text_persisted'] is False
    assert normalized['personality_profile_generated'] is False


@pytest.mark.parametrize('count', [0, 40])
def test_valid_history_length_boundaries_are_preserved(count):
    assert ScenarioSessionV1.model_validate(payload(['observe'] * count)).choice_ids == ['observe'] * count


@pytest.mark.parametrize('history', [[SENTINEL], ['unknown_choice'], [''], ['OBSERVE'], ['observe ']])
def test_unbounded_choice_history_is_rejected_by_shared_contract(history):
    with pytest.raises(ValidationError):
        validate_record_payload(RecordType.SCENARIO_SESSION, payload(history))


@pytest.mark.parametrize('history', [[False], [None], [{'choice': 'observe'}], ['observe'] * 41])
def test_history_types_and_original_maximum_remain_enforced(history):
    with pytest.raises(ValidationError):
        ScenarioSessionV1.model_validate(payload(history))


@pytest.fixture(scope='module')
def scenario_service(service):
    client, database, namespace = service
    root = Path(__file__).resolve().parents[2]
    with closing(database()) as conn, conn.cursor() as cursor:
        cursor.execute((root/'migrations/0238_sunday_school_ai_formation_batches_01_12.sql').read_text())
        cursor.execute((root/'migrations/0239_ai_formation_production_workflows.sql').read_text())
        conn.commit()
    formation.init_ai_formation_router(
        get_db=database, release_db=lambda conn: conn.close(),
        get_session_user=namespace['_get_session_user'], is_admin=namespace['_is_admin'])
    namespace['app'].include_router(formation.router)
    return client, database


@pytest.fixture
def actor(scenario_service, monkeypatch):
    client, database = scenario_service
    monkeypatch.setenv('SUNDAY_SCHOOL_AI_FORMATION_ENABLED', 'true')
    client.cookies.clear()
    response, account = register(client, 'bearer')
    assert response.status_code == 200
    headers = {'Authorization': 'Bearer ' + response.json()['token']}
    client.cookies.clear()
    try:
        yield client, database, account['email'], headers
    finally:
        client.cookies.clear()
        with closing(database()) as conn, conn.cursor() as cursor:
            cursor.execute('DELETE FROM sunday_school_ai_formation_audit WHERE actor_email=%s', (account['email'],))
            cursor.execute('DELETE FROM sunday_school_ai_formation_records WHERE email=%s', (account['email'],))
            conn.commit()


def postimage(database, email):
    with closing(database()) as conn, conn.cursor() as cursor:
        cursor.execute('SELECT pg_backend_pid()')
        pid = cursor.fetchone()[0]
        cursor.execute('SELECT id::text,payload_json,payload_hash,status,revision FROM '
                       'sunday_school_ai_formation_records WHERE email=%s ORDER BY id', (email,))
        rows = cursor.fetchall()
        cursor.execute('SELECT id,action,resource_id FROM sunday_school_ai_formation_audit '
                       'WHERE actor_email=%s ORDER BY id', (email,))
        audits = cursor.fetchall()
    assert pid > 0
    digest = hashlib.sha256(json.dumps([rows, audits], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    print('SCENARIO_BOUNDARY_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'sha256': digest,
          'record_rows': len(rows), 'audit_rows': len(audits)}), flush=True)
    return rows, audits


@pytest.mark.parametrize('history', [[SENTINEL], ['unknown_choice']])
def test_native_generic_create_rejects_unbounded_history_without_writes(actor, history):
    client, database, email, headers = actor
    before = postimage(database, email)
    response = client.post(BASE+'/records', headers=headers, json={
        'record_type': 'scenario_session', 'payload': payload(history),
        'idempotency_key': 'choice-create-'+uuid.uuid4().hex, 'retention_days': 1})
    after = postimage(database, email)
    assert response.status_code == 422
    assert SENTINEL not in response.text and 'unknown_choice' not in response.text
    assert after == before == ([], [])


@pytest.mark.parametrize('history', [[SENTINEL], ['unknown_choice']])
def test_native_generic_patch_rejects_unbounded_history_and_rolls_back(actor, history):
    client, database, email, headers = actor
    created = client.post(BASE+'/records', headers=headers, json={
        'record_type': 'scenario_session', 'payload': payload(['observe']),
        'idempotency_key': 'choice-patch-'+uuid.uuid4().hex, 'retention_days': 1})
    assert created.status_code == 201
    before = postimage(database, email)
    response = client.patch(BASE+'/records/'+created.json()['record']['id'], headers=headers,
                            json={'expected_revision': 1, 'payload': payload(history)})
    after = postimage(database, email)
    assert response.status_code == 422
    assert SENTINEL not in response.text and 'unknown_choice' not in response.text
    assert after == before


def test_native_generic_valid_choices_retain_hash_revision_and_audit(actor):
    client, database, email, headers = actor
    created = client.post(BASE+'/records', headers=headers, json={
        'record_type': 'scenario_session', 'payload': payload(list(CHOICES)),
        'idempotency_key': 'choice-valid-'+uuid.uuid4().hex, 'retention_days': 1})
    assert created.status_code == 201
    updated = client.patch(BASE+'/records/'+created.json()['record']['id'], headers=headers,
                           json={'expected_revision': 1, 'payload': payload(['observe'] * 40)})
    assert updated.status_code == 200
    rows, audits = postimage(database, email)
    expected = validate_record_payload(RecordType.SCENARIO_SESSION, payload(['observe'] * 40))
    expected_hash = hashlib.sha256(json.dumps(expected, ensure_ascii=False, sort_keys=True,
                                            separators=(',', ':')).encode()).hexdigest()
    assert len(rows) == 1 and rows[0][1] == expected and rows[0][2] == expected_hash
    assert rows[0][3:] == ('active', 2)
    assert [r[1] for r in audits] == ['record.created', 'record.updated']


@pytest.mark.parametrize('history', [[SENTINEL], ['observe'] * 40])
def test_native_existing_or_full_history_returns_conflict_without_mutation(actor, history):
    """Retain legacy data or a full history; never normalize it by discarding choices."""
    client, database, email, headers = actor
    legacy = {**payload(history), 'version': '1.0.0',
              'raw_free_text_persisted': False, 'personality_profile_generated': False}
    digest = hashlib.sha256(json.dumps(legacy, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode()).hexdigest()
    record_id = str(uuid.uuid4())
    with closing(database()) as conn, conn.cursor() as cursor:
        cursor.execute('INSERT INTO sunday_school_ai_formation_records '
                       '(id,tenant_id,email,record_type,schema_version,payload_json,payload_hash,'
                       'status,revision,idempotency_key,retention_until) '
                       "VALUES(%s,%s,%s,'scenario_session','1.0.0',%s,%s,'active',1,%s,NOW()+INTERVAL '1 day')",
                       (record_id, 'personal:'+email, email, Json(legacy), digest,
                        'choice-historical-'+uuid.uuid4().hex))
        conn.commit()
    before = postimage(database, email)
    response = client.post(BASE+'/scenarios/sessions/'+record_id+'/choices', headers=headers,
                           json={'choice': 'observe', 'expected_revision': 1})
    after = postimage(database, email)
    assert response.status_code == 409
    assert response.json()['detail'] == 'Stored scenario history cannot accept this choice'
    assert SENTINEL not in response.text
    assert after == before
