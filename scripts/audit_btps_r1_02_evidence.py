"""Reconcile byte-bound local R1-02 readback evidence in a separate directory."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re

import audit_btps_execution_receipt as custody


STATUS = 'LOCAL_PG17_R1_02_INTEGRATED_READBACK_PASS'
HEALTHY = 'integrated-healthy.log'
HELD = 'integrated-overlap.log'
HELD_STDERR = 'integrated-overlap.stderr.log'
FRESH = 'integrated-fresh-snapshot-rejects-drift.log'
GATE_BOUNDARY = {'release_gate': 'BLOCK', 'full_r1_02_acceptance': 'NOT_RUN'}
ROW_SETS = {'asset_draft', 'governance', 'scripture_corpus', 'scripture_fingerprint', 'asset_scripture_binding'}
ACL_CHECKPOINT = 'LOCAL_PG_READBACK_COLUMN_GRANT_GUARD_IMPLEMENTED'
ACL_CASES = {
    'asset_draft': ('UPDATE', 'payload', 'Expected the exact non-privileged readback role'),
    'sunday_school_ai_formation_content': ('UPDATE', 'review_status', 'Expected a read-only role for public.sunday_school_ai_formation_content'),
    'sunday_school_ai_formation_content_reviews': ('INSERT', 'decision', 'Expected a read-only role for public.sunday_school_ai_formation_content_reviews'),
    'scripture_corpus': ('INSERT', 'translation', 'Expected a read-only role for scripture_corpus'),
    'scripture_fingerprint': ('UPDATE', 'text_sha256', 'Expected a read-only role for scripture_fingerprint'),
    'asset_scripture_binding': ('INSERT', 'text_sha256', 'Expected a read-only role for asset_scripture_binding'),
}


def require(condition, reason):
    if not condition:
        raise custody.ReceiptError(reason)


def references(rows: list) -> dict:
    require(isinstance(rows, list) and len(rows) <= custody.MAX_ARTIFACT_REFERENCES, 'INVALID_ARTIFACT_CATALOG')
    result = {}
    for row in rows:
        path = row['path']
        require(isinstance(path, str) and Path(path).is_absolute() and path not in result
                and custody._sha(row['sha256'], 64) and type(row['byte_count']) is int
                and 0 <= row['byte_count'] <= custody.MAX_ARTIFACT_BYTES, 'INVALID_ARTIFACT_REFERENCE')
        result[path] = row
    return result


def read_bound(root_fd: int, filename: str, reference: dict, observed: dict) -> bytes:
    fd = custody._open_artifact(root_fd, filename)
    try:
        raw, identity = custody._read_regular(fd, custody.MAX_ARTIFACT_BYTES)
    finally:
        os.close(fd)
    require(len(raw) == reference['byte_count'] and hashlib.sha256(raw).hexdigest() == reference['sha256'],
            'ARTIFACT_BYTES_DO_NOT_MATCH_PIN')
    observed[filename] = identity
    return raw


def boundary(value: dict) -> bool:
    return all(value.get(key) == expected for key, expected in GATE_BOUNDARY.items())


def exact_counts(value: dict, expected: dict) -> None:
    require(all(type(value.get(key)) is int and value[key] == count for key, count in expected.items()),
            'READBACK_DENOMINATOR_MISMATCH')


def recheck_bound_files(root_fd, native_directory, observed, checkpoint, checkpoint_identity):
    for name, identity in observed.items():
        fd = custody._open_artifact(root_fd, name)
        try:
            require(custody._identity(os.fstat(fd)) == identity, 'EVIDENCE_CHANGED_AFTER_READ')
        finally:
            os.close(fd)
    require(custody._recheck_evidence_root(native_directory, root_fd) is None
            and custody._recheck_receipt_input(checkpoint, checkpoint_identity) is None, 'EVIDENCE_CHANGED_AFTER_READ')


def snapshot(value: dict) -> list[int]:
    require(value['status'] == STATUS and boundary(value) and value['certification'] == 'NOT_CERTIFIED'
            and value['shared_repeatable_read_snapshot'] is True, 'INVALID_LOCAL_READBACK_STATUS')
    exact_counts(value, {'asset_versions_verified': 857, 'asset_source_provenance_verified': 857, 'logical_assets': 827})
    exact_counts(value['governance'], {'governance_rows_verified': 827, 'legacy_case_version_pairs': 30,
                 'required_review_slots': 4135, 'published_rows': 0, 'human_reviews': 0})
    exact_counts(value['governance']['governance_batches'], {'09': 527, '10': 300})
    require(set(value['governance']['governance_batches']) == {'09', '10'}, 'READBACK_DENOMINATOR_MISMATCH')
    exact_counts(value['scripture'], {'asset_versions_bound': 857, 'bindings_verified': 3580, 'corpora_verified': 2,
                 'fingerprints_verified': 550, 'text_hashes_recomputed': 550})
    digests = value['observed_row_sets_sha256']
    require(set(digests) == ROW_SETS and all(custody._sha(digest, 64) for digest in digests.values()),
            'INVALID_READBACK_ROW_SET_PINS')
    readers = value['observations']
    require(isinstance(readers, list) and len(readers) == 2, 'INVALID_READER_COUNT')
    pids = [reader['backend_pid'] for reader in readers]
    require(all(type(pid) is int and pid > 0 for pid in pids) and len(set(pids)) == 2
            and isinstance(readers[0]['role'], str) and bool(readers[0]['role'].strip())
            and readers[0]['role'] == readers[1]['role']
            and all(reader['database'] == 'btps_kae_nic02_test' and reader['read_only'] is True
                    and reader['local_unix_socket'] is True and reader['isolation'] == 'repeatable read'
                    and type(reader['server_version_num']) is int and 170000 <= reader['server_version_num'] < 180000
                    for reader in readers), 'INVALID_READER_OBSERVATION')
    return pids


def reconcile(checkpoint: Path, native_directory: Path, expected_sha256: str, candidate_commit: str) -> dict:
    require(custody._sha(expected_sha256, 64) and custody._sha(candidate_commit, 40), 'EXACT_CHECKPOINT_AND_COMMIT_REQUIRED')
    checkpoint, native_directory = checkpoint.absolute(), native_directory.absolute()
    raw, checkpoint_identity = custody._read_receipt_bytes(checkpoint)
    require(hashlib.sha256(raw).hexdigest() == expected_sha256, 'CHECKPOINT_SHA256_MISMATCH')
    report = custody._parse_receipt(raw)
    require(report['status'] == STATUS and report['candidate_commit'] == candidate_commit
            and boundary(report) and report['certification'] == 'NOT_CERTIFIED'
            and report['historical_database'] == 'NOT_RUN' and report['full_r1_09'] == 'NOT_RUN',
            'INVALID_CHECKPOINT_SCOPE')
    catalog = references(report['evidence'])
    held_paths = [path for path in catalog if Path(path).name == HELD]
    require(len(held_paths) == 1, 'MISSING_OR_AMBIGUOUS_HELD_SNAPSHOT')
    origin = Path(held_paths[0]).parent

    root_fd = custody._open_absolute_input(native_directory, directory=True)
    observed = {}
    try:
        native = custody._parse_receipt(read_bound(root_fd, 'receipt.json', catalog[str(origin / 'receipt.json')], observed))
        manifest = references(native['artifacts'])
        captured = {}
        for name in ('worker-result.json', HEALTHY, HELD, HELD_STDERR, FRESH):
            path = str(origin / name)
            reference = manifest[path]
            if name in ('worker-result.json', HELD, FRESH):
                require(reference == catalog[path], 'CROSS_RECEIPT_ARTIFACT_MISMATCH')
            captured[name] = read_bound(root_fd, name, reference, observed)
        worker = custody._parse_receipt(captured['worker-result.json'])
        healthy, held, fresh = (custody._parse_receipt(captured[name]) for name in (HEALTHY, HELD, FRESH))
        phase = native['phase']
        exact_counts(native, {'tests_ran': 14})
        exact_counts(phase, {'exitCode': 0})
        exact_counts(worker, {'postmaster_exit_code': 0})
        require(native['status'] == 'LOCAL_PG_ASSET_READBACK_PASS'
                and worker['status'] == 'LOCAL_PG_ASSET_READBACK_ACCEPTANCE_PASS'
                and native['full_r1_02_acceptance'] == worker['full_r1_02_acceptance'] == 'NOT_RUN'
                and native['full_r1_09'] == 'NOT_RUN'
                and type(phase['pid']) is int and phase['pid'] > 0
                and phase['cleanup'] == 'CONFIRMED_ABSENT' and phase['cleanupErrors'] == []
                and phase['timedOut'] is False and phase['logBudgetExceeded'] is False
                and native['owned_temporary_removed'] is True
                and worker['checkpoint_before_shutdown'] == 'PASS'
                and worker['external_database_connection'] == 'NOT_RUN', 'NATIVE_EXECUTION_INCOMPLETE')
        require(healthy == worker['integrated_readback'] == report['readback'], 'HEALTHY_READBACK_DOES_NOT_RECONCILE')
        healthy_pids = snapshot(healthy)
        held_pids = snapshot(held)
        require({k: v for k, v in healthy.items() if k != 'observations'}
                == {k: v for k, v in held.items() if k != 'observations'}, 'HELD_SNAPSHOT_DIVERGED')
        overlap = worker['concurrent_commit']
        exact_counts(overlap, {'reader_exit_code': 0})
        require(overlap == report['concurrent_commit'] and overlap['reader_pids'] == held_pids
                and type(overlap['wait_pid']) is int and overlap['wait_pid'] in held_pids
                and overlap['wait_event'] == 'relation'
                and type(overlap['child_pid']) is int and overlap['child_pid'] > 0
                and isinstance(overlap['writer_xid'], str) and overlap['writer_xid'].isascii()
                and overlap['writer_xid'].isdecimal() and overlap['writer_xid'].lstrip('0')
                and overlap['held_snapshot_log_sha256'] == manifest[str(origin / HELD)]['sha256']
                and overlap['held_snapshot_stderr_sha256'] == manifest[str(origin / HELD_STDERR)]['sha256'],
                'CONCURRENT_COMMIT_WITNESS_MISMATCH')
        require(boundary(fresh) and fresh['status'] == 'BLOCK'
                and fresh['reason'] == 'Binding fingerprint join mismatch', 'FRESH_SNAPSHOT_DID_NOT_BLOCK_DRIFT')
        for case, filename, exit_code in (('integrated-healthy', HEALTHY, 0), ('integrated-fresh-snapshot-rejects-drift', FRESH, 2)):
            matches = [row for row in worker['observations'] if row['case'] == case]
            require(len(matches) == 1
                    and matches[0]['log'] == str(origin / filename)
                    and matches[0]['log_sha256'] == manifest[str(origin / filename)]['sha256'],
                    'WORKER_OBSERVATION_MISMATCH')
            exact_counts(matches[0], {'exit_code': exit_code, 'expected_exit': exit_code})
        recheck_bound_files(root_fd, native_directory, observed, checkpoint, checkpoint_identity)
    finally:
        os.close(root_fd)
    return {'status': 'LOCAL_R1_02_EVIDENCE_RECONCILED', 'candidate_commit': candidate_commit,
            'checkpoint_sha256': expected_sha256, 'native_files_verified': len(observed),
            'healthy_reader_pids': healthy_pids, 'held_reader_pids': held_pids,
            'fresh_snapshot_rejection_verified': True, 'assurance': 'PINNED_ARTIFACT_CONSISTENCY_ONLY',
            'independent_acceptance': 'NOT_RUN', 'certification': 'NOT_CERTIFIED', **GATE_BOUNDARY}


def reconcile_column_acl(checkpoint: Path, native_directory: Path, expected_sha256: str, candidate_commit: str) -> dict:
    require(custody._sha(expected_sha256, 64) and custody._sha(candidate_commit, 40), 'EXACT_CHECKPOINT_AND_COMMIT_REQUIRED')
    checkpoint, native_directory = checkpoint.absolute(), native_directory.absolute()
    raw, identity = custody._read_receipt_bytes(checkpoint)
    require(hashlib.sha256(raw).hexdigest() == expected_sha256, 'CHECKPOINT_SHA256_MISMATCH')
    report = custody._parse_receipt(raw)
    require(report['status'] == ACL_CHECKPOINT and report['commit'] == candidate_commit
            and boundary(report) and report['certification'] == 'NOT_CERTIFIED'
            and report['fully_qualified_historical_database'] == report['full_r1_09'] == 'NOT_RUN', 'INVALID_CHECKPOINT_SCOPE')
    exact_counts(report['verification'], {'native_original_and_new_cases': 21, 'native_column_only_green_rejections': 6})
    catalog = references(report['evidence'])
    origins = [Path(path) for path in catalog if Path(path).name == 'receipt.json'
               and re.fullmatch(r'native-green-[0-9a-f]{8}', Path(path).parent.name)]
    require(len(origins) == 1, 'MISSING_OR_AMBIGUOUS_COLUMN_ACL_RECEIPT')
    origin = origins[0].parent
    root_fd = custody._open_absolute_input(native_directory, directory=True)
    observed = {}
    try:
        native = custody._parse_receipt(read_bound(root_fd, 'receipt.json', catalog[str(origins[0])], observed))
        manifest = references(native['artifacts'])

        def artifact(name):
            return read_bound(root_fd, name, manifest[str(origin / name)], observed)

        phase = native['phase']
        require(native['status'] == 'LOCAL_PG_READBACK_COLUMN_GRANT_GUARD_PASS' and native['mode'] == 'green'
                and native['full_r1_02_acceptance'] == native['full_r1_09'] == 'NOT_RUN'
                and native['owned_temporary_removed'] is True and phase['cleanup'] == 'CONFIRMED_ABSENT'
                and phase['cleanupErrors'] == [] and phase['timedOut'] is False and phase['logBudgetExceeded'] is False
                and type(phase['pid']) is int and phase['pid'] > 0, 'NATIVE_EXECUTION_INCOMPLETE')
        exact_counts(native, {'tests_ran': 21})
        exact_counts(phase, {'exitCode': 0})

        worker = custody._parse_receipt(artifact('worker-result.json'))
        exact_counts(worker, {'postmaster_exit_code': 0})
        require(worker['status'] == 'LOCAL_PG_ASSET_READBACK_ACCEPTANCE_PASS'
                and worker['external_database_connection'] == worker['full_r1_02_acceptance'] == 'NOT_RUN'
                and worker['checkpoint_before_shutdown'] == 'PASS'
                and type(worker['postmaster_pid']) is int and worker['postmaster_pid'] > 0, 'NATIVE_EXECUTION_INCOMPLETE')
        expected = {'column-' + name: details for name, details in ACL_CASES.items()}
        cases = worker['column_grant_cases']
        case_names = [case['name'] for case in cases]
        require(len(case_names) == len(expected) and set(case_names) == set(expected), 'INVALID_COLUMN_ACL_CASE_SET')
        for case in cases:
            privilege, column, _ = expected[case['name']]
            require(case == {'name': case['name'], 'permission': privilege, 'column': column,
                             'table_acl': False, 'column_acl': True, 'revoked': True, 'status': 'BLOCK'}
                    and case['table_acl'] is False and case['column_acl'] is True and case['revoked'] is True,
                    'INVALID_COLUMN_ACL_WITNESS')

        def observation(name, exit_code):
            matches = [row for row in worker['observations'] if row['case'] == name]
            require(len(matches) == 1, 'WORKER_OBSERVATION_MISMATCH')
            row = matches[0]
            exact_counts(row, {'exit_code': exit_code, 'expected_exit': exit_code})
            require(type(row['child_pid']) is int and row['child_pid'] > 0, 'WORKER_OBSERVATION_MISMATCH')
            for suffix, field in (('.log', 'log'), ('.stderr.log', 'stderr')):
                filename = name + suffix
                path = str(origin / filename)
                require(row[field] == path and row[field + '_sha256'] == manifest[path]['sha256'],
                        'WORKER_OBSERVATION_MISMATCH')
            stdout = custody._parse_receipt(artifact(name + '.log'))
            artifact(name + '.stderr.log')
            return stdout

        for name, (_, _, reason) in expected.items():
            verdict = observation(name, 2)
            require(boundary(verdict) and verdict['status'] == 'BLOCK' and verdict['reason'] == reason
                    and verdict['error_type'] == 'SourceAuditError', 'COLUMN_ACL_DID_NOT_BLOCK')
        control = observation('integrated-healthy', 0)
        restored = observation('least-privilege-restored', 0)
        snapshot(control)
        snapshot(restored)
        require(control == worker['integrated_readback'] and control['observed_row_sets_sha256']
                == restored['observed_row_sets_sha256'] == worker['post_revoke_row_sets'], 'ACL_REVOCATION_READBACK_MISMATCH')
        recheck_bound_files(root_fd, native_directory, observed, checkpoint, identity)
    finally:
        os.close(root_fd)
    return {'status': 'LOCAL_R1_02_COLUMN_ACL_EVIDENCE_RECONCILED', 'candidate_commit': candidate_commit,
            'checkpoint_sha256': expected_sha256, 'native_files_verified': len(observed),
            'column_grant_rejections_verified': len(expected), 'post_revoke_row_sets_verified': True,
            'assurance': 'PINNED_ARTIFACT_CONSISTENCY_ONLY', 'independent_acceptance': 'NOT_RUN',
            'certification': 'NOT_CERTIFIED', **GATE_BOUNDARY}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkpoint', type=Path, required=True)
    native = parser.add_mutually_exclusive_group(required=True)
    native.add_argument('--native-directory', type=Path)
    native.add_argument('--column-acl-native-directory', type=Path)
    parser.add_argument('--checkpoint-sha256', required=True)
    parser.add_argument('--candidate-commit', required=True)
    args = parser.parse_args()
    try:
        verifier, directory = ((reconcile_column_acl, args.column_acl_native_directory)
                               if args.column_acl_native_directory is not None else (reconcile, args.native_directory))
        result = verifier(args.checkpoint, directory, args.checkpoint_sha256, args.candidate_commit)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(json.dumps({'status': 'BLOCK', 'reason': str(error) if isinstance(error, custody.ReceiptError)
                          else 'INVALID_LOCAL_EVIDENCE', **GATE_BOUNDARY}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
