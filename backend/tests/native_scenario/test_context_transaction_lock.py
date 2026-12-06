"""Actual HTTP/PG interleavings for cooperative context transaction leases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
import json
import time
import uuid

import httpx
import pytest
from psycopg2 import sql

from test_choice_boundary import BASE, actor, isolated_rate_limits, register, scenario_service, service
from test_context_projection import prepared, context, save, image, exercise_valid
from test_record_idempotency import insertion_gate

BUSY = 'Learner records are busy; retry the operation'


def scope_key(email, tenant=None):
    return json.dumps(['btps-ai-formation-context/v1', tenant or 'personal:'+email, email],
                      ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def modes(connection, pid, key):
    with connection.cursor() as cur:
        cur.execute("SELECT mode FROM pg_locks WHERE pid=%s AND locktype='advisory' "
                    'AND granted AND objsubid=1 '
                    'AND classid::bigint=((hashtextextended(%s,0)>>32)&4294967295) '
                    'AND objid::bigint=(hashtextextended(%s,0)&4294967295) ORDER BY mode',
                    (pid, key, key))
        return [r[0] for r in cur.fetchall()]


@contextmanager
def external_lease(database, email, *, shared, tenant=None):
    with closing(database()) as conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout='2s'")
            command = ('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))' if shared
                       else 'SELECT pg_advisory_xact_lock(hashtextextended(%s,0))')
            key = scope_key(email, tenant)
            cur.execute(command, (key,))
            cur.execute('SELECT pg_backend_pid()')
            pid = cur.fetchone()[0]
        assert pid > 0 and modes(conn, pid, key) == ['ShareLock' if shared else 'ExclusiveLock']
        print('CONTEXT_EXTERNAL_LEASE '+json.dumps({'backend_pid': pid, 'shared': shared,
              'scope_sha256': hashlib.sha256(key.encode()).hexdigest()}), flush=True)
        try:
            yield conn
        finally:
            conn.rollback()


@contextmanager
def update_gate(database, email, record_id):
    with closing(database()) as conn:
        conn.autocommit = True
        nonce = uuid.uuid4().hex
        function, trigger = 'ctx_gate_'+nonce, 'ctx_update_'+nonce
        lock1, lock2 = int(nonce[:7], 16)+1, int(nonce[7:14], 16)+1
        with conn.cursor() as cur:
            cur.execute('SELECT current_schema(),pg_backend_pid()')
            schema, pid = cur.fetchone()
            assert schema.startswith('native_auth_') and pid > 0
            cur.execute(sql.SQL("CREATE FUNCTION {}.{}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                                "BEGIN IF NEW.email=TG_ARGV[0] AND NEW.id::text=TG_ARGV[1] THEN "
                                "PERFORM pg_advisory_xact_lock(TG_ARGV[2]::integer,TG_ARGV[3]::integer); "
                                "END IF; RETURN NEW; END $$").format(sql.Identifier(schema), sql.Identifier(function)))
            cur.execute(sql.SQL('CREATE TRIGGER {} BEFORE UPDATE ON sunday_school_ai_formation_records '
                                'FOR EACH ROW EXECUTE FUNCTION {}.{}({},{},{},{})').format(
                sql.Identifier(trigger), sql.Identifier(schema), sql.Identifier(function), sql.Literal(email),
                sql.Literal(record_id), sql.Literal(str(lock1)), sql.Literal(str(lock2))))
            cur.execute('SELECT pg_advisory_lock(%s,%s)', (lock1, lock2))
        released = False

        def release():
            nonlocal released
            if not released:
                with conn.cursor() as cur:
                    cur.execute('SELECT pg_advisory_unlock(%s,%s)', (lock1, lock2))
                    assert cur.fetchone()[0] is True
                released = True

        try:
            yield conn, pid, release
        finally:
            release()
            with conn.cursor() as cur:
                cur.execute('SET statement_timeout=2000')
                cur.execute(sql.SQL('DROP TRIGGER {} ON sunday_school_ai_formation_records').format(sql.Identifier(trigger)))
                cur.execute(sql.SQL('DROP FUNCTION {}.{}()').format(sql.Identifier(schema), sql.Identifier(function)))


def observe_wait(connection, blocker):
    deadline = time.monotonic()+2
    waiting = []
    while time.monotonic() < deadline:
        with connection.cursor() as cur:
            cur.execute("SELECT DISTINCT w.pid FROM pg_locks w JOIN pg_locks b "
                        'ON w.locktype=b.locktype AND w.database IS NOT DISTINCT FROM b.database '
                        'AND w.classid IS NOT DISTINCT FROM b.classid AND w.objid IS NOT DISTINCT FROM b.objid '
                        'AND w.objsubid IS NOT DISTINCT FROM b.objsubid '
                        "WHERE b.pid=%s AND b.locktype='advisory' AND b.granted AND NOT w.granted "
                        'AND w.pid<>b.pid ORDER BY w.pid', (blocker,))
            waiting = [r[0] for r in cur.fetchall()]
        if len(waiting) == 1:
            break
        time.sleep(.01)
    assert len(waiting) == 1 and waiting[0] > 0 and waiting[0] != blocker
    return waiting[0]


def invoke(url, headers, ids, record_id, operation, key):
    assert url.host == '127.0.0.1' and url.port > 0
    with httpx.Client(base_url=str(url), timeout=5) as client:
        if operation == 'start':
            return client.post(BASE+'/scenarios/sessions', headers=headers, json={
                'scenario_id': ids['elementary'], 'idempotency_key': key, 'retention_days': 1})
        if operation == 'update':
            return client.patch(BASE+'/records/'+record_id, headers=headers,
                                json={'payload': context('adult'), 'expected_revision': 1})
        if operation == 'delete':
            return client.delete(BASE+'/records/'+record_id, headers=headers)
        if operation == 'delete_all':
            return client.delete(BASE+'/data-rights/records', headers=headers)
        if operation == 'purge':
            return client.post(BASE+'/admin/retention/purge', headers=headers)
        assert operation in {'content','scenarios'}
        return client.get(BASE+'/'+operation, headers=headers)


@pytest.mark.parametrize('order,mutation', [
    pytest.param(order, mutation, id=order+'-'+mutation)
    for order in ['start-first','mutation-first'] for mutation in ['delete','delete_all','update']
])
def test_start_and_context_mutation_have_a_single_transaction_order(prepared, order, mutation):
    client, database, email, headers, ids, _ = prepared
    record_id = save(client, headers, context('7_12'))
    key = 'context-race-'+uuid.uuid4().hex
    before = image(database, email)
    gate = insertion_gate(database, email, key) if order == 'start-first' else update_gate(database, email, record_id)
    with gate as (connection, blocker, release):
        with ThreadPoolExecutor(max_workers=1) as pool:
            first_op = 'start' if order == 'start-first' else mutation
            second_op = mutation if order == 'start-first' else 'start'
            future = pool.submit(invoke, client.base_url, headers, ids, record_id, first_op, key)
            try:
                api_pid = observe_wait(connection, blocker)
                held_modes = modes(connection, api_pid, scope_key(email))
                second = invoke(client.base_url, headers, ids, record_id, second_op, key)
                print('CONTEXT_INTERLEAVING '+json.dumps({'order': order, 'mutation': mutation,
                      'gate_backend_pid': blocker, 'waiting_api_backend_pid': api_pid,
                      'held_owner_modes': held_modes, 'second_http_status': second.status_code}), flush=True)
            finally:
                release()
            first = future.result(timeout=5)
    after = image(database, email)
    assert second.status_code == 409
    assert second.json()['detail'] == BUSY
    assert first.status_code == (201 if order == 'start-first' else 200)
    assert held_modes == ['ShareLock' if order == 'start-first' else 'ExclusiveLock']
    assert after[2] == before[2] and after[1][:-1] == before[1]
    if order == 'start-first':
        assert len(after[0]) == 2 and after[1][-1]['action'] == 'scenario.started'
        assert next(r for r in after[0] if r['id'] == record_id) == before[0][0]
        retried = invoke(client.base_url, headers, ids, record_id, mutation, key)
        assert retried.status_code == 200
        final = image(database, email)
        assert len(final[1]) == len(after[1])+1
        if mutation == 'delete_all':
            assert retried.json()['deletedRecords'] == 2
            assert all(r['status'] == 'deleted' and r['payload_json'] == {} for r in final[0])
    else:
        assert len(after[0]) == 1 and not any(r['record_type'] == 'scenario_session' for r in after[0])
        assert after[1][-1]['action'] == {'delete': 'record.deleted', 'delete_all': 'records.deleted_all',
                                       'update': 'record.updated'}[mutation]
        retried = invoke(client.base_url, headers, ids, record_id, 'start', key)
        assert retried.status_code == (404 if mutation == 'update' else 409)
        assert image(database, email) == after


@pytest.mark.parametrize('route', ['content','scenarios','start'])
def test_exclusive_lease_denies_consumers_without_writes(prepared, route):
    client, database, email, headers, ids, _ = prepared
    record_id = save(client, headers, context('7_12'))
    before = image(database, email)
    with external_lease(database, email, shared=False):
        response = invoke(client.base_url, headers, ids, record_id, route, 'exclusive-'+uuid.uuid4().hex)
        after = image(database, email)
    assert response.status_code == 409 and response.json()['detail'] == BUSY
    assert after == before


@pytest.mark.parametrize('route', ['content','scenarios','start'])
def test_shared_lease_keeps_concurrent_consumers_compatible(prepared, route):
    client, database, email, headers, ids, _ = prepared
    record_id = save(client, headers, context('7_12'))
    before = image(database, email)
    with external_lease(database, email, shared=True):
        response = invoke(client.base_url, headers, ids, record_id, route, 'shared-'+uuid.uuid4().hex)
        after = image(database, email)
    assert response.status_code == (201 if route == 'start' else 200)
    if route == 'start':
        assert len(after[0]) == len(before[0])+1 and len(after[1]) == len(before[1])+1
    else:
        assert after == before


@pytest.mark.parametrize('dimension', ['email','tenant'])
def test_scope_lock_does_not_block_a_different_owner_or_tenant(prepared, dimension):
    client, database, email, headers, _, _ = prepared
    save(client, headers, context('7_12'))
    other_email = 'other-'+email if dimension == 'email' else email
    other_tenant = 'personal:'+other_email if dimension == 'email' else 'foreign:'+email
    with external_lease(database, other_email, shared=False, tenant=other_tenant):
        exercise_valid(prepared, '7_12')


def test_transaction_rollback_releases_the_scope_lock(prepared):
    client, database, email, headers, ids, _ = prepared
    record_id = save(client, headers, context('7_12'))
    before = image(database, email)
    with external_lease(database, email, shared=False) as connection:
        response = invoke(client.base_url, headers, ids, record_id, 'scenarios', 'unused')
        assert response.status_code == 409 and response.json()['detail'] == BUSY
        assert image(database, email) == before
        connection.rollback()
        response = invoke(client.base_url, headers, ids, record_id, 'scenarios', 'unused')
        assert response.status_code == 200
    assert image(database, email) == before


def test_retention_purge_respects_consumers_then_releases_on_commit(prepared):
    client, database, email, headers, ids, _ = prepared
    record_id = save(client, headers, context('7_12'))
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('UPDATE users SET is_admin=TRUE WHERE email=%s', (email,))
        cur.execute("UPDATE sunday_school_ai_formation_records SET retention_until=NOW()-INTERVAL '1 day' "
                    'WHERE id=%s AND tenant_id=%s AND email=%s', (record_id, 'personal:'+email, email))
        conn.commit()
    before = image(database, email)
    with external_lease(database, email, shared=True):
        response = invoke(client.base_url, headers, ids, record_id, 'purge', 'unused')
        assert response.status_code == 409 and response.json()['detail'] == BUSY
        assert image(database, email) == before
    response = invoke(client.base_url, headers, ids, record_id, 'purge', 'unused')
    assert response.status_code == 200 and response.json()['purgedRecords'] == 1
    after = image(database, email)
    assert after[0][0]['status'] == 'deleted' and after[0][0]['payload_json'] == {}
    assert after[0][0]['revision'] == 2 and after[1][-1]['action'] == 'retention.purged'
