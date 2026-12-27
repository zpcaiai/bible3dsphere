"""Real HTTP/PG managed continuation checks; fixture flags are not human approval."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
import uuid

import httpx
import pytest
from psycopg2.extras import Json

from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import prepared, context, save, replace, image
from test_context_transaction_lock import BUSY, update_gate, observe_wait, modes, scope_key

UNAVAILABLE = 'Scenario is no longer available for this learner'


@pytest.fixture
def managed(prepared):
    client, database, email, headers, ids, content_id = prepared
    context_id = save(client, headers, context('7_12'))
    response = client.post(BASE+'/scenarios/sessions', headers=headers, json={
        'scenario_id': ids['elementary'], 'idempotency_key': 'managed-'+uuid.uuid4().hex, 'retention_days': 1})
    assert response.status_code == 201
    session_id = response.json()['session']['id']
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT batch_id FROM sunday_school_ai_formation_records WHERE id=%s AND email=%s',
                    (session_id, email))
        assert cur.fetchone()[0] == '10'
    return (*prepared, context_id, session_id)


def choose(values, choice='observe', revision=1):
    client, _, _, headers, _, _, _, session_id = values
    return client.post(BASE+'/scenarios/sessions/'+session_id+'/choices', headers=headers,
                       json={'choice': choice, 'expected_revision': revision})


def add_version(database, content_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('INSERT INTO sunday_school_ai_formation_content '
                    '(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,'
                    'content_json,content_sha256,created_by,published_at) '
                    "SELECT id,batch_id,content_kind,'2.0.0',authority_level,'approved',age_bands_json,"
                    'content_json,content_sha256,created_by,NOW()+INTERVAL \'1 second\' '
                    "FROM sunday_school_ai_formation_content WHERE id=%s AND version='1.0.0'", (content_id,))
        assert cur.rowcount == 1
        conn.commit()


@contextmanager
def changed(values, kind):
    client, database, email, headers, _, content_id, context_id, _ = values
    extra_version = False
    try:
        if kind == 'context_deleted':
            response = client.delete(BASE+'/records/'+context_id, headers=headers)
            assert response.status_code == 200
        elif kind == 'consent_withdrawn':
            denied = context('7_12')
            denied['consent']['guardian_confirmed'] = False
            replace(database, email, context_id, denied)
        elif kind == 'age_changed':
            response = client.patch(BASE+'/records/'+context_id, headers=headers,
                                    json={'payload': context('adult'), 'expected_revision': 1})
            assert response.status_code == 200
        else:
            with closing(database()) as conn, conn.cursor() as cur:
                if kind in {'retired','version_replaced'}:
                    cur.execute("UPDATE sunday_school_ai_formation_content SET retired_at=NOW() "
                                "WHERE id=%s AND version='1.0.0'", (content_id,))
                elif kind == 'pending':
                    cur.execute("UPDATE sunday_school_ai_formation_content SET review_status='theology_review',"
                                "published_at=NULL WHERE id=%s AND version='1.0.0'", (content_id,))
                else:
                    assert kind == 'malformed'
                    cur.execute("UPDATE sunday_school_ai_formation_content SET content_json=%s "
                                "WHERE id=%s AND version='1.0.0'", (Json(None), content_id))
                assert cur.rowcount == 1
                conn.commit()
            if kind == 'version_replaced':
                add_version(database, content_id)
                extra_version = True
        yield
    finally:
        if extra_version:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s AND version='2.0.0'",
                            (content_id,))
                conn.commit()


def assert_denied(response, expected, before, after):
    assert response.status_code == 409
    assert response.json()['detail'] == expected
    assert before == after


def assert_progress(values, response, before, after, choice):
    _, _, _, _, _, _, _, session_id = values
    assert response.status_code == 200
    returned = response.json()['session']
    assert returned['id'] == session_id and returned['revision'] == 2
    assert returned['payload_json']['scenario_version'] == '1.0.0'
    assert returned['payload_json']['choice_ids'] == [choice]
    assert response.json()['rawFreeTextPersisted'] is False
    assert len(after[0]) == len(before[0]) and after[2] == before[2]
    by_id = {r['id']: r for r in after[0]}
    assert all(by_id[r['id']] == r for r in before[0] if r['id'] != session_id)
    assert len(after[1]) == len(before[1])+1 and after[1][:-1] == before[1]
    assert after[1][-1]['action'] == 'scenario.'+choice


@pytest.mark.parametrize('kind', ['context_deleted','consent_withdrawn','age_changed','retired','pending','version_replaced'])
def test_managed_progress_rejects_lost_eligibility_without_mutation(managed, kind):
    _, database, email, _, _, _, _, _ = managed
    with changed(managed, kind):
        before = image(database, email)
        response = choose(managed)
        after = image(database, email)
        expected = ('Saved learner context is required before scenarios' if kind == 'context_deleted' else
                    'Stored learner consent requires correction' if kind == 'consent_withdrawn' else UNAVAILABLE)
        assert_denied(response, expected, before, after)


@pytest.mark.parametrize('choice', ['observe','pause','seek_help','repair','complete'])
def test_currently_eligible_managed_progress_keeps_existing_behavior(managed, choice):
    _, database, email, _, _, _, _, _ = managed
    before = image(database, email)
    response = choose(managed, choice)
    assert_progress(managed, response, before, image(database, email), choice)


@pytest.mark.parametrize('kind,choice', [(k,c) for k in ['context_deleted','consent_withdrawn']
                                      for c in ['skip','safety_interrupt']])
def test_explicit_stop_remains_available_after_context_withdrawal(managed, kind, choice):
    _, database, email, _, _, _, _, _ = managed
    with changed(managed, kind):
        before = image(database, email)
        response = choose(managed, choice)
        assert_progress(managed, response, before, image(database, email), choice)
        assert response.json()['session']['status'] == ('completed' if choice == 'skip' else 'paused')


def test_safety_interruption_remains_available_after_content_retirement(managed):
    _, database, email, _, _, _, _, _ = managed
    with changed(managed, 'retired'):
        before = image(database, email)
        response = choose(managed, 'safety_interrupt')
        assert_progress(managed, response, before, image(database, email), 'safety_interrupt')
        assert response.json()['session']['status'] == 'paused'


def test_newer_publication_does_not_rewrite_the_existing_session_version(managed):
    _, database, email, _, _, content_id, _, _ = managed
    add_version(database, content_id)
    try:
        before = image(database, email)
        response = choose(managed)
        assert_progress(managed, response, before, image(database, email), 'observe')
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sunday_school_ai_formation_content WHERE id=%s AND version='2.0.0'", (content_id,))
            conn.commit()


def test_latest_denied_context_does_not_reuse_an_older_confirmation(managed):
    client, database, email, headers, _, _, _, _ = managed
    newest = save(client, headers, context('7_12'))
    denied = context('7_12')
    denied['consent']['guardian_confirmed'] = False
    replace(database, email, newest, denied, newest=True)
    before = image(database, email)
    response = choose(managed)
    assert_denied(response, 'Stored learner consent requires correction', before, image(database, email))


@pytest.mark.parametrize(('transition', 'inactive'), [
    ('pause', 'paused'), ('archive', 'archived'), ('complete', 'completed'),
])
def test_inactive_latest_context_blocks_learner_use_without_fallback(managed, transition, inactive):
    client, database, email, headers, ids, _, older_context, session_id = managed
    newest = save(client, headers, context('7_12'))
    path = BASE+'/records/'+newest+'/transition'
    reply = client.post(path, headers=headers, json={'transition': transition, 'expected_revision': 1})
    assert reply.status_code == 200 and reply.json()['record']['status'] == inactive
    before = image(database, email)
    records = {row['id']: row for row in before[0]}
    assert records[older_context]['status'] == 'active' and records[newest]['status'] == inactive
    start = {'scenario_id': ids['elementary'], 'retention_days': 1,
             'idempotency_key': records[session_id]['idempotency_key']}

    content = client.get(BASE+'/content?batch_id=10', headers=headers)
    scenarios = client.get(BASE+'/scenarios', headers=headers)
    fresh = client.post(BASE+'/scenarios/sessions', headers=headers,
                        json=dict(start, idempotency_key='inactive-'+uuid.uuid4().hex))
    retry = client.post(BASE+'/scenarios/sessions', headers=headers, json=start)
    choice = choose(managed)
    after = image(database, email)
    statuses = [response.status_code for response in (content, scenarios, fresh, retry, choice)]
    hidden = content.json().get('content') == [] and scenarios.json().get('scenarios') == []
    print('INACTIVE_LEARNER_CONTEXT_POSTIMAGE '+json.dumps({
        'transition': transition, 'context_state': inactive, 'statuses': statuses,
        'hidden': hidden, 'unchanged': before == after,
    }, sort_keys=True), flush=True)
    assert statuses == [200, 200, 409, 409, 409]
    assert hidden and content.json()['contextRequired'] is True and scenarios.json()['contextRequired'] is True
    assert all(response.json()['detail'] == 'Saved learner context is required before scenarios'
               for response in (fresh, retry, choice))
    assert before == after

    if transition == 'pause':
        resumed = client.post(path, headers=headers, json={'transition': 'resume', 'expected_revision': 2})
        assert resumed.status_code == 200 and resumed.json()['record']['status'] == 'active'
        current = image(database, email)
        assert_progress(managed, choose(managed), current, image(database, email), 'observe')
    else:
        assert_progress(managed, choose(managed, 'skip'), after, image(database, email), 'skip')


@pytest.mark.parametrize('conflict', ['age', 'status'])
def test_equal_latest_context_timestamps_do_not_grant_learner_authority(managed, conflict):
    client, database, email, headers, ids, _, first, session_id = managed
    second = save(client, headers, context('adult' if conflict == 'age' else '7_12'))
    if conflict == 'status':
        paused = client.post(BASE+'/records/'+second+'/transition', headers=headers,
                             json={'transition': 'pause', 'expected_revision': 1})
        assert paused.status_code == 200 and paused.json()['record']['status'] == 'paused'
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE sunday_school_ai_formation_records SET updated_at=statement_timestamp() '
                    'WHERE tenant_id=%s AND email=%s AND id IN (%s,%s) RETURNING updated_at,pg_backend_pid()',
                    ('personal:'+email, email, first, second))
        observations = cur.fetchall()
        assert len(observations) == 2 and observations[0] == observations[1] and observations[0][1] > 0
        conn.commit()

    before = image(database, email)
    start = {'scenario_id': ids['elementary'], 'retention_days': 1,
             'idempotency_key': next(row['idempotency_key'] for row in before[0] if row['id'] == session_id)}
    responses = [
        client.get(BASE+'/content?batch_id=10', headers=headers),
        client.get(BASE+'/scenarios', headers=headers),
        client.post(BASE+'/scenarios/sessions', headers=headers,
                    json=dict(start, idempotency_key='tie-'+uuid.uuid4().hex)),
        client.post(BASE+'/scenarios/sessions', headers=headers, json=start),
        choose(managed),
    ]
    after = image(database, email)
    statuses = [response.status_code for response in responses]
    print('AMBIGUOUS_LEARNER_CONTEXT_POSTIMAGE '+json.dumps({
        'conflict': conflict, 'backend_pid': observations[0][1], 'statuses': statuses, 'unchanged': before == after,
    }, sort_keys=True), flush=True)
    assert statuses == [409, 409, 409, 409, 409]
    assert all(response.json() == {'detail': 'Stored learner context order requires correction'}
               for response in responses)
    assert before == after

    if conflict == 'status':
        assert_progress(managed, choose(managed, 'safety_interrupt'), after, image(database, email), 'safety_interrupt')
    else:
        save(client, headers, context('7_12'))
        current = image(database, email)
        assert_progress(managed, choose(managed), current, image(database, email), 'observe')


@pytest.mark.parametrize(('age_band', 'age_alias'), [
    pytest.param('7_12', 'adult', id='child-conflict'),
    pytest.param('adult', '7_12', id='adult-conflict'),
    pytest.param('7_12', None, id='null-conflict'),
    pytest.param('7_12', '7_12', id='matching'),
])
def test_saved_age_aliases_must_agree_before_granting_learner_authority(managed, age_band, age_alias):
    client, database, email, headers, ids, _, context_id, session_id = managed
    stored = dict(context(age_band), ageBand=age_alias)
    replace(database, email, context_id, stored)
    before = image(database, email)
    original_key = next(row['idempotency_key'] for row in before[0] if row['id'] == session_id)
    start_path = BASE+'/scenarios/sessions'
    content = client.get(BASE+'/content?batch_id=10', headers=headers)
    scenarios = client.get(BASE+'/scenarios', headers=headers)
    fresh = client.post(start_path, headers=headers, json={
        'scenario_id': ids['adult' if age_band == 'adult' else 'elementary'],
        'idempotency_key': 'age-alias-'+uuid.uuid4().hex, 'retention_days': 1,
    })
    retry = client.post(start_path, headers=headers, json={
        'scenario_id': ids['elementary'], 'idempotency_key': original_key, 'retention_days': 1,
    })
    choice = choose(managed)
    after = image(database, email)
    responses = (content, scenarios, fresh, retry, choice)
    statuses = [response.status_code for response in responses]
    print('LEARNER_AGE_ALIAS_POSTIMAGE '+json.dumps({
        'age_band': age_band, 'ageBand': age_alias, 'statuses': statuses, 'unchanged': after == before,
    }, sort_keys=True), flush=True)
    if age_alias == age_band:
        assert statuses == [200, 200, 201, 201, 200]
        assert content.json()['ageBand'] == age_band and scenarios.json()['scenarios'][0]['id'] == ids['elementary']
        assert retry.json()['idempotentReplay'] is True and retry.json()['session']['id'] == session_id
        assert choice.json()['session']['revision'] == 2
    else:
        assert statuses == [409, 409, 409, 409, 409]
        assert all(response.json() == {'detail': 'Stored learner audience requires correction'} for response in responses)
        assert before == after


def test_explicit_context_correction_restores_existing_managed_session(managed):
    client, database, email, headers, _, _, context_id, _ = managed
    with changed(managed, 'consent_withdrawn'):
        before = image(database, email)
        response = choose(managed)
        assert_denied(response, 'Stored learner consent requires correction', before, image(database, email))
        corrected = client.patch(BASE+'/records/'+context_id, headers=headers,
                                 json={'payload': context('7_12'), 'expected_revision': 1})
        assert corrected.status_code == 200
        before_resume = image(database, email)
        response = choose(managed)
        assert_progress(managed, response, before_resume, image(database, email), 'observe')


def test_pending_choice_serializes_context_delete_then_rejects_next_choice(managed):
    client, database, email, headers, _, _, context_id, session_id = managed
    before = image(database, email)

    def progressing():
        with httpx.Client(base_url=str(client.base_url), timeout=5) as independent:
            return independent.post(BASE+'/scenarios/sessions/'+session_id+'/choices', headers=headers,
                                    json={'choice': 'observe', 'expected_revision': 1})

    with update_gate(database, email, session_id) as (connection, blocker, release):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(progressing)
            try:
                pid = observe_wait(connection, blocker)
                assert modes(connection, pid, scope_key(email)) == ['ShareLock']
                denied = client.delete(BASE+'/records/'+context_id, headers=headers)
                assert denied.status_code == 409 and denied.json()['detail'] == BUSY
                print('MANAGED_CHOICE_INTERLEAVING '+json.dumps({'gate_backend_pid': blocker,
                      'waiting_api_backend_pid': pid, 'delete_http_status': denied.status_code}), flush=True)
            finally:
                release()
            response = future.result(timeout=5)
    assert_progress(managed, response, before, image(database, email), 'observe')
    deleted = client.delete(BASE+'/records/'+context_id, headers=headers)
    assert deleted.status_code == 200
    withdrawn = image(database, email)
    response = choose(managed, revision=2)
    assert_denied(response, 'Saved learner context is required before scenarios', withdrawn, image(database, email))


def test_malformed_current_scenario_source_conflicts_without_mutation(managed):
    _, database, email, _, _, _, _, _ = managed
    with changed(managed, 'malformed'):
        before = image(database, email)
        response = choose(managed)
        assert_denied(response, UNAVAILABLE, before, image(database, email))
