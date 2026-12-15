"""Real learner-route controls for unknown practice-case review status."""
from contextlib import closing
import json
import uuid

from psycopg2.extras import Json
import pytest

from test_btps_case_runtime_adapter import (
    BASE, UNAVAILABLE, _configure_env, _digest, _inserted_case_row, _synthetic_approved_case,
    actors, case_runtime_service, isolated_rate_limits, scenario_service, service,
)


@pytest.mark.parametrize('defect', ['missing', 'unrecognized', 'non_string'])
def test_learner_routes_require_explicit_case_approval(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, defect
):
    client, database, _, _ = case_runtime_service
    team, (publisher, _), learners = actors
    _configure_env(monkeypatch, team, publisher)
    email, headers, _ = learners['adult_learner']
    case_id = 'SYN-STATE-' + uuid.uuid4().hex[:10].upper()
    scenario = case_id.lower()
    content_id = 'curriculum.batch10.case.' + scenario
    approved = _synthetic_approved_case(case_id)
    submitted = dict(approved)
    if defect == 'missing':
        del submitted['review_status']
    else:
        submitted['review_status'] = 'REVIEW_IN_PROGRESS' if defect == 'unrecognized' else True
    start_key = 'review-state-start-' + uuid.uuid4().hex
    rejected_key = 'review-state-reject-' + uuid.uuid4().hex

    def snapshot():
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('SELECT pg_backend_pid()')
            pid = cur.fetchone()[0]
            cur.execute(
                'SELECT id::text,revision,payload_hash,status FROM sunday_school_ai_formation_records '
                'WHERE email=%s AND idempotency_key IN (%s,%s) ORDER BY id::text',
                (email, start_key, rejected_key),
            )
            return pid, cur.fetchall()

    with _inserted_case_row(database, content_id=content_id, version='1', payload=approved,
                            review_status='approved', published=True) as (row_id, version, _):
        initial = client.post(f'{BASE}/scenarios/sessions', headers=headers,
                              json={'scenario_id': scenario, 'idempotency_key': start_key, 'retention_days': 7})
        assert initial.status_code == 201, initial.text
        session = initial.json()['session']['id']
        try:
            _, before = snapshot()
            assert len(before) == 1 and before[0][0] == session
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('UPDATE sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s '
                            'WHERE id=%s AND version=%s', (Json(submitted), _digest(submitted), row_id, version))
                assert cur.rowcount == 1
                conn.commit()
            responses = [
                client.get(f'{BASE}/scenarios', headers=headers),
                client.post(f'{BASE}/scenarios/sessions', headers=headers,
                            json={'scenario_id': scenario, 'idempotency_key': rejected_key, 'retention_days': 7}),
                client.post(f'{BASE}/scenarios/sessions/{session}/choices', headers=headers,
                            json={'choice': 'observe', 'expected_revision': 1}),
            ]
            assert [response.status_code for response in responses] == [409, 409, 409]
            assert all(response.json() == {'detail': UNAVAILABLE} for response in responses)
            pid, after = snapshot()
            assert pid > 0 and after == before
            print('GOV06_CASE_POSTIMAGE ' + json.dumps(
                {'label': 'review_status_' + defect, 'backend_pid': pid, 'sha256': _digest(after),
                 'session_count': len(after), 'revision': after[0][1]}, sort_keys=True), flush=True)
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE resource_id IN '
                            '(SELECT id::text FROM sunday_school_ai_formation_records '
                            'WHERE email=%s AND idempotency_key IN (%s,%s))', (email, start_key, rejected_key))
                cur.execute('DELETE FROM sunday_school_ai_formation_records '
                            'WHERE email=%s AND idempotency_key IN (%s,%s)', (email, start_key, rejected_key))
                conn.commit()
