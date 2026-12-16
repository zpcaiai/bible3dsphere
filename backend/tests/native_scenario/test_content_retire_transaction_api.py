"""Private PG retirement atomicity; active timestamps are synthetic setup only."""
from contextlib import closing, contextmanager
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
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env, _sample_case_payload, _sha


def prepare(svc, actors):
    cid = 'btps-kae.cases.retire-tx-' + uuid.uuid4().hex
    payload = _sample_case_payload('CASE-RETIRE-SYNTHETIC')
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        # A schema-valid synthetic approved label and active timestamp exercise
        # removal. Neither is a publish operation or actual human approval.
        cur.execute('INSERT INTO public.sunday_school_ai_formation_content '
                    '(id,batch_id,content_kind,version,content_sha256,authority_level,review_status,'
                    'required_reviews_json,age_bands_json,content_json,source_provenance_json,created_by,published_at) '
                    "VALUES(%s,'10','cases','2',%s,'PASTORAL_WISDOM','approved',%s,'[\"adult\"]'::jsonb,%s,"
                    "'[{\"qualification_only\":true,\"publication_allowed\":false}]'::jsonb,%s,NOW())",
                    (cid, _sha(payload), Json(list(FIVE_CORE_ROLES)), Json(payload), actors['author_account'][0]))
        conn.commit()
    return cid


def snapshot(database, cid):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, where, order, value in [
            ('sunday_school_ai_formation_content', 'id=%s AND version=\'2\'', 'id,version', cid),
            ('sunday_school_ai_formation_audit', 'resource_id=%s', 'id', cid + '@2'),
        ]:
            cur.execute(f'SELECT * FROM public.{table} WHERE {where} ORDER BY {order}', (value,))
            rows = cur.fetchall()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(
                json.dumps(rows, default=str, separators=(',', ':')).encode()).hexdigest()}
    assert pid > 0
    print('CONTENT_RETIRE_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'content': cid, 'images': images}), flush=True)
    return images


def retire(svc, headers, cid):
    return svc['client'].post(BASE + f'/content/{cid}/versions/2/retire', headers=headers)


def active_state(database, cid):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT content_sha256,content_json,published_at,retired_at,review_status,source_provenance_json '
                    'FROM public.sunday_school_ai_formation_content WHERE id=%s AND version=%s', (cid, '2'))
        row = cur.fetchone()
        assert row[2] is not None and row[3] is None and row[4] == 'approved'
        assert row[5] == [{'qualification_only': True, 'publication_allowed': False}]
    return row


def assert_retired(database, cid, prior, actor):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT content_sha256,content_json,published_at,retired_at,review_status,source_provenance_json '
                    'FROM public.sunday_school_ai_formation_content WHERE id=%s AND version=%s', (cid, '2'))
        row = cur.fetchone()
        assert row[:3] == prior[:3] and row[3] is not None and row[3] >= row[2] and row[4:] == prior[4:]
        cur.execute('SELECT actor_email,action,resource_type,reason_codes_json FROM public.sunday_school_ai_formation_audit '
                    'WHERE resource_id=%s ORDER BY id', (cid + '@2',))
        assert cur.fetchall() == [(actor, 'content.retired', 'content_version', ['AUTHORIZED_RETIREMENT'])]
        cur.execute("SELECT count(*) FROM public.sunday_school_ai_formation_content_reviews WHERE decision='approve'")
        assert cur.fetchone()[0] == 0


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_retire_audit_' + suffix, 'owned_retire_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='content.retired' THEN "
                            "RAISE EXCEPTION 'Owned local retirement audit rejection' USING ERRCODE='23514'; "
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
def test_autocommit_retirement_cannot_commit_without_transaction(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    cid = prepare(svc, actors)
    prior = active_state(svc['operator_db'], cid)
    before = snapshot(svc['operator_db'], cid)
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('CONTENT_RETIRE_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return retire(svc, actors['publisher'][1], cid)

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    after = snapshot(svc['operator_db'], cid)
    print('CONTENT_RETIRE_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape, 'content': cid,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Content retirement requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = retire(svc, actors['publisher'][1], cid)
    assert recovered.status_code == 200 and recovered.json() == {
        'ok': True, 'status': 'retired', 'retiredBy': actors['publisher'][0]}
    final = snapshot(svc['operator_db'], cid)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_retired(svc['operator_db'], cid, prior, actors['publisher'][0])


def test_transactional_retirement_audit_failure_rolls_back_and_boundaries_remain(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    cid, sibling = prepare(svc, actors), prepare(svc, actors)
    prior = active_state(svc['operator_db'], cid)
    sibling_before = snapshot(svc['operator_db'], sibling)
    before = snapshot(svc['operator_db'], cid)
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE public.users SET is_admin=FALSE WHERE email=%s', (actors['blind_rater_1'][0],))
        conn.commit()
    try:
        with _bound_runtime_pool(svc):
            anonymous = retire(svc, {}, cid)
            unauthorized = retire(svc, actors['blind_rater_1'][1], cid)
            missing = retire(svc, actors['publisher'][1], cid + '-missing')
    finally:
        with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
            cur.execute('UPDATE public.users SET is_admin=TRUE WHERE email=%s', (actors['blind_rater_1'][0],))
            conn.commit()
    assert anonymous.status_code == 401
    assert unauthorized.status_code == 403
    assert missing.status_code == 409 and missing.json()['detail'] == 'Published active content version not found'
    assert snapshot(svc['operator_db'], cid) == before
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(svc):
            rejected = retire(svc, actors['publisher'][1], cid)
        after = snapshot(svc['operator_db'], cid)
        assert rejected.status_code == 500, rejected.text
        assert after == before
    with _bound_runtime_pool(svc):
        recovered = retire(svc, actors['publisher'][1], cid)
    assert recovered.status_code == 200 and recovered.json() == {
        'ok': True, 'status': 'retired', 'retiredBy': actors['publisher'][0]}
    final = snapshot(svc['operator_db'], cid)
    assert_retired(svc['operator_db'], cid, prior, actors['publisher'][0])
    with _bound_runtime_pool(svc):
        repeated = retire(svc, actors['publisher'][1], cid)
    assert repeated.status_code == 409 and repeated.json()['detail'] == 'Published active content version not found'
    assert snapshot(svc['operator_db'], cid) == final
    assert snapshot(svc['operator_db'], sibling) == sibling_before
    print('CONTENT_RETIRE_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'content': cid,
          'anonymous_status': anonymous.status_code, 'unauthorized_status': unauthorized.status_code,
          'missing_status': missing.status_code, 'repeat_status': repeated.status_code,
          'http_status': rejected.status_code, 'recovery_status': recovered.status_code,
          'sibling_unchanged': True, 'before': before, 'after': after, 'final': final}), flush=True)
