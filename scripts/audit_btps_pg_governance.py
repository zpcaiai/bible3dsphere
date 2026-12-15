"""Audit the archived R1 governance baseline in two local PostgreSQL sessions."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

import psycopg2

import audit_btps_sources as source
from audit_btps_pg_readback import open_readers, read_assets, read_rows
from audit_btps_review_orders import ROLES, latest_manifest


CONTENT_TABLE = 'public.sunday_school_ai_formation_content'
REVIEWS_TABLE = 'public.sunday_school_ai_formation_content_reviews'
NAMESPACE = 'btps-kae.'
GOVERNANCE_ROWS = """
SELECT row_to_json(governance)::text
FROM (
    SELECT id, version, batch_id, content_sha256, review_status, published_at, retired_at,
           required_reviews_json,
           source_provenance_json->0->>'sha256' AS provenance_sha256,
           source_provenance_json->0->'qualification_only' AS qualification_only,
           COALESCE(
               NOT ((source_provenance_json->0) ? 'publication_allowed')
               OR source_provenance_json->0->'publication_allowed' = 'false'::jsonb,
               false
           ) AS publication_flag_safe,
           pg_backend_pid() AS readback_pid
    FROM public.sunday_school_ai_formation_content
    WHERE lower(btrim(id)) LIKE 'btps-kae.%'
    ORDER BY id COLLATE "C", version COLLATE "C"
    LIMIT 828
) AS governance
"""


def validate_governance(manifest: dict, rows: list[dict], review_count: int) -> dict:
    latest = latest_manifest(manifest)
    expected = {(NAMESPACE + kind + '.' + asset_id, str(key[2])): manifest[key]
                for (kind, asset_id), key in latest.items()}
    source.require(len(expected) == len(latest) == len(rows), 'Governance denominator mismatch')
    seen = set()
    batches: Counter[str] = Counter()
    for row in rows:
        key = row['id'], row['version']
        source.require(key in expected and key not in seen, 'Unknown or duplicate exact governance identity/version')
        seen.add(key)
        source.require(row['content_sha256'] == row['provenance_sha256'] == expected[key],
                       'Governance content or source provenance hash mismatch')
        source.require(row['qualification_only'] is True and row['publication_flag_safe'] is True,
                       'Unsafe governance qualification or publication flag')
        source.require(row['review_status'] == 'theology_review'
                       and row['published_at'] is None and row['retired_at'] is None,
                       'Governance row has left the pending qualification baseline')
        roles = row['required_reviews_json']
        source.require(isinstance(roles, list) and len(roles) == len(ROLES)
                       and all(isinstance(role, str) for role in roles) and set(roles) == set(ROLES),
                       'Governance review roles do not match the exact five-role contract')
        batches[row['batch_id']] += 1
    source.require(batches == Counter({'09': 527, '10': 300}), 'Governance batch denominator mismatch')
    source.require(type(review_count) is int and review_count == 0, 'Unexpected BTPS human review on archived baseline')
    cases = {(asset_id, version): digest for (kind, asset_id, version), digest in manifest.items() if kind == 'cases'}
    legacy = [asset_id for asset_id, version in cases if version == 2]
    source.require(len(legacy) == 30 and all((asset_id, 1) in cases
                   and cases[asset_id, 1] != cases[asset_id, 2] for asset_id in legacy),
                   'Legacy case version pairs do not match the archived baseline')
    return {'governance_rows_verified': len(seen), 'legacy_case_version_pairs': len(legacy),
            'governance_batches': dict(batches), 'required_review_slots': len(seen) * len(ROLES),
            'published_rows': 0, 'human_reviews': review_count}


def read_governance(connection, pid: int) -> tuple[list[dict], str, int]:
    with connection.cursor() as cursor:
        for relation in (CONTENT_TABLE, REVIEWS_TABLE):
            cursor.execute("SELECT has_table_privilege(current_user, %s, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')",
                           (relation,))
            writable, = cursor.fetchone()
            source.require(not writable, 'Expected a read-only role for ' + relation)
        cursor.execute("""
            SELECT count(*) FROM public.sunday_school_ai_formation_content_reviews
            WHERE lower(btrim(content_id)) LIKE 'btps-kae.%'
        """)
        review_count, = cursor.fetchone()
    rows, digest = read_rows(connection, pid, GOVERNANCE_ROWS, 827, 'governance')
    return rows, digest, review_count


def audit(directory: Path, port: int, user: str, archive: Path, recovered: Path, reference_manifest: Path) -> dict:
    with open_readers(directory, port, user) as (readers, observations):
        assets, asset_digest = read_assets(readers[0], observations[0]['backend_pid'])
        _, second_asset_digest = read_assets(readers[1], observations[1]['backend_pid'])
        source.require(asset_digest == second_asset_digest, 'Asset readback diverges between sessions')
        first, second = (read_governance(reader, observation['backend_pid'])
                         for reader, observation in zip(readers, observations, strict=True))
        rows, digest, reviews = first
        source.require((digest, reviews) == second[1:], 'Governance readback diverges between sessions')

    with tempfile.TemporaryDirectory(prefix='btps-pg-governance-') as scratch:
        export = Path(scratch) / 'asset-versions.json'
        export.write_text(json.dumps({'rows': assets, 'totalRowCount': len(assets), 'truncated': False},
                                     ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')
        checks, manifest, _ = source.inspect_source(archive, recovered, reference_manifest, export)
    source.require(checks['database_payload_provenance_matched'] == len(manifest), 'Incomplete source provenance')
    return {'status': 'LOCAL_PG17_GOVERNANCE_READBACK_PASS', 'observations': observations,
            'shared_repeatable_read_snapshot': True, 'asset_set_sha256': asset_digest,
            'governance_set_sha256': digest, **validate_governance(manifest, rows, reviews),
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
        result = audit(args.socket_dir, args.port, args.user, args.archive, args.recovered, args.reference_manifest)
    except (OSError, ValueError, psycopg2.Error) as error:
        print(json.dumps({'status': 'BLOCK', 'error_type': type(error).__name__,
                          'reason': str(error) if isinstance(error, source.SourceAuditError) else 'PG_READBACK_FAILED',
                          'full_r1_02_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK'}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
