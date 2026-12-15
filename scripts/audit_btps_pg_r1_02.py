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
from audit_btps_pg_readback import open_readers, read_assets
from audit_btps_pg_scripture import read_scripture, validate_scripture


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
        scripture_groups, scripture_digests = read_scripture(readers, observations)

    with tempfile.TemporaryDirectory(prefix='btps-pg-r1-02-') as scratch:
        export = Path(scratch) / 'asset-versions.json'
        export.write_text(json.dumps({'rows': assets, 'totalRowCount': len(assets), 'truncated': False},
                                     ensure_ascii=False, separators=(',', ':'), allow_nan=False), encoding='utf-8')
        checks, manifest, _ = source.inspect_source(archive, recovered, reference_manifest, export)
        context = bindings.build_context(archive, export, corpus_root)

    source.require(checks['database_payload_provenance_matched'] == len(manifest), 'Incomplete source provenance')
    return {
        'status': 'LOCAL_PG17_R1_02_INTEGRATED_READBACK_PASS',
        'observations': observations, 'shared_repeatable_read_snapshot': True,
        'asset_versions_verified': checks['database_payloads_recomputed'],
        'asset_source_provenance_verified': checks['database_payload_provenance_matched'],
        'logical_assets': checks['logical_assets'],
        'observed_row_sets_sha256': {'asset_draft': asset_digest, 'governance': governance_digest, **scripture_digests},
        'governance': validate_governance(manifest, governance, review_count),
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
    except (OSError, ValueError, psycopg2.Error) as error:
        print(json.dumps({'status': 'BLOCK', 'error_type': type(error).__name__,
                          'reason': str(error) if isinstance(error, source.SourceAuditError) else 'PG_READBACK_FAILED',
                          'full_r1_02_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK'}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
