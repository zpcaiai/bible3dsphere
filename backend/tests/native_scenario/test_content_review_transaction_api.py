"""Private PostgreSQL nonapproval review atomicity; no genuine human signoffs."""
from contextlib import closing, contextmanager
import hashlib
import json
import uuid

from psycopg2 import sql
import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_review_binding_transaction_api import prepare, bind
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env


def prepare_bound(svc, actors):
    slot, prior_review, cid = prepare(svc, actors, 'request_changes')
    with _bound_runtime_pool(svc):
        response = bind(svc, actors, slot, prior_review)
    assert response.status_code == 200, response.text
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT content_sha256,review_event_seq_counter FROM public.sunday_school_ai_formation_content '
                    'WHERE id=%s AND version=%s', (cid, '2'))
        digest, counter = cur.fetchone()
        cur.execute('SELECT assignment_status,human_review_id FROM public.sunday_school_ai_formation_review_work_orders '
                    'WHERE slot_id=%s', (slot,))
        status, bound = cur.fetchone()
        assert status == 'COMPLETED_CHANGES_REQUESTED' and str(bound) == prior_review and counter > 0
    payload = {'reviewer_role': 'theology_reviewer', 'decision': 'reject', 'content_sha256': digest,
               'reason_codes': ['LOCAL_SYNTHETIC_NONAPPROVAL_TRANSACTION'],
               'note': 'Synthetic local rejection; not genuine human review or acceptance.'}
    return cid, slot, counter, payload


def snapshot(database, cid, slot):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, order in [('sunday_school_ai_formation_content', 'id,version'),
                             ('sunday_school_ai_formation_content_reviews', 'id'),
                             ('sunday_school_ai_formation_review_work_orders', 'slot_id'),
                             ('sunday_school_ai_formation_audit', 'id')]:
            if table.endswith('_audit'):
                cur.execute(f'SELECT * FROM public.{table} WHERE resource_id IN (%s,%s) ORDER BY {order}',
                            (cid + '@2', slot))
            elif table.endswith('_content'):
                cur.execute(f'SELECT * FROM public.{table} WHERE id=%s AND version=%s ORDER BY {order}', (cid, '2'))
            else:
                cur.execute(f'SELECT * FROM public.{table} WHERE content_id=%s AND content_version=%s ORDER BY {order}',
                            (cid, '2'))
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('CONTENT_REVIEW_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'content': cid, 'images': images}), flush=True)
    return images


def review(svc, headers, cid, payload):
    return svc['client'].post(BASE + f'/content/{cid}/versions/2/reviews', headers=headers, json=payload)


def assert_reviewed(database, cid, slot, counter, payload, reviewer, review_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT id::text,content_sha256,reviewer_email,reviewer_role,decision,reason_codes_json,note,event_seq '
                    'FROM public.sunday_school_ai_formation_content_reviews WHERE id=%s', (review_id,))
        assert cur.fetchone() == (review_id, payload['content_sha256'], reviewer, 'theology_reviewer', 'reject',
                                 payload['reason_codes'], payload['note'], counter + 1)
        cur.execute('SELECT review_status,review_event_seq_counter,published_at,retired_at '
                    'FROM public.sunday_school_ai_formation_content WHERE id=%s AND version=%s', (cid, '2'))
        assert cur.fetchone() == ('pastoral_review', counter + 1, None, None)
        cur.execute('SELECT assignment_status,human_review_id FROM public.sunday_school_ai_formation_review_work_orders '
                    'WHERE slot_id=%s', (slot,))
        assert cur.fetchone() == ('REVOKED_REOPENED', None)
        cur.execute('SELECT actor_email,action,resource_type FROM public.sunday_school_ai_formation_audit '
                    "WHERE resource_id=%s AND action='content.reviewed' ORDER BY id", (cid + '@2',))
        assert cur.fetchall() == [(reviewer, 'content.reviewed', 'content_version')] * 2
        cur.execute("SELECT count(*) FROM public.sunday_school_ai_formation_content_reviews WHERE decision='approve'")
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT count(*) FROM public.sunday_school_ai_formation_review_work_orders "
                    "WHERE assignment_status='COMPLETED_APPROVED'")
        assert cur.fetchone()[0] == 0


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_review_audit_' + suffix, 'owned_review_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='content.reviewed' THEN "
                            "RAISE EXCEPTION 'Owned local review audit rejection' USING ERRCODE='23514'; "
                            'END IF; RETURN NEW; END; $body$').format(sql.Identifier(function)))
        cur.execute(sql.SQL('CREATE TRIGGER {} BEFORE INSERT ON public.sunday_school_ai_formation_audit '
                            'FOR EACH ROW EXECUTE FUNCTION public.{}()').format(sql.Identifier(trigger), sql.Identifier(function)))
        conn.commit()
    try:
        yield
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute(sql.SQL('DROP TRIGGER {} ON public.sunday_school_ai_formation_audit').format(sql.Identifier(trigger)))
            cur.execute(sql.SQL('DROP FUNCTION public.{}()').format(sql.Identifier(function)))
            conn.commit()


@pytest.mark.parametrize('shape', ['valid', 'audit-reject'])
def test_autocommit_content_review_cannot_commit_without_transaction(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    cid, slot, counter, payload = prepare_bound(svc, actors)
    before = snapshot(svc['operator_db'], cid, slot)
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('CONTENT_REVIEW_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return review(svc, actors['theology_reviewer'][1], cid, payload)

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    after = snapshot(svc['operator_db'], cid, slot)
    print('CONTENT_REVIEW_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape, 'content': cid,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Content review requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = review(svc, actors['theology_reviewer'][1], cid, payload)
    assert recovered.status_code == 201, recovered.text
    assert recovered.json()['publishable'] is False and recovered.json()['reviewStatus'] == 'pastoral_review'
    final = snapshot(svc['operator_db'], cid, slot)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_reviewed(svc['operator_db'], cid, slot, counter, payload, actors['theology_reviewer'][0], recovered.json()['reviewId'])


def test_transactional_content_review_audit_failure_rolls_back_and_boundaries_remain(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    monkeypatch.setenv('AI_FORMATION_THEOLOGY_REVIEWERS', actors['theology_reviewer'][0] + ',' + actors['author_account'][0])
    cid, slot, counter, payload = prepare_bound(svc, actors)
    before = snapshot(svc['operator_db'], cid, slot)
    with _bound_runtime_pool(svc):
        anonymous = review(svc, {}, cid, payload)
        unauthorized = review(svc, actors['blind_rater_1'][1], cid, payload)
        self_review = review(svc, actors['author_account'][1], cid, payload)
        stale = review(svc, actors['theology_reviewer'][1], cid, {**payload, 'content_sha256': '0' * 64})
    assert anonymous.status_code == 401
    assert unauthorized.status_code == 403
    assert self_review.status_code == 409 and self_review.json()['detail'] == 'Author cannot review the same content version'
    assert stale.status_code == 409 and stale.json()['detail'] == 'Content hash changed; review is stale'
    assert snapshot(svc['operator_db'], cid, slot) == before
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(svc):
            rejected = review(svc, actors['theology_reviewer'][1], cid, payload)
        after = snapshot(svc['operator_db'], cid, slot)
        assert rejected.status_code == 500, rejected.text
        assert after == before
    with _bound_runtime_pool(svc):
        recovered = review(svc, actors['theology_reviewer'][1], cid, payload)
    assert recovered.status_code == 201, recovered.text
    assert recovered.json()['publishable'] is False and recovered.json()['reviewStatus'] == 'pastoral_review'
    final = snapshot(svc['operator_db'], cid, slot)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_reviewed(svc['operator_db'], cid, slot, counter, payload, actors['theology_reviewer'][0], recovered.json()['reviewId'])
    with _bound_runtime_pool(svc):
        publication = svc['client'].post(BASE + f'/content/{cid}/versions/2/publish', headers=actors['publisher'][1],
                                       json={'content_sha256': payload['content_sha256'], 'reason_code': 'LOCAL_EXPECTED_DENIAL'})
    assert publication.status_code == 409 and publication.json()['detail'] == 'Qualification-only content cannot publish'
    assert snapshot(svc['operator_db'], cid, slot) == final
    print('CONTENT_REVIEW_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'content': cid,
          'anonymous_status': anonymous.status_code, 'unauthorized_status': unauthorized.status_code,
          'self_review_status': self_review.status_code, 'stale_status': stale.status_code,
          'http_status': rejected.status_code, 'recovery_status': recovered.status_code,
          'publication_status': publication.status_code, 'publishable': recovered.json()['publishable'],
          'before': before, 'after': after, 'final': final}), flush=True)
