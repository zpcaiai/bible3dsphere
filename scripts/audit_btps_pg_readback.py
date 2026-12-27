"""Replay the BTPS asset-version readback on an operator-owned local PostgreSQL 17."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import pwd
import stat
import tempfile

import psycopg2

import audit_btps_sources as source


DATABASE = 'btps_kae_nic02_test'
ASSET_TABLE = 'btps_kae_ingest.asset_draft'
VERSIONS = 857
ASSET_ROWS = """
SELECT row_to_json(asset)::text
FROM (
    SELECT asset_kind, asset_id, version, content_sha256, source_package_sha256,
           CASE WHEN octet_length(payload::text) <= 131072 THEN payload END AS payload,
           pg_backend_pid() AS readback_pid
    FROM btps_kae_ingest.asset_draft
    ORDER BY asset_kind COLLATE "C", asset_id COLLATE "C", version
    LIMIT 858
) AS asset
"""


def validate_socket(directory: Path, port: int) -> None:
    source.require(type(port) is int and 1 <= port <= 65535, 'Invalid PostgreSQL socket port')
    source.require(directory.is_absolute() and directory.resolve() == directory
                   and ',' not in str(directory), 'Canonical private socket directory required')
    info = directory.stat()
    source.require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700
                   and info.st_uid == os.geteuid(), 'Socket directory is not private and operator-owned')
    sock = (directory / f'.s.PGSQL.{port}').lstat()
    source.require(stat.S_ISSOCK(sock.st_mode) and sock.st_uid == os.geteuid(),
                   'Expected operator-owned PostgreSQL Unix socket')
    source.require(not any(os.environ.get(key) for key in
                           ('PGHOSTADDR', 'PGSERVICE', 'PGSERVICEFILE', 'PGOPTIONS', 'PGPASSWORD', 'PGPASSFILE')),
                   'Ambient PostgreSQL routing or credentials are not allowed')


def require_readback_relation(cursor, relation: str, reason: str) -> None:
    cursor.execute("""
        SELECT has_table_privilege(current_user, %s, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER'),
               has_any_column_privilege(current_user, %s, 'INSERT,UPDATE')
    """, (relation, relation))
    table_write, column_write = cursor.fetchone()
    source.require(table_write is False and column_write is False, reason)


def observe_session(connection, user: str) -> dict:
    with connection.cursor() as cursor:
        cursor.execute("""
            SELECT pg_backend_pid(), current_database(), current_setting('server_version_num')::int,
                   current_setting('transaction_read_only'), current_setting('transaction_isolation'),
                   inet_server_addr() IS NULL AND inet_client_addr() IS NULL,
                   current_setting('listen_addresses'), session_user, current_user,
                   rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication
            FROM pg_roles WHERE rolname = current_user
        """)
        pid, database, version, readonly, isolation, unix, listen, login, role, privileged = cursor.fetchone()
        source.require(pid > 0 and database == DATABASE and 170000 <= version < 180000
                       and readonly == 'on' and isolation == 'repeatable read' and unix and listen == '',
                       'Expected local PostgreSQL 17 repeatable-read read-only session')
        role_error = 'Expected the exact non-privileged readback role'
        source.require(login == role == user and privileged is False, role_error)
        require_readback_relation(cursor, ASSET_TABLE, role_error)
    return {'backend_pid': pid, 'database': database, 'server_version_num': version,
            'read_only': True, 'isolation': isolation, 'local_unix_socket': True, 'role': role}


def read_rows(connection, pid: int, query: str, expected_count: int, label: str) -> tuple[list[dict], str]:
    rows = []
    total_bytes = 0
    with connection.cursor(name='btps_readback_rows') as cursor:
        cursor.itersize = 16
        cursor.execute(query)
        for text, in cursor:
            total_bytes += len(text.encode('utf-8'))
            source.require(total_bytes <= source.MAX_BYTES and len(rows) < expected_count,
                           label + ' readback size or denominator exceeded')
            row = source.parse_json(text)
            source.require(row['readback_pid'] == pid, label + ' row has incorrect reader identity')
            rows.append(row)
    source.require(len(rows) == expected_count, 'Incomplete ' + label + ' readback')
    canonical = json.dumps([{k: v for k, v in row.items() if k != 'readback_pid'} for row in rows],
                           ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return rows, source.digest(canonical.encode('utf-8'))


def read_assets(connection, pid: int) -> tuple[list[dict], str]:
    rows, digest = read_rows(connection, pid, ASSET_ROWS, VERSIONS, 'asset-version')
    source.require(all(isinstance(row['payload'], dict) for row in rows), 'Invalid asset payload')
    return rows, digest


@contextmanager
def open_readers(directory: Path, port: int, user: str):
    validate_socket(directory, port)
    parameters = {'host': str(directory), 'hostaddr': '', 'port': port, 'dbname': DATABASE, 'user': user,
                  'requirepeer': pwd.getpwuid(os.geteuid()).pw_name, 'passfile': '/dev/null',
                  'connect_timeout': 3, 'application_name': 'btps_readback',
                  'options': '-c statement_timeout=10000 -c lock_timeout=3000 -c idle_in_transaction_session_timeout=30000'}
    with closing(psycopg2.connect(**parameters)) as first, closing(psycopg2.connect(**parameters)) as second:
        for connection in (first, second):
            connection.set_session(readonly=True, isolation_level='REPEATABLE READ')
        reader_one = observe_session(first, user)
        with first.cursor() as cursor:
            cursor.execute('SELECT pg_export_snapshot()')
            snapshot, = cursor.fetchone()
        with second.cursor() as cursor:
            cursor.execute('SET TRANSACTION SNAPSHOT %s', (snapshot,))
        reader_two = observe_session(second, user)
        source.require(reader_one['backend_pid'] != reader_two['backend_pid'],
                       'Two distinct PostgreSQL backends are required')
        yield (first, second), [reader_one, reader_two]


def audit(directory: Path, port: int, user: str, archive: Path, recovered: Path, reference_manifest: Path) -> dict:
    with open_readers(directory, port, user) as (readers, observations):
        rows, first_digest = read_assets(readers[0], observations[0]['backend_pid'])
        _, second_digest = read_assets(readers[1], observations[1]['backend_pid'])
        source.require(first_digest == second_digest, 'Asset readback diverges between sessions')
    with tempfile.TemporaryDirectory(prefix='btps-pg-readback-') as scratch:
        export = Path(scratch) / 'asset-versions.json'
        export.write_text(json.dumps({'rows': rows, 'totalRowCount': VERSIONS, 'truncated': False},
                                     ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')
        checks = source.audit(archive, recovered, reference_manifest, export)
    source.require(checks['database_payload_provenance_matched'] == VERSIONS, 'Incomplete source provenance')
    return {'status': 'LOCAL_PG17_ASSET_READBACK_PASS', 'observations': observations,
            'shared_repeatable_read_snapshot': True, 'reader_row_counts': [len(rows), len(rows)],
            'asset_set_sha256': first_digest, 'versions_verified': checks['database_payloads_recomputed'],
            'logical_assets': checks['logical_assets'], 'source_provenance_matches': VERSIONS,
            'full_r1_02_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED'}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=5432)
    parser.add_argument('--user', required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--recovered', type=Path, required=True)
    parser.add_argument('--reference-manifest', type=Path, required=True)
    args = parser.parse_args()
    try:
        report = audit(args.socket_dir, args.port, args.user, args.archive, args.recovered, args.reference_manifest)
    except (OSError, ValueError, psycopg2.Error) as error:
        print(json.dumps({'status': 'BLOCK', 'error_type': type(error).__name__,
                          'reason': str(error) if isinstance(error, source.SourceAuditError) else 'PG_READBACK_FAILED',
                          'full_r1_02_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK'}))
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
