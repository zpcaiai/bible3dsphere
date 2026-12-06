"""Read-only metadata audit of BTPS pending review and unwritten blind templates.

A work order is not an assignment, approval, independent evaluation, executable
acceptance test, or permission to publish teaching material.
"""
from __future__ import annotations

import argparse
from collections import Counter
import io
import json
from pathlib import Path
import sys
import zipfile

import audit_btps_sources as core
import audit_btps_cases as cases_audit
from audit_btps_cases import parse_csv

ASSET_HEADER = ['asset_kind', 'asset_id', 'version', 'content_sha256', 'required_role',
                'reviewer_id', 'decision', 'evidence_receipt_id', 'source']
HOLDOUT_HEADER = ['holdout_id', 'topic_id', 'focus', 'independent_author', 'reviewer',
                  'scenario', 'sealed_oracle_sha256', 'status', 'result']
FOCUS = {'1': 'NOVEL_TRANSFER', '2': 'ADVERSARIAL_BOUNDARY'}
ROLES = cases_audit.ROLES
require = core.require


def latest_manifest(manifest):
    require(isinstance(manifest, dict) and len(manifest) == 857, 'Full manifest denominator mismatch')
    latest = {}
    for key, digest in manifest.items():
        require(isinstance(key, tuple) and len(key) == 3, 'Invalid manifest identity shape')
        kind, asset_id, version = key
        require(isinstance(kind, str) and kind in core.KINDS and isinstance(asset_id, str) and bool(asset_id),
                'Invalid manifest kind/id')
        require(type(version) is int and version > 0 and core.valid_digest(digest), 'Invalid manifest version/hash')
        logical = kind, asset_id
        if logical not in latest or version > latest[logical][2]:
            latest[logical] = key
    require(Counter(key[0] for key in manifest) == Counter(core.KINDS), 'Manifest kind denominator mismatch')
    require(len(latest) == 827, 'Latest logical asset denominator mismatch')
    return latest


def load_work_order_sources(archive, recovered):
    # SOURCE04 independently validates the complete payload recovery and exact
    # teaching index/slot projection; its implementation and oracles stay intact.
    source = cases_audit.load_case_sources(archive, recovered)
    case_result = cases_audit.validate_contracts(source['cases'], source['topics'],
                                                source['index'], source['work_orders'])
    case_result['source_csv_sha256'] = source['source_csv_sha256']
    result = source['core_result']
    result['case_contracts'] = case_result
    manifest, _supplied = core.load_source(archive)
    raw = core.read_bytes(archive)
    require(len(raw) == 557522 and core.digest(raw) == core.ARCHIVE_SHA256, 'Pinned archive mismatch')
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        asset_raw = package.read(core.PREFIX + '.agents/skills/btps-r1-orchestrator/templates/asset-review-work-orders.csv')
        holdout_raw = package.read(core.ASSETS + 'holdout-work-orders.csv')
    return {'manifest': manifest, 'topics': source['topics'], 'case_orders': source['work_orders'],
            'asset_orders': parse_csv(asset_raw, ASSET_HEADER, 4135),
            'holdout_orders': parse_csv(holdout_raw, HOLDOUT_HEADER, 200),
            'source_result': result,
            'source_csv_sha256': {'asset-review-work-orders.csv': core.digest(asset_raw),
                                  'holdout-work-orders.csv': core.digest(holdout_raw)}}


def validate_work_orders(manifest, topics, case_orders, asset_orders, holdout_orders):
    latest = latest_manifest(manifest)
    topic_ids = {asset_id for kind, asset_id in latest if kind == 'topics'}
    require(isinstance(topics, dict) and set(topics) == topic_ids and len(topics) == 100,
            'Recovered topic identity mismatch')
    require(all(isinstance(topic, dict) and topic.get('id') == topic_id
                for topic_id, topic in topics.items()), 'Invalid recovered topic identity')
    expected_slots = {(kind, asset_id, str(key[2]), manifest[key], role)
                      for (kind, asset_id), key in latest.items() for role in ROLES}
    seen = set()
    for row in cases_audit.checked_rows(asset_orders, ASSET_HEADER, 4135):
        logical = row['asset_kind'], row['asset_id']
        require(logical in latest, 'Unknown review work order asset')
        key = latest[logical]
        role = row['required_role']
        require(role in ROLES, 'Unknown review work order role')
        expected = {'asset_kind': key[0], 'asset_id': key[1], 'version': str(key[2]),
                    'content_sha256': manifest[key], 'required_role': role, 'reviewer_id': '',
                    'decision': 'PENDING_UNASSIGNED', 'evidence_receipt_id': '',
                    'source': 'MANIFEST_DERIVED_TASK_NOT_APPROVAL'}
        require(row == expected, 'Nonlatest or forged review work order metadata')
        identity = (*key[:2], row['version'], row['content_sha256'], role)
        require(identity not in seen, 'Duplicate review work order identity')
        seen.add(identity)
    require(seen == expected_slots, 'Incomplete review work order identities')
    case_slots = set()
    for row in cases_audit.checked_rows(case_orders, cases_audit.WORK_HEADER, 1500):
        require(row['reviewer_id'] == '' and row['decision'] == 'PENDING_UNASSIGNED' and
                row['evidence_receipt_id'] == '', 'Case subset has assignment/approval claims')
        identity = ('cases', row['case_id'], row['version'], row['content_sha256'], row['required_role'])
        require(identity in expected_slots and identity not in case_slots, 'Unknown/duplicate case subset identity')
        case_slots.add(identity)
    asset_case_slots = {identity for identity in seen if identity[0] == 'cases'}
    require(case_slots == asset_case_slots and len(case_slots) == 1500, 'Case subset correspondence mismatch')
    expected_holdouts = {(f'HOLD-{topic_id}-{suffix}', topic_id, focus)
                         for topic_id in topic_ids for suffix, focus in FOCUS.items()}
    holdouts = set()
    for row in cases_audit.checked_rows(holdout_orders, HOLDOUT_HEADER, 200):
        identity = row['holdout_id'], row['topic_id'], row['focus']
        require(identity in expected_holdouts and identity not in holdouts, 'Unknown/duplicate blind template identity')
        require(all(row[field] == '' for field in ('independent_author', 'reviewer', 'scenario', 'sealed_oracle_sha256')),
                'Blind template contains authorship/review/oracle claims')
        require(row['status'] == 'NOT_AUTHORED' and row['result'] == 'NOT_RUN',
                'Blind template contains execution/authorship claims')
        holdouts.add(identity)
    require(holdouts == expected_holdouts, 'Blind template topic/focus bijection mismatch')
    return {'status': 'TEMPLATE_METADATA_MATCHED',
            'scope': 'PENDING_REVIEW_AND_UNWRITTEN_BLIND_TEMPLATE_METADATA_ONLY',
            'source_versions': len(manifest), 'latest_assets': len(latest),
            'latest_assets_by_kind': dict(Counter(kind for kind, _asset_id in latest)),
            'pending_review_slots': len(seen), 'review_slots_by_role': dict(Counter(identity[4] for identity in seen)),
            'case_subset_slots': len(case_slots), 'holdout_templates': len(holdouts),
            'holdouts_by_focus': dict(Counter(identity[2] for identity in holdouts)),
            'human_review': 'NOT_RUN', 'independent_holdout': 'NOT_RUN', 'native_execution': 'NOT_RUN',
            'learning_readiness': 'NOT_ESTABLISHED', 'executable_acceptance_tests': 0,
            'publication_allowed': False, 'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED'}


def audit(archive, recovered):
    source = load_work_order_sources(archive, recovered)
    result = source['source_result']
    result['review_work_order_contracts'] = validate_work_orders(
        source['manifest'], source['topics'], source['case_orders'], source['asset_orders'], source['holdout_orders'])
    result['review_work_order_contracts']['source_csv_sha256'] = source['source_csv_sha256']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--recovered-export', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = audit(args.archive, args.recovered_export)
    except (ValueError, OSError, KeyError, TypeError, zipfile.BadZipFile) as error:
        print(json.dumps({'status': 'REJECTED', 'error': str(error), 'release_gate': 'BLOCK'}), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
