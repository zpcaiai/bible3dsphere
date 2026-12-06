"""Actual learner-read consent checks on owned synthetic PostgreSQL records."""
import copy
import uuid

import pytest

from test_choice_boundary import (
    BASE, actor, isolated_rate_limits, register, scenario_service, service,
)
from test_context_projection import (
    prepared, context, save, replace, image, exercise_valid,
)


def with_consent(value):
    data = context('7_12')
    data['consent'] = value
    return data


def without_consent():
    data = context('7_12')
    del data['consent']
    return data


def consume(client, headers, ids, route):
    if route == 'start':
        return client.post(BASE+'/scenarios/sessions', headers=headers, json={
            'scenario_id': ids['elementary'], 'idempotency_key': 'consent-start-'+uuid.uuid4().hex,
            'retention_days': 1})
    return client.get(BASE+('/content' if route == 'content' else '/scenarios'), headers=headers)


@pytest.mark.parametrize('route,flag', [
    pytest.param(route, flag, id=route+'-'+flag)
    for flag in ['data_minimization_accepted','guardian_confirmed']
    for route in ['content','scenarios','start']
])
def test_denied_consent_blocks_all_learner_consumers_without_writes(prepared, route, flag):
    client, database, email, headers, ids, _ = prepared
    record_id = save(client, headers, context('7_12'))
    data = context('7_12')
    data['consent'][flag] = False
    replace(database, email, record_id, data)
    before = image(database, email)
    response = consume(client, headers, ids, route)
    after = image(database, email)
    assert response.status_code == 409
    assert response.json()['detail'] == 'Stored learner consent requires correction'
    assert 'projection-content-' not in response.text
    assert after == before


@pytest.mark.parametrize('data', [
    pytest.param(without_consent(), id='missing-object'),
    pytest.param(with_consent(None), id='null-object'),
    pytest.param(with_consent([True]), id='array-object'),
    pytest.param(with_consent(False), id='bool-object'),
    pytest.param(with_consent({'guardian_confirmed': True}), id='missing-minimization'),
    pytest.param(with_consent({'data_minimization_accepted': 1, 'guardian_confirmed': True}), id='integer-minimization'),
    pytest.param(with_consent({'data_minimization_accepted': 'true', 'guardian_confirmed': True}), id='string-minimization'),
    pytest.param(with_consent({'data_minimization_accepted': True}), id='missing-guardian'),
    pytest.param(with_consent({'data_minimization_accepted': True, 'guardian_confirmed': None}), id='null-guardian'),
    pytest.param(with_consent({'data_minimization_accepted': True, 'guardian_confirmed': 1}), id='integer-guardian'),
    pytest.param(with_consent({'data_minimization_accepted': True, 'guardian_confirmed': 'true'}), id='string-guardian'),
    pytest.param(with_consent({'data_minimization_accepted': True, 'dataMinimizationAccepted': False,
                              'guardian_confirmed': True}), id='conflicting-minimization-alias'),
    pytest.param(with_consent({'data_minimization_accepted': True, 'guardian_confirmed': True,
                              'guardianConfirmed': False}), id='conflicting-guardian-alias'),
])
def test_malformed_or_conflicting_consent_is_rejected_without_coercion(prepared, data):
    client, database, email, headers, ids, _ = prepared
    record_id = save(client, headers, context('7_12'))
    replace(database, email, record_id, data)
    before = image(database, email)
    response = consume(client, headers, ids, 'scenarios')
    after = image(database, email)
    assert response.status_code == 409
    assert response.json()['detail'] == 'Stored learner consent requires correction'
    assert after == before


@pytest.mark.parametrize('kind', ['snake-minor','camel-minor','mixed-minor','adult-null','adult-false'])
def test_literal_true_aliases_and_adult_guardian_compatibility(prepared, kind):
    client, database, email, headers, _, _ = prepared
    age = 'adult' if kind.startswith('adult') else '7_12'
    data = context(age)
    record_id = save(client, headers, data)
    if kind == 'camel-minor':
        data['ageBand'] = data.pop('age_band')
        data['consent'] = {'dataMinimizationAccepted': True, 'guardianConfirmed': True}
    elif kind == 'mixed-minor':
        data['consent'].update({'dataMinimizationAccepted': True, 'guardianConfirmed': True})
    elif kind == 'adult-false':
        data['consent']['guardian_confirmed'] = False
    replace(database, email, record_id, data, canonical_alias=kind == 'camel-minor')
    exercise_valid(prepared, age)


def test_explicit_valid_correction_restores_learner_flow(prepared):
    client, database, email, headers, ids, _ = prepared
    valid = context('7_12')
    record_id = save(client, headers, valid)
    denied = copy.deepcopy(valid)
    denied['consent']['guardian_confirmed'] = False
    replace(database, email, record_id, denied)
    before = image(database, email)
    response = consume(client, headers, ids, 'scenarios')
    assert response.status_code == 409
    assert response.json()['detail'] == 'Stored learner consent requires correction'
    assert image(database, email) == before
    corrected = client.patch(BASE+'/records/'+record_id, headers=headers,
                             json={'payload': valid, 'expected_revision': 1})
    assert corrected.status_code == 200 and corrected.json()['record']['revision'] == 2
    exercise_valid(prepared, '7_12')


def test_latest_denied_consent_never_falls_back_to_older_confirmation(prepared):
    client, database, email, headers, ids, _ = prepared
    save(client, headers, context('7_12'))
    newest = save(client, headers, context('7_12'))
    denied = context('7_12')
    denied['consent']['guardian_confirmed'] = False
    replace(database, email, newest, denied, newest=True)
    before = image(database, email)
    response = consume(client, headers, ids, 'scenarios')
    assert response.status_code == 409
    assert response.json()['detail'] == 'Stored learner consent requires correction'
    assert image(database, email) == before
