"""Owned synthetic GOV02 state transitions, never genuine approval or release."""
from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
import uuid

from psycopg2 import sql
from psycopg2.extras import Json
import pytest

from ai_formation.content_audit import REQUIRED_REVIEW_ATTESTATIONS, required_reviews
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env, _sha

VERSION = '1.0.0'
REASON = 'LOCAL_SYNTHETIC_TRANSACTION_ONLY_NOT_SOURCE_ACCEPTANCE'


def prepare(svc, actors):
    cid = 'synthetic-publication-tx.' + uuid.uuid4().hex
    payload = {'id': cid, 'title': 'Owned synthetic publication transaction fixture'}
    digest = _sha(payload)
    roles = required_reviews('01')
    assert len(roles) == 5 and len({actors[role][0] for role in roles}) == 5
    assert actors['author_account'][0] not in {actors[role][0] for role in roles}
    assert actors['publisher'][0] not in {actors[role][0] for role in roles} | {actors['author_account'][0]}
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('INSERT INTO public.sunday_school_ai_formation_content '
                    '(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,'
                    'content_json,source_provenance_json,content_sha256,required_reviews_json,created_by) '
                    "VALUES(%s,'01','synthetic-gov02-fixture',%s,'PRODUCT_DEFAULT','theology_review',"
                    "'[\"adult\"]'::jsonb,%s,'[]'::jsonb,%s,%s,%s)",
                    (cid, VERSION, Json(payload), digest, Json(roles), actors['author_account'][0]))
        conn.commit()
    with _bound_runtime_pool(svc):
        for role in roles:
            response = svc['client'].post(BASE + f'/content/{cid}/versions/{VERSION}/reviews',
                headers=actors[role][1], json={'reviewer_role': role, 'decision': 'approve',
                'content_sha256': digest, 'reason_codes': REQUIRED_REVIEW_ATTESTATIONS[role],
                'note': 'SYNTHETIC PRIVATE TEST ONLY; not a human attestation or source approval.'})
            assert response.status_code == 201, response.text
    assert response.json()['reviewStatus'] == 'approved' and response.json()['publishable'] is True
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT reviewer_role,reviewer_email,decision,content_sha256,reason_codes_json,event_seq '
                    'FROM public.sunday_school_ai_formation_content_reviews '
                    'WHERE content_id=%s AND content_version=%s ORDER BY event_seq', (cid, VERSION))
        rows = cur.fetchall()
        assert len(rows) == 5 and {row[0] for row in rows} == set(roles)
        for role, email, decision, content_hash, reasons, sequence in rows:
            assert email == actors[role][0] and decision == 'approve' and content_hash == digest
            assert reasons == REQUIRED_REVIEW_ATTESTATIONS[role] and sequence > 0
    return cid, {'content_sha256': digest, 'reason_code': REASON}


def snapshot(database, cid):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, where, order, parameters in [
            ('sunday_school_ai_formation_content', 'id=%s AND version=%s', 'id,version', (cid, VERSION)),
            ('sunday_school_ai_formation_content_reviews', 'content_id=%s AND content_version=%s', 'id', (cid, VERSION)),
            ('sunday_school_ai_formation_audit', 'resource_id=%s', 'id', (cid + '@' + VERSION,)),
        ]:
            cur.execute(f'SELECT * FROM public.{table} WHERE {where} ORDER BY {order}', parameters)
            rows = cur.fetchall()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(
                json.dumps(rows, default=str, separators=(',', ':')).encode()).hexdigest()}
    assert pid > 0
    print('CONTENT_PUBLISH_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'content': cid, 'images': images}), flush=True)
    return images


def publish(svc, headers, cid, payload):
    return svc['client'].post(BASE + f'/content/{cid}/versions/{VERSION}/publish', headers=headers, json=payload)


def content_state(database, cid):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT content_sha256,content_json,required_reviews_json,review_status,review_event_seq_counter,'
                    'published_at,retired_at FROM public.sunday_school_ai_formation_content '
                    'WHERE id=%s AND version=%s', (cid, VERSION))
        return cur.fetchone()


def assert_published(database, cid, prior, actor, response):
    row = content_state(database, cid)
    assert row[:5] == prior[:5] and row[3] == 'approved' and row[4] == 5
    assert row[5] is not None and row[6] is None
    assert datetime.fromisoformat(response.json()['publishedAt']) == row[5]
    assert response.json()['ok'] is True and response.json()['publishedBy'] == actor
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT actor_email,action,resource_type,reason_codes_json FROM public.sunday_school_ai_formation_audit '
                    "WHERE resource_id=%s AND action='content.published' ORDER BY id", (cid + '@' + VERSION,))
        assert cur.fetchall() == [(actor, 'content.published', 'content_version', [REASON])]
        cur.execute("SELECT count(*) FROM public.sunday_school_ai_formation_content_reviews "
                    "WHERE content_id LIKE 'synthetic-publication-tx.%' AND decision='approve'")
        total = cur.fetchone()[0]
    return total


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_publish_audit_' + suffix, 'owned_publish_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='content.published' THEN "
                            "RAISE EXCEPTION 'Owned synthetic publication audit rejection' USING ERRCODE='23514'; "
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
def test_autocommit_publication_cannot_commit_without_transaction(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    cid, payload = prepare(svc, actors)
    prior = content_state(svc['operator_db'], cid)
    assert prior[5:] == (None, None)
    before = snapshot(svc['operator_db'], cid)
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('CONTENT_PUBLISH_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return publish(svc, actors['publisher'][1], cid, payload)

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    after = snapshot(svc['operator_db'], cid)
    print('CONTENT_PUBLISH_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape, 'content': cid,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Content publication requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = publish(svc, actors['publisher'][1], cid, payload)
    assert recovered.status_code == 200, recovered.text
    final = snapshot(svc['operator_db'], cid)
    assert final['sunday_school_ai_formation_content_reviews'] == before['sunday_school_ai_formation_content_reviews']
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_published(svc['operator_db'], cid, prior, actors['publisher'][0], recovered)


def test_transactional_publication_audit_failure_rolls_back_and_boundaries_remain(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    cid, payload = prepare(svc, actors)
    qid = 'btps-kae.cases.synthetic-pub-block-' + uuid.uuid4().hex
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE public.sunday_school_ai_formation_content '
                    "SET published_at=NOW()-INTERVAL '1 day',retired_at=NOW() WHERE id=%s AND version=%s", (cid, VERSION))
        cur.execute('INSERT INTO public.sunday_school_ai_formation_content '
                    '(id,batch_id,content_kind,version,authority_level,review_status,age_bands_json,content_json,'
                    'source_provenance_json,content_sha256,required_reviews_json,created_by) '
                    "SELECT %s,batch_id,content_kind,version,authority_level,review_status,age_bands_json,content_json,"
                    "'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,content_sha256,"
                    'required_reviews_json,created_by FROM public.sunday_school_ai_formation_content WHERE id=%s AND version=%s',
                    (qid, cid, VERSION))
        conn.commit()
    prior = content_state(svc['operator_db'], cid)
    assert prior[5] is not None and prior[6] is not None
    before = snapshot(svc['operator_db'], cid)
    qbefore = snapshot(svc['operator_db'], qid)
    monkeypatch.setenv('AI_FORMATION_PUBLISHERS', ','.join(actors[key][0] for key in ['publisher','author_account','theology_reviewer']))
    with _bound_runtime_pool(svc):
        anonymous = publish(svc, {}, cid, payload)
        unauthorized = publish(svc, actors['blind_rater_1'][1], cid, payload)
        missing = publish(svc, actors['publisher'][1], cid + '-missing', payload)
        stale = publish(svc, actors['publisher'][1], cid, {**payload, 'content_sha256': '0' * 64})
        author = publish(svc, actors['author_account'][1], cid, payload)
        reviewer = publish(svc, actors['theology_reviewer'][1], cid, payload)
        qualification = publish(svc, actors['publisher'][1], qid, payload)
    assert anonymous.status_code == 401 and unauthorized.status_code == 403
    assert missing.status_code == 404 and stale.status_code == 409
    assert author.status_code == reviewer.status_code == 409
    assert author.json()['detail'] == reviewer.json()['detail'] == 'Publisher must be separate from author and reviewers'
    assert qualification.status_code == 409 and qualification.json()['detail'] == 'Qualification-only content cannot publish'
    assert snapshot(svc['operator_db'], cid) == before
    assert snapshot(svc['operator_db'], qid) == qbefore
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(svc):
            rejected = publish(svc, actors['publisher'][1], cid, payload)
        after = snapshot(svc['operator_db'], cid)
        assert rejected.status_code == 500, rejected.text
        assert after == before
    with _bound_runtime_pool(svc):
        recovered = publish(svc, actors['publisher'][1], cid, payload)
    assert recovered.status_code == 200, recovered.text
    final = snapshot(svc['operator_db'], cid)
    assert final['sunday_school_ai_formation_content_reviews'] == before['sunday_school_ai_formation_content_reviews']
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    total = assert_published(svc['operator_db'], cid, prior, actors['publisher'][0], recovered)
    assert snapshot(svc['operator_db'], qid) == qbefore
    print('CONTENT_PUBLISH_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'content': cid,
          'anonymous_status': anonymous.status_code, 'unauthorized_status': unauthorized.status_code,
          'missing_status': missing.status_code, 'stale_status': stale.status_code,
          'author_status': author.status_code, 'reviewer_status': reviewer.status_code,
          'qualification_status': qualification.status_code, 'qualification_unchanged': True,
          'http_status': rejected.status_code, 'recovery_status': recovered.status_code,
          'synthetic_approve_rows': total, 'genuine_human_approvals': 0,
          'before': before, 'after': after, 'final': final}), flush=True)
