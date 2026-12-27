"""Observe the complete archived R1-02 readback in one local PostgreSQL snapshot."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

import psycopg2

import audit_btps_bindings as bindings
import audit_btps_sources as source
from audit_btps_pg_governance import read_governance, validate_governance
from audit_btps_pg_readback import open_readers, read_assets, read_rows
from audit_btps_pg_scripture import read_scripture, validate_scripture


GOVERNANCE_COUNT = 827
# Use the same scope and ordering as the metadata projection. Keep its historical
# digest intact and bound each JSON object before transferring it to the client.
BODY_ROWS = """
SELECT row_to_json(item)::text
FROM (
    SELECT id, version,
           CASE WHEN octet_length(content_json::text) <= 131072 THEN content_json END AS content_json,
           pg_backend_pid() AS readback_pid
    FROM public.sunday_school_ai_formation_content
    WHERE lower(btrim(id)) LIKE 'btps-kae.%'
    ORDER BY id COLLATE "C", version COLLATE "C"
    LIMIT 828
) AS item
"""


def validate_governance_bodies(governance: list[dict], bodies: list[dict]) -> int:
    """Bind complete stored objects to manifest-verified governance metadata."""
    source.require(len(governance) == len(bodies) == GOVERNANCE_COUNT, 'Governance body denominator mismatch')
    for row, item in zip(governance, bodies, strict=True):
        source.require((row['id'], row['version']) == (item['id'], item['version']),
                       'Governance body identity/version mismatch')
        body = item['content_json']
        source.require(isinstance(body, dict), 'Invalid governance body object')
        # Unlike draft envelopes, governance objects have no removable self-digest.
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
        source.require(source.digest(canonical.encode('utf-8')) == row['content_sha256'],
                       'Governance body digest mismatch')
    return len(bodies)


def audit(directory: Path, port: int, user: str, archive: Path, recovered: Path,
          reference_manifest: Path, corpus_root: Path, fingerprint_source: Path) -> dict:
    with open_readers(directory, port, user) as (readers, observations):
        first, second = (read_assets(reader, session['backend_pid'])
                         for reader, session in zip(readers, observations, strict=True))
        assets, asset_digest = first
        source.require(asset_digest == second[1], 'Asset readback diverges between sessions')

        first_governance, second_governance = (read_governance(reader, session['backend_pid'])
                                               for reader, session in zip(readers, observations, strict=True))
        governance, governance_digest, review_count = first_governance
        source.require((governance_digest, review_count) == second_governance[1:],
                       'Governance readback diverges between sessions')
        (bodies, body_digest), (_, second_body_digest) = (
            read_rows(reader, session['backend_pid'], BODY_ROWS, GOVERNANCE_COUNT, 'governance body')
            for reader, session in zip(readers, observations, strict=True)
        )
        source.require(body_digest == second_body_digest, 'Governance body readback diverges between sessions')
        scripture_groups, scripture_digests = read_scripture(readers, observations)

    with tempfile.TemporaryDirectory(prefix='btps-pg-r1-02-') as scratch:
        export = Path(scratch) / 'asset-versions.json'
        export.write_text(json.dumps({'rows': assets, 'totalRowCount': len(assets), 'truncated': False},
                                     ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')
        checks, manifest, _ = source.inspect_source(archive, recovered, reference_manifest, export)
        context = bindings.build_context(archive, export, corpus_root)

    source.require(checks['database_payload_provenance_matched'] == len(manifest), 'Incomplete source provenance')
    governance_summary = validate_governance(manifest, governance, review_count)
    verified_bodies = validate_governance_bodies(governance, bodies)
    return {
        'status': 'LOCAL_PG17_R1_02_INTEGRATED_READBACK_PASS',
        'observations': observations, 'shared_repeatable_read_snapshot': True,
        'asset_versions_verified': checks['database_payloads_recomputed'],
        'asset_source_provenance_verified': checks['database_payload_provenance_matched'],
        'logical_assets': checks['logical_assets'],
        'observed_row_sets_sha256': {'asset_draft': asset_digest, 'governance': governance_digest, **scripture_digests},
        'governance': governance_summary,
        'governance_bodies': {'verified': verified_bodies, 'observed_sha256': body_digest},
        'scripture': validate_scripture(context, scripture_groups, fingerprint_source),
        'full_r1_02_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED',
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=5432)
    parser.add_argument('--user', required=True)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--recovered', type=Path, required=True)
    parser.add_argument('--reference-manifest', type=Path, required=True)
    parser.add_argument('--corpus-root', type=Path, required=True)
    parser.add_argument('--fingerprint-source-archive', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = audit(args.socket_dir, args.port, args.user, args.archive, args.recovered,
                       args.reference_manifest, args.corpus_root, args.fingerprint_source_archive)
    except (OSError, ValueError, RecursionError, psycopg2.Error) as error:
        print(json.dumps({'status': 'BLOCK', 'error_type': type(error).__name__,
                          'reason': str(error) if isinstance(error, source.SourceAuditError) else 'PG_READBACK_FAILED',
                          'full_r1_02_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK'}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
