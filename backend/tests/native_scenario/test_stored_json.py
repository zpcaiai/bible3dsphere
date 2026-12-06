"""Real HTTP and private PostgreSQL checks for malformed stored scenario JSON."""
from contextlib import closing
import hashlib
import json
import uuid

import pytest
from psycopg2.extras import Json

from test_choice_boundary import (
    BASE, actor, isolated_rate_limits, payload, register, scenario_service, service,
)

SENTINEL = 'synthetic private malformed JSON sentinel'
MALFORMED = [
    pytest.param(None, id='root-null'),
    pytest.param(False, id='root-bool'),
    pytest.param(17, id='root-int'),
    pytest.param(SENTINEL, id='root-string'),
    pytest.param([[k, v] for k, v in payload([]).items()], id='root-pairs'),
    pytest.param(payload(None), id='history-null'),
    pytest.param(payload(False), id='history-bool'),
    pytest.param(payload(17), id='history-int'),
    pytest.param(payload({}), id='history-object'),
]


def store(client, database, email, headers, stored):
    response = client.post(BASE+'/records', headers=headers, json={
        'record_type': 'scenario_session', 'payload': payload([]),
        'idempotency_key': 'stored-json-'+uuid.uuid4().hex, 'retention_days': 1})
    assert response.status_code == 201
    record_id = response.json()['record']['id']
    digest = hashlib.sha256(json.dumps(stored, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode()).hexdigest()
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE sunday_school_ai_formation_records SET payload_json=%s,payload_hash=%s '
                    'WHERE id=%s AND tenant_id=%s AND email=%s AND revision=1',
                    (Json(stored), digest, record_id, 'personal:'+email, email))
        assert cur.rowcount == 1
        conn.commit()
    return record_id


def image(database, email, record_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        cur.execute('SELECT row_to_json(r) FROM sunday_school_ai_formation_records r '
                    'WHERE tenant_id=%s AND email=%s AND id=%s', ('personal:'+email, email, record_id))
        rows = [r[0] for r in cur.fetchall()]
        cur.execute('SELECT row_to_json(a) FROM sunday_school_ai_formation_audit a '
                    'WHERE tenant_id=%s AND email=%s ORDER BY id', ('personal:'+email, email))
        audits = [r[0] for r in cur.fetchall()]
    digest = hashlib.sha256(json.dumps([rows, audits], ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode()).hexdigest()
    assert pid > 0
    print('STORED_JSON_POSTIMAGE '+json.dumps({'backend_pid': pid, 'sha256': digest,
          'record_rows': len(rows), 'audit_rows': len(audits)}), flush=True)
    return rows, audits


@pytest.mark.parametrize('stored', MALFORMED)
def test_malformed_stored_json_returns_conflict_without_coercion(actor, stored):
    client, database, email, headers = actor
    record_id = store(client, database, email, headers, stored)
    before = image(database, email, record_id)
    response = client.post(BASE+'/scenarios/sessions/'+record_id+'/choices', headers=headers,
                           json={'choice': 'observe', 'expected_revision': 1})
    after = image(database, email, record_id)
    assert response.status_code == 409
    assert response.json()['detail'] == 'Stored scenario history cannot accept this choice'
    assert SENTINEL not in response.text
    assert before == after
    assert before[0][0]['payload_json'] == stored
    assert before[0][0]['revision'] == 1 and len(before[1]) == 1


@pytest.mark.parametrize('stored,expected,length', [
    pytest.param(payload([]), 200, 1, id='valid-empty'),
    pytest.param({k: v for k, v in payload([]).items() if k != 'choice_ids'},
                 200, 1, id='valid-missing-history'),
    pytest.param(payload(['observe'] * 39), 200, 40, id='valid-39'),
    pytest.param(payload(['observe'] * 40), 409, 40, id='full-40'),
])
def test_valid_and_full_stored_history_keeps_existing_behavior(actor, stored, expected, length):
    client, database, email, headers = actor
    record_id = store(client, database, email, headers, stored)
    before = image(database, email, record_id)
    response = client.post(BASE+'/scenarios/sessions/'+record_id+'/choices', headers=headers,
                           json={'choice': 'observe', 'expected_revision': 1})
    after = image(database, email, record_id)
    assert response.status_code == expected
    if expected == 200:
        assert len(response.json()['session']['payload_json']['choice_ids']) == length
        assert after[0][0]['revision'] == 2 and len(after[1]) == len(before[1])+1
        assert after[1][-1]['action'] == 'scenario.observe'
    else:
        assert response.json()['detail'] == 'Stored scenario history cannot accept this choice'
        assert before == after
