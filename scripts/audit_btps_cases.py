"""Read-only correspondence audit for 300 BTPS teaching cases and pending slots.

Teaching scenarios and review work orders are source material, not executable
acceptance tests, assigned reviewers, approvals, or learner-release authority.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import io
import json
from pathlib import Path
import sys
import zipfile

import audit_btps_sources as core

INDEX_HEADER = ['case_id', 'version', 'domain', 'topic_id', 'topic_name', 'variant',
                'title', 'scenario', 'risk_review', 'review_status', 'publication_allowed']
WORK_HEADER = ['case_id', 'version', 'content_sha256', 'title', 'risk_review',
               'required_role', 'reviewer_id', 'decision', 'evidence_receipt_id']
ROLES = ('theology_reviewer', 'pastoral_reviewer', 'child_safety_reviewer',
         'rights_reviewer', 'content_reviewer')
require = core.require


def parse_csv(raw, header, expected_rows):
    require(isinstance(raw, bytes) and len(raw) <= core.MAX_BYTES, 'Unsafe CSV byte size/type')
    reader = csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
    try:
        actual_header = next(reader, None)
        require(actual_header == header and len(actual_header) == len(set(actual_header)),
                'Unexpected/duplicate CSV headers')
        rows = []
        for cells in reader:
            require(len(cells) == len(header), 'Unexpected CSV cell count')
            require(len(rows) < expected_rows, 'Extra CSV rows')
            rows.append(dict(zip(header, cells)))
    except csv.Error as error:
        raise core.SourceAuditError('Malformed CSV quoting') from error
    require(len(rows) == expected_rows, 'Missing CSV rows')
    return rows


def load_case_sources(archive, recovered):
    # Keep SOURCE01's original behavior and full 857-payload qualification intact.
    base = core.audit(archive, recovered)
    manifest, supplied = core.load_source(archive)
    payloads = dict(supplied)
    # Validate the exact recovery bytes consumed here, avoiding validation/read-use
    # splits if the caller changes an export between the two independent reads.
    for row in core.export_rows(recovered, 207):
        require(isinstance(row, dict), 'Invalid recovery row')
        key = core.identity(row.get('asset_kind'), row.get('asset_id'), row.get('version'))
        require(key in manifest and key not in payloads, 'Unknown/duplicate recovery identity')
        require(row.get('content_sha256') == manifest[key], 'Recovery digest mismatch')
        require(core.valid_digest(row.get('source_package_sha256')), 'Missing recovery source digest')
        core.check_payload(key, row.get('payload'), manifest[key])
        payloads[key] = row['payload']
    require(set(payloads) == set(manifest), 'Incomplete original payload recovery')
    latest = {}
    for key in manifest:
        if key[0] == 'cases':
            previous = latest.get(key[1])
            if previous is None or key[2] > previous[2]:
                latest[key[1]] = key
    cases = {case_id: payloads[key] for case_id, key in latest.items()}
    topics = {}
    for key, payload in payloads.items():
        if key[0] == 'topics':
            require(key[1] not in topics, 'Ambiguous topic versions')
            topics[key[1]] = payload
    raw = core.read_bytes(archive)
    require(len(raw) == 557522 and core.digest(raw) == core.ARCHIVE_SHA256, 'Pinned archive mismatch')
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        index_raw = package.read(core.ASSETS + 'CASE_INDEX.csv')
        work_raw = package.read(core.ASSETS + 'case-review-work-orders.csv')
    return {'core_result': base, 'cases': cases, 'topics': topics,
            'index': parse_csv(index_raw, INDEX_HEADER, 300),
            'work_orders': parse_csv(work_raw, WORK_HEADER, 1500),
            'source_csv_sha256': {'CASE_INDEX.csv': core.digest(index_raw),
                                  'case-review-work-orders.csv': core.digest(work_raw)}}


def checked_rows(rows, header, count):
    require(isinstance(rows, list) and len(rows) == count, 'Row denominator mismatch')
    for row in rows:
        require(isinstance(row, dict) and set(row) == set(header) and
                all(isinstance(value, str) for value in row.values()), 'Invalid row schema/scalar')
    return rows


def validate_contracts(cases, topics, index, work_orders):
    expected_ids = {f'CASE-{number:03d}' for number in range(1, 301)}
    require(isinstance(cases, dict) and set(cases) == expected_ids, 'Case identity denominator mismatch')
    require(isinstance(topics, dict) and len(topics) == 100, 'Topic denominator mismatch')
    owned_cases = set()
    for topic_id, topic in topics.items():
        require(isinstance(topic, dict) and topic.get('id') == topic_id, 'Topic identity mismatch')
        require(isinstance(topic.get('name'), str) and bool(topic['name'].strip()) and
                isinstance(topic.get('domain'), str) and bool(topic['domain'].strip()), 'Invalid topic name/domain')
        require(topic.get('review_status') == 'DRAFT' and
                ('publication_allowed' not in topic or topic['publication_allowed'] is False),
                'Topic is not an unapproved source draft')
        ids = topic.get('case_ids')
        require(isinstance(ids, list) and len(ids) == 3 and all(isinstance(value, str) for value in ids),
                'Invalid topic case list')
        require(len(set(ids)) == len(ids), 'Duplicate topic case identity')
        variants = set()
        for case_id in ids:
            require(case_id in cases and case_id not in owned_cases, 'Unknown/ambiguous topic case ownership')
            owned_cases.add(case_id)
            case = cases[case_id]
            require(isinstance(case, dict) and case.get('id') == case_id and case.get('topic_id') == topic_id,
                    'Reverse topic/case identity mismatch')
            require(case.get('domain') == topic['domain'], 'Topic/case domain mismatch')
            variant = case.get('scenario_variant')
            require(isinstance(variant, str) and variant in {'A', 'B', 'C'}, 'Invalid scenario variant')
            variants.add(variant)
        require(variants == {'A', 'B', 'C'}, 'Topic variant coverage mismatch')
    require(owned_cases == expected_ids, 'Missing reverse topic coverage')
    for case_id, case in cases.items():
        expected_version = 2 if int(case_id[5:]) <= 30 else 1
        require(type(case.get('version')) is int and case['version'] == expected_version,
                'Nonlatest case version')
        require(case.get('source_type') == 'SYNTHETIC_TEACHING' and case.get('review_status') == 'DRAFT' and
                case.get('publication_allowed') is False, 'Case is not unpublished teaching source material')
        facts = case.get('facts')
        require(isinstance(facts, list) and bool(facts) and isinstance(facts[0], str) and bool(facts[0].strip()),
                'Missing scenario first fact')
        require(all(isinstance(case.get(field), str) and bool(case[field].strip())
                    for field in ('title', 'domain', 'risk_review')), 'Invalid case projection field')
        require(core.valid_digest(case.get('content_sha256')), 'Invalid case digest')
    seen_index = set()
    for row in checked_rows(index, INDEX_HEADER, 300):
        case_id = row['case_id']
        require(case_id in cases and case_id not in seen_index, 'Unknown/duplicate case index identity')
        seen_index.add(case_id)
        case = cases[case_id]
        topic = topics[case['topic_id']]
        expected = {'case_id': case_id, 'version': str(case['version']), 'domain': case['domain'],
                    'topic_id': case['topic_id'], 'topic_name': topic['name'], 'variant': case['scenario_variant'],
                    'title': case['title'], 'scenario': case['facts'][0], 'risk_review': case['risk_review'],
                    'review_status': 'DRAFT', 'publication_allowed': 'False'}
        require(row == expected, 'Case index projection mismatch')
    require(seen_index == expected_ids, 'Missing case index identities')
    seen_slots = set()
    for row in checked_rows(work_orders, WORK_HEADER, 1500):
        case_id, role = row['case_id'], row['required_role']
        require(case_id in cases and role in ROLES, 'Unknown work order case/role')
        case = cases[case_id]
        expected = {'case_id': case_id, 'version': str(case['version']), 'content_sha256': case['content_sha256'],
                    'title': case['title'], 'risk_review': case['risk_review'], 'required_role': role,
                    'reviewer_id': '', 'decision': 'PENDING_UNASSIGNED', 'evidence_receipt_id': ''}
        require(row == expected, 'Work order mismatch or forged assignment/approval')
        key = (case_id, row['version'], row['content_sha256'], role)
        require(key not in seen_slots, 'Duplicate work order identity')
        seen_slots.add(key)
    expected_slots = {(case_id, str(case['version']), case['content_sha256'], role)
                      for case_id, case in cases.items() for role in ROLES}
    require(seen_slots == expected_slots, 'Missing work order identities')
    return {'status': 'METADATA_MATCHED', 'scope': 'TEACHING_CASE_INDEX_AND_UNASSIGNED_WORK_ORDER_CORRESPONDENCE_ONLY',
            'teaching_cases': len(cases), 'topics': len(topics), 'index_rows': len(seen_index),
            'pending_case_review_slots': len(seen_slots),
            'slots_by_role': dict(Counter(key[3] for key in seen_slots)),
            'full_source_review_slots': {'declared_denominator': 4135, 'status': 'NOT_AUDITED'},
            'executable_acceptance_tests': 0, 'human_review': 'NOT_RUN', 'native_execution': 'NOT_RUN',
            'learning_readiness': 'NOT_ESTABLISHED', 'publication_allowed': False,
            'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED'}


def audit(archive, recovered):
    sources = load_case_sources(archive, recovered)
    result = sources['core_result']
    result['case_contracts'] = validate_contracts(sources['cases'], sources['topics'],
                                                sources['index'], sources['work_orders'])
    result['case_contracts']['source_csv_sha256'] = sources['source_csv_sha256']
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
