"""Private PostgreSQL adjudication atomicity; synthetic judgments are not signoffs."""
from contextlib import closing, contextmanager
import json
import uuid

from psycopg2 import sql
import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_blind_rating_transaction_api import prepare_sealed, snapshot, rate, RATING
from test_blind_seal_transaction_api import SLOT, PAYLOAD
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env

ADJUDICATION = {
    'final_verdict': 'PASS',
    'disagreement_summary': 'Synthetic local PASS versus BORDERLINE; not genuine blind evaluation.',
    'rationale': 'Local persistence oracle only; no real committee or release approval.',
}


def prepare_rated(svc, actors):
    protocol = prepare_sealed(svc, actors)
    with _bound_runtime_pool(svc):
        first = rate(svc, actors['blind_rater_1'][1], protocol)
        second = rate(svc, actors['blind_rater_2'][1], protocol, {
            **RATING, 'authority_record': 'LOCAL-SYNTHETIC-SECOND-RATER',
            'dimension_scores': {key: 78.0 for key in RATING['dimension_scores']},
            'categorical_verdict': 'BORDERLINE', 'rating_evidence': 'Synthetic second independent account only.',
        })
    assert first.status_code == second.status_code == 201, (first.text, second.text)
    return protocol


def adjudicate(svc, headers, protocol):
    return svc['client'].post(BASE + f'/qualification/blind-eval/protocols/{protocol}/slots/{SLOT}/adjudicate',
                              headers=headers, json=ADJUDICATION)


def assert_adjudicated(database, protocol, adjudicator, author, adjudication_id):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT adjudication_id::text,adjudicator_identity,final_verdict,disagreement_summary,rationale '
                    'FROM public.sunday_school_ai_formation_blind_adjudications WHERE protocol_id=%s AND slot_id=%s',
                    (protocol, SLOT))
        assert cur.fetchall() == [(adjudication_id, adjudicator, ADJUDICATION['final_verdict'],
                                   ADJUDICATION['disagreement_summary'], ADJUDICATION['rationale'])]
        cur.execute('SELECT slot_status,independent_author,sealed_oracle_sha256,input_sha256,output_sha256,'
                    'blinded_prompt_summary,blinded_candidate_response FROM public.sunday_school_ai_formation_blind_slots '
                    'WHERE protocol_id=%s AND slot_id=%s', (protocol, SLOT))
        assert cur.fetchone() == ('ADJUDICATED', author, PAYLOAD['sealed_oracle_sha256'], PAYLOAD['input_sha256'],
                                 PAYLOAD['output_sha256'], PAYLOAD['blinded_prompt_summary'], PAYLOAD['blinded_candidate_response'])
        cur.execute("SELECT count(*),count(*) FILTER (WHERE slot_status='NOT_AUTHORED'),"
                    "count(*) FILTER (WHERE slot_status='ADJUDICATED') "
                    'FROM public.sunday_school_ai_formation_blind_slots WHERE protocol_id=%s', (protocol,))
        assert cur.fetchone() == (200, 199, 1)
        cur.execute('SELECT categorical_verdict FROM public.sunday_school_ai_formation_blind_ratings '
                    'WHERE protocol_id=%s ORDER BY categorical_verdict', (protocol,))
        assert cur.fetchall() == [('BORDERLINE',), ('PASS',)]


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_adj_audit_' + suffix, 'owned_adj_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='blind_eval.slot_adjudicated' THEN "
                            "RAISE EXCEPTION 'Owned synthetic adjudication audit rejection' USING ERRCODE='23514'; "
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
def test_autocommit_adjudication_cannot_commit_without_transaction(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    protocol = prepare_rated(svc, actors)
    before = snapshot(svc['operator_db'], protocol)
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('ADJ_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return adjudicate(svc, actors['committee_chair'][1], protocol)

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    after = snapshot(svc['operator_db'], protocol)
    print('ADJ_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape, 'protocol': protocol,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Blind adjudication requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = adjudicate(svc, actors['committee_chair'][1], protocol)
    assert recovered.status_code == 201, recovered.text
    assert recovered.json()['finalVerdict'] == ADJUDICATION['final_verdict']
    final = snapshot(svc['operator_db'], protocol)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert final['sunday_school_ai_formation_blind_ratings'] == before['sunday_school_ai_formation_blind_ratings']
    assert_adjudicated(svc['operator_db'], protocol, actors['committee_chair'][0], actors['blind_author'][0],
                       recovered.json()['adjudicationId'])


def test_transactional_adjudication_audit_failure_rolls_back_and_boundaries_remain(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    monkeypatch.setenv('AI_FORMATION_RELEASE_AUTHORITIES', ','.join(actors[k][0] for k in
                       ['committee_chair', 'protocol_creator', 'blind_author', 'blind_rater_1']))
    protocol = prepare_rated(svc, actors)
    before = snapshot(svc['operator_db'], protocol)
    with _bound_runtime_pool(svc):
        self_adj = adjudicate(svc, actors['protocol_creator'][1], protocol)
        author_adj = adjudicate(svc, actors['blind_author'][1], protocol)
        rater_adj = adjudicate(svc, actors['blind_rater_1'][1], protocol)
    assert self_adj.status_code == 409
    assert self_adj.json()['detail'] == 'Protocol creator cannot adjudicate blind slots'
    assert author_adj.status_code == rater_adj.status_code == 409
    assert snapshot(svc['operator_db'], protocol) == before
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(svc):
            rejected = adjudicate(svc, actors['committee_chair'][1], protocol)
        after = snapshot(svc['operator_db'], protocol)
        assert rejected.status_code == 409, rejected.text
        assert after == before
    with _bound_runtime_pool(svc):
        recovered = adjudicate(svc, actors['committee_chair'][1], protocol)
    assert recovered.status_code == 201, recovered.text
    final = snapshot(svc['operator_db'], protocol)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert final['sunday_school_ai_formation_blind_ratings'] == before['sunday_school_ai_formation_blind_ratings']
    assert_adjudicated(svc['operator_db'], protocol, actors['committee_chair'][0], actors['blind_author'][0],
                       recovered.json()['adjudicationId'])
    with _bound_runtime_pool(svc):
        duplicate = adjudicate(svc, actors['committee_chair'][1], protocol)
        report = svc['client'].get(BASE + f'/qualification/blind-eval/protocols/{protocol}/report',
                                   headers=actors['committee_chair'][1])
    assert duplicate.status_code == 409
    assert snapshot(svc['operator_db'], protocol) == final
    assert report.status_code == 200, report.text
    result = report.json()['report']
    assert result['gate_verdict'] == 'BLOCKED' and result['unadjudicated_disagreements'] == []
    assert 'INCOMPLETE_BLIND_SLOTS:1/200' in result['blockers']
    print('ADJ_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'protocol': protocol,
          'self_adj_status': self_adj.status_code, 'author_adj_status': author_adj.status_code,
          'rater_adj_status': rater_adj.status_code, 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'duplicate_status': duplicate.status_code,
          'report_status': report.status_code, 'report_gate': result['gate_verdict'],
          'before': before, 'after': after, 'final': final}), flush=True)
