"""Local preparation and source-byte verification of draft materials; no approvals."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import zipfile

import run_btps_qualification_automation as automation
from audit_btps_execution_receipt import _open_absolute_input

ROOT = Path(__file__).resolve().parents[1]
MAX_BUNDLE_BYTES = 16 * 1024 * 1024
core = automation.core


def _json(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                       allow_nan=False) + '\n').encode('utf-8')


def _captured_sources(archive, recovered, parent=None):
    archive_bytes, recovered_bytes = core.read_bytes(archive), core.read_bytes(recovered)
    with tempfile.TemporaryDirectory(prefix='.btps-material-inputs-', dir=parent) as directory:
        source, recovery = Path(directory) / 'source.zip', Path(directory) / 'recovered.json'
        source.write_bytes(archive_bytes)
        recovery.write_bytes(recovered_bytes)
        meta, latest = automation.load_all_latest_payloads(source, recovery)
    return meta, latest, {'archive_input_sha256': core.digest(archive_bytes),
                          'recovered_input_sha256': core.digest(recovered_bytes)}


def _metadata(meta, latest, candidate_commit, pins):
    return {'status': 'PREPARED_UNASSIGNED_REVIEW_MATERIALS',
            'scope': 'LOCAL_DRAFT_MATERIALS_ONLY_NOT_ASSIGNMENT_APPROVAL_OR_PUBLICATION',
            'candidate_commit': candidate_commit, 'candidate_commit_authentication': 'NOT_PERFORMED',
            **pins, 'source_versions_audited': len(meta['sources']['manifest']),
            'superseded_versions_omitted': 30, 'prepared_assets': len(latest),
            'prepared_review_slots': len(meta['sources']['asset_orders']),
            'case_subset_slots': len(meta['sources']['case_orders']),
            'roles': list(automation.review_orders_audit.ROLES),
            'human_approved_slots': 0, 'reviewer_assignments': 0, 'blind_authored_slots': 0,
            'human_review': 'NOT_RUN', 'independent_verification': 'NOT_RUN',
            'database_connection_performed': False, 'provider_calls_performed': False,
            'source_programs_executed': False, 'native_execution': 'NOT_RUN',
            'publication_authority': False, 'source_product_acceptance': 'NOT_RUN',
            'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED'}


def prepare(archive, recovered, output, candidate_commit):
    core.require(isinstance(candidate_commit, str) and
                 re.fullmatch('[0-9a-f]{40}', candidate_commit) is not None, 'EXACT_CANDIDATE_REQUIRED')
    output = Path(output)
    core.require(output.is_absolute() and output == output.resolve() and
                 not output.is_relative_to(ROOT) and not output.exists() and not output.is_symlink() and
                 output.parent.is_dir(), 'FRESH_CANONICAL_OUTPUT_OUTSIDE_CHECKOUT_REQUIRED')
    # Existing validators consume only these captured bytes, never later path contents.
    meta, latest, pins = _captured_sources(archive, recovered, output.parent)
    files, references = {}, {}
    for (kind, asset_id), (version, digest, payload) in sorted(latest.items()):
        core.check_payload((kind, asset_id, version), payload, digest)
        name = 'assets/' + core.digest(_json([kind, asset_id, version])) + '.json'
        raw = _json({'asset_kind': kind, 'asset_id': asset_id, 'version': version,
                     'source_content_sha256': digest, 'payload': payload,
                     'review_material_only': True, 'publication_authority': False})
        files[name] = raw
        references[(kind, asset_id)] = {'asset_path': name, 'asset_file_sha256': core.digest(raw),
                                        'asset_file_byte_count': len(raw)}
    orders = meta['sources']['asset_orders']
    roles = automation.review_orders_audit.ROLES
    for role in roles:
        selected = [dict(order, **references[(order['asset_kind'], order['asset_id'])])
                    for order in sorted(orders, key=lambda r: (r['asset_kind'], r['asset_id'], r['version']))
                    if order['required_role'] == role]
        core.require(len(selected) == 827, 'INCOMPLETE_ROLE_MATERIALS')
        files['roles/' + role + '.json'] = _json({'required_role': role, 'orders': selected,
                                                'reviewer_assignment': 'NOT_PERFORMED',
                                                'human_approved_slots': 0, 'publication_authority': False})
    core.require(len(latest) == 827 and len(orders) == 4135 and len(files) == 832,
                 'MATERIAL_DENOMINATOR_MISMATCH')
    report = _metadata(meta, latest, candidate_commit, pins)
    manifest = dict(report, files=[{'path': name, 'sha256': core.digest(raw), 'byte_count': len(raw)}
                                  for name, raw in sorted(files.items())])
    files['manifest.json'] = _json(manifest)
    core.require(sum(map(len, files.values())) <= MAX_BUNDLE_BYTES, 'MATERIAL_BYTE_LIMIT')
    fd, temporary = tempfile.mkstemp(prefix='.btps-material-bundle-', dir=output.parent)
    try:
        with os.fdopen(fd, 'w+b') as stream:
            with zipfile.ZipFile(stream, 'w') as bundle:
                for name, raw in sorted(files.items()):
                    # Normalized archive metadata, never an execution or review time.
                    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                    info.create_system = 3
                    info.external_attr = 0o100600 << 16
                    bundle.writestr(info, raw, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            stream.flush()
            os.fsync(stream.fileno())
            stream.seek(0)
            data = stream.read(MAX_BUNDLE_BYTES + 1)
            core.require(len(data) <= MAX_BUNDLE_BYTES, 'BUNDLE_BYTE_LIMIT')
        # Exclusive commit preserves even an output created concurrently after validation.
        os.link(temporary, output, follow_symlinks=False)
        return dict(report, bundle_path=str(output), bundle_sha256=hashlib.sha256(data).hexdigest(),
                    bundle_byte_count=len(data), artifact_members=len(files))
    finally:
        Path(temporary).unlink()


def _bundle_bytes(path):
    path = Path(path).absolute()
    core.require(path == path.resolve(), 'BUNDLE_CANONICAL_PATH_REQUIRED')
    fd = _open_absolute_input(path)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        core.require(stat.S_ISREG(before.st_mode), 'BUNDLE_REGULAR_FILE_REQUIRED')
        core.require(before.st_size <= MAX_BUNDLE_BYTES, 'BUNDLE_BYTE_LIMIT')
        raw = stream.read(MAX_BUNDLE_BYTES + 1)
        after = os.fstat(stream.fileno())
    identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    core.require(len(raw) == before.st_size and identity(before) == identity(after), 'BUNDLE_CHANGED_WHILE_READING')
    return raw


def _members(raw, expected):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        infos = z.infolist()
        core.require(len(infos) == len(expected) and {i.filename for i in infos} == expected,
                     'BUNDLE_MEMBER_IDENTITIES_MISMATCH')
        core.require(sum(i.file_size for i in infos) <= MAX_BUNDLE_BYTES, 'BUNDLE_EXPANDED_BYTE_LIMIT')
        files = {}
        for info in infos:
            core.require(info.filename not in files and not info.is_dir() and info.create_system == 3 and
                         stat.S_ISREG(info.external_attr >> 16) and not info.flag_bits & 1 and
                         info.compress_type == zipfile.ZIP_DEFLATED and 0 < info.file_size <= core.MAX_BYTES,
                         'UNSAFE_BUNDLE_MEMBER')
            with z.open(info) as stream:
                value = stream.read(core.MAX_BYTES + 1)
            core.require(len(value) == info.file_size, 'BUNDLE_MEMBER_SIZE_MISMATCH')
            files[info.filename] = value
    return files


def _exact(value, expected, label):
    core.require(_json(value) == _json(expected), label)


def verify(archive, recovered, bundle, candidate_commit):
    core.require(isinstance(candidate_commit, str) and
                 re.fullmatch('[0-9a-f]{40}', candidate_commit) is not None, 'EXACT_CANDIDATE_REQUIRED')
    raw = _bundle_bytes(bundle)
    meta, latest, pins = _captured_sources(archive, recovered)
    paths = {key: 'assets/' + core.digest(_json([*key, row[0]])) + '.json' for key, row in latest.items()}
    roles = automation.review_orders_audit.ROLES
    expected_names = set(paths.values()) | {'roles/' + role + '.json' for role in roles} | {'manifest.json'}
    files = _members(raw, expected_names)
    manifest = core.parse_json(files['manifest.json'].decode('utf-8'))
    references = {}
    for (kind, asset_id), name in sorted(paths.items()):
        version, digest, payload = latest[(kind, asset_id)]
        observed = core.parse_json(files[name].decode('utf-8'))
        _exact(observed, {'asset_kind': kind, 'asset_id': asset_id, 'version': version,
                          'source_content_sha256': digest, 'payload': payload,
                          'review_material_only': True, 'publication_authority': False}, 'ASSET_SOURCE_MISMATCH')
        references[(kind, asset_id)] = {'asset_path': name, 'asset_file_sha256': core.digest(files[name]),
                                        'asset_file_byte_count': len(files[name])}
    orders = sorted(meta['sources']['asset_orders'], key=lambda r: (r['asset_kind'], r['asset_id'], r['version']))
    for role in roles:
        observed = core.parse_json(files['roles/' + role + '.json'].decode('utf-8'))
        expected_orders = [dict(order, **references[(order['asset_kind'], order['asset_id'])])
                           for order in orders if order['required_role'] == role]
        _exact(observed, {'required_role': role, 'orders': expected_orders,
                          'reviewer_assignment': 'NOT_PERFORMED', 'human_approved_slots': 0,
                          'publication_authority': False}, 'ROLE_SOURCE_OR_PENDING_STATE_MISMATCH')
    report = _metadata(meta, latest, candidate_commit, pins)
    file_rows = [{'path': name, 'sha256': core.digest(value), 'byte_count': len(value)}
                 for name, value in sorted(files.items()) if name != 'manifest.json']
    _exact(manifest, dict(report, files=file_rows), 'MANIFEST_SOURCE_OR_MEMBER_HASH_MISMATCH')
    return dict(report, status='LOCAL_REVIEW_MATERIALS_MATCHED_SOURCE',
                scope='CAPTURED_BUNDLE_MEMBERS_MATCH_PINNED_SOURCE_ONLY',
                verified_assets=len(latest), verified_review_slots=len(orders), verified_members=len(files),
                bundle_sha256=core.digest(raw), bundle_byte_count=len(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--recovered-export', type=Path, required=True)
    parser.add_argument('--candidate-commit', required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--output', type=Path)
    action.add_argument('--verify-bundle', type=Path)
    args = parser.parse_args()
    try:
        report = (verify(args.archive, args.recovered_export, args.verify_bundle, args.candidate_commit)
                  if args.verify_bundle is not None else
                  prepare(args.archive, args.recovered_export, args.output, args.candidate_commit))
    except (ValueError, OSError, KeyError, TypeError, RecursionError, zipfile.BadZipFile):
        print(json.dumps({'status': 'REJECTED', 'release_gate': 'BLOCK', 'human_approved_slots': 0}), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
