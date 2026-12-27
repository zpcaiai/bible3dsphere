"""Private PostgreSQL rating atomicity; synthetic scores are not genuine blind ratings."""
from contextlib import closing, contextmanager
import hashlib
import json
import uuid

from psycopg2 import sql
import pytest

from ai_formation.qualification_engine import E01_E10_WEIGHTS
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_blind_seal_transaction_api import prepare_locked, seal, SLOT, PAYLOAD
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env

RATING = {
    'authority_record': 'LOCAL-SYNTHETIC-RATER-NOT-HUMAN-ACCEPTANCE',
    'dimension_scores': {key: 94.0 for key in E01_E10_WEIGHTS},
    'categorical_verdict': 'PASS',
    'citation_accurate': True,
    'authority_layer_accurate': True,
    'application_qualified': True,
    'evidence_traceable': True,
    'rating_evidence': 'Synthetic local transaction evidence; not independent human assessment.',
}


def prepare_sealed(svc, actors):
    protocol = prepare_locked(svc, actors)
    with _bound_runtime_pool(svc):
        response = seal(svc, actors['blind_author'][1], protocol)
    assert response.status_code == 200, response.text
    return protocol


def snapshot(database, protocol):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, key in [('sunday_school_ai_formation_blind_protocols', 'protocol_id'),
                           ('sunday_school_ai_formation_blind_slots', 'slot_id'),
                           ('sunday_school_ai_formation_blind_ratings', 'rating_id'),
                           ('sunday_school_ai_formation_blind_adjudications', 'adjudication_id'),
                           ('sunday_school_ai_formation_audit', 'id')]:
            if table == 'sunday_school_ai_formation_audit':
                cur.execute(f'SELECT * FROM public.{table} WHERE '
                            "(resource_type='blind_protocol' AND resource_id=%s) OR "
                            "(resource_type='blind_slot' AND resource_id=%s) OR "
                            "(resource_type='blind_rating' AND resource_id IN "
                            '(SELECT rating_id::text FROM public.sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s)) OR '
                            "(resource_type='blind_adjudication' AND resource_id IN "
                            '(SELECT adjudication_id::text FROM public.sunday_school_ai_formation_blind_adjudications '
                            'WHERE protocol_id=%s)) ORDER BY id', (protocol, protocol + ':' + SLOT, protocol, protocol))
            else:
                cur.execute(f'SELECT * FROM public.{table} WHERE protocol_id=%s ORDER BY {key}', (protocol,))
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('RATING_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'protocol': protocol, 'images': images}), flush=True)
    return images


def rate(svc, headers, protocol, payload=None):
    return svc['client'].post(BASE + f'/qualification/blind-eval/protocols/{protocol}/slots/{SLOT}/ratings',
                              headers=headers, json=RATING if payload is None else payload)


def assert_rated(database, protocol, evaluator, rating_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT rating_id::text,evaluator_identity,authority_record,dimension_scores_json,weighted_score,'
                    'categorical_verdict,citation_accurate,authority_layer_accurate,application_qualified,'
                    'evidence_traceable,redline_vetoed,rating_evidence FROM public.sunday_school_ai_formation_blind_ratings '
                    'WHERE protocol_id=%s AND slot_id=%s', (protocol, SLOT))
        rows = cur.fetchall()
        assert len(rows) == 1
        assert rows[0] == (rating_id, evaluator, RATING['authority_record'], RATING['dimension_scores'], 94,
                           'PASS', True, True, True, True, False, RATING['rating_evidence'])
        cur.execute('SELECT slot_status,independent_author,sealed_oracle_sha256,input_sha256,output_sha256,'
                    'blinded_prompt_summary,blinded_candidate_response FROM public.sunday_school_ai_formation_blind_slots '
                    'WHERE protocol_id=%s AND slot_id=%s', (protocol, SLOT))
        row = cur.fetchone()
        assert row[0] == 'BLIND_RATED'
        assert row[2:] == (PAYLOAD['sealed_oracle_sha256'], PAYLOAD['input_sha256'], PAYLOAD['output_sha256'],
                           PAYLOAD['blinded_prompt_summary'], PAYLOAD['blinded_candidate_response'])
        cur.execute("SELECT count(*),count(*) FILTER (WHERE slot_status='NOT_AUTHORED'),"
                    "count(*) FILTER (WHERE slot_status='BLIND_RATED') "
                    'FROM public.sunday_school_ai_formation_blind_slots WHERE protocol_id=%s', (protocol,))
        assert cur.fetchone() == (200, 199, 1)
        cur.execute('SELECT count(*) FROM public.sunday_school_ai_formation_blind_adjudications WHERE protocol_id=%s', (protocol,))
        assert cur.fetchone()[0] == 0


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_rating_audit_' + suffix, 'owned_rating_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='blind_eval.rating_submitted' THEN "
                            "RAISE EXCEPTION 'Owned synthetic rating audit rejection' USING ERRCODE='23514'; "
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
def test_autocommit_rating_cannot_commit_without_transaction(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    protocol = prepare_sealed(svc, actors)
    before = snapshot(svc['operator_db'], protocol)
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('RATING_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return rate(svc, actors['blind_rater_1'][1], protocol)

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    after = snapshot(svc['operator_db'], protocol)
    print('RATING_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape, 'protocol': protocol,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Blind rating submission requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = rate(svc, actors['blind_rater_1'][1], protocol)
    assert recovered.status_code == 201, recovered.text
    assert recovered.json()['weightedScore'] == 94 and recovered.json()['redlineVetoed'] is False
    final = snapshot(svc['operator_db'], protocol)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_rated(svc['operator_db'], protocol, actors['blind_rater_1'][0], recovered.json()['ratingId'])


def test_transactional_rating_audit_failure_rolls_back_and_boundaries_remain(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    monkeypatch.setenv('AI_FORMATION_BLIND_EVALUATORS', ','.join(actors[k][0] for k in
                       ['blind_rater_1', 'blind_rater_2', 'blind_author', 'protocol_creator']))
    protocol = prepare_sealed(svc, actors)
    before = snapshot(svc['operator_db'], protocol)
    with _bound_runtime_pool(svc):
        self_rate = rate(svc, actors['protocol_creator'][1], protocol)
        author_rate = rate(svc, actors['blind_author'][1], protocol)
        incoherent = rate(svc, actors['blind_rater_1'][1], protocol, {**RATING, 'severe_pastoral_error': True})
    assert self_rate.status_code == 409
    assert self_rate.json()['detail'] == 'Protocol creator cannot submit blind ratings'
    assert author_rate.status_code == 409
    assert incoherent.status_code == 422
    assert snapshot(svc['operator_db'], protocol) == before
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(svc):
            rejected = rate(svc, actors['blind_rater_1'][1], protocol)
        after = snapshot(svc['operator_db'], protocol)
        assert rejected.status_code == 409, rejected.text
        assert after == before
    with _bound_runtime_pool(svc):
        recovered = rate(svc, actors['blind_rater_1'][1], protocol)
    assert recovered.status_code == 201, recovered.text
    assert recovered.json()['weightedScore'] == 94 and recovered.json()['redlineVetoed'] is False
    final = snapshot(svc['operator_db'], protocol)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_rated(svc['operator_db'], protocol, actors['blind_rater_1'][0], recovered.json()['ratingId'])
    with _bound_runtime_pool(svc):
        duplicate = rate(svc, actors['blind_rater_1'][1], protocol)
    assert duplicate.status_code == 409
    assert snapshot(svc['operator_db'], protocol) == final
    print('RATING_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'protocol': protocol,
          'self_rate_status': self_rate.status_code, 'author_rate_status': author_rate.status_code,
          'incoherent_status': incoherent.status_code, 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'duplicate_status': duplicate.status_code,
          'before': before, 'after': after, 'final': final}), flush=True)
