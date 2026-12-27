"""Original bulk statement-count/atomicity oracles on exact public0253."""
from contextlib import closing
import json

import pytest

from public_qualification_support import (
    service, scenario_service, qual_api_service, actors, isolated_rate_limits, qualification_index,
)
from test_blind_protocol_bulk_insert_api import (
    creator,
    test_real_protocol_persists_exact_200_slots_in_one_server_statement,
    test_private_row_constraint_rejects_entire_protocol_transaction,
    test_duplicate_protocol_rejection_preserves_all_existing_rows_and_audit,
)


@pytest.fixture(scope='module', autouse=True)
def owned_statement_statistics(qualification_index):
    with closing(qualification_index['operator_db']()) as conn, conn.cursor() as cur:
        cur.execute('CREATE EXTENSION IF NOT EXISTS pg_stat_statements WITH SCHEMA public')
        cur.execute("SELECT pg_backend_pid(),extversion,extnamespace::regnamespace::text "
                    "FROM pg_extension WHERE extname='pg_stat_statements'")
        pid, version, schema = cur.fetchone()
        assert pid > 0 and version == '1.11' and schema == 'public'
        conn.commit()
    print('PUBLIC_STAT_EXTENSION ' + json.dumps({'backend_pid': pid, 'version': version, 'schema': schema}), flush=True)
