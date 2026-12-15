"""Private PostgreSQL blocked-decision atomicity; no approval or deployment effects."""
from contextlib import closing, contextmanager
import hashlib
import json
import uuid

from psycopg2 import sql
import pytest

from ai_formation.catalog import RELEASE_GATES
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_release_evidence_transaction_api import release_record_service
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env


@pytest.fixture(scope='module')
def decision_service(release_record_service):
    svc = release_record_service
    with closing(svc['runtime_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user')
        role, superuser, bypass = cur.fetchone()
        assert superuser is False and bypass is False
    # Match the existing canonical native role, only in this owned private DB.
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL('GRANT INSERT ON public.sunday_school_ai_formation_release_decisions TO {}')
                    .format(sql.Identifier(role)))
        conn.commit()
    with closing(svc['runtime_db']()) as conn, conn.cursor() as cur:
        permissions = {}
        for table in ['sunday_school_ai_formation_release_evidence', 'sunday_school_ai_formation_release_decisions']:
            cur.execute('SELECT c.relowner=r.oid FROM pg_class c JOIN pg_roles r ON r.rolname=current_user '
                        'WHERE c.oid=%s::regclass', ('public.' + table,))
            assert cur.fetchone() == (False,)
            values = {}
            for permission in ['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']:
                cur.execute('SELECT has_table_privilege(current_user,%s,%s)', ('public.' + table, permission))
                values[permission] = cur.fetchone()[0]
            assert values == {'SELECT': True, 'INSERT': True, 'UPDATE': False, 'DELETE': False, 'TRUNCATE': False}
            permissions[table] = values
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        assert pid > 0
    print('RELEASE_DECISION_TX_ROLE ' + json.dumps({'backend_pid': pid, 'superuser': superuser,
          'bypass_rls': bypass, 'permissions': permissions}), flush=True)
    return svc


def body():
    return {'artifact_id': 'synthetic-blocked-' + uuid.uuid4().hex, 'artifact_version': 'local-fixture-1',
            'environment': 'staging', 'artifact_sha256': hashlib.sha256(b'LOCAL_BLOCKED_DECISION_FIXTURE').hexdigest(),
            'decision': 'blocked', 'rollout_percent': 0, 'rollback_owner': 'synthetic-local-rollback-owner',
            'incident_owner': 'synthetic-local-incident-owner', 'reason_codes': ['LOCAL_BLOCKED_METADATA_NO_DEPLOYMENT']}


def snapshot(database, payload, actor):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table in ['sunday_school_ai_formation_release_evidence', 'sunday_school_ai_formation_release_decisions',
                      'sunday_school_ai_formation_audit']:
            if table == 'sunday_school_ai_formation_audit':
                cur.execute(f'SELECT * FROM public.{table} WHERE actor_email=%s '
                            "AND action='release.decision_recorded' AND resource_type='release_decision' ORDER BY id", (actor,))
            else:
                cur.execute(f'SELECT * FROM public.{table} WHERE artifact_id=%s ORDER BY id', (payload['artifact_id'],))
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('RELEASE_DECISION_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid,
          'artifact': payload['artifact_id'], 'images': images}), flush=True)
    return images


def record(svc, headers, payload):
    return svc['client'].post(BASE + '/certification/release-decisions', headers=headers, json=payload)


def assert_recorded(svc, payload, actor, response):
    result = response.json()
    assert result['automatedDecision'] is False
    certification = result['certification']
    assert certification['status'] == 'NOT_CERTIFIED'
    assert certification['automatedApproval'] is False
    assert certification['humanReleaseDecisionRequired'] is True
    assert set(certification['blockers']) == {gate + ':MISSING' for gate in RELEASE_GATES}
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT id::text,artifact_version,environment,artifact_sha256,decision,rollout_percent,'
                    'authorized_by,rollback_owner,incident_owner,blocker_snapshot_json '
                    'FROM public.sunday_school_ai_formation_release_decisions WHERE artifact_id=%s', (payload['artifact_id'],))
        assert cur.fetchall() == [(result['decisionId'], payload['artifact_version'], 'staging', payload['artifact_sha256'],
                                   'blocked', 0, actor, payload['rollback_owner'], payload['incident_owner'],
                                   certification['blockers'])]
        cur.execute('SELECT actor_email,action,resource_type,resource_id FROM public.sunday_school_ai_formation_audit '
                    'WHERE resource_id=%s', (result['decisionId'],))
        assert cur.fetchall() == [(actor, 'release.decision_recorded', 'release_decision', result['decisionId'])]
        cur.execute("SELECT count(*) FROM public.sunday_school_ai_formation_release_decisions "
                    "WHERE decision IN ('approved','limited_rollout')")
        assert cur.fetchone()[0] == 0
    return certification['status']


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_decision_audit_' + suffix, 'owned_decision_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='release.decision_recorded' THEN "
                            "RAISE EXCEPTION 'Owned local decision audit rejection' USING ERRCODE='23514'; "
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
def test_autocommit_decision_cannot_commit_without_transaction(
    decision_service, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = decision_service
    _configure_env(monkeypatch, actors)
    payload = body()
    actor, headers = actors['committee_chair']
    before = snapshot(svc['operator_db'], payload, actor)
    observed = []

    def autocommit_factory():
        conn = svc['runtime_db']()
        conn.autocommit = True
        row = {'backend_pid': conn.get_backend_pid(), 'autocommit': conn.autocommit}
        assert row['backend_pid'] > 0 and row['autocommit'] is True
        observed.append(row)
        print('RELEASE_DECISION_TX_CONNECTION ' + json.dumps(row), flush=True)
        return conn

    def attempt():
        with _bound_runtime_pool({**svc, 'runtime_db': autocommit_factory}):
            return record(svc, headers, payload)

    if shape == 'audit-reject':
        with reject_owned_audit(svc['operator_db']):
            rejected = attempt()
    else:
        rejected = attempt()
    after = snapshot(svc['operator_db'], payload, actor)
    print('RELEASE_DECISION_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape,
          'artifact': payload['artifact_id'], 'connections': observed, 'http_status': rejected.status_code,
          'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Release decision recording requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = record(svc, headers, payload)
    assert recovered.status_code == 201, recovered.text
    assert_recorded(svc, payload, actor, recovered)
    final = snapshot(svc['operator_db'], payload, actor)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert final['sunday_school_ai_formation_release_evidence'] == before['sunday_school_ai_formation_release_evidence']


def test_transactional_decision_audit_failure_rolls_back_and_boundaries_remain(
    decision_service, actors, isolated_rate_limits, monkeypatch,
):
    svc = decision_service
    _configure_env(monkeypatch, actors)
    payload = body()
    actor, headers = actors['committee_chair']
    before = snapshot(svc['operator_db'], payload, actor)
    with _bound_runtime_pool(svc):
        anonymous = record(svc, {}, payload)
        unauthorized = record(svc, actors['blind_rater_1'][1], payload)
        premature = record(svc, headers, {**payload, 'decision': 'approved', 'rollout_percent': 100})
    assert anonymous.status_code == 401
    assert unauthorized.status_code == 403
    assert premature.status_code == 409
    assert premature.json()['detail']['message'] == 'Release gates are not ready'
    assert set(premature.json()['detail']['blockers']) == {gate + ':MISSING' for gate in RELEASE_GATES}
    assert snapshot(svc['operator_db'], payload, actor) == before
    with reject_owned_audit(svc['operator_db']):
        with _bound_runtime_pool(svc):
            rejected = record(svc, headers, payload)
        after = snapshot(svc['operator_db'], payload, actor)
        assert rejected.status_code == 500, rejected.text
        assert after == before
    with _bound_runtime_pool(svc):
        recovered = record(svc, headers, payload)
    assert recovered.status_code == 201, recovered.text
    certification = assert_recorded(svc, payload, actor, recovered)
    final = snapshot(svc['operator_db'], payload, actor)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert final['sunday_school_ai_formation_release_evidence'] == before['sunday_school_ai_formation_release_evidence']
    assert snapshot(svc['operator_db'], payload, actor) == final
    print('RELEASE_DECISION_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'artifact': payload['artifact_id'],
          'anonymous_status': anonymous.status_code, 'unauthorized_status': unauthorized.status_code,
          'premature_approval_status': premature.status_code, 'http_status': rejected.status_code,
          'recovery_status': recovered.status_code, 'certification': certification,
          'before': before, 'after': after, 'final': final}), flush=True)
