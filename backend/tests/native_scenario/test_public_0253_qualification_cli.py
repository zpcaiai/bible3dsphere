"""Unchanged original CLI/archive/SQL oracles on an owned public0253 database."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sys

import psycopg2
import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'scripts/tests'))
from test_btps_qualification_automation import QualificationAutomationTests


@pytest.fixture(scope='module', autouse=True)
def owned_cli_database(qualification_index):
    database = qualification_index['operator_db']
    with closing(database()) as conn, conn.cursor() as cur:
        cur.execute('SELECT current_database(),current_schema()')
        name, schema = cur.fetchone()
        assert name.startswith('btps_public_') and schema == 'public'
    dsn = psycopg2.extensions.make_dsn(
        os.environ['NATIVE_AUTH_TEST_DSN'], dbname=name,
        options='-csearch_path=public -cstatement_timeout=8000 -clock_timeout=5000',
    )
    original = os.environ.get('TEST_DATABASE_URL')
    os.environ['TEST_DATABASE_URL'] = dsn
    try:
        yield
        with closing(database()) as conn, conn.cursor() as cur:
            cur.execute('SELECT pg_backend_pid()')
            pid = cur.fetchone()[0]
            cur.execute('SELECT required_role,count(*) FROM sunday_school_ai_formation_review_work_orders GROUP BY 1 ORDER BY 1')
            roles = dict(cur.fetchall())
            assert len(roles) == 5 and all(n == 827 for n in roles.values())
            cur.execute('SELECT count(*),count(*) FILTER (WHERE is_case_subset),'
                        "count(*) FILTER (WHERE assignment_status='COMPLETED_APPROVED') "
                        'FROM sunday_school_ai_formation_review_work_orders')
            work_orders, case_subset, approvals = cur.fetchone()
            assert (work_orders, case_subset, approvals) == (4135, 1500, 0)
            cur.execute('SELECT protocol_id,count(*) FROM sunday_school_ai_formation_blind_slots GROUP BY 1 ORDER BY 1')
            protocols = dict(cur.fetchall())
            assert len(protocols) == 3 and all(n == 200 for n in protocols.values())
            cur.execute('SELECT count(*) FROM sunday_school_ai_formation_blind_ratings')
            ratings = cur.fetchone()[0]
            assert ratings == 0
            cur.execute("SELECT checksum FROM public.schema_migrations WHERE version='0253'")
            migration = cur.fetchone()[0]
            assert migration == hashlib.sha256((ROOT / 'backend/migrations/0253_btps_r1_reviewer_uniqueness.sql').read_bytes()).hexdigest()
            cur.execute("SELECT pg_get_indexdef('public.uq_btps_wo_asset_version_reviewer'::regclass)")
            definition = cur.fetchone()[0]
            images = {}
            for table, key in [('sunday_school_ai_formation_review_work_orders', 'slot_id'),
                               ('sunday_school_ai_formation_blind_slots', 'protocol_id,slot_id')]:
                cur.execute(f'SELECT * FROM public.{table} ORDER BY {key}')
                raw = json.dumps(cur.fetchall(), default=str, separators=(',', ':')).encode()
                images[table] = {'byte_count': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        assert pid > 0
        print('PUBLIC_CLI_POSTIMAGE ' + json.dumps({
            'backend_pid': pid, 'database': name, 'work_orders': work_orders,
            'case_subset': case_subset, 'roles': roles, 'synthetic_protocol_slots': protocols,
            'human_approvals': approvals, 'human_ratings': ratings, 'migration_sha256': migration,
            'index_definition_sha256': hashlib.sha256(definition.encode()).hexdigest(), 'post_images': images,
            'candidate_commit_scope': 'Original fixture payload constant; not current Git HEAD',
        }), flush=True)
    finally:
        if original is None:
            del os.environ['TEST_DATABASE_URL']
        else:
            os.environ['TEST_DATABASE_URL'] = original
