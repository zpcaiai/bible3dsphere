"""Real overlapping HTTP/PG record idempotency; all rows are task-owned synthetic data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import hashlib
import json
import time
import uuid

import httpx
import pytest
from psycopg2 import sql

from test_choice_boundary import (
    BASE, actor, isolated_rate_limits, payload, register, scenario_service, service,
)


def body(key, choice='observe'):
    return {'record_type': 'scenario_session', 'payload': payload([choice]),
            'idempotency_key': key, 'retention_days': 1}


def image(database, email, key):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        cur.execute('SELECT id::text,record_type,payload_json,payload_hash,status,revision,deleted_at::text '
                    'FROM sunday_school_ai_formation_records WHERE email=%s AND idempotency_key=%s ORDER BY id',
                    (email, key))
        rows = cur.fetchall()
        cur.execute('SELECT id,action,resource_id FROM sunday_school_ai_formation_audit '
                    'WHERE actor_email=%s ORDER BY id', (email,))
        audits = cur.fetchall()
    digest = hashlib.sha256(json.dumps([rows, audits], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    assert pid > 0
    print('RECORD_IDEMPOTENCY_POSTIMAGE '+json.dumps({'backend_pid': pid, 'sha256': digest,
          'record_rows': len(rows), 'audit_rows': len(audits)}), flush=True)
    return rows, audits


@contextmanager
def insertion_gate(database, email, key):
    """Observe two actual INSERT backends waiting on one precisely owned SQL lock."""
    with closing(database()) as conn:
        conn.autocommit = True
        nonce = uuid.uuid4().hex
        function = 'idem_gate_'+nonce
        trigger = 'idem_insert_'+nonce
        lock1 = int(nonce[:7], 16)+1
        lock2 = int(nonce[7:14], 16)+1
        with conn.cursor() as cur:
            cur.execute("SELECT current_schema(),pg_backend_pid(),current_setting('transaction_isolation')")
            schema, blocker, isolation = cur.fetchone()
            assert schema.startswith('native_auth_') and blocker > 0 and isolation == 'read committed'
            cur.execute(sql.SQL("CREATE FUNCTION {}.{}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                                "BEGIN IF NEW.email=TG_ARGV[0] AND NEW.idempotency_key=TG_ARGV[1] THEN "
                                "PERFORM pg_advisory_xact_lock(TG_ARGV[2]::integer,TG_ARGV[3]::integer); "
                                "END IF; RETURN NEW; END $$").format(sql.Identifier(schema), sql.Identifier(function)))
            cur.execute(sql.SQL('CREATE TRIGGER {} BEFORE INSERT ON sunday_school_ai_formation_records '
                                'FOR EACH ROW EXECUTE FUNCTION {}.{}({},{},{},{})').format(
                sql.Identifier(trigger), sql.Identifier(schema), sql.Identifier(function),
                sql.Literal(email), sql.Literal(key), sql.Literal(str(lock1)), sql.Literal(str(lock2))))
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
            yield conn, blocker, release
        finally:
            release()
            with conn.cursor() as cur:
                cur.execute('SET statement_timeout=2000')
                cur.execute(sql.SQL('DROP TRIGGER {} ON sunday_school_ai_formation_records').format(sql.Identifier(trigger)))
                cur.execute(sql.SQL('DROP FUNCTION {}.{}()').format(sql.Identifier(schema), sql.Identifier(function)))


@pytest.mark.parametrize('same_payload', [True, False])
def test_overlapping_owner_key_requests_create_one_logical_record(actor, same_payload):
    client, database, email, headers = actor
    key = 'race-'+uuid.uuid4().hex
    # A real positive request primes the existing schema catalog, without changing
    # any timeout or replacing normalization/authentication.
    warm = client.post(BASE+'/records', headers=headers, json=body('warm-'+uuid.uuid4().hex))
    assert warm.status_code == 201
    before = image(database, email, key)
    assert before[0] == []
    url = client.base_url
    assert url.host == '127.0.0.1' and url.port > 0 and url.scheme == 'http'

    def submit(data):
        with httpx.Client(base_url=str(url), timeout=5) as independent_client:
            return independent_client.post(BASE+'/records', headers=headers, json=data)

    with insertion_gate(database, email, key) as (blocker_connection, blocker, release):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, body(key)),
                       pool.submit(submit, body(key, 'observe' if same_payload else 'repair'))]
            try:
                deadline = time.monotonic()+2
                waiting = []
                while time.monotonic() < deadline:
                    with blocker_connection.cursor() as cur:
                        cur.execute("SELECT DISTINCT w.pid FROM pg_locks w JOIN pg_locks b "
                                    "ON w.locktype=b.locktype AND w.database IS NOT DISTINCT FROM b.database "
                                    "AND w.classid IS NOT DISTINCT FROM b.classid "
                                    "AND w.objid IS NOT DISTINCT FROM b.objid "
                                    "AND w.objsubid IS NOT DISTINCT FROM b.objsubid "
                                    "WHERE b.pid=%s AND b.locktype='advisory' AND b.granted "
                                    "AND NOT w.granted AND w.pid<>b.pid ORDER BY w.pid", (blocker,))
                        waiting = [r[0] for r in cur.fetchall()]
                    if len(waiting) == 2:
                        break
                    time.sleep(.01)
                assert len(waiting) == len(set(waiting)) == 2 and all(pid > 0 and pid != blocker for pid in waiting)
                print('RECORD_IDEMPOTENCY_OVERLAP '+json.dumps({'blocker_pid': blocker,
                      'waiting_backend_pids': waiting, 'operator_isolation': 'read committed'}), flush=True)
            finally:
                release()
            responses = [future.result(timeout=5) for future in futures]
    after = image(database, email, key)
    assert sorted(r.status_code for r in responses) == ([201, 201] if same_payload else [201, 409])
    assert len(after[0]) == 1 and after[0][0][4:] == ('active', 1, None)
    assert after[1][:len(before[1])] == before[1] and len(after[1]) == len(before[1])+1
    assert after[1][-1][1:] == ('record.created', after[0][0][0])
    created = next(r for r in responses if r.status_code == 201 and not r.json()['idempotentReplay'])
    assert created.json()['record']['id'] == after[0][0][0]
    assert created.json()['record']['payload_json'] == after[0][0][2]
    if same_payload:
        assert sorted(r.json()['idempotentReplay'] for r in responses) == [False, True]
        assert {r.json()['record']['id'] for r in responses} == {after[0][0][0]}


@pytest.mark.parametrize('same_payload', [True, False])
def test_deleted_key_is_consumed_without_resurrection(actor, same_payload):
    client, database, email, headers = actor
    key = 'deleted-'+uuid.uuid4().hex
    created = client.post(BASE+'/records', headers=headers, json=body(key))
    assert created.status_code == 201
    removed = client.delete(BASE+'/records/'+created.json()['record']['id'], headers=headers)
    assert removed.status_code == 200
    before = image(database, email, key)
    response = client.post(BASE+'/records', headers=headers, json=body(key, 'observe' if same_payload else 'repair'))
    after = image(database, email, key)
    assert response.status_code == 409
    assert response.json()['detail'] == 'Idempotency key is unavailable'
    assert after == before and len(after[0]) == 1
    assert after[0][0][2] == {} and after[0][0][3] == hashlib.sha256(b'{}').hexdigest()
    assert after[0][0][4] == 'deleted' and after[0][0][5] == 2 and after[0][0][6] is not None


@pytest.mark.parametrize('same_payload', [True, False])
def test_serial_replay_or_conflict_preserves_committed_state(actor, same_payload):
    client, database, email, headers = actor
    key = 'serial-'+uuid.uuid4().hex
    first = client.post(BASE+'/records', headers=headers, json=body(key))
    assert first.status_code == 201
    before = image(database, email, key)
    second = client.post(BASE+'/records', headers=headers, json=body(key, 'observe' if same_payload else 'repair'))
    after = image(database, email, key)
    assert second.status_code == (201 if same_payload else 409)
    assert before == after
    if same_payload:
        assert second.json()['idempotentReplay'] is True
        assert second.json()['record']['id'] == first.json()['record']['id']


def test_canonical_equivalent_payload_replays_existing_record(actor):
    client, database, email, headers = actor
    key = 'canonical-'+uuid.uuid4().hex
    first = client.post(BASE+'/records', headers=headers, json=body(key))
    assert first.status_code == 201
    before = image(database, email, key)
    equivalent = body(key)
    equivalent['payload'] = dict(reversed(list(first.json()['record']['payload_json'].items())))
    response = client.post(BASE+'/records', headers=headers, json=equivalent)
    assert response.status_code == 201 and response.json()['idempotentReplay'] is True
    assert image(database, email, key) == before


def test_equal_keys_for_two_owners_do_not_share_records(actor):
    client, database, email, headers = actor
    key = 'owners-'+uuid.uuid4().hex
    client.cookies.clear()
    registered, account = register(client, 'bearer')
    assert registered.status_code == 200
    other_headers = {'Authorization': 'Bearer '+registered.json()['token']}
    client.cookies.clear()
    try:
        first = client.post(BASE+'/records', headers=headers, json=body(key))
        other = client.post(BASE+'/records', headers=other_headers, json=body(key))
        assert first.status_code == other.status_code == 201
        assert first.json()['record']['id'] != other.json()['record']['id']
        assert len(image(database, email, key)[0]) == len(image(database, account['email'], key)[0]) == 1
        for owner_headers, record_id in [(headers, first.json()['record']['id']),
                                         (other_headers, other.json()['record']['id'])]:
            listed = client.get(BASE+'/records', headers=owner_headers).json()['records']
            assert [r['id'] for r in listed] == [record_id]
    finally:
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('DELETE FROM sunday_school_ai_formation_audit WHERE actor_email=%s', (account['email'],))
            cur.execute('DELETE FROM sunday_school_ai_formation_records WHERE email=%s', (account['email'],))
            conn.commit()
