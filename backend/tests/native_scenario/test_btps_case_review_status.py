"""Real learner-route and publication controls for practice-case eligibility."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import time
import uuid

import httpx
from psycopg2 import sql
from psycopg2.extras import Json
import pytest

from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS, required_reviews
from routers import ai_formation
from test_btps_case_runtime_adapter import (
    BASE, UNAVAILABLE, _configure_env, _digest, _emit_postimage, _inserted_case_row, _synthetic_approved_case,
    actors, case_runtime_service, isolated_rate_limits, scenario_service, service,
)
from test_effective_approvals import _revoke_reviewer_authority


@pytest.mark.parametrize(('decision', 'kind'), [
    ('approve', 'practice-case'), ('request_changes', 'cases'), ('reject', 'support'),
])
def test_review_requires_hash_of_locked_payload(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, decision, kind,
):
    client, database, _, _ = case_runtime_service
    team, (publisher, _), _ = actors
    _configure_env(monkeypatch, team, publisher)
    role = 'theology_reviewer'
    _, headers = team[role]
    case_id = 'SYN-REVIEW-HASH-' + uuid.uuid4().hex[:10].upper()
    payload = _synthetic_approved_case(case_id)
    replacement = dict(payload, title='A different synthetic payload under the same stored digest')
    content_id = 'curriculum.batch10.review-hash.' + case_id.lower()
    assert _digest(payload) != _digest(replacement)

    with _inserted_case_row(database, content_id=content_id, version='1', content_kind=kind,
                            payload=payload, review_status='approved', published=True) as (_, version, digest):
        def replace_payload(data):
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('UPDATE sunday_school_ai_formation_content SET content_json=%s '
                            'WHERE id=%s AND version=%s AND content_sha256=%s',
                            (Json(data), content_id, version, digest))
                assert cur.rowcount == 1
                conn.commit()

        def snapshot():
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('SELECT pg_backend_pid(),row_to_json(c) FROM sunday_school_ai_formation_content c '
                            'WHERE id=%s AND version=%s', (content_id, version))
                pid, current = cur.fetchone()
                cur.execute('SELECT row_to_json(r) FROM sunday_school_ai_formation_content_reviews r '
                            'WHERE content_id=%s AND content_version=%s ORDER BY id', (content_id, version))
                reviews = [row[0] for row in cur.fetchall()]
                cur.execute('SELECT row_to_json(a) FROM sunday_school_ai_formation_audit a '
                            'WHERE resource_id=%s ORDER BY id', (f'{content_id}@{version}',))
                return pid, (current, reviews, [row[0] for row in cur.fetchall()])

        replace_payload(replacement)
        _, before = snapshot()
        assert before[0]['published_at'] and before[0]['content_sha256'] == digest and before[0]['content_json'] == replacement
        body = {'reviewer_role': role, 'decision': decision, 'content_sha256': digest,
                'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role] if decision == 'approve' else ['SOURCE_MISMATCH']}
        path = f'{BASE}/content/{content_id}/versions/{version}/reviews'
        rejected = client.post(path, headers=headers, json=body)
        pid, after = snapshot()
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'review_payload_integrity_' + decision, 'backend_pid': pid, 'sha256': _digest(after),
            'status': rejected.status_code, 'unchanged': after == before, 'reviews': len(after[1]),
            'review_events': after[0]['review_event_seq_counter'] - before[0]['review_event_seq_counter'],
            'audits': len(after[2]),
        }, sort_keys=True), flush=True)
        assert rejected.status_code == 409
        assert rejected.json() == {'detail': 'Stored content payload integrity requires correction'}
        assert pid > 0 and after == before

        replace_payload(payload)
        accepted = client.post(path, headers=headers, json=body)
        assert accepted.status_code == 201, accepted.text
        _, final = snapshot()
        assert final[0]['review_event_seq_counter'] == before[0]['review_event_seq_counter'] + 1
        assert len(final[1]) == 1 and final[1][0]['content_sha256'] == digest and final[1][0]['decision'] == decision
        assert {row['action'] for row in final[2]} == {'content.reviewed', 'content.auto_retired'}


@pytest.mark.parametrize('changed_field', ['payload', 'digest'])
def test_review_detail_requires_content_integrity(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, changed_field,
):
    client, database, _, _ = case_runtime_service
    team, (publisher, _), _ = actors
    _configure_env(monkeypatch, team, publisher)
    role = 'theology_reviewer'
    _, headers = team[role]
    case_id = 'SYN-DETAIL-HASH-' + uuid.uuid4().hex[:10].upper()
    payload = _synthetic_approved_case(case_id)
    replacement = dict(payload, title='A different synthetic body after approval')
    content_id = 'curriculum.batch10.detail-hash.' + case_id.lower()

    with _inserted_case_row(database, content_id=content_id, version='1', payload=payload) as (_, version, digest):
        path = f'{BASE}/content/{content_id}/versions/{version}'
        review = client.post(f'{path}/reviews', headers=headers, json={
            'reviewer_role': role, 'decision': 'approve', 'content_sha256': digest,
            'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role],
        })
        assert review.status_code == 201, review.text
        original = client.get(path, headers=headers)
        assert original.status_code == 200, original.text
        assert original.json()['content']['content_json'] == payload
        assert original.json()['reviewSummary']['approvedRoles'] == [role]
        assert len(original.json()['reviews']) == 1
        assert original.json()['reviews'][0]['content_sha256'] == digest

        def replace_content(body, stored_digest):
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('UPDATE sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s '
                            'WHERE id=%s AND version=%s', (Json(body), stored_digest, content_id, version))
                assert cur.rowcount == 1
                conn.commit()

        def snapshot():
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute(
                    'SELECT pg_backend_pid(), to_jsonb(c), '
                    '(SELECT jsonb_agg(to_jsonb(r) ORDER BY r.id) FROM sunday_school_ai_formation_content_reviews r '
                    ' WHERE r.content_id=c.id AND r.content_version=c.version), '
                    '(SELECT jsonb_agg(to_jsonb(a) ORDER BY a.id) FROM sunday_school_ai_formation_audit a '
                    " WHERE a.resource_id=c.id || '@' || c.version) "
                    'FROM sunday_school_ai_formation_content c WHERE c.id=%s AND c.version=%s',
                    (content_id, version),
                )
                pid, *rows = cur.fetchone()
                return pid, rows

        new_digest = _digest(replacement)
        assert new_digest != digest
        if changed_field == 'payload':
            replace_content(replacement, digest)
        else:
            replace_content(payload, new_digest)
        _, before = snapshot()
        denied = client.get(path, headers=headers)
        pid, after = snapshot()
        summary = denied.json().get('reviewSummary', {})
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'review_detail_integrity_' + changed_field, 'backend_pid': pid, 'sha256': _digest(after),
            'status': denied.status_code, 'unchanged': after == before, 'review_count': len(after[1]),
            'approved_roles_returned': summary.get('approvedRoles'),
        }, sort_keys=True), flush=True)
        assert denied.status_code == 409
        assert denied.json() == {'detail': 'Stored content payload integrity requires correction'}
        assert pid > 0 and after == before

        replace_content(replacement, new_digest)
        revised = client.get(path, headers=headers)
        assert revised.status_code == 200, revised.text
        assert revised.json()['content']['content_json'] == replacement
        assert revised.json()['reviewSummary']['approvedRoles'] == []
        assert revised.json()['reviews'] == original.json()['reviews']

        replace_content(payload, digest)
        recovered = client.get(path, headers=headers)
        assert recovered.status_code == 200, recovered.text
        assert recovered.json() == original.json()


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
                client.get(f'{BASE}/content?batch_id=10', headers=headers),
                client.get(f'{BASE}/scenarios', headers=headers),
                client.post(f'{BASE}/scenarios/sessions', headers=headers,
                            json={'scenario_id': scenario, 'idempotency_key': rejected_key, 'retention_days': 7}),
                client.post(f'{BASE}/scenarios/sessions/{session}/choices', headers=headers,
                            json={'choice': 'observe', 'expected_revision': 1}),
            ]
            assert [response.status_code for response in responses] == [409, 409, 409, 409]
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


@pytest.mark.parametrize(('defect', 'content_kind', 'overrides'), [
    pytest.param('unconfirmed', 'practice-case', {'review_status': 'REVIEW_IN_PROGRESS'}, id='unconfirmed'),
    pytest.param('disabled', 'cases', {'publication_allowed': False}, id='disabled'),
    pytest.param('invalid_projection', 'practice-case', {'options': []}, id='invalid_projection'),
    pytest.param('safety_hold', 'practice-case', {'safety_disposition': 'HIGH_RISK_HOLD'}, id='safety_hold'),
    pytest.param('safety_crisis', 'cases', {'safety_disposition': 'CRISIS_ESCALATION'}, id='safety_crisis'),
    pytest.param('safety_safeguarding', 'practice-case',
                 {'safety_disposition': 'SAFEGUARDING_ESCALATION'}, id='safety_safeguarding'),
    pytest.param('safety_unknown', 'cases', {'safety_disposition': 'UNRECOGNIZED'}, id='safety_unknown'),
])
def test_ineligible_case_cannot_commit_publication(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, defect, content_kind, overrides
):
    client, database, _, _ = case_runtime_service
    team, (publisher, publisher_headers), _ = actors
    _configure_env(monkeypatch, team, publisher)
    case_id = 'SYN-PUBLISH-' + uuid.uuid4().hex[:10].upper()
    payload = dict(_synthetic_approved_case(case_id), **overrides)

    def snapshot(row_id, version):
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('SELECT pg_backend_pid()')
            pid = cur.fetchone()[0]
            cur.execute(
                'SELECT review_status,content_sha256,published_at::text,retired_at::text,updated_at::text '
                'FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s',
                (row_id, version),
            )
            row = cur.fetchone()
            cur.execute(
                "SELECT count(*) FROM sunday_school_ai_formation_audit WHERE resource_id=%s AND action='content.published'",
                (f'{row_id}@{version}',),
            )
            return pid, row, cur.fetchone()[0]

    with _inserted_case_row(database, content_id='curriculum.batch10.case.' + case_id.lower(),
                            version='1', content_kind=content_kind, payload=payload) as (row_id, version, digest):
        path = f'{BASE}/content/{row_id}/versions/{version}'
        roles = required_reviews('10')
        assert roles
        for role in roles:
            _, reviewer_headers = team[role]
            reviewed = client.post(f'{path}/reviews', headers=reviewer_headers, json={
                'reviewer_role': role,
                'decision': 'approve',
                'content_sha256': digest,
                'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role],
                'note': 'synthetic independent review for publication qualification',
            })
            assert reviewed.status_code == 201, reviewed.text
        review_result = reviewed.json()
        assert review_result['reviewStatus'] == 'approved'
        _, before, before_audit = snapshot(row_id, version)
        assert before[:4] == ('approved', digest, None, None) and before_audit == 0

        response = client.post(f'{path}/publish', headers=publisher_headers,
                               json={'content_sha256': digest, 'reason_code': 'PRACTICE_CASE_PROJECTION_CHECK'})
        pid, after, after_audit = snapshot(row_id, version)
        unchanged = after == before and after_audit == before_audit
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'publish_ineligible_' + defect,
            'backend_pid': pid,
            'sha256': _digest([after, after_audit]),
            'unchanged': unchanged,
            'published': after[2] is not None,
            'publish_audit_count': after_audit,
            'publishable_reported': review_result['publishable'],
        }, sort_keys=True), flush=True)
        assert response.status_code == 409, response.text
        assert response.json() == {'detail': 'Practice case is not eligible for learner publication'}
        assert pid > 0 and unchanged
        assert review_result['publishable'] is False


def test_content_respects_case_role_audience(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch
):
    client, database, _, _ = case_runtime_service
    team, (publisher, _), learners = actors
    _configure_env(monkeypatch, team, publisher)
    case_id = 'SYN-AUDIENCE-' + uuid.uuid4().hex[:10].upper()
    scenario = case_id.lower()
    content_id = 'curriculum.batch10.case.' + scenario
    support_id = 'curriculum.batch10.support.' + scenario
    payload = _synthetic_approved_case(case_id, audience=['learner'])

    with (
        _inserted_case_row(database, content_id=content_id, version='1', payload=payload,
                           review_status='approved', published=True),
        _inserted_case_row(database, content_id=support_id, version='1', content_kind='support',
                           payload={'title': 'Synthetic learner support'}, review_status='approved', published=True),
    ):
        seen = {}
        for role in ('adult_learner', 'adult_parent'):
            _, headers, _ = learners[role]
            content = client.get(f'{BASE}/content?batch_id=10', headers=headers)
            scenarios = client.get(f'{BASE}/scenarios', headers=headers)
            assert [content.status_code, scenarios.status_code] == [200, 200]
            content_rows = {row['id']: row for row in content.json()['content']}
            assert support_id in content_rows
            seen[role] = (content_id in content_rows, scenario in {row['id'] for row in scenarios.json()['scenarios']})
            if role == 'adult_learner':
                assert content_rows[content_id]['content_json'] == payload

        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                'SELECT pg_backend_pid(),content_sha256 FROM sunday_school_ai_formation_content '
                'WHERE id=%s AND version=%s', (content_id, '1'),
            )
            pid, digest = cur.fetchone()
        assert pid > 0 and digest == _digest(payload)
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'content_role_audience',
            'backend_pid': pid,
            'sha256': digest,
            'adult_learner': seen['adult_learner'],
            'adult_parent': seen['adult_parent'],
        }, sort_keys=True), flush=True)
        assert seen['adult_learner'] == (True, True)
        assert seen['adult_parent'] == (False, False)


@pytest.fixture
def practice_session(case_runtime_service, actors, isolated_rate_limits, monkeypatch):
    client, database, _, _ = case_runtime_service
    team, (publisher, _), learners = actors
    _configure_env(monkeypatch, team, publisher)
    _, headers, _ = learners['adult_learner']
    case_id = 'SYN-BINDING-' + uuid.uuid4().hex[:10].upper()
    content_id = 'curriculum.batch10.case.' + case_id.lower()
    replacement_id = content_id + '.replacement'
    payload = _synthetic_approved_case(case_id)
    body = {'scenario_id': case_id.lower(), 'idempotency_key': 'bind-' + uuid.uuid4().hex, 'retention_days': 7}
    with (
        _inserted_case_row(database, content_id=content_id, version='1', payload=payload,
                           review_status='approved', published=True),
        _inserted_case_row(database, content_id=replacement_id, version='1', payload=payload,
                           review_status='approved'),
    ):
        created = client.post(f'{BASE}/scenarios/sessions', headers=headers, json=body)
        assert created.status_code == 201, created.text
        session = created.json()['session']
        try:
            yield client, database, headers, content_id, replacement_id, payload, body, session
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s', (session['id'],))
                cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE id=%s', (session['id'],))
                conn.commit()


def _bound_session_image(database, session_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid(),payload_json,payload_hash,status,revision '
                    'FROM sunday_school_ai_formation_records WHERE id=%s', (session_id,))
        pid, *record = cur.fetchone()
        cur.execute('SELECT count(*) FROM sunday_school_ai_formation_audit WHERE resource_id=%s', (session_id,))
        return pid, (record, cur.fetchone()[0])


def test_learner_publication_and_session_responses_prevent_http_storage(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch,
):
    client, database, _, _ = case_runtime_service
    team, (publisher, publisher_headers), learners = actors
    _configure_env(monkeypatch, team, publisher)
    email, headers, _ = learners['adult_learner']
    case_id = 'SYN-HTTP-CACHE-' + uuid.uuid4().hex[:10].upper()
    scenario_id = case_id.lower()
    content_id = 'curriculum.batch10.case.' + scenario_id
    content_path = f'{BASE}/content?batch_id=10'
    catalog_path = f'{BASE}/scenarios'
    start_path = f'{catalog_path}/sessions'
    start_body = {'scenario_id': scenario_id, 'idempotency_key': 'http-cache-' + uuid.uuid4().hex}
    with _inserted_case_row(database, content_id=content_id, version='1',
                            payload=_synthetic_approved_case(case_id), review_status='approved', published=True):
        try:
            content = client.get(content_path, headers=headers)
            scenarios = client.get(catalog_path, headers=headers)
            assert content.status_code == scenarios.status_code == 200
            assert any(row['id'] == content_id for row in content.json()['content'])
            assert any(row['id'] == scenario_id for row in scenarios.json()['scenarios'])
            opened = client.post(start_path, headers=headers, json=start_body)
            assert opened.status_code == 201, opened.text
            session = opened.json()['session']
            replay = client.post(start_path, headers=headers, json=start_body)
            assert replay.status_code == 201 and replay.json()['idempotentReplay'] is True
            assert replay.json()['session']['id'] == session['id']
            chosen = client.post(f"{start_path}/{session['id']}/choices", headers=headers,
                                 json={'choice': 'observe', 'expected_revision': 1})
            assert chosen.status_code == 200 and chosen.json()['session']['revision'] == 2
            pid, persisted = _bound_session_image(database, session['id'])
            assert pid > 0 and persisted[0][3] == 2 and persisted[1] == 2

            retired = client.post(f'{BASE}/content/{content_id}/versions/1/retire', headers=publisher_headers)
            assert retired.status_code == 200, retired.text
            withdrawn_content = client.get(content_path, headers=headers)
            withdrawn_catalog = client.get(catalog_path, headers=headers)
            assert withdrawn_content.status_code == withdrawn_catalog.status_code == 200
            assert all(row['id'] != content_id for row in withdrawn_content.json()['content'])
            assert all(row['id'] != scenario_id for row in withdrawn_catalog.json()['scenarios'])
            cache = [r.headers.get('Cache-Control') for r in (
                content, scenarios, opened, replay, chosen, withdrawn_content, withdrawn_catalog,
            )]
            print('GOV06_CASE_POSTIMAGE ' + json.dumps({
                'label': 'learner_publication_http_storage', 'backend_pid': pid,
                'headers': cache, 'revision': persisted[0][3], 'scenario_audits': persisted[1],
            }, sort_keys=True), flush=True)
            assert cache == ['no-store'] * 7
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_audit WHERE resource_id IN "
                    "(SELECT id::text FROM sunday_school_ai_formation_records WHERE email=%s AND idempotency_key=%s)",
                    (email, start_body['idempotency_key']),
                )
                cur.execute("DELETE FROM sunday_school_ai_formation_records WHERE email=%s AND idempotency_key=%s",
                            (email, start_body['idempotency_key']))
                conn.commit()


@pytest.mark.parametrize('mode', ['admin_revoked', 'user_banned', 'account_deleting', 'env_role_removed'])
def test_current_reviewer_revocation_hides_released_case_and_fences_sessions(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, mode,
):
    client, database, namespace, _ = case_runtime_service
    team, (publisher, publisher_headers), learners = actors
    _configure_env(monkeypatch, team, publisher)
    email, headers, _ = learners['adult_learner']
    case_id = 'SYN-LIVE-APPROVAL-' + uuid.uuid4().hex[:10].upper()
    scenario_id = case_id.lower()
    content_id = 'curriculum.batch10.case.' + scenario_id
    content_path = f'{BASE}/content/{content_id}/versions/1'
    open_path = f'{BASE}/scenarios/sessions'
    started_body = {'scenario_id': scenario_id, 'idempotency_key': 'authority-start-' + uuid.uuid4().hex}
    fresh_body = dict(started_body, idempotency_key='authority-fresh-' + uuid.uuid4().hex)
    keys = [started_body['idempotency_key'], fresh_body['idempotency_key']]

    def snapshot():
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT pg_backend_pid(),to_jsonb(c),"
                "ARRAY(SELECT to_jsonb(r) FROM sunday_school_ai_formation_records r "
                "WHERE r.email=%s AND r.idempotency_key=ANY(%s) ORDER BY r.id), "
                "ARRAY(SELECT to_jsonb(a) FROM sunday_school_ai_formation_audit a "
                "WHERE a.resource_id=c.id || '@' || c.version OR a.resource_id IN ("
                "SELECT s.id::text FROM sunday_school_ai_formation_records s "
                "WHERE s.email=%s AND s.idempotency_key=ANY(%s)) ORDER BY a.id) "
                "FROM sunday_school_ai_formation_content c WHERE c.id=%s AND c.version='1'",
                (email, keys, email, keys, content_id),
            )
            pid, content, sessions, audits = cur.fetchone()
            return pid, {'content': content, 'sessions': sessions, 'audits': audits}

    with _inserted_case_row(database, content_id=content_id, version='1',
                            payload=_synthetic_approved_case(case_id)) as (_, _, digest):
        for role in required_reviews('10'):
            result = client.post(f'{content_path}/reviews', headers=team[role][1], json={
                'reviewer_role': role, 'decision': 'approve', 'content_sha256': digest,
                'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role],
            })
            assert result.status_code == 201, result.text
        released = client.post(f'{content_path}/publish', headers=publisher_headers, json={
            'content_sha256': digest, 'reason_code': 'CASE_CURRENT_REVIEWER_AUTHORITY',
        })
        assert released.status_code == 200, released.text
        listed = client.get(f'{BASE}/content?batch_id=10', headers=headers)
        scenarios = client.get(f'{BASE}/scenarios', headers=headers)
        assert listed.status_code == scenarios.status_code == 200
        assert any(row['id'] == content_id for row in listed.json()['content'])
        assert any(row['id'] == scenario_id for row in scenarios.json()['scenarios'])
        try:
            opened = client.post(open_path, headers=headers, json=started_body)
            assert opened.status_code == 201, opened.text
            session_id = opened.json()['session']['id']
            choices = f'{open_path}/{session_id}/choices'
            _, before = snapshot()
            reviewer_email, _ = team['theology_reviewer']
            with _revoke_reviewer_authority(database, namespace, monkeypatch, mode,
                                            'theology_reviewer', reviewer_email):
                current_content = client.get(f'{BASE}/content?batch_id=10', headers=headers)
                current_scenarios = client.get(f'{BASE}/scenarios', headers=headers)
                fresh = client.post(open_path, headers=headers, json=fresh_body)
                replay = client.post(open_path, headers=headers, json=started_body)
                progressed = client.post(choices, headers=headers, json={'choice': 'observe', 'expected_revision': 1})
                pid, after = snapshot()
                visible = [
                    any(row['id'] == content_id for row in current_content.json().get('content', [])),
                    any(row['id'] == scenario_id for row in current_scenarios.json().get('scenarios', [])),
                ]
                statuses = [r.status_code for r in (current_content, current_scenarios, fresh, replay, progressed)]
                print('GOV06_CASE_POSTIMAGE ' + json.dumps({
                    'label': 'reviewer_loss_visibility_' + mode, 'backend_pid': pid,
                    'visible': visible, 'statuses': statuses, 'unchanged': after == before,
                    'before_sha256': _digest(before), 'after_sha256': _digest(after),
                }, sort_keys=True), flush=True)
                assert statuses == [200, 200, 404, 404, 409]
                assert visible == [False, False]
                assert progressed.json() == {'detail': UNAVAILABLE}
                assert pid > 0 and after == before
                assert after['content']['review_status'] == 'approved' and after['content']['published_at']
                safety_exit = client.post(choices, headers=headers, json={'choice': 'skip', 'expected_revision': 1})
                assert safety_exit.status_code == 200, safety_exit.text
                assert safety_exit.json()['session']['revision'] == 2
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_audit WHERE resource_id IN "
                    "(SELECT id::text FROM sunday_school_ai_formation_records WHERE email=%s AND idempotency_key=ANY(%s))",
                    (email, keys),
                )
                cur.execute(
                    "DELETE FROM sunday_school_ai_formation_records WHERE email=%s AND idempotency_key=ANY(%s)",
                    (email, keys),
                )
                conn.commit()


def _overlapping_case_publish(database, client, headers, content_id, newer_version, newer_request, publish_older):
    target = sql.SQL('NEW.id={} AND NEW.version={}').format(sql.Literal(content_id), sql.Literal(newer_version))
    return _overlap_case_write(database, client, headers, newer_request, publish_older,
                               'sunday_school_ai_formation_content', 'published_at', target)


def _overlap_case_write(database, client, headers, request, attempt, table_name, column, target):
    suffix = uuid.uuid4().hex[:12]
    gate_key = int(suffix, 16)
    gate_trigger = sql.Identifier('practice_publish_gate_' + suffix)
    with closing(database()) as holder, closing(database()) as observer:
        with holder.cursor() as cur:
            cur.execute('SELECT pg_backend_pid(),pg_advisory_xact_lock(%s)', (gate_key,))
            holder_pid = cur.fetchone()[0]
        with observer.cursor() as cur:
            cur.execute('SELECT current_schema()')
            schema = cur.fetchone()[0]
            function = sql.Identifier(schema, 'practice_publish_gate_' + suffix)
            table = sql.Identifier(schema, table_name)
            cur.execute(sql.SQL(
                'CREATE FUNCTION {}() RETURNS trigger LANGUAGE plpgsql AS $$ '
                'BEGIN IF {} THEN PERFORM pg_catalog.pg_advisory_xact_lock({}); '
                'END IF; RETURN NEW; END $$'
            ).format(function, target, sql.Literal(gate_key)))
            cur.execute(sql.SQL('CREATE TRIGGER {} BEFORE UPDATE OF {} ON {} FOR EACH ROW '
                                'EXECUTE FUNCTION {}()').format(gate_trigger, sql.Identifier(column), table, function))
            observer.commit()
        base_url = client.base_url
        assert base_url.host == '127.0.0.1' and base_url.port > 0
        try:
            with httpx.Client(base_url=base_url, timeout=5, trust_env=False) as other_client, \
                    ThreadPoolExecutor(max_workers=1) as pool:
                path, body = request
                future = pool.submit(other_client.post, path, headers=headers, json=body)
                try:
                    blocked_pids = []
                    deadline = time.monotonic() + 2
                    while not blocked_pids and time.monotonic() < deadline:
                        with observer.cursor() as cur:
                            cur.execute("SELECT pid FROM pg_stat_activity WHERE wait_event='advisory' "
                                        "AND %s=ANY(pg_blocking_pids(pid))", (holder_pid,))
                            blocked_pids = [row[0] for row in cur.fetchall()]
                        observer.rollback()
                        if not blocked_pids:
                            time.sleep(0.01)
                    assert len(blocked_pids) == 1 and blocked_pids[0] != holder_pid
                    competing = attempt()
                finally:
                    holder.rollback()
                pending = future.result(timeout=5)
        finally:
            with observer.cursor() as cur:
                cur.execute(sql.SQL('DROP TRIGGER {} ON {}').format(gate_trigger, table))
                cur.execute(sql.SQL('DROP FUNCTION {}()').format(function))
                observer.commit()
    return pending, competing, holder_pid, blocked_pids[0]


@pytest.mark.parametrize('owner', ['publisher', 'learner'])
def test_practice_case_learner_and_newer_publication_are_fenced(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, owner,
):
    client, database, _, _ = case_runtime_service
    team, (publisher, publisher_headers), learners = actors
    _configure_env(monkeypatch, team, publisher)
    _, learner_headers, _ = learners['adult_learner']
    case_id = 'SYN-LEARN-PUBLISH-' + uuid.uuid4().hex[:10].upper()
    content_id = 'curriculum.batch10.case.' + case_id.lower()
    content_path = f'{BASE}/content/{content_id}/versions/2'
    start_path = f'{BASE}/scenarios/sessions'
    opening = {'scenario_id': case_id.lower(), 'idempotency_key': 'old-'+uuid.uuid4().hex}
    fresh = dict(opening, idempotency_key='fresh-'+uuid.uuid4().hex)
    sessions = []

    with (
        _inserted_case_row(database, content_id=content_id, version='1', payload=_synthetic_approved_case(case_id),
                           review_status='approved', published=True),
        _inserted_case_row(database, content_id=content_id, version='2',
                           payload=_synthetic_approved_case(case_id, version=2)) as (_, _, digest),
    ):
        for role in required_reviews('10'):
            review = client.post(f'{content_path}/reviews', headers=team[role][1], json={
                'reviewer_role': role, 'decision': 'approve', 'content_sha256': digest,
                'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role],
            })
            assert review.status_code == 201, review.text
        opened = client.post(start_path, headers=learner_headers, json=opening)
        assert opened.status_code == 201, opened.text
        sid = opened.json()['session']['id']
        sessions.append(sid)
        choices = f'{start_path}/{sid}/choices'
        choice_body = {'choice': 'observe', 'expected_revision': 1}
        publication = (f'{content_path}/publish', {'content_sha256': digest, 'reason_code': 'LEARNER_OVERLAP'})

        def try_publication():
            return client.post(publication[0], headers=publisher_headers, json=publication[1])

        def try_learner_requests():
            started = client.post(start_path, headers=learner_headers, json=fresh)
            if started.status_code == 201:
                sessions.append(started.json()['session']['id'])
            return [started, client.post(start_path, headers=learner_headers, json=opening),
                    client.post(choices, headers=learner_headers, json=choice_body)]

        _, before = _bound_session_image(database, sid)
        try:
            if owner == 'publisher':
                pending, rejected, holder, backend = _overlapping_case_publish(
                    database, client, publisher_headers, content_id, '2', publication, try_learner_requests,
                )
            else:
                target = sql.SQL('NEW.id={}::uuid').format(sql.Literal(sid))
                pending, competing, holder, backend = _overlap_case_write(
                    database, client, learner_headers, (choices, choice_body), try_publication,
                    'sunday_school_ai_formation_records', 'revision', target,
                )
                rejected = [competing]
            pid, after = _bound_session_image(database, sid)
            publication_image = _emit_postimage(database, 'learner_publication_state_' + owner, content_id, '2')
            print('GOV06_CASE_POSTIMAGE ' + json.dumps({
                'label': 'learner_publication_overlap_' + owner, 'backend_pid': pid, 'sha256': _digest(after),
                'lock_pids': [holder, backend], 'pending': pending.status_code,
                'competing': [response.status_code for response in rejected], 'unchanged': before == after,
                'published': publication_image['published_at'] is not None, 'spawned': len(sessions) - 1,
            }), flush=True)
            assert pending.status_code == 200, pending.text
            assert all(response.status_code == 409 for response in rejected)
            if owner == 'publisher':
                assert all(response.json() == {'detail': UNAVAILABLE} for response in rejected)
                assert after == before and len(sessions) == 1
                revision = 1
            else:
                assert rejected[0].json()['detail'] == 'Practice case publication is being changed'
                assert publication_image['published_at'] is None
                assert pending.json()['session']['revision'] == 2
                retried = try_publication()
                assert retried.status_code == 200, retried.text
                revision = 2
                normal_connection = ai_formation._state["get_db"]

                def repeatable_read_connection():
                    conn = normal_connection()
                    conn.set_session(isolation_level='REPEATABLE READ')
                    return conn

                with monkeypatch.context() as patch:
                    patch.setitem(ai_formation._state, 'get_db', repeatable_read_connection)
                    denied_publish = try_publication()
                    denied_start = client.post(start_path, headers=learner_headers, json=fresh)
                assert denied_publish.status_code == denied_start.status_code == 409
                assert denied_publish.json()['detail'] == 'Practice case publication requires READ COMMITTED isolation'
                assert denied_start.json() == {'detail': UNAVAILABLE}
            progressed = client.post(choices, headers=learner_headers, json=dict(choice_body, expected_revision=revision))
            assert progressed.status_code == 409
            exited = client.post(choices, headers=learner_headers, json={'choice': 'skip', 'expected_revision': revision})
            assert exited.status_code == 200
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=ANY(%s)', (sessions,))
                cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE id=ANY(%s::uuid[])', (sessions,))
                conn.commit()


@pytest.mark.parametrize('mode', ['newer_active', 'newer_retired', 'overlap'])
def test_older_practice_case_publication_is_rejected(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, mode,
):
    client, database, _, _ = case_runtime_service
    team, (publisher, publisher_headers), _ = actors
    _configure_env(monkeypatch, team, publisher)
    case_id = 'SYN-PUBLISH-ORDER-' + uuid.uuid4().hex[:10].upper()
    content_id = 'curriculum.batch10.case.' + case_id.lower()
    older, newer = ('1.2.0', '1.10.0') if mode == 'newer_retired' else ('2', '10')
    path = f'{BASE}/content/{content_id}/versions'

    def image(version):
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('SELECT pg_backend_pid(),to_jsonb(c) FROM sunday_school_ai_formation_content c '
                        'WHERE id=%s AND version=%s', (content_id, version))
            pid, content = cur.fetchone()
            cur.execute("SELECT to_jsonb(a) FROM sunday_school_ai_formation_audit a "
                        "WHERE resource_id=%s AND action='content.published' ORDER BY id",
                        (f'{content_id}@{version}',))
            return pid, (content, cur.fetchall())

    with (
        _inserted_case_row(database, content_id=content_id, version=older,
                           payload=_synthetic_approved_case(case_id, version=int(older.split('.')[0]))) as (_, _, old_hash),
        _inserted_case_row(database, content_id=content_id, version=newer,
                           payload=dict(_synthetic_approved_case(case_id, version=int(newer.split('.')[0])),
                                        title='Newer synthetic case')) as (_, _, new_hash),
    ):
        for version, digest in [(older, old_hash), (newer, new_hash)]:
            for role in required_reviews('10'):
                response = client.post(f'{path}/{version}/reviews', headers=team[role][1], json={
                    'reviewer_role': role, 'decision': 'approve', 'content_sha256': digest,
                    'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role],
                })
                assert response.status_code == 201, response.text
        new_request = (f'{path}/{newer}/publish', {'content_sha256': new_hash, 'reason_code': 'ORDER_CHECK'})

        def publish_older():
            return client.post(f'{path}/{older}/publish', headers=publisher_headers,
                               json={'content_sha256': old_hash, 'reason_code': 'ORDER_CHECK'})

        _, before = image(older)
        lock_pids = []
        if mode == 'overlap':
            current, denied, holder_pid, publisher_pid = _overlapping_case_publish(
                database, client, publisher_headers, content_id, newer, new_request, publish_older,
            )
            lock_pids = [holder_pid, publisher_pid]
        else:
            current = client.post(new_request[0], headers=publisher_headers, json=new_request[1])
            assert current.status_code == 200, current.text
            if mode == 'newer_retired':
                retired = client.post(f'{path}/{newer}/retire', headers=publisher_headers)
                assert retired.status_code == 200, retired.text
            denied = publish_older()
        pid, after = image(older)
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'publish_version_order_' + mode, 'backend_pid': pid, 'sha256': _digest(after),
            'statuses': [current.status_code, denied.status_code], 'unchanged': after == before,
            'audit_delta': len(after[1]) - len(before[1]), 'lock_pids': lock_pids,
        }), flush=True)
        assert current.status_code == 200, current.text
        assert denied.status_code == 409, denied.text
        assert after == before
        if mode == 'overlap':
            assert denied.json()['detail'] == 'Practice case publication is being changed'
            retry = publish_older()
            assert retry.status_code == 409
            assert retry.json()['detail'] == 'A newer or equivalent practice case version has already been released'
            assert image(older)[1] == before
        else:
            assert denied.json()['detail'] == 'A newer or equivalent practice case version has already been released'


@pytest.mark.parametrize('mode', ['managed', 'legacy', 'concurrent', 'disjoint'])
def test_scenario_publication_prevents_visible_identity_collision(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, mode,
):
    client, database, _, _ = case_runtime_service
    team, (publisher, headers), learners = actors
    _configure_env(monkeypatch, team, publisher)
    case_id = 'SYN-PUBLISH-IDENTITY-' + uuid.uuid4().hex[:10].upper()
    scenario_id = case_id.lower()
    primary = 'curriculum.batch10.case.' + scenario_id
    candidate = 'curriculum.batch10.collision.' + scenario_id
    kind = 'scenario-runtime-scenarios.seed' if mode == 'legacy' else 'cases'
    candidate_ages = ('13_15',) if mode == 'disjoint' else ('adult',)
    payload = _synthetic_approved_case(scenario_id)
    if mode == 'legacy':
        payload = {'scenarios': [{
            'id': scenario_id, 'title': 'Synthetic legacy identity', 'trigger': 'Synthetic governance workflow',
            'formation_tension': 'Overlapping scenario audience', 'audience': ['adult'], 'safe_outcomes': ['skip'],
        }]}
    roles = required_reviews('10')

    def approve(content_id, digest, role):
        response = client.post(f'{BASE}/content/{content_id}/versions/1/reviews', headers=team[role][1], json={
            'reviewer_role': role, 'decision': 'approve', 'content_sha256': digest,
            'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role],
        })
        assert response.status_code == 201, response.text
        return response.json()

    def image():
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT pg_backend_pid(),c.published_at,c.retired_at,"
                "(SELECT count(*) FROM sunday_school_ai_formation_audit a WHERE a.resource_id=c.id || '@' || c.version "
                "AND a.action='content.published') FROM sunday_school_ai_formation_content c WHERE c.id=%s AND c.version='1'",
                (candidate,),
            )
            pid, *row = cur.fetchone()
            return pid, row

    with (
        _inserted_case_row(database, content_id=primary, version='1',
                           payload=_synthetic_approved_case(case_id)) as (_, _, primary_hash),
        _inserted_case_row(database, content_id=candidate, version='1', content_kind=kind,
                           age_bands=candidate_ages, payload=payload) as (_, _, candidate_hash),
    ):
        for content_id, digest in ((primary, primary_hash), (candidate, candidate_hash)):
            for role in roles:
                review = approve(content_id, digest, role)
            assert review['publishable'] is True
        primary_version = f'{BASE}/content/{primary}/versions/1'
        candidate_path = f'{BASE}/content/{candidate}/versions/1/publish'
        primary_request = (f'{primary_version}/publish',
                           {'content_sha256': primary_hash, 'reason_code': 'PRIMARY_SCENARIO'})
        candidate_body = {'content_sha256': candidate_hash, 'reason_code': 'SCENARIO_IDENTITY_CHECK'}

        def publish_candidate():
            return client.post(candidate_path, headers=headers, json=candidate_body)

        _, before = image()
        lock_pids = []
        if mode == 'concurrent':
            first, second, holder_pid, writer_pid = _overlapping_case_publish(
                database, client, headers, primary, '1', primary_request, publish_candidate,
            )
            lock_pids = [holder_pid, writer_pid]
        else:
            first = client.post(primary_request[0], headers=headers, json=primary_request[1])
            second = publish_candidate()
        retry = publish_candidate() if mode == 'concurrent' else second
        pid, after = image()
        approval = approve(candidate, candidate_hash, roles[-1])
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'scenario_publication_identity_' + mode, 'backend_pid': pid,
            'statuses': [first.status_code, second.status_code, retry.status_code],
            'unchanged': after == before, 'published_audits': after[2],
            'publishable': approval['publishable'], 'review_status': approval['reviewStatus'],
            'lock_pids': lock_pids,
        }, sort_keys=True), flush=True)
        assert first.status_code == 200, first.text
        assert approval['reviewStatus'] == 'approved'
        if mode == 'disjoint':
            assert retry.status_code == 200, retry.text
            assert after[0] is not None and after[2] == 1 and approval['publishable'] is True
            for actor, expected in (('adult_learner', primary), ('teen_learner', candidate)):
                visible = client.get(f'{BASE}/scenarios', headers=learners[actor][1])
                assert visible.status_code == 200, visible.text
                assert [s['contentId'] for s in visible.json()['scenarios'] if s['id'] == scenario_id] == [expected]
        else:
            assert second.status_code == retry.status_code == 409
            assert after == before and approval['publishable'] is False
            assert retry.json()['detail'] == 'Scenario identity overlaps an existing learner publication'
            if mode == 'concurrent':
                assert second.json()['detail'] == 'Scenario identity publication is being changed'
                assert len(set(lock_pids)) == 2 and min(lock_pids) > 0
            assert client.post(f'{primary_version}/retire', headers=headers).status_code == 200
            recovered = publish_candidate()
            assert recovered.status_code == 200, recovered.text
            assert image()[1][2] == 1


@pytest.mark.parametrize('newer_state', ['active', 'retired', 'publishing'])
def test_practice_case_review_publishability_matches_released_versions(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, newer_state,
):
    client, database, _, _ = case_runtime_service
    team, (publisher, publisher_headers), _ = actors
    _configure_env(monkeypatch, team, publisher)
    case_id = 'SYN-REVIEW-READY-' + uuid.uuid4().hex[:10].upper()
    content_id = 'curriculum.batch10.case.' + case_id.lower()
    path = f'{BASE}/content/{content_id}/versions'
    roles = required_reviews('10')

    def approve(version, digest, role):
        return client.post(f'{path}/{version}/reviews', headers=team[role][1], json={
            'reviewer_role': role, 'decision': 'approve', 'content_sha256': digest,
            'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role],
        })

    def stored_review():
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('SELECT pg_backend_pid(),review_status,review_event_seq_counter '
                        'FROM sunday_school_ai_formation_content WHERE id=%s AND version=%s', (content_id, '1'))
            pid, status, sequence = cur.fetchone()
            cur.execute("SELECT id::text,content_sha256 FROM sunday_school_ai_formation_content_reviews "
                        "WHERE content_id=%s AND content_version='1' ORDER BY event_seq DESC LIMIT 1", (content_id,))
            return pid, status, sequence, cur.fetchone()

    with (
        _inserted_case_row(database, content_id=content_id, version='1',
                           payload=_synthetic_approved_case(case_id)) as (_, _, older_digest),
        _inserted_case_row(database, content_id=content_id, version='2',
                           payload=_synthetic_approved_case(case_id, version=2)) as (_, _, newer_digest),
    ):
        for version, digest in [('1', older_digest), ('2', newer_digest)]:
            for role in roles:
                response = approve(version, digest, role)
                assert response.status_code == 201, response.text
            assert response.json()['publishable'] is True
        _, _, previous_sequence, _ = stored_review()
        publication = (f'{path}/2/publish', {'content_sha256': newer_digest, 'reason_code': 'READINESS_CHECK'})

        def review_older():
            return approve('1', older_digest, roles[-1])

        overlap_pids = []
        if newer_state == 'publishing':
            published, reviewed, holder, backend = _overlapping_case_publish(
                database, client, publisher_headers, content_id, '2', publication, review_older,
            )
            overlap_pids = [holder, backend]
        else:
            published = client.post(publication[0], headers=publisher_headers, json=publication[1])
            assert published.status_code == 200, published.text
            if newer_state == 'retired':
                retired = client.post(f'{path}/2/retire', headers=publisher_headers)
                assert retired.status_code == 200, retired.text
            reviewed = review_older()
        assert published.status_code == 200 and reviewed.status_code == 201
        denied = client.post(f'{path}/1/publish', headers=publisher_headers, json={
            'content_sha256': older_digest, 'reason_code': 'READINESS_CHECK',
        })
        recorded = reviewed.json()
        pid, status, sequence, latest = stored_review()
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'review_release_readiness_' + newer_state, 'backend_pid': pid,
            'sha256': _digest([status, sequence, latest]), 'lock_pids': overlap_pids,
            'publishable': recorded['publishable'], 'review_status': recorded['reviewStatus'],
            'review_persisted': latest == (recorded['reviewId'], older_digest) and sequence == previous_sequence + 1,
            'publish_status': denied.status_code,
        }), flush=True)
        assert recorded['publishable'] is False
        assert recorded['reviewStatus'] == status == 'approved'
        assert pid > 0 and latest == (recorded['reviewId'], older_digest) and sequence == previous_sequence + 1
        assert denied.status_code == 409


@pytest.mark.parametrize(('old_version', 'new_version', 'withdrawal'), [
    pytest.param('2', '10', 'retirement', id='integer-retirement'),
    pytest.param('1.2.0', '1.10.0', 'adverse_review', id='semver-adverse-review'),
])
def test_withdrawn_newer_case_never_reexposes_old_version(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, old_version, new_version, withdrawal,
):
    client, database, _, _ = case_runtime_service
    team, (publisher, publisher_headers), learners = actors
    _configure_env(monkeypatch, team, publisher)
    _, headers, _ = learners['adult_learner']
    case_id = 'SYN-NOFALLBACK-' + uuid.uuid4().hex[:10].upper()
    scenario_id = case_id.lower()
    content_id = 'curriculum.batch10.case.' + scenario_id
    old_payload = _synthetic_approved_case(case_id, version=int(old_version.split('.')[0]))
    new_payload = dict(_synthetic_approved_case(case_id, version=int(new_version.split('.')[0])),
                       title='Newer synthetic case')
    content_path = f'{BASE}/content/{content_id}/versions/{new_version}'
    start_path = f'{BASE}/scenarios/sessions'
    opening = {'scenario_id': scenario_id, 'idempotency_key': 'old-'+uuid.uuid4().hex}
    sessions = []

    def listed_versions():
        content = client.get(f'{BASE}/content?batch_id=10', headers=headers)
        catalog = client.get(f'{BASE}/scenarios', headers=headers)
        assert content.status_code == catalog.status_code == 200
        return ([row['version'] for row in content.json()['content'] if row['id'] == content_id],
                [row['contentVersion'] for row in catalog.json()['scenarios'] if row['id'] == scenario_id])

    def review(role, decision):
        return client.post(f'{content_path}/reviews', headers=team[role][1], json={
            'reviewer_role': role, 'decision': decision, 'content_sha256': digest,
            'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role] if decision == 'approve' else ['WITHDRAWAL'],
        })

    with (
        _inserted_case_row(database, content_id=content_id, version=old_version, payload=old_payload,
                           review_status='approved', published=True),
        _inserted_case_row(database, content_id=content_id, version=new_version, payload=new_payload) as (_, _, digest),
    ):
        assert listed_versions() == ([old_version], [old_version])
        started = client.post(start_path, headers=headers, json=opening)
        assert started.status_code == 201, started.text
        sid = started.json()['session']['id']
        sessions.append(sid)
        choices = f'{start_path}/{sid}/choices'
        try:
            for role in required_reviews('10'):
                response = review(role, 'approve')
                assert response.status_code == 201, response.text
            published = client.post(f'{content_path}/publish', headers=publisher_headers, json={
                'content_sha256': digest, 'reason_code': 'SYNTHETIC_NO_FALLBACK',
            })
            assert published.status_code == 200, published.text
            while_live = listed_versions()
            if withdrawal == 'retirement':
                withdrawn = client.post(f'{content_path}/retire', headers=publisher_headers)
                assert withdrawn.status_code == 200, withdrawn.text
            else:
                withdrawn = review('theology_reviewer', 'request_changes')
                assert withdrawn.status_code == 201, withdrawn.text
            after_withdrawal = listed_versions()
            _, before = _bound_session_image(database, sid)
            fresh = client.post(start_path, headers=headers, json=dict(opening, idempotency_key='fresh-'+uuid.uuid4().hex))
            if fresh.status_code == 201:
                sessions.append(fresh.json()['session']['id'])
            replay = client.post(start_path, headers=headers, json=opening)
            progressed = client.post(choices, headers=headers, json={'choice': 'observe', 'expected_revision': 1})
            pid, after = _bound_session_image(database, sid)
            print('GOV06_CASE_POSTIMAGE ' + json.dumps({
                'label': 'no_version_fallback_' + withdrawal, 'backend_pid': pid, 'sha256': _digest(after),
                'while_live': while_live, 'after_withdrawal': after_withdrawal, 'unchanged': after == before,
                'statuses': [fresh.status_code, replay.status_code, progressed.status_code],
            }), flush=True)
            assert while_live == ([new_version], [new_version])
            assert after_withdrawal == ([], [])
            assert fresh.status_code == replay.status_code == 404
            assert progressed.status_code == 409 and progressed.json() == {'detail': UNAVAILABLE}
            assert pid > 0 and after == before
            safe_exit = client.post(choices, headers=headers, json={'choice': 'skip', 'expected_revision': 1})
            assert safe_exit.status_code == 200
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=ANY(%s)', (sessions,))
                cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE id=ANY(%s::uuid[])', (sessions,))
                conn.commit()


@pytest.mark.parametrize('event', [
    'retirement', 'adverse_review', 'publish_retry', 'publication_lock',
    'legacy_retirement', 'legacy_adverse_review', 'legacy_publish_retry',
])
def test_case_session_tracks_the_current_publication_interval(
    case_runtime_service, actors, isolated_rate_limits, monkeypatch, event,
):
    event_id = event
    legacy = event.startswith('legacy_')
    event = event.removeprefix('legacy_')
    client, database, _, _ = case_runtime_service
    team, (publisher, publisher_headers), learners = actors
    _configure_env(monkeypatch, team, publisher)
    _, headers, _ = learners['adult_learner']
    case_id = 'SYN-INTERVAL-' + uuid.uuid4().hex[:10].upper()
    scenario_id = case_id.lower()
    content_id = 'curriculum.batch10.case.' + scenario_id
    if legacy:
        payload = {'scenarios': [{
            'id': scenario_id, 'title': 'Synthetic legacy scenario', 'trigger': 'Synthetic test only',
            'formation_tension': 'Synthetic test only', 'safe_outcomes': ['observe'], 'audience': ['adult'],
        }]}
    else:
        payload = _synthetic_approved_case(case_id)
    content_kind = 'scenario-runtime-scenarios.seed' if legacy else 'practice-case'
    session_ids = []

    with _inserted_case_row(database, content_id=content_id, version='1', content_kind=content_kind,
                            payload=payload) as (_, version, digest):
        path = f'{BASE}/content/{content_id}/versions/{version}'
        def review(role, decision):
            return client.post(f'{path}/reviews', headers=team[role][1], json={
                'reviewer_role': role, 'decision': decision, 'content_sha256': digest,
                'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role] if decision == 'approve' else ['BOUNDARY_REVIEW'],
            })

        def publish():
            answer = client.post(f'{path}/publish', headers=publisher_headers, json={
                'content_sha256': digest, 'reason_code': 'PRACTICE_CASE_INTERVAL_CHECK',
            })
            assert answer.status_code == 200, answer.text
            return answer.json()['publishedAt']

        start_path = f'{BASE}/scenarios/sessions'
        opening = {'scenario_id': scenario_id, 'idempotency_key': 'interval-' + uuid.uuid4().hex}
        for role in required_reviews('10'):
            assert review(role, 'approve').status_code == 201
        first_publication = publish()
        start = client.post(start_path, headers=headers, json=opening)
        assert start.status_code == 201, start.text
        sid = start.json()['session']['id']
        session_ids.append(sid)
        choices = f'{start_path}/{sid}/choices'
        try:
            if event == 'publication_lock':
                _, before = _bound_session_image(database, sid)
                with closing(database()) as blocker, blocker.cursor() as cur:
                    cur.execute('SELECT pg_backend_pid() FROM sunday_school_ai_formation_content '
                                'WHERE id=%s AND version=%s FOR UPDATE', (content_id, version))
                    lock_pid = cur.fetchone()[0]
                    retry = client.post(start_path, headers=headers, json=opening)
                    choice = client.post(choices, headers=headers, json={'choice': 'observe', 'expected_revision': 1})
                    blocker.rollback()
                pid, after = _bound_session_image(database, sid)
                print('GOV06_CASE_POSTIMAGE ' + json.dumps({
                    'label': 'case_publication_interval_' + event, 'backend_pid': pid, 'lock_pid': lock_pid,
                    'sha256': _digest(after), 'unchanged': after == before,
                    'retry': retry.status_code, 'choice': choice.status_code,
                }, sort_keys=True), flush=True)
                assert retry.status_code == choice.status_code == 409
                assert pid > 0 and lock_pid > 0 and lock_pid != pid and after == before
                continue_response = client.post(choices, headers=headers, json={'choice': 'observe', 'expected_revision': 1})
                assert continue_response.status_code == 200
                return
            if event == 'retirement':
                retired = client.post(f'{path}/retire', headers=publisher_headers)
                assert retired.status_code == 200, retired.text
            elif event == 'adverse_review':
                adverse = review('theology_reviewer', 'request_changes')
                assert adverse.status_code == 201 and adverse.json()['publishable'] is False
            if event != 'publish_retry':
                assert client.get(f'{BASE}/scenarios', headers=headers).json()['scenarios'] == []
            if event == 'adverse_review':
                approved = review('theology_reviewer', 'approve')
                assert approved.status_code == 201 and approved.json()['publishable'] is True

            current_publication = publish()
            _, before = _bound_session_image(database, sid)
            retry = client.post(start_path, headers=headers, json=opening)
            choice = client.post(choices, headers=headers, json={'choice': 'observe', 'expected_revision': 1})
            pid, after = _bound_session_image(database, sid)
            print('GOV06_CASE_POSTIMAGE ' + json.dumps({
                'label': 'case_publication_interval_' + event_id, 'backend_pid': pid, 'sha256': _digest(after),
                'same_interval': first_publication == current_publication, 'unchanged': after == before,
                'retry': retry.status_code, 'choice': choice.status_code,
            }, sort_keys=True), flush=True)
            assert pid > 0
            if event == 'publish_retry':
                assert current_publication == first_publication
                assert retry.status_code == 201 and retry.json()['session']['id'] == sid
                assert choice.status_code == 200 and choice.json()['session']['revision'] == 2
            else:
                assert current_publication != first_publication
                assert retry.status_code == choice.status_code == 409
                assert retry.json() == choice.json() == {'detail': UNAVAILABLE}
                assert after == before
                safe_exit = client.post(choices, headers=headers, json={'choice': 'skip', 'expected_revision': 1})
                assert safe_exit.status_code == 200
                fresh = client.post(start_path, headers=headers, json=dict(opening, idempotency_key='new-' + uuid.uuid4().hex))
                assert fresh.status_code == 201 and fresh.json()['idempotentReplay'] is False
                fresh_id = fresh.json()['session']['id']
                session_ids.append(fresh_id)
                assert fresh_id != sid
                progressed = client.post(f'{start_path}/{fresh_id}/choices', headers=headers,
                                         json={'choice': 'observe', 'expected_revision': 1})
                assert progressed.status_code == 200
        finally:
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=ANY(%s)',
                            (session_ids,))
                cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE id=ANY(%s::uuid[])',
                            (session_ids,))
                conn.commit()


@pytest.mark.parametrize('disposition', ['HIGH_RISK_HOLD', 'UNRECOGNIZED'])
def test_unsafe_case_disposition_blocks_learner_routes(practice_session, disposition):
    client, database, headers, content_id, _, payload, body, session = practice_session
    sid = session['id']
    unsafe_source = dict(payload, safety_disposition=disposition)
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute("UPDATE sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s "
                    "WHERE id=%s AND version='1'", (Json(unsafe_source), _digest(unsafe_source), content_id))
        assert cur.rowcount == 1
        conn.commit()

    key = 'unsafe-start-' + uuid.uuid4().hex
    _, before = _bound_session_image(database, sid)
    try:
        content = client.get(f'{BASE}/content?batch_id=10', headers=headers)
        catalog = client.get(f'{BASE}/scenarios', headers=headers)
        start = client.post(f'{BASE}/scenarios/sessions', headers=headers, json=dict(body, idempotency_key=key))
        choice = client.post(f'{BASE}/scenarios/sessions/{sid}/choices', headers=headers,
                             json={'choice': 'observe', 'expected_revision': 1})
        pid, after = _bound_session_image(database, sid)
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('SELECT count(*) FROM sunday_school_ai_formation_records WHERE idempotency_key=%s', (key,))
            new_rows = cur.fetchone()[0]
        responses = (content, catalog, start, choice)
        statuses = [response.status_code for response in responses]
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'learner_disposition_' + disposition, 'backend_pid': pid, 'sha256': _digest(after),
            'unchanged': after == before, 'statuses': statuses, 'new_rows': new_rows,
        }, sort_keys=True), flush=True)
        assert statuses == [409, 409, 409, 409]
        assert all(response.json() == {'detail': UNAVAILABLE} for response in responses)
        assert pid > 0 and after == before and new_rows == 0
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE resource_id IN '
                        '(SELECT id::text FROM sunday_school_ai_formation_records WHERE idempotency_key=%s)', (key,))
            cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE idempotency_key=%s', (key,))
            conn.commit()


@pytest.mark.parametrize('drift', ['payload_hash', 'content_id'])
def test_case_session_rejects_same_version_source_drift(practice_session, drift):
    client, database, headers, content_id, replacement_id, payload, body, session = practice_session
    sid = session['id']
    path = f'{BASE}/scenarios/sessions'
    assert client.post(path, headers=headers, json=body).json()['idempotentReplay'] is True
    _, before = _bound_session_image(database, sid)

    with closing(database()) as conn, conn.cursor() as cur:
        if drift == 'payload_hash':
            changed = dict(payload, title='Revised content for the same synthetic version')
            cur.execute('UPDATE sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s '
                        "WHERE id=%s AND version='1'", (Json(changed), _digest(changed), content_id))
            assert cur.rowcount == 1
        else:
            cur.execute("UPDATE sunday_school_ai_formation_content SET retired_at=NOW() WHERE id=%s AND version='1'",
                        (content_id,))
            assert cur.rowcount == 1
            cur.execute("UPDATE sunday_school_ai_formation_content SET published_at=NOW() WHERE id=%s AND version='1'",
                        (replacement_id,))
            assert cur.rowcount == 1
        conn.commit()

    retry = client.post(path, headers=headers, json=body)
    choice = client.post(f'{path}/{sid}/choices', headers=headers, json={'choice': 'observe', 'expected_revision': 1})
    pid, after = _bound_session_image(database, sid)
    print('GOV06_CASE_POSTIMAGE ' + json.dumps({
        'label': 'bound_case_drift_' + drift, 'backend_pid': pid, 'sha256': _digest(after),
        'unchanged': after == before, 'retry': retry.status_code, 'choice': choice.status_code,
    }, sort_keys=True), flush=True)
    assert [retry.status_code, choice.status_code] == [409, 409]
    assert choice.json() == {'detail': UNAVAILABLE}
    assert pid > 0 and before == after


def test_case_source_binding_is_owned_by_the_start_route(practice_session):
    client, database, headers, content_id, _, payload, _, session = practice_session
    sid = session['id']
    _, before = _bound_session_image(database, sid)
    unbound = {name: value for name, value in session['payload_json'].items() if name != 'practice_case_source'}
    binding = {'content_id': content_id, 'content_sha256': _digest(payload)}
    forged = client.post(f'{BASE}/records', headers=headers, json={
        'record_type': 'scenario_session', 'payload': dict(unbound, practice_case_source=binding),
        'idempotency_key': 'forged-' + uuid.uuid4().hex,
    })
    replaced = client.patch(f'{BASE}/records/{sid}', headers=headers,
                            json={'payload': unbound, 'expected_revision': 1})
    pid, after = _bound_session_image(database, sid)
    print('GOV06_CASE_POSTIMAGE ' + json.dumps({
        'label': 'bound_case_server_owned', 'backend_pid': pid, 'sha256': _digest(after),
        'unchanged': after == before, 'forged': forged.status_code, 'replacement': replaced.status_code,
    }, sort_keys=True), flush=True)
    assert [forged.status_code, replaced.status_code] == [422, 409]
    assert session['payload_json']['practice_case_source'] == binding
    assert pid > 0 and before == after


def test_unbound_existing_case_session_can_only_exit_safely(practice_session):
    client, database, headers, _, _, _, _, session = practice_session
    sid = session['id']
    unbound = {name: value for name, value in session['payload_json'].items() if name != 'practice_case_source'}
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE sunday_school_ai_formation_records SET payload_json=%s,payload_hash=%s WHERE id=%s',
                    (Json(unbound), _digest(unbound), sid))
        assert cur.rowcount == 1
        conn.commit()
    _, before = _bound_session_image(database, sid)
    path = f'{BASE}/scenarios/sessions/{sid}/choices'
    choice = client.post(path, headers=headers, json={'choice': 'observe', 'expected_revision': 1})
    pid, after = _bound_session_image(database, sid)
    print('GOV06_CASE_POSTIMAGE ' + json.dumps({
        'label': 'legacy_case_without_binding', 'backend_pid': pid, 'sha256': _digest(after),
        'unchanged': before == after, 'choice': choice.status_code,
    }, sort_keys=True), flush=True)
    assert choice.status_code == 409
    assert choice.json() == {'detail': UNAVAILABLE}
    assert pid > 0 and before == after
    stopped = client.post(path, headers=headers, json={'choice': 'safety_interrupt', 'expected_revision': 1})
    assert stopped.status_code == 200 and stopped.json()['session']['status'] == 'paused'


@pytest.mark.parametrize('transition', ['complete', 'resume'])
def test_generic_transition_cannot_change_bound_case_session(practice_session, transition):
    client, database, headers, _, _, _, _, session = practice_session
    sid = session['id']
    choices = f'{BASE}/scenarios/sessions/{sid}/choices'
    revision = 1
    if transition == 'resume':
        interrupted = client.post(
            choices, headers=headers, json={'choice': 'safety_interrupt', 'expected_revision': revision},
        )
        assert interrupted.status_code == 200, interrupted.text
        state = interrupted.json()['session']
        assert state['status'] == 'paused' and state['payload_json']['status'] == 'safety_interrupted'
        revision = state['revision']

    _, before = _bound_session_image(database, sid)
    response = client.post(f'{BASE}/records/{sid}/transition', headers=headers,
                           json={'transition': transition, 'expected_revision': revision})
    pid, after = _bound_session_image(database, sid)
    print('GOV06_CASE_POSTIMAGE ' + json.dumps({
        'label': 'bound_case_generic_' + transition, 'backend_pid': pid, 'sha256': _digest(after),
        'unchanged': after == before, 'status': response.status_code,
    }, sort_keys=True), flush=True)
    assert response.status_code == 409
    assert response.json() == {'detail': 'Bound practice case sessions must use the choices route'}
    assert pid > 0 and before == after
    if transition == 'complete':
        completed = client.post(choices, headers=headers, json={'choice': 'complete', 'expected_revision': revision})
        assert completed.status_code == 200 and completed.json()['session']['status'] == 'completed'
    else:
        erased = client.delete(f'{BASE}/records/{sid}', headers=headers)
        assert erased.status_code == 200 and erased.json()['status'] == 'deleted'
        _, (record, _) = _bound_session_image(database, sid)
        assert record[0] == {} and record[2] == 'deleted'


def test_generic_transition_still_supports_unbound_records(practice_session):
    client, database, headers, _, _, _, _, session = practice_session
    payload = {key: value for key, value in session['payload_json'].items() if key != 'practice_case_source'}
    created = client.post(f'{BASE}/records', headers=headers, json={
        'record_type': 'scenario_session', 'payload': payload, 'idempotency_key': 'record-' + uuid.uuid4().hex,
    })
    assert created.status_code == 201, created.text
    record = created.json()['record']
    sid = record['id']
    try:
        response = client.post(f'{BASE}/records/{sid}/transition', headers=headers,
                               json={'transition': 'pause', 'expected_revision': record['revision']})
        pid, (persisted, audits) = _bound_session_image(database, sid)
        print('GOV06_CASE_POSTIMAGE ' + json.dumps({
            'label': 'generic_unbound_pause', 'backend_pid': pid, 'sha256': _digest([persisted, audits]),
            'status': response.status_code, 'record_status': persisted[2],
        }, sort_keys=True), flush=True)
        assert response.status_code == 200 and response.json()['record']['status'] == 'paused'
        assert pid > 0 and persisted[3] == record['revision'] + 1 and audits == 2
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE resource_id=%s', (sid,))
            cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE id=%s', (sid,))
            conn.commit()
