"""Private PostgreSQL metadata atomicity; NOT_RUN rows never assert real execution."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import uuid

from psycopg2 import sql
import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_qualification_and_blind_eval_api import BASE, _bound_runtime_pool, _configure_env


@pytest.fixture(scope='module')
def release_record_service(qualification_index):
    svc = qualification_index
    with closing(svc['runtime_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT current_user,rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user')
        role, superuser, bypass = cur.fetchone()
        assert superuser is False and bypass is False
    # The existing canonical native role grants evidence SELECT/INSERT. This
    # private qualification role adds exactly that surface and decision reads.
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL('GRANT SELECT,INSERT ON public.sunday_school_ai_formation_release_evidence TO {}')
                    .format(sql.Identifier(role)))
        cur.execute(sql.SQL('GRANT SELECT ON public.sunday_school_ai_formation_release_decisions TO {}')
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
            assert values == {'SELECT': True, 'INSERT': table.endswith('_evidence'),
                              'UPDATE': False, 'DELETE': False, 'TRUNCATE': False}
            permissions[table] = values
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        assert pid > 0
    print('RELEASE_EVIDENCE_TX_ROLE ' + json.dumps({'backend_pid': pid, 'superuser': superuser,
          'bypass_rls': bypass, 'permissions': permissions}), flush=True)
    return svc


def body():
    return {'artifact_id': 'synthetic-transaction-' + uuid.uuid4().hex, 'artifact_version': 'local-fixture-1',
            'environment': 'local', 'artifact_sha256': hashlib.sha256(b'NOT_EXECUTED_LOCAL_METADATA_FIXTURE').hexdigest(),
            'gate': 'tenant_isolation', 'result': 'not_run', 'command': 'NOT_EXECUTED_SYNTHETIC_TRANSACTION_FIXTURE',
            'exit_code': None, 'executed_at': datetime.now(timezone.utc).isoformat(), 'human_reviewer': None}


def snapshot(database, payload, actor):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        images = {}
        for table in ['sunday_school_ai_formation_release_evidence', 'sunday_school_ai_formation_release_decisions',
                      'sunday_school_ai_formation_audit']:
            if table == 'sunday_school_ai_formation_audit':
                cur.execute(f'SELECT * FROM public.{table} WHERE actor_email=%s '
                            "AND action='release.evidence_recorded' AND resource_type='release_evidence' ORDER BY id", (actor,))
            else:
                cur.execute(f'SELECT * FROM public.{table} WHERE artifact_id=%s ORDER BY id', (payload['artifact_id'],))
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            images[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    print('RELEASE_EVIDENCE_TX_POSTIMAGE ' + json.dumps({'backend_pid': pid,
          'artifact': payload['artifact_id'], 'images': images}), flush=True)
    return images


def record(svc, headers, payload):
    return svc['client'].post(BASE + '/certification/evidence', headers=headers, json=payload)


def assert_recorded(svc, payload, actor, evidence_id):
    with closing(svc['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('SELECT id::text,artifact_version,environment,artifact_sha256,gate,result,command,exit_code,'
                    'executed_at,human_reviewer,recorded_by FROM public.sunday_school_ai_formation_release_evidence '
                    'WHERE artifact_id=%s', (payload['artifact_id'],))
        assert cur.fetchall() == [(evidence_id, payload['artifact_version'], 'local', payload['artifact_sha256'],
                                   'tenant_isolation', 'not_run', payload['command'], None,
                                   datetime.fromisoformat(payload['executed_at']), None, actor)]
        cur.execute('SELECT actor_email,action,resource_type,resource_id FROM public.sunday_school_ai_formation_audit '
                    'WHERE resource_id=%s', (evidence_id,))
        assert cur.fetchall() == [(actor, 'release.evidence_recorded', 'release_evidence', evidence_id)]


def assert_uncertified(svc, headers, payload):
    scope = {key: payload[key] for key in ['artifact_id', 'artifact_version', 'environment', 'artifact_sha256']}
    with _bound_runtime_pool(svc):
        response = svc['client'].get(BASE + '/certification/status', headers=headers, params=scope)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['scopeComplete'] is True
    assert result['certification']['status'] == 'NOT_CERTIFIED'
    assert result['certification']['automatedApproval'] is False
    assert result['certification']['humanReleaseDecisionRequired'] is True
    assert 'tenant_isolation:NOT_RUN' in result['certification']['blockers']
    assert result['decisions'] == []
    return result['certification']['status']


@contextmanager
def reject_owned_audit(database):
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'owned_evidence_audit_' + suffix, 'owned_evidence_audit_' + suffix
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                            "BEGIN IF NEW.action='release.evidence_recorded' THEN "
                            "RAISE EXCEPTION 'Owned local audit rejection' USING ERRCODE='23514'; "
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
def test_autocommit_evidence_cannot_commit_without_transaction(
    release_record_service, actors, isolated_rate_limits, monkeypatch, shape,
):
    svc = release_record_service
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
        print('RELEASE_EVIDENCE_TX_CONNECTION ' + json.dumps(row), flush=True)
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
    print('RELEASE_EVIDENCE_TX_BOUNDARY ' + json.dumps({'mode': 'autocommit', 'shape': shape,
          'artifact': payload['artifact_id'], 'connections': observed, 'http_status': rejected.status_code,
          'before': before, 'after': after}), flush=True)
    assert observed
    assert after == before
    assert rejected.status_code == 409
    assert rejected.json()['detail'] == 'Release evidence recording requires an explicit database transaction'
    with _bound_runtime_pool(svc):
        recovered = record(svc, headers, payload)
    assert recovered.status_code == 201, recovered.text
    assert recovered.json()['releaseAutomaticallyApproved'] is False
    final = snapshot(svc['operator_db'], payload, actor)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_recorded(svc, payload, actor, recovered.json()['evidenceId'])
    assert_uncertified(svc, headers, payload)


def test_transactional_evidence_audit_failure_rolls_back_and_boundaries_remain(
    release_record_service, actors, isolated_rate_limits, monkeypatch,
):
    svc = release_record_service
    _configure_env(monkeypatch, actors)
    payload = body()
    actor, headers = actors['committee_chair']
    before = snapshot(svc['operator_db'], payload, actor)
    with _bound_runtime_pool(svc):
        anonymous = record(svc, {}, payload)
        human = record(svc, headers, {**payload, 'gate': 'theology'})
    assert anonymous.status_code == 401
    assert human.status_code == 403
    assert human.json()['detail'] == 'Human gate evidence must be submitted by the named reviewer'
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
    assert recovered.json()['releaseAutomaticallyApproved'] is False
    final = snapshot(svc['operator_db'], payload, actor)
    assert final['sunday_school_ai_formation_audit']['rows'] == before['sunday_school_ai_formation_audit']['rows'] + 1
    assert_recorded(svc, payload, actor, recovered.json()['evidenceId'])
    certification = assert_uncertified(svc, headers, payload)
    assert snapshot(svc['operator_db'], payload, actor) == final
    print('RELEASE_EVIDENCE_TX_BOUNDARY ' + json.dumps({'mode': 'transactional', 'artifact': payload['artifact_id'],
          'anonymous_status': anonymous.status_code, 'human_status': human.status_code,
          'http_status': rejected.status_code, 'recovery_status': recovered.status_code,
          'certification': certification, 'before': before, 'after': after, 'final': final}), flush=True)
