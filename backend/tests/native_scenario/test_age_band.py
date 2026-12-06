"""Actual HTTP/PG row-age eligibility checks; synthetic flags are not approval."""
from contextlib import closing

import pytest
from psycopg2.extras import Json

from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import prepared, context, image
from test_managed_eligibility import managed, choose, assert_progress, UNAVAILABLE
from test_source_shape import source, write_source, request

ROUTES = ['list', 'start', 'choice']
INVALID = [pytest.param(None, id='null'), pytest.param('7_12', id='string'),
           pytest.param({'7_12': True}, id='object'), pytest.param(True, id='bool'),
           pytest.param(7, id='integer'), pytest.param(['7_12', False], id='mixed-bool'),
           pytest.param(['7_12', 'unknown-synthetic-age'], id='unknown'),
           pytest.param(['7_12', 7], id='mixed-integer')]


def age_bands(values, ages, *, unpublished=False):
    _, database, _, _, _, content_id, _, _ = values
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE sunday_school_ai_formation_content SET age_bands_json=%s,'
                    "published_at=CASE WHEN %s THEN NULL ELSE published_at END "
                    "WHERE id=%s AND version='1.0.0'", (Json(ages), unpublished, content_id))
        assert cur.rowcount == 1
        conn.commit()


def unavailable(response, route, before, after):
    assert response.status_code == {'list': 200, 'start': 404, 'choice': 409}[route]
    if route == 'list':
        assert len(response.json()['scenarios']) == 0
        assert response.json() == {'ok': True, 'scenarios': [], 'contextRequired': False}
    else:
        assert response.json() == {'detail': 'Approved age-appropriate scenario not found' if route == 'start' else UNAVAILABLE}
    assert after == before


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('ages', [pytest.param(['adult'], id='adult-only'),
                                 pytest.param([], id='empty'),
                                 pytest.param(['13_15', '16_18'], id='teen-only')])
def test_row_age_exclusion_cannot_be_overridden_by_scenario_audience(managed, route, ages):
    _, database, email, _, _, _, _, _ = managed
    age_bands(managed, ages)
    before = image(database, email)
    response = request(managed, route)
    unavailable(response, route, before, image(database, email))


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('ages', INVALID)
def test_malformed_row_age_metadata_is_not_coerced_or_exposed(managed, route, ages):
    _, database, email, _, _, _, _, _ = managed
    age_bands(managed, ages)
    before = image(database, email)
    response = request(managed, route)
    after = image(database, email)
    assert response.status_code == 409
    assert response.json() == {'detail': UNAVAILABLE}
    assert 'unknown-synthetic-age' not in response.text and 'projection-content-' not in response.text
    assert after == before


@pytest.mark.parametrize('route', ROUTES)
@pytest.mark.parametrize('ages', [pytest.param(['7_12'], id='exact'),
                                 pytest.param(['adult', '7_12'], id='contains'),
                                 pytest.param(['7_12', '7_12'], id='duplicate')])
def test_matching_row_age_preserves_existing_projection_and_mutation(managed, route, ages):
    _, database, email, _, ids, content_id, _, _ = managed
    age_bands(managed, ages)
    before = image(database, email)
    response = request(managed, route)
    after = image(database, email)
    if route == 'choice':
        assert_progress(managed, response, before, after, 'observe')
    elif route == 'list':
        assert response.status_code == 200 and after == before
        rows = response.json()['scenarios']
        assert len(rows) == 1 and rows[0]['id'] == ids['elementary']
        assert rows[0]['contentId'] == content_id and rows[0]['contentVersion'] == '1.0.0'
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
def test_matching_row_age_does_not_override_scenario_audience(managed, route):
    _, database, email, _, _, _, _, _ = managed
    age_bands(managed, ['7_12'])
    payload = source(managed)
    for scenario in payload['scenarios']:
        scenario['audience'] = ['adult']
    write_source(managed, payload)
    before = image(database, email)
    response = request(managed, route)
    unavailable(response, route, before, image(database, email))


@pytest.mark.parametrize('route', ROUTES)
def test_unpublished_malformed_age_metadata_is_not_consumed(managed, route):
    _, database, email, _, _, _, _, _ = managed
    age_bands(managed, {'7_12': True}, unpublished=True)
    before = image(database, email)
    response = request(managed, route)
    unavailable(response, route, before, image(database, email))


@pytest.mark.parametrize('choice', ['skip', 'safety_interrupt'])
def test_explicit_stop_remains_available_with_invalid_age_metadata(managed, choice):
    _, database, email, _, _, _, _, _ = managed
    age_bands(managed, None)
    before = image(database, email)
    response = choose(managed, choice)
    assert_progress(managed, response, before, image(database, email), choice)


@pytest.mark.parametrize('route', ROUTES)
def test_saved_age_change_rechecks_row_age_even_when_audience_matches(managed, route):
    client, database, email, headers, _, _, context_id, _ = managed
    age_bands(managed, ['7_12'])
    payload = source(managed)
    for scenario in payload['scenarios']:
        scenario['audience'] = ['elementary', 'adult']
    write_source(managed, payload)
    changed = client.patch(BASE+'/records/'+context_id, headers=headers,
                           json={'payload': context('adult'), 'expected_revision': 1})
    assert changed.status_code == 200
    before = image(database, email)
    response = request(managed, route)
    unavailable(response, route, before, image(database, email))
