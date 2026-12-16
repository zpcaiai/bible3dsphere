"""Private PostgreSQL seal atomicity; synthetic authors are not human signoffs."""
from contextlib import closing, contextmanager
import hashlib
import json
import uuid

from psycopg2 import sql
import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_blind_lock_transaction_api import prepare, lock
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env

SLOT = 'HOLD-TOP-001-1'
PAYLOAD = {
    'sealed_oracle_sha256': '3' * 64,
    'input_sha256': '1' * 64,
    'output_sha256': '2' * 64,
    'blinded_prompt_summary': 'Synthetic local seal transaction prompt; no genuine assessment.',
    'blinded_candidate_response': 'Synthetic local response; not a human-approved answer.',
}


def prepare_locked(svc, actors):
    protocol = prepare(svc, actors)
    with _bound_runtime_pool(svc):
        response = lock(svc, actors['committee_chair'][1], protocol)
    assert response.status_code == 200, response.text
    return protocol


def snapshot(database, protocol):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table, key in [('sunday_school_ai_formation_blind_protocols', 'protocol_id'),
                           ('sunday_school_ai_formation_blind_slots', 'slot_id'),
                           ('sunday_school_ai_formation_audit', 'id')]:
            if table == 'sunday_school_ai_formation_audit':
                cur.execute(f'SELECT * FROM public.{table} WHERE '
                            "(resource_type='blind_protocol' AND resource_id=%s) OR "
                            "(resource_type='blind_slot' AND resource_id=%s) ORDER BY id",
                            (protocol, protocol + ':' + SLOT))
            else:
                cur.execute(f'SELECT * FROM public.{table} WHERE protocol_id=%s ORDER BY {key}', (protocol,))
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('SEAL_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid, 'protocol': protocol, 'images': images}), flush=True)
    return images


def seal(svc, headers, protocol):
    return svc['client'].post(BASE + f'/qualification/blind-eval/protocols/{protocol}/slots/{SLOT}/seal',
                              headers=headers, json=PAYLOAD)


def assert_sealed(database, protocol, author):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT slot_status,independent_author,sealed_oracle_sha256,input_sha256,output_sha256,'
                    'blinded_prompt_summary,blinded_candidate_response FROM public.sunday_school_ai_formation_blind_slots '
                    'WHERE protocol_id=%s AND slot_id=%s', (protocol, SLOT))
        assert cur.fetchone() == ('AUTHORED_SEALED', author, PAYLOAD['sealed_oracle_sha256'],
                                 PAYLOAD['input_sha256'], PAYLOAD['output_sha256'],
                                 PAYLOAD['blinded_prompt_summary'], PAYLOAD['blinded_candidate_response'])
        cur.execute("SELECT count(*),count(*) FILTER (WHERE slot_status='NOT_AUTHORED'),"
                    "count(*) FILTER (WHERE slot_status='AUTHORED_SEALED') "
                    'FROM public.sunday_school_ai_formation_blind_slots WHERE protocol_id=%s', (protocol,))
        assert cur.fetchone() == (200, 199, 1)
        cur.execute('SELECT count(*) FROM public.sunday_school_ai_formation_blind_ratings WHERE protocol_id=%s', (protocol,))
        assert cur.fetchone()[0] == 0


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_seal_audit_' + suffix, 'owned_seal_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='blind_eval.slot_sealed' THEN "
                            "RAISE EXCEPTION 'Owned synthetic seal audit rejection' USING ERRCODE='23514'; "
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
def test_autocommit_seal_cannot_commit_without_transaction(
    qualification_index, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    protocol = prepare_locked(svc, actors)
    before = snapshot(svc['operator_db'], protocol)
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('SEAL_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return seal(svc, actors['blind_author'][1], protocol)

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    after = snapshot(svc['operator_db'], protocol)
    print('SEAL_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape, 'protocol': protocol,
          'connections': observed, 'http_status': rejected.status_code, 'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Blind slot sealing requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = seal(svc, actors['blind_author'][1], protocol)
    assert recovered.status_code == 200, recovered.text
    final = snapshot(svc['operator_db'], protocol)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_sealed(svc['operator_db'], protocol, actors['blind_author'][0])


def test_transactional_seal_audit_failure_rolls_back_and_boundaries_remain(
    qualification_index, actors, isolated_rate_limits, monkeypatch,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    monkeypatch.setenv('AI_FORMATION_BLIND_AUTHORS', actors['blind_author'][0] + ',' + actors['protocol_creator'][0])
    protocol = prepare_locked(svc, actors)
    before = snapshot(svc['operator_db'], protocol)
    with _bound_runtime_pool(svc):
        self_seal = seal(svc, actors['protocol_creator'][1], protocol)
    assert self_seal.status_code == 409, self_seal.text
    assert self_seal.json()['detail'] == 'Protocol creator cannot author or seal holdout slots'
    assert snapshot(svc['operator_db'], protocol) == before
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(svc):
            rejected = seal(svc, actors['blind_author'][1], protocol)
        after = snapshot(svc['operator_db'], protocol)
        assert rejected.status_code == 409, rejected.text
        assert after == before
    with _bound_runtime_pool(svc):
        recovered = seal(svc, actors['blind_author'][1], protocol)
    assert recovered.status_code == 200, recovered.text
    final = snapshot(svc['operator_db'], protocol)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_sealed(svc['operator_db'], protocol, actors['blind_author'][0])
    with _bound_runtime_pool(svc):
        overwritten = seal(svc, actors['blind_author'][1], protocol)
        view = svc['client'].get(BASE + f'/qualification/blind-eval/protocols/{protocol}/slots/{SLOT}/blind-view',
                                 headers=actors['blind_rater_1'][1])
    assert overwritten.status_code == 409
    assert overwritten.json()['detail'] == 'Sealed blind evaluation slot cannot be overwritten'
    assert snapshot(svc['operator_db'], protocol) == final
    assert view.status_code == 200, view.text
    blind = view.json()['blindView']
    assert blind['promptSummary'] == PAYLOAD['blinded_prompt_summary']
    assert blind['candidateResponse'] == PAYLOAD['blinded_candidate_response']
    assert blind['sealedOracleHidden'] is True and blind['sourceLabelHidden'] is True and blind['peerRatingsHidden'] is True
    assert not {'independent_author', 'sealed_oracle_sha256', 'model_config_ref', 'candidate_commit', 'peerRatings'} & set(blind)
    print('SEAL_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'protocol': protocol,
          'self_seal_status': self_seal.status_code, 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'overwrite_status': overwritten.status_code,
          'view_status': view.status_code, 'before': before, 'after': after, 'final': final}), flush=True)
