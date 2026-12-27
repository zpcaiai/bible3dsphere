"""Actual first-insert races on owned PG; no real reviewers or content approval."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid

import httpx
import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json
import pytest

from ai_formation.qualification_engine import compute_role_ai_precheck, is_safety_special_case, make_btps_content_id
from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_qualification_and_blind_eval_api import (
    BASE, _bound_runtime_pool, _configure_env, _sample_case_payload, _sha,
)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'scripts'))
import run_btps_qualification_automation as automation


def snapshot(database):
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT pg_backend_pid()')
        pid = cur.fetchone()[0]
        tables = {}
        for table, key in [('sunday_school_ai_formation_review_work_orders', 'slot_id'),
                           ('sunday_school_ai_formation_audit', 'id'),
                           ('sunday_school_ai_formation_blind_protocols', 'protocol_id'),
                           ('sunday_school_ai_formation_blind_slots', 'protocol_id,slot_id')]:
            cur.execute(f'SELECT * FROM public.{table} ORDER BY {key}')
            rows = cur.fetchall()
            raw = json.dumps(rows, default=str, separators=(',', ':')).encode()
            tables[table] = {'rows': len(rows), 'sha256': hashlib.sha256(raw).hexdigest()}
    assert pid > 0
    return tables


@pytest.mark.parametrize('channel', ['api', 'cli'])
@pytest.mark.parametrize('hashmode', ['same', 'different'])
def test_first_insert_conflict_binds_advisory_to_content_hash(
    qualification_index, actors, isolated_rate_limits, monkeypatch, channel, hashmode,
):
    svc = qualification_index
    _configure_env(monkeypatch, actors)
    database = svc['operator_db']
    archive = Path(os.environ['BTPS_V110_ARCHIVE'])
    recovered = Path(os.environ['BTPS_RECOVERED_EXPORT'])
    if channel == 'api':
        asset = 'CASE-HASH-' + uuid.uuid4().hex[:8].upper()
        kind, version, role = 'cases', '2', 'theology_reviewer'
        payload = _sample_case_payload(asset)
    else:
        meta, latest = automation.load_all_latest_payloads(archive, recovered)
        order = meta['sources']['asset_orders'][0]
        kind, asset, version, role = (order[k] for k in ['asset_kind', 'asset_id', 'version', 'required_role'])
        payload = latest[(kind, asset)][2]
    digest = _sha(payload) if channel == 'api' else order['content_sha256']
    packet = compute_role_ai_precheck(asset_kind=kind, asset_id=asset, version=version,
                                     content_sha256=digest, payload=payload, required_role=role)
    assert packet['hash_verified']
    winning_payload = dict(payload)
    if hashmode == 'different':
        winning_payload['fixture_variant'] = 'owned-competing-content'
    winning_digest = digest if hashmode == 'same' else _sha(winning_payload)
    winning = compute_role_ai_precheck(asset_kind=kind, asset_id=asset, version=version,
                                      content_sha256=winning_digest, payload=winning_payload, required_role=role)
    assert winning['hash_verified'] and (digest == winning_digest) == (hashmode == 'same')
    slot = packet['slot_id']
    suffix = uuid.uuid4().hex[:10]
    trigger, function = 'zz_sync_barrier_' + suffix, 'sync_barrier_' + suffix
    key, tag = int(suffix, 16), 'owned-sync-' + suffix
    with closing(svc['runtime_db']()) as runtime, runtime.cursor() as cur:
        cur.execute('SELECT current_user')
        runtime_role = cur.fetchone()[0]
    with closing(database()) as holder, closing(database()) as observer:
        with holder.cursor() as cur:
            cur.execute('SELECT pg_backend_pid(),pg_advisory_xact_lock(%s)', (key,))
            holder_pid = cur.fetchone()[0]
        with observer.cursor() as cur:
            cur.execute(sql.SQL("CREATE FUNCTION public.{}() RETURNS trigger LANGUAGE plpgsql AS $body$ "
                                "BEGIN IF NEW.slot_id={} AND (current_user={} OR "
                                "current_setting('application_name')={}) THEN "
                                "PERFORM pg_catalog.pg_advisory_xact_lock({}); END IF; RETURN NEW; END; $body$").format(
                                    sql.Identifier(function), sql.Literal(slot), sql.Literal(runtime_role),
                                    sql.Literal(tag), sql.Literal(key)))
            cur.execute(sql.SQL('CREATE TRIGGER {} BEFORE INSERT ON public.sunday_school_ai_formation_review_work_orders '
                                'FOR EACH ROW EXECUTE FUNCTION public.{}()').format(sql.Identifier(trigger), sql.Identifier(function)))
            observer.commit()

        def contender():
            if channel == 'api':
                with httpx.Client(base_url=svc['client'].base_url, timeout=5, trust_env=False) as client:
                    return client.post(BASE + '/qualification/work-orders/sync-and-precheck',
                                       headers=actors['theology_reviewer'][1], json={'items': [{
                                           'asset_kind': kind, 'asset_id': asset, 'version': version,
                                           'content_sha256': digest, 'payload': payload, 'roles': [role],
                                       }]})
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('SELECT current_database()')
                name = cur.fetchone()[0]
            dsn = psycopg2.extensions.make_dsn(os.environ['NATIVE_AUTH_TEST_DSN'], dbname=name,
                                               options=f'-csearch_path=public -cstatement_timeout=8000 -capplication_name={tag}')
            try:
                return automation.execute_qualification_automation(
                    archive=archive, recovered=recovered, candidate_commit='a' * 40,
                    protocol_id='owned-sync-' + suffix, database_url=dsn,
                )
            except ValueError as error:
                return error

        try:
            with _bound_runtime_pool(svc), ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(contender)
                try:
                    deadline = time.monotonic() + (2 if channel == 'api' else 12)
                    blocked = []
                    while time.monotonic() < deadline:
                        with observer.cursor() as cur:
                            cur.execute("SELECT pid,wait_event_type,pg_blocking_pids(pid) FROM pg_stat_activity "
                                        "WHERE %s=ANY(pg_blocking_pids(pid)) AND backend_type='client backend'", (holder_pid,))
                            blocked = cur.fetchall()
                        observer.rollback()
                        if blocked:
                            break
                        time.sleep(0.01)
                    assert len(blocked) == 1 and blocked[0][0] != holder_pid and blocked[0][1] == 'Lock'
                    with observer.cursor() as cur:
                        cur.execute('INSERT INTO public.sunday_school_ai_formation_review_work_orders '
                                    '(slot_id,asset_kind,asset_id,content_id,content_version,content_sha256,required_role,'
                                    'is_case_subset,is_safety_special,ai_precheck_status,ai_precheck_flags_json,ai_precheck_sha256,ai_precheck_ran_at) '
                                    'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())',
                                    (slot, kind, asset, make_btps_content_id(kind, asset), version, winning_digest, role,
                                     kind == 'cases', kind == 'cases' and is_safety_special_case(winning_payload),
                                     winning['ai_precheck_status'], Json(winning['flags']), winning['ai_precheck_sha256']))
                        cur.execute('SELECT pg_backend_pid()')
                        winner_pid = cur.fetchone()[0]
                        observer.commit()
                    before = snapshot(database)
                finally:
                    holder.rollback()
                result = future.result(timeout=5 if channel == 'api' else 60)
            after = snapshot(database)
            print('SYNC_HASH_RACE ' + json.dumps({'channel': channel, 'hashmode': hashmode,
                  'holder_pid': holder_pid, 'contender_pid': blocked[0][0], 'winner_pid': winner_pid,
                  'before': before, 'after': after}), flush=True)
            if hashmode == 'different':
                assert (result.status_code == 409) if channel == 'api' else isinstance(result, ValueError)
                assert before == after
            else:
                assert (result.status_code == 200) if channel == 'api' else result['database_persistence']['persisted']
                assert after['sunday_school_ai_formation_review_work_orders']['rows'] == (1 if channel == 'api' else 4135)
            with closing(database()) as conn, conn.cursor() as cur:
                cur.execute('SELECT content_sha256,ai_precheck_sha256 FROM public.sunday_school_ai_formation_review_work_orders WHERE slot_id=%s', (slot,))
                assert cur.fetchone() == (winning_digest, winning['ai_precheck_sha256'])
        finally:
            holder.rollback()
            with observer.cursor() as cur:
                cur.execute(sql.SQL('DROP TRIGGER {} ON public.sunday_school_ai_formation_review_work_orders').format(sql.Identifier(trigger)))
                cur.execute(sql.SQL('DROP FUNCTION public.{}()').format(sql.Identifier(function)))
                cur.execute('DELETE FROM public.sunday_school_ai_formation_blind_slots')
                cur.execute('DELETE FROM public.sunday_school_ai_formation_blind_protocols')
                cur.execute('DELETE FROM public.sunday_school_ai_formation_review_work_orders')
                observer.commit()
