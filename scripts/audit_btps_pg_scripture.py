"""Replay archived BTPS scripture binding checks in two local PostgreSQL sessions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

import psycopg2

import audit_btps_bindings as scripture
import audit_btps_sources as source
from audit_btps_pg_readback import open_readers, read_assets, read_rows


# These identifiers, order keys and denominators are operator code, never CLI inputs.
TABLES = (
    ('scripture_corpus', scripture.CORPUS_FIELDS, ('translation',), 2),
    ('scripture_fingerprint', scripture.FINGERPRINT_FIELDS, ('translation', 'reference'), 550),
    ('asset_scripture_binding', scripture.BINDING_FIELDS,
     ('asset_kind', 'asset_id', 'version', 'reference', 'translation', 'binding_kind', 'via_topic'), 3580),
)


def read_scripture(readers, observations) -> tuple[list[list[dict]], dict[str, str]]:
    groups = []
    digests = {}
    for table, fields, order, count in TABLES:
        relation = 'btps_kae_ingest.' + table
        # The frozen corpus snapshot serializes its bigint byte count as decimal text.
        columns = ', '.join('byte_count::text AS byte_count' if field == 'byte_count' else field
                            for field in sorted(fields - {'readback_pid'}))
        query = (f'SELECT row_to_json(item)::text FROM ('
                 f'SELECT {columns}, pg_backend_pid() AS readback_pid FROM {relation} '
                 f'ORDER BY {", ".join(order)} LIMIT {count + 1}) AS item')
        captures = []
        for connection, session in zip(readers, observations, strict=True):
            with connection.cursor() as cursor:
                cursor.execute("SELECT has_table_privilege(current_user, %s, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')",
                               (relation,))
                writable, = cursor.fetchone()
                source.require(not writable, 'Expected a read-only role for ' + table)
            captures.append(read_rows(connection, session['backend_pid'], query, count, table))
        rows, first = captures[0]
        source.require(first == captures[1][1], table + ' diverges between PostgreSQL sessions')
        groups.append(rows)
        digests[table] = first
    return groups, digests


def validate_scripture(context, groups, fingerprint_source: Path) -> dict:
    corpora, fingerprints, bindings = groups
    scripture.validate_corpora(context, corpora)
    by_reference, fingerprint_digests = scripture.validate_fingerprints(context, fingerprints)
    binding_digest = scripture.validate_bindings(context, bindings, by_reference)
    return {
        'corpora_verified': len(corpora), 'fingerprints_verified': len(fingerprints),
        'bindings_verified': len(bindings), 'asset_versions_bound': len(context['manifest']),
        'binding_set_sha256': binding_digest, 'fingerprint_set_sha256': fingerprint_digests,
        **scripture.recompute_text_hashes(context, by_reference, fingerprint_source),
    }


def audit(directory: Path, port: int, user: str, archive: Path, corpus_root: Path, fingerprint_source: Path) -> dict:
    with open_readers(directory, port, user) as (readers, observations):
        assets, asset_digest = read_assets(readers[0], observations[0]['backend_pid'])
        _, second_digest = read_assets(readers[1], observations[1]['backend_pid'])
        source.require(asset_digest == second_digest, 'Asset readback diverges between sessions')
        groups, observed_digests = read_scripture(readers, observations)

    with tempfile.TemporaryDirectory(prefix='btps-pg-scripture-') as scratch:
        payloads = Path(scratch) / 'asset-versions.json'
        payloads.write_text(json.dumps({'rows': assets, 'totalRowCount': len(assets), 'truncated': False},
                                       ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')
        context = scripture.build_context(archive, payloads, corpus_root)
    return {'status': 'LOCAL_PG17_SCRIPTURE_READBACK_PASS', 'observations': observations,
            'shared_repeatable_read_snapshot': True, 'asset_set_sha256': asset_digest,
            'observed_row_sets_sha256': observed_digests,
            **validate_scripture(context, groups, fingerprint_source),
            'full_r1_02_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED'}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=5432)
    parser.add_argument('--user', required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--corpus-root', type=Path, required=True)
    parser.add_argument('--fingerprint-source-archive', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = audit(args.socket_dir, args.port, args.user, args.archive, args.corpus_root,
                       args.fingerprint_source_archive)
    except (OSError, ValueError, psycopg2.Error) as error:
        print(json.dumps({'status': 'BLOCK', 'error_type': type(error).__name__,
                          'reason': str(error) if isinstance(error, source.SourceAuditError) else 'PG_READBACK_FAILED',
                          'full_r1_02_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK'}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
