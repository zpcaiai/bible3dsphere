"""Actual HTTP/PG scenario projection shapes; synthetic flags are not approval."""
from contextlib import closing
from copy import deepcopy
import uuid

import pytest
from psycopg2.extras import Json

from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import prepared, image
from test_managed_eligibility import managed, choose, assert_progress, UNAVAILABLE

ROUTES = ['list', 'start', 'choice']
KINDS = ['root_null', 'root_array', 'root_bool', 'missing_scenarios',
         'scenarios_null', 'scenarios_object', 'scenarios_string',
         'entry_null', 'entry_array', 'entry_string', 'audience_string',
         'audience_object', 'audience_mixed', 'outcomes_string', 'outcomes_mixed',
         'missing_id', 'title_null', 'trigger_integer', 'tension_object', 'id_bool']
SENTINEL = 'synthetic-malformed-source-must-not-be-exposed'


def source(values):
    _, database, _, _, _, content_id, _, _ = values
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("SELECT content_json FROM sunday_school_ai_formation_content WHERE id=%s AND version='1.0.0'",
                    (content_id,))
        return cur.fetchone()[0]


def write_source(values, payload, *, unpublished=False):
    _, database, _, _, _, content_id, _, _ = values
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE sunday_school_ai_formation_content SET content_json=%s,'
                    "published_at=CASE WHEN %s THEN NULL ELSE published_at END "
                    "WHERE id=%s AND version='1.0.0'", (Json(payload), unpublished, content_id))
        assert cur.rowcount == 1
        conn.commit()


def request(values, route):
    client, _, _, headers, ids, _, _, _ = values
    if route == 'list':
        return client.get(BASE+'/scenarios', headers=headers)
    if route == 'start':
        return client.post(BASE+'/scenarios/sessions', headers=headers, json={
            'scenario_id': ids['elementary'], 'idempotency_key': 'shape-'+uuid.uuid4().hex,
            'retention_days': 1})
    assert route == 'choice'
    return choose(values)


def malformed(payload, kind):
    if kind.startswith('root_'):
        return {'root_null': None, 'root_array': [], 'root_bool': True}[kind]
    if kind == 'missing_scenarios':
        return {'private_extra': SENTINEL}
    if kind.startswith('scenarios_'):
        payload['scenarios'] = {'scenarios_null': None, 'scenarios_object': {},
                                'scenarios_string': SENTINEL}[kind]
        return payload
    entry = payload['scenarios'][1]
    if kind.startswith('entry_'):
        payload['scenarios'][1] = {'entry_null': None, 'entry_array': [], 'entry_string': SENTINEL}[kind]
    elif kind.startswith('audience_'):
        entry['audience'] = {'audience_string': 'elementary', 'audience_object': {'elementary': True},
                             'audience_mixed': ['elementary', False]}[kind]
    elif kind.startswith('outcomes_'):
        entry['safe_outcomes'] = SENTINEL if kind == 'outcomes_string' else ['observe', {'secret': SENTINEL}]
    elif kind == 'missing_id':
        del entry['id']
    elif kind == 'title_null':
        entry['title'] = None
    elif kind == 'trigger_integer':
        entry['trigger'] = 42
    elif kind == 'tension_object':
        entry['formation_tension'] = {'secret': SENTINEL}
    else:
        assert kind == 'id_bool'
        entry['id'] = True
    return payload


def denied(response, before, after):
    assert response.status_code == 409
    assert response.json() == {'detail': UNAVAILABLE}
    assert SENTINEL not in response.text and 'projection-content-' not in response.text
    assert after == before


@pytest.mark.parametrize('route,kind', [(r,k) for r in ROUTES for k in KINDS])
def test_malformed_projection_source_is_rejected_before_exposure_or_mutation(managed, route, kind):
    _, database, email, _, _, _, _, _ = managed
    write_source(managed, malformed(source(managed), kind))
    before = image(database, email)
    response = request(managed, route)
    denied(response, before, image(database, email))


@pytest.mark.parametrize('route', ROUTES)
def test_invalid_unselected_entry_is_not_hidden_by_audience_filter(managed, route):
    _, database, email, _, _, _, _, _ = managed
    payload = source(managed)
    hidden = deepcopy(payload['scenarios'][1])
    hidden['audience'] = ['unrelated-synthetic-audience']
    hidden['title'] = {'secret': SENTINEL}
    payload['scenarios'].append(hidden)
    write_source(managed, payload)
    before = image(database, email)
    response = request(managed, route)
    denied(response, before, image(database, email))


@pytest.mark.parametrize('route', ROUTES)
def test_valid_projection_preserves_fields_and_ignores_extra_metadata(managed, route):
    _, database, email, _, ids, content_id, _, _ = managed
    payload = source(managed)
    payload['untrusted_extra'] = {'permission': SENTINEL}
    payload['scenarios'][1]['untrusted_extra'] = SENTINEL
    write_source(managed, payload)
    before = image(database, email)
    response = request(managed, route)
    after = image(database, email)
    assert SENTINEL not in response.text
    if route == 'choice':
        assert_progress(managed, response, before, after, 'observe')
    elif route == 'list':
        assert response.status_code == 200 and after == before
        rows = response.json()['scenarios']
        assert len(rows) == 1 and rows[0]['id'] == ids['elementary']
        assert rows[0]['contentId'] == content_id and rows[0]['contentVersion'] == '1.0.0'
        assert rows[0]['safeOutcomes'] == ['observe']
    else:
        assert response.status_code == 201
        assert response.json()['scenario']['id'] == ids['elementary']
        assert response.json()['session']['payload_json']['scenario_version'] == '1.0.0'
        assert len(after[0]) == len(before[0])+1 and len(after[1]) == len(before[1])+1
        by_id = {row['id']: row for row in after[0]}
        assert all(by_id[row['id']] == row for row in before[0])
        assert after[1][:-1] == before[1] and after[1][-1]['action'] == 'scenario.started'
        assert after[2] == before[2]


@pytest.mark.parametrize('route', ROUTES)
def test_explicit_empty_collection_preserves_no_scenario_behavior(managed, route):
    _, database, email, _, _, _, _, _ = managed
    write_source(managed, {'scenarios': []})
    before = image(database, email)
    response = request(managed, route)
    assert image(database, email) == before
    assert response.status_code == {'list': 200, 'start': 404, 'choice': 409}[route]
    if route == 'list':
        assert response.json() == {'ok': True, 'scenarios': [], 'contextRequired': False}
    else:
        assert response.json()['detail'] == ('Approved age-appropriate scenario not found' if route == 'start' else UNAVAILABLE)


@pytest.mark.parametrize('route', ROUTES)
def test_unpublished_malformed_content_is_not_consumed(managed, route):
    _, database, email, _, _, _, _, _ = managed
    write_source(managed, None, unpublished=True)
    before = image(database, email)
    response = request(managed, route)
    assert image(database, email) == before
    assert response.status_code == {'list': 200, 'start': 404, 'choice': 409}[route]
    if route == 'list':
        assert response.json()['scenarios'] == []
    else:
        assert response.json()['detail'] == ('Approved age-appropriate scenario not found' if route == 'start' else UNAVAILABLE)


@pytest.mark.parametrize('choice', ['skip', 'safety_interrupt'])
def test_explicit_stop_remains_available_with_malformed_source(managed, choice):
    _, database, email, _, _, _, _, _ = managed
    write_source(managed, None)
    before = image(database, email)
    response = choose(managed, choice)
    assert_progress(managed, response, before, image(database, email), choice)
