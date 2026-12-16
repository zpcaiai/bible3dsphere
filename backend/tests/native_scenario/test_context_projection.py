"""Real HTTP/PG audience-projection checks on task-owned synthetic contexts."""
from contextlib import closing
import hashlib
import json
import uuid

import pytest
from psycopg2.extras import Json

from test_choice_boundary import (
    BASE, actor, isolated_rate_limits, register, scenario_service, service,
)

SENTINEL = 'synthetic-invalid-age-sentinel'


def context(age='adult', role='learner'):
    return {'role': role, 'age_band': age, 'locale': 'zh-CN',
            'goals': ['ai_discernment'], 'accessibility_needs': [],
            'device_context': 'prefer_not_to_say',
            'consent': {'data_minimization_accepted': True,
                        'guardian_confirmed': True if age != 'adult' else None,
                        'pastoral_followup_allowed': False}}


def save(client, headers, data):
    response = client.post(BASE+'/records', headers=headers, json={
        'record_type': 'learner_context', 'payload': data,
        'idempotency_key': 'context-projection-'+uuid.uuid4().hex, 'retention_days': 1})
    assert response.status_code == 201
    return response.json()['record']['id']


def replace(database, email, record_id, data, *, newest=False, canonical_alias=False):
    digest = hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode()).hexdigest()
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE sunday_school_ai_formation_records SET payload_json=%s,payload_hash=%s,'
                    "updated_at=CASE WHEN %s THEN NOW()+INTERVAL '1 second' ELSE updated_at END,"
                    "record_type=CASE WHEN %s THEN 'legacy-profile' ELSE record_type END,"
                    "schema_name=CASE WHEN %s THEN 'learner-context' ELSE schema_name END "
                    'WHERE id=%s AND tenant_id=%s AND email=%s',
                    (Json(data), digest, newest, canonical_alias, canonical_alias,
                     record_id, 'personal:'+email, email))
        assert cur.rowcount == 1
        conn.commit()


def image(database, email):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        cur.execute('SELECT row_to_json(r) FROM sunday_school_ai_formation_records r '
                    'WHERE tenant_id=%s AND email=%s ORDER BY id', ('personal:'+email, email))
        records = [r[0] for r in cur.fetchall()]
        cur.execute('SELECT row_to_json(a) FROM sunday_school_ai_formation_audit a '
                    'WHERE tenant_id=%s AND email=%s ORDER BY id', ('personal:'+email, email))
        audits = [r[0] for r in cur.fetchall()]
        cur.execute('SELECT row_to_json(c) FROM sunday_school_ai_formation_content c '
                    'WHERE created_by=%s ORDER BY id,version', (email,))
        contents = [r[0] for r in cur.fetchall()]
    digest = hashlib.sha256(json.dumps([records, audits, contents], ensure_ascii=False,
                                      sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    assert pid > 0
    print('CONTEXT_PROJECTION_POSTIMAGE '+json.dumps({'backend_pid': pid, 'sha256': digest,
          'record_rows': len(records), 'audit_rows': len(audits), 'content_rows': len(contents)}), flush=True)
    return records, audits, contents


@pytest.fixture
def prepared(actor):
    client, database, email, headers = actor
    nonce = uuid.uuid4().hex
    scenarios = [{'id': 'projection-'+nonce+'-'+audience, 'title': 'Synthetic audience fixture',
                  'trigger': 'Synthetic fixture only', 'formation_tension': 'Synthetic fixture only',
                  'safe_outcomes': ['observe'], 'audience': [audience]}
                 for audience in ['adult', 'elementary']]
    content = {'scenarios': scenarios}
    digest = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    content_id = 'projection-content-'+nonce
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('INSERT INTO sunday_school_ai_formation_content '
                    '(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,'
                    'content_json,content_sha256,created_by,published_at) '
                    "VALUES(%s,'10','scenario-runtime-scenarios.seed','1.0.0','PRODUCT_DEFAULT',"
                    "'approved',%s,%s,%s,%s,NOW())",
                    (content_id, Json(['0_6','7_12','13_15','16_18','adult']), Json(content), digest, email))
        conn.commit()
    try:
        # Fixture activation is not human review or source-content qualification.
        yield client, database, email, headers, {s['audience'][0]: s['id'] for s in scenarios}, content_id
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('DELETE FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s',
                        (content_id, '1.0.0'))
            conn.commit()


def request(client, headers, ids, route):
    if route == 'start':
        return client.post(BASE+'/scenarios/sessions', headers=headers, json={
            'scenario_id': ids['adult'], 'idempotency_key': 'projection-start-'+uuid.uuid4().hex,
            'retention_days': 1})
    return client.get(BASE+('/content' if route == 'content' else '/scenarios'), headers=headers)


@pytest.mark.parametrize('route,age,role', [
    pytest.param(route, SENTINEL, 'learner', id=route+'-bad-age')
    for route in ['content','scenarios','start']
] + [
    pytest.param(route, 'adult', 'elementary', id=route+'-bad-role')
    for route in ['content','scenarios','start']
])
def test_invalid_saved_audience_conflicts_without_exposure_or_writes(prepared, route, age, role):
    client, database, email, headers, ids, _ = prepared
    record_id = save(client, headers, context())
    replace(database, email, record_id, context(age, role))
    before = image(database, email)
    response = request(client, headers, ids, route)
    after = image(database, email)
    assert response.status_code == 409
    assert response.json()['detail'] == 'Stored learner audience requires correction'
    assert SENTINEL not in response.text and 'projection-content-' not in response.text
    assert after == before


def exercise_valid(prepared, age):
    client, database, email, headers, ids, content_id = prepared
    before = image(database, email)
    content = client.get(BASE+'/content', headers=headers)
    assert content.status_code == 200 and content.json()['contextRequired'] is False
    assert content.json()['ageBand'] == age
    assert [row['id'] for row in content.json()['content']] == [content_id]
    listed = client.get(BASE+'/scenarios', headers=headers)
    assert listed.status_code == 200 and listed.json()['contextRequired'] is False
    expected = [ids['elementary']] if age in {'0_6','7_12'} else [ids['adult']] if age == 'adult' else []
    assert [row['id'] for row in listed.json()['scenarios']] == expected
    started = client.post(BASE+'/scenarios/sessions', headers=headers, json={
        'scenario_id': expected[0] if expected else ids['adult'],
        'idempotency_key': 'projection-valid-'+uuid.uuid4().hex, 'retention_days': 1})
    after = image(database, email)
    if expected:
        assert started.status_code == 201 and started.json()['session']['payload_json']['scenario_id'] == expected[0]
        assert len(after[0]) == len(before[0])+1 and len(after[1]) == len(before[1])+1
        by_id = {row['id']: row for row in after[0]}
        assert all(by_id[row['id']] == row for row in before[0])
        assert after[1][:-1] == before[1] and after[1][-1]['action'] == 'scenario.started'
        assert after[2] == before[2]
    else:
        assert started.status_code == 404 and after == before


@pytest.mark.parametrize('age,role', [
    ('0_6','learner'),('7_12','parent'),('13_15','teacher'),('16_18','pastor'),('adult','guardian'),
])
def test_canonical_age_and_role_values_keep_read_and_start_behavior(prepared, age, role):
    client, _, _, headers, _, _ = prepared
    save(client, headers, context(age, role))
    exercise_valid(prepared, age)


def test_camel_case_schema_alias_remains_readable(prepared):
    client, database, email, headers, _, _ = prepared
    record_id = save(client, headers, context())
    data = context()
    data['ageBand'] = data.pop('age_band')
    replace(database, email, record_id, data, canonical_alias=True)
    exercise_valid(prepared, 'adult')


def test_legacy_missing_role_retains_learner_default(prepared):
    client, database, email, headers, _, _ = prepared
    record_id = save(client, headers, context())
    data = context()
    del data['role']
    replace(database, email, record_id, data)
    exercise_valid(prepared, 'adult')


def test_missing_context_keeps_existing_empty_and_conflict_responses(prepared):
    client, database, email, headers, ids, _ = prepared
    before = image(database, email)
    for route, key in [('content','content'),('scenarios','scenarios')]:
        response = request(client, headers, ids, route)
        assert response.status_code == 200 and response.json()['contextRequired'] is True
        assert response.json()[key] == []
    response = request(client, headers, ids, 'start')
    assert response.status_code == 409
    assert response.json()['detail'] == 'Saved learner context is required before scenarios'
    assert image(database, email) == before


def test_latest_invalid_context_does_not_fall_back_to_older_valid_context(prepared):
    client, database, email, headers, ids, _ = prepared
    save(client, headers, context())
    newest = save(client, headers, context())
    replace(database, email, newest, context(SENTINEL), newest=True)
    before = image(database, email)
    response = request(client, headers, ids, 'scenarios')
    assert response.status_code == 409
    assert response.json()['detail'] == 'Stored learner audience requires correction'
    assert image(database, email) == before


def test_invalid_other_owner_context_does_not_block_current_owner(prepared):
    client, database, email, headers, _, _ = prepared
    save(client, headers, context())
    client.cookies.clear()
    registered, account = register(client, 'bearer')
    assert registered.status_code == 200
    other = {'Authorization': 'Bearer '+registered.json()['token']}
    client.cookies.clear()
    try:
        record_id = save(client, other, context())
        replace(database, account['email'], record_id, context(SENTINEL), newest=True)
        exercise_valid(prepared, 'adult')
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE actor_email=%s', (account['email'],))
            cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE email=%s', (account['email'],))
            conn.commit()


def test_deleted_invalid_context_does_not_shadow_active_context(prepared):
    client, database, email, headers, _, _ = prepared
    save(client, headers, context())
    deleted = save(client, headers, context())
    response = client.delete(BASE+'/records/'+deleted, headers=headers)
    assert response.status_code == 200
    replace(database, email, deleted, context(SENTINEL), newest=True)
    exercise_valid(prepared, 'adult')


@pytest.mark.parametrize('changed_field', ['payload', 'digest'])
def test_legacy_seed_digest_protects_catalog_start_and_choice(prepared, changed_field):
    client, database, email, headers, ids, content_id = prepared
    save(client, headers, context())
    start_path = BASE+'/scenarios/sessions'
    start_body = {'scenario_id': ids['adult'], 'idempotency_key': 'seed-start-'+uuid.uuid4().hex, 'retention_days': 1}
    opened = client.post(start_path, headers=headers, json=start_body)
    assert opened.status_code == 201, opened.text
    choice_path = start_path+'/'+opened.json()['session']['id']+'/choices'
    fresh_body = dict(start_body, idempotency_key='seed-corruption-'+uuid.uuid4().hex)

    def replace_seed(payload, digest):
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('UPDATE sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s '
                        'WHERE id=%s AND version=%s', (Json(payload), digest, content_id, '1.0.0'))
            assert cur.rowcount == 1
            conn.commit()

    _, _, contents = image(database, email)
    assert len(contents) == 1
    payload, digest = contents[0]['content_json'], contents[0]['content_sha256']
    changed = {'scenarios': [dict(scenario, title='Unapproved seed replacement') for scenario in payload['scenarios']]}
    changed_digest = hashlib.sha256(json.dumps(changed, ensure_ascii=False, sort_keys=True,
                                              separators=(',', ':')).encode()).hexdigest()
    assert changed_digest != digest
    if changed_field == 'payload':
        replace_seed(changed, digest)
    else:
        replace_seed(payload, changed_digest)

    before = image(database, email)
    responses = [
        client.get(BASE+'/scenarios', headers=headers),
        client.post(start_path, headers=headers, json=fresh_body),
        client.post(choice_path, headers=headers, json={'choice': 'observe', 'expected_revision': 1}),
    ]
    after = image(database, email)
    statuses = [response.status_code for response in responses]
    print('LEGACY_SEED_INTEGRITY ' + json.dumps({
        'field': changed_field, 'statuses': statuses, 'unchanged': after == before,
        'record_delta': len(after[0])-len(before[0]), 'audit_delta': len(after[1])-len(before[1]),
    }), flush=True)
    assert statuses == [409, 409, 409]
    assert all(response.json() == {'detail': 'Scenario is no longer available for this learner'}
               for response in responses)
    assert after == before

    skipped = client.post(choice_path, headers=headers, json={'choice': 'skip', 'expected_revision': 1})
    assert skipped.status_code == 200 and skipped.json()['session']['status'] == 'completed'
    replace_seed(payload, digest)
    listed = client.get(BASE+'/scenarios', headers=headers)
    assert listed.status_code == 200
    assert [scenario['id'] for scenario in listed.json()['scenarios']] == [ids['adult']]
    recovered = client.post(start_path, headers=headers, json=fresh_body)
    assert recovered.status_code == 201 and recovered.json()['idempotentReplay'] is False


@pytest.mark.parametrize('retirement', ['rollback', 'commit'])
def test_legacy_seed_retirement_fences_session_writes(prepared, retirement):
    client, database, email, headers, ids, content_id = prepared
    save(client, headers, context())
    start_path = BASE+'/scenarios/sessions'
    start_body = {'scenario_id': ids['adult'], 'idempotency_key': 'legacy-lock-'+uuid.uuid4().hex, 'retention_days': 1}
    opened = client.post(start_path, headers=headers, json=start_body)
    assert opened.status_code == 201, opened.text
    choice_path = start_path+'/'+opened.json()['session']['id']+'/choices'
    choice = {'choice': 'observe', 'expected_revision': 1}
    fresh_body = dict(start_body, idempotency_key='legacy-lock-fresh-'+uuid.uuid4().hex)
    before = image(database, email)

    with closing(database()) as writer, writer.cursor() as cur:
        cur.execute('UPDATE sunday_school_ai_formation_content SET retired_at=clock_timestamp() '
                    'WHERE id=%s AND version=%s AND retired_at IS NULL RETURNING pg_backend_pid()',
                    (content_id, '1.0.0'))
        lock_pid, = cur.fetchone()
        assert lock_pid > 0
        responses = [
            client.post(start_path, headers=headers, json=fresh_body),
            client.post(start_path, headers=headers, json=start_body),
            client.post(choice_path, headers=headers, json=choice),
        ]
        after = image(database, email)
        statuses = [response.status_code for response in responses]
        print('LEGACY_PUBLICATION_LOCK ' + json.dumps({
            'field': retirement, 'lock_pid': lock_pid, 'statuses': statuses, 'unchanged': after == before,
            'record_delta': len(after[0])-len(before[0]), 'audit_delta': len(after[1])-len(before[1]),
        }), flush=True)
        assert statuses == [409, 409, 409]
        assert all(response.json() == {'detail': 'Scenario is no longer available for this learner'}
                   for response in responses)
        assert after == before
        if retirement == 'commit':
            writer.commit()
        else:
            writer.rollback()

    if retirement == 'commit':
        retired = image(database, email)
        assert client.post(start_path, headers=headers, json=fresh_body).status_code == 404
        assert client.post(choice_path, headers=headers, json=choice).status_code == 409
        assert image(database, email) == retired
        skipped = client.post(choice_path, headers=headers, json=dict(choice, choice='skip'))
        assert skipped.status_code == 200 and skipped.json()['session']['status'] == 'completed'
    else:
        replayed = client.post(start_path, headers=headers, json=start_body)
        assert replayed.status_code == 201 and replayed.json()['idempotentReplay'] is True
        assert replayed.json()['session']['id'] == opened.json()['session']['id']
        assert client.post(choice_path, headers=headers, json=choice).status_code == 200
        recovered = client.post(start_path, headers=headers, json=fresh_body)
        assert recovered.status_code == 201 and recovered.json()['idempotentReplay'] is False
