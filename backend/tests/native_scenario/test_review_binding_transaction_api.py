"""Actual private-PG binding atomicity using synthetic non-approval records only."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import uuid

from psycopg2 import sql
from psycopg2.extras import Json
import pytest

from ai_formation.qualification_engine import FIVE_CORE_ROLES
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_qualification_and_blind_eval_api import (
    BASE, _bound_runtime_pool, _configure_env, _sample_case_payload, _sha,
)


def prepare(svc, actors, decision):
    asset = 'CASE-BIND-TX-' + uuid.uuid4().hex[:8].upper()
    cid = 'btps-kae.cases.' + asset.lower()
    payload = _sample_case_payload(asset)
    digest = _sha(payload)
    slot = f'WO:cases:{asset}:v2:theology_reviewer'
    headers = actors['theology_reviewer'][1]
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('INSERT INTO public.sunday_school_ai_formation_content '
                    '(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,'
                    'required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by) '
                    "VALUES(%s,'10','cases','2',%s,'PASTORAL_WISDOM','theology_review',%s,'[\"adult\"]'::jsonb,%s,"
                    "'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,%s)",
                    (cid, digest, Json(list(FIVE_CORE_ROLES)), Json(payload), actors['author_account'][0]))
        conn.commit()
    with _bound_runtime_pool(svc):
        synced = svc['client'].post(BASE + '/qualification/work-orders/sync-and-precheck', headers=headers,
                                    json={'items': [{'asset_kind': 'cases', 'asset_id': asset, 'version': '2',
                                                     'content_sha256': digest, 'payload': payload,
                                                     'roles': ['theology_reviewer']}]})
        assert synced.status_code == 200, synced.text
        assigned = svc['client'].post(BASE + f'/qualification/work-orders/{slot}/assign', headers=headers,
                                      json={'reviewer_identity': actors['theology_reviewer'][0],
                                            'authority_record': 'LOCAL-SYNTHETIC-NONAPPROVAL-AUTHORITY',
                                            'authority_valid_until': (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                                            'recusal_attested': True})
        assert assigned.status_code == 200, assigned.text
        reviewed = svc['client'].post(BASE + f'/content/{cid}/versions/2/reviews', headers=headers,
                                      json={'reviewer_role': 'theology_reviewer', 'decision': decision,
                                            'content_sha256': digest, 'reason_codes': ['LOCAL_SYNTHETIC_NONAPPROVAL'],
                                            'note': 'Owned local non-approval fixture; not genuine human acceptance'})
        assert reviewed.status_code == 201, reviewed.text
        assert reviewed.json()['publishable'] is False
    review_id = reviewed.json()['reviewId']
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT event_seq,decision FROM public.sunday_school_ai_formation_content_reviews WHERE id=%s', (review_id,))
        sequence, actual = cur.fetchone()
        assert sequence > 0 and actual == decision and actual != 'approve'
    return slot, review_id, cid


def snapshot(database):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, key in [('sunday_school_ai_formation_review_work_orders', 'slot_id'),
                           ('sunday_school_ai_formation_content_reviews', 'id'),
                           ('sunday_school_ai_formation_content', 'id,version'),
                           ('sunday_school_ai_formation_audit', 'id')]:
            cur.execute(f'SELECT * FROM public.{table} ORDER BY {key}')
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('BIND_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'images': images}), flush=True)
    return images


def bind(svc, actors, slot, review):
    return svc['client'].post(BASE + f'/qualification/work-orders/{slot}/bind-review',
                              headers=actors['theology_reviewer'][1],
                              json={'human_review_id': review, 'evidence_receipt_id': 'LOCAL-SYNTHETIC-NONAPPROVAL'})


def assert_bound(database, slot, review, decision):
    expected = {'request_changes': 'COMPLETED_CHANGES_REQUESTED', 'reject': 'COMPLETED_REJECTED'}[decision]
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT assignment_status,human_review_id FROM public.sunday_school_ai_formation_review_work_orders WHERE slot_id=%s', (slot,))
        status, bound = cur.fetchone()
        assert status == expected and str(bound) == review
        cur.execute("SELECT count(*) FROM public.sunday_school_ai_formation_review_work_orders WHERE assignment_status='COMPLETED_APPROVED'")
        assert cur.fetchone()[0] == 0


@pytest.fixture(autouse=True)
def clean_owned_binding(qualification_index):
    yield
    with closing(qualification_index['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('DELETE FROM public.sunday_school_ai_formation_review_work_orders')
        cur.execute("DELETE FROM public.sunday_school_ai_formation_content_reviews WHERE content_id LIKE 'btps-kae.cases.case-bind-tx-%'")
        cur.execute("DELETE FROM public.sunday_school_ai_formation_content WHERE id LIKE 'btps-kae.cases.case-bind-tx-%'")
        cur.execute('DELETE FROM public.sunday_school_ai_formation_audit')
        conn.commit()


@pytest.mark.parametrize('decision', ['request_changes', 'reject'])
def test_autocommit_binding_cannot_commit_completion_without_audit(
    qualification_index, actors, isolated_rate_limits, monkeypatch, decision,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    slot, review, _ = prepare(svc, actors, decision)
    before = snapshot(svc['operator_db'])
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('BIND_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
        rejected = bind(svc, actors, slot, review)
    after = snapshot(svc['operator_db'])
    print('BIND_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'decision': decision,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Work-order review binding requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = bind(svc, actors, slot, review)
    assert recovered.status_code == 200, recovered.text
    final = snapshot(svc['operator_db'])
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_bound(svc['operator_db'], slot, review, decision)


def test_transactional_binding_audit_rejection_rolls_back_and_recovers(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    slot, review, _ = prepare(svc, actors, 'reject')
    before = snapshot(svc['operator_db'])
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_bind_audit_' + suffix, 'owned_bind_audit_' + suffix
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='qualification.work_order_bound' THEN "
                            "RAISE EXCEPTION 'Owned synthetic audit rejection' USING ERRCODE='23514'; "
                            "END IF; RETURN NEW; END; $body$").format(sql.Identifier(function)))
        cur.execute(sql.SQL('CREATE TRIGGER {} BEFORE INSERT ON public.sunday_school_ai_formation_audit '
                            'FOR EACH ROW EXECUTE FUNCTION public.{}()').format(sql.Identifier(trigger), sql.Identifier(function)))
        conn.commit()
    try:
        with _bound_runtime_pool(svc):
            rejected = bind(svc, actors, slot, review)
        after = snapshot(svc['operator_db'])
        assert rejected.status_code == 409, rejected.text
        assert after == before
    finally:
        with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
            cur.execute(sql.SQL('DROP TRIGGER {} ON public.sunday_school_ai_formation_audit').format(sql.Identifier(trigger)))
            cur.execute(sql.SQL('DROP FUNCTION public.{}()').format(sql.Identifier(function)))
            conn.commit()
    with _bound_runtime_pool(svc):
        recovered = bind(svc, actors, slot, review)
    final = snapshot(svc['operator_db'])
    print('BIND_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'before': before, 'after': after, 'final': final}), flush=True)
    assert recovered.status_code == 200, recovered.text
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_bound(svc['operator_db'], slot, review, 'reject')


@pytest.mark.parametrize('changed_field', ['payload', 'digest'])
def test_binding_requires_current_content(qualification_index, actors, isolated_rate_limits, monkeypatch, changed_field):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    slot, review, cid = prepare(svc, actors, 'reject')
    database = svc['operator_db']
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT content_json,content_sha256 FROM public.sunday_school_ai_formation_content '
                    'WHERE id=%s AND version=%s', (cid, '2'))
        original_body, original_digest = cur.fetchone()
        updated_body = {**original_body, 'summary': 'Changed after review'} if changed_field == 'payload' else original_body
        updated_digest = _sha({**original_body, 'summary': 'Different digest'}) if changed_field == 'digest' else original_digest
        assert (updated_body != original_body) == (changed_field == 'payload')
        assert (updated_digest != original_digest) == (changed_field == 'digest')
        cur.execute('UPDATE public.sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s '
                    'WHERE id=%s AND version=%s', (Json(updated_body), updated_digest, cid, '2'))
        assert cur.rowcount == 1
        conn.commit()
    before = snapshot(database)
    with _bound_runtime_pool(svc):
        rejected = bind(svc, actors, slot, review)
    after = snapshot(database)
    print('BIND_CONTENT_BOUNDARY ' + json.dumps({'field': changed_field, 'http_status': rejected.status_code,
          'before': before, 'after': after}), flush=True)
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()['detail'] == 'Work-order content integrity requires correction'
    assert after == before

    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE public.sunday_school_ai_formation_content SET content_json=%s,content_sha256=%s '
                    'WHERE id=%s AND version=%s', (Json(original_body), original_digest, cid, '2'))
        assert cur.rowcount == 1
        conn.commit()
    restored = snapshot(database)
    with _bound_runtime_pool(svc):
        recovered = bind(svc, actors, slot, review)
    assert recovered.status_code == 200, recovered.text
    assert_bound(database, slot, review, 'reject')
    final = snapshot(database)
    for table in ('sunday_school_ai_formation_content', 'sunday_school_ai_formation_content_reviews'):
        assert final[table] == restored[table]
    assert final['sunday_school_ai_formation_audit']['rows'] == restored['sunday_school_ai_formation_audit']['rows'] + 1
