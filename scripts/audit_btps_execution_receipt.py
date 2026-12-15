"""Bounded R1 receipt structure/file-digest check; never authenticates or releases."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from urllib.parse import urlsplit

R1_BASE_COMMIT = '1c85c2d02cc23d50815d7e09f04a81a78d1fe41f'
REQUIRED = {
    'R1-01': 'STATIC_SOURCE', 'R1-02': 'LIVE_PG_PERSISTENT_READBACK',
    **{f'R1-{n:02d}': 'NATIVE_APP_PG' for n in range(3, 11)},
    'R1-11': 'NATIVE_BROWSER', 'R1-12': 'HUMAN_REVIEW',
    'R1-13': 'HUMAN_REVIEW', 'R1-14': 'INDEPENDENT_ACCEPTANCE',
}
MAX_RECEIPT_BYTES = 2_000_000
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_ARTIFACT_REFERENCES = 256


class ReceiptError(ValueError):
    """A rejected input, never a successful fallback."""


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _read_regular(fd, limit):
    before = os.fstat(fd)
    if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
        raise ReceiptError('NONREGULAR_OR_OVERSIZED_FILE')
    data = bytearray()
    while len(data) <= limit:
        chunk = os.read(fd, min(65536, limit + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    after = os.fstat(fd)
    if len(data) > limit or _identity(before) != _identity(after) or len(data) != before.st_size:
        raise ReceiptError('FILE_CHANGED_OR_OVERSIZED')
    return bytes(data), _identity(after)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ReceiptError('DUPLICATE_JSON_KEY')
        result[key] = value
    return result


def _nonfinite(value):
    raise ReceiptError('NONFINITE_JSON_NUMBER')


def _read_receipt_bytes(path: Path):
    if path.resolve() != path:
        raise ReceiptError('NONCANONICAL_RECEIPT_PATH')
    fd = _open_receipt_input(path)
    try:
        return _read_regular(fd, MAX_RECEIPT_BYTES)
    finally:
        os.close(fd)


def _parse_receipt(raw: bytes):
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs, parse_constant=_nonfinite)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ReceiptError('INVALID_RECEIPT_JSON') from error


def load_receipt(path):
    raw, _ = _read_receipt_bytes(Path(path).absolute())
    return _parse_receipt(raw)


def _recheck_receipt_input(path: Path, expected_identity) -> str | None:
    try:
        if path.resolve(strict=True) != path:
            return 'RECEIPT_INPUT_UNAVAILABLE_AFTER_READ'
        fd = _open_receipt_input(path)
        try:
            current = os.fstat(fd)
        finally:
            os.close(fd)
    except (OSError, ValueError, RuntimeError):
        return 'RECEIPT_INPUT_UNAVAILABLE_AFTER_READ'
    if not stat.S_ISREG(current.st_mode) or _identity(current) != expected_identity:
        return 'RECEIPT_INPUT_CHANGED_AFTER_READ'
    return None


def _open_artifact(root_fd, relative, *, directory=False):
    if not isinstance(relative, str) or not relative or len(relative) > 1024 or '\\' in relative:
        raise ReceiptError('UNSAFE_ARTIFACT_PATH')
    path = PurePosixPath(relative)
    if path.is_absolute() or str(path) != relative or '..' in path.parts or not path.parts:
        raise ReceiptError('UNSAFE_ARTIFACT_PATH')
    current = os.dup(root_fd)
    try:
        for component in path.parts[:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            os.close(current)
            current = child
        flags = os.O_DIRECTORY if directory else os.O_NONBLOCK
        return os.open(path.parts[-1], os.O_RDONLY | os.O_NOFOLLOW | flags, dir_fd=current)
    finally:
        os.close(current)


def _open_absolute_input(path: Path, *, directory=False):
    root = path.anchor
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if directory and path == Path(root):
            return os.dup(root_fd)
        return _open_artifact(root_fd, path.relative_to(root).as_posix(), directory=directory)
    finally:
        os.close(root_fd)


def _open_receipt_input(path: Path):
    return _open_absolute_input(path)


def _artifact(root_fd, relative, remaining):
    fd = _open_artifact(root_fd, relative)
    try:
        data, identity = _read_regular(fd, min(MAX_ARTIFACT_BYTES, remaining))
    finally:
        os.close(fd)
    return len(data), hashlib.sha256(data).hexdigest(), identity


def _recheck_evidence_root(root: Path, root_fd: int) -> str | None:
    try:
        if root.resolve(strict=True) != root:
            return 'EVIDENCE_ROOT_UNAVAILABLE_AFTER_READ'
        current_fd = _open_absolute_input(root, directory=True)
        try:
            same_directory = os.path.samestat(os.fstat(root_fd), os.fstat(current_fd))
        finally:
            os.close(current_fd)
    except (OSError, ValueError, RuntimeError):
        return 'EVIDENCE_ROOT_UNAVAILABLE_AFTER_READ'
    return None if same_directory else 'EVIDENCE_ROOT_CHANGED_AFTER_READ'


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 16384


def _sha(value, length):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{' + str(length) + '}', value) is not None


def _utc(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)', value):
        return None
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return result if result.utcoffset() == timedelta(0) else None


def _ci_reference(value):
    if not _text(value) or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        return False
    try:
        parsed = urlsplit(value)
        port = parsed.port
        return (parsed.scheme == 'https' and bool(parsed.hostname) and
                parsed.username is None and parsed.password is None and
                (port is None or 1 <= port <= 65535))
    except ValueError:
        return False


def _report(problems, files, size, references):
    return {'structural_result': 'BLOCK' if problems else 'ELIGIBLE_FOR_INDEPENDENT_REVIEW',
            'problems': problems, 'gate_denominator': 14,
            'artifact_files_checked': files, 'artifact_bytes_checked': size,
            'artifact_references_checked': references,
            'execution_authentication': 'NOT_PERFORMED', 'identity_authentication': 'NOT_PERFORMED',
            'independent_acceptance': 'NOT_VERIFIED', 'release_gate': 'BLOCK',
            'production_certification': 'NOT_CERTIFIED_BY_THIS_TOOL'}


def check(receipt, root):
    if not isinstance(receipt, dict):
        return _report(['RECEIPT_OBJECT_REQUIRED'], 0, 0, 0)
    problems = []

    def require(condition, code):
        if not condition:
            problems.append(code)

    def object_field(name):
        value = receipt.get(name)
        require(isinstance(value, dict), name.upper() + '_OBJECT_REQUIRED')
        return value if isinstance(value, dict) else {}

    require(receipt.get('phase') == 'BTPS-KAE-NIC-02D-R1', 'WRONG_PHASE')
    require(receipt.get('kind') == 'ACTUAL_EXECUTION_RECEIPT', 'WRONG_RECEIPT_KIND')
    candidate = receipt.get('candidate_commit')
    require(_sha(candidate, 40), 'CANDIDATE_SHA_REQUIRED')
    base = receipt.get('base_commit')
    if not _sha(base, 40):
        problems.append('BASE_SHA_REQUIRED')
    elif base != R1_BASE_COMMIT:
        problems.append('BASE_COMMIT_MISMATCH')
    repositories = object_field('repositories')
    require(all(_sha(repositories.get(name), 40) for name in ('backend', 'web', 'admin')), 'REPOSITORY_SHA_REQUIRED')
    require(repositories.get('backend') == candidate, 'BACKEND_CANDIDATE_MISMATCH')
    require(_ci_reference(receipt.get('ci_run_url')), 'CI_REFERENCE_REQUIRED')
    environment = object_field('environment')
    require(environment.get('isolated_confirmed') is True and
            environment.get('database') == 'btps_kae_nic02_test', 'TEST_ENVIRONMENT_REQUIRED')
    version = environment.get('pg_version')
    require(isinstance(version, str) and re.fullmatch(r'17\.\d+(?:\.\d+)?', version) is not None, 'EXACT_PG17_VERSION_REQUIRED')
    require(all(_text(environment.get(k)) for k in ('project_id', 'branch_id')), 'ENVIRONMENT_SCOPE_REQUIRED')
    human = object_field('human')
    require(type(human.get('content_approved_slots')) is int and human['content_approved_slots'] == 4135 and
            type(human.get('blind_evaluated_slots')) is int and human['blind_evaluated_slots'] == 200 and
            human.get('thresholds_approved') is True and _sha(human.get('oracle_sha256'), 64), 'SUBMITTED_HUMAN_METADATA_INCOMPLETE')
    independent = object_field('independent_acceptance')
    require(all(_text(independent.get(k)) for k in ('reviewer', 'record', 'rollback_owner', 'incident_owner')),
            'SUBMITTED_INDEPENDENT_METADATA_INCOMPLETE')
    require(receipt.get('release_gate') == 'BLOCK' and receipt.get('certification') == 'NOT_CERTIFIED', 'R1_RELEASE_MUST_REMAIN_BLOCKED')
    gates = receipt.get('gates')
    require(isinstance(gates, list) and len(gates) == 14, 'EXACT_14_GATES_REQUIRED')
    gates = gates if isinstance(gates, list) else []
    seen, observed = set(), {}
    size = references = 0
    try:
        root = Path(root).absolute()
        if root.resolve() != root:
            raise ReceiptError('NONCANONICAL_EVIDENCE_ROOT')
        root_fd = _open_absolute_input(root, directory=True)
    except (ValueError, OSError, RuntimeError):
        return _report(problems + ['EVIDENCE_ROOT_UNAVAILABLE'], 0, 0, 0)
    try:
        for gate in gates[:MAX_ARTIFACT_REFERENCES]:
            if not isinstance(gate, dict) or not isinstance(gate.get('id'), str) or gate['id'] not in REQUIRED:
                problems.append('UNKNOWN_GATE_OBJECT_OR_ID')
                continue
            gate_id = gate['id']
            require(gate_id not in seen, gate_id + ':DUPLICATE_GATE')
            seen.add(gate_id)
            require(gate.get('status') == 'PASS', gate_id + ':STATUS_NOT_PASS')
            require(gate.get('scope') == REQUIRED[gate_id], gate_id + ':SCOPE_MISMATCH')
            require(gate.get('candidate_commit') == candidate, gate_id + ':CANDIDATE_MISMATCH')
            require(_text(gate.get('command')) and type(gate.get('exit_code')) is int and gate['exit_code'] == 0,
                    gate_id + ':COMMAND_OR_EXIT_INVALID')
            start, end = _utc(gate.get('start_utc')), _utc(gate.get('end_utc'))
            require(start is not None and end is not None and start <= end, gate_id + ':UTC_INTERVAL_INVALID')
            artifacts = gate.get('artifacts')
            if not isinstance(artifacts, list) or not artifacts:
                problems.append(gate_id + ':ARTIFACTS_REQUIRED')
                continue
            has_verified_payload = False
            for artifact in artifacts:
                references += 1
                if references > MAX_ARTIFACT_REFERENCES:
                    problems.append('ARTIFACT_REFERENCE_LIMIT')
                    break
                if not isinstance(artifact, dict) or not _sha(artifact.get('sha256'), 64):
                    problems.append(gate_id + ':ARTIFACT_SCHEMA_INVALID')
                    continue
                try:
                    path = artifact.get('path')
                    if not isinstance(path, str):
                        raise ReceiptError('ARTIFACT_PATH_REQUIRED')
                    if path not in observed:
                        count, digest, identity = _artifact(root_fd, path, MAX_TOTAL_BYTES - size)
                        observed[path] = (count, digest, identity)
                        size += count
                    count, digest, _ = observed[path]
                    digest_matches = digest == artifact['sha256']
                    size_matches = ('byte_count' not in artifact
                                    or (type(artifact['byte_count']) is int and artifact['byte_count'] == count))
                    require(digest_matches, gate_id + ':ARTIFACT_DIGEST_MISMATCH')
                    require(size_matches, gate_id + ':ARTIFACT_BYTE_COUNT_MISMATCH')
                    if count > 0 and digest_matches and size_matches:
                        has_verified_payload = True
                except (OSError, ValueError):
                    problems.append(gate_id + ':ARTIFACT_UNREADABLE_OR_UNSAFE')
            if references > MAX_ARTIFACT_REFERENCES:
                break
            require(has_verified_payload, gate_id + ':NONEMPTY_VERIFIED_ARTIFACT_REQUIRED')
        for path, (_, _, expected_identity) in observed.items():
            try:
                fd = _open_artifact(root_fd, path)
                try:
                    current = os.fstat(fd)
                    require(stat.S_ISREG(current.st_mode) and _identity(current) == expected_identity,
                            'ARTIFACT_CHANGED_AFTER_READ')
                finally:
                    os.close(fd)
            except (OSError, ValueError):
                problems.append('ARTIFACT_UNAVAILABLE_AFTER_READ')
        root_problem = _recheck_evidence_root(root, root_fd)
        if root_problem:
            problems.append(root_problem)
    finally:
        os.close(root_fd)
    require(seen == set(REQUIRED), 'GATE_IDENTITIES_INCOMPLETE')
    return _report(problems, len(observed), size, references)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('receipt', type=Path)
    parser.add_argument('--evidence-root', type=Path)
    args = parser.parse_args()
    try:
        path = args.receipt.absolute()
        raw, identity = _read_receipt_bytes(path)
        result = check(_parse_receipt(raw), args.evidence_root or path.parent)
        result.update(receipt_sha256=hashlib.sha256(raw).hexdigest(), receipt_byte_count=len(raw))
        problem = _recheck_receipt_input(path, identity)
        if problem:
            result['problems'].append(problem)
            result['structural_result'] = 'BLOCK'
    except (OSError, ValueError, RuntimeError):
        result = _report(['RECEIPT_INPUT_UNREADABLE_OR_INVALID'], 0, 0, 0)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result['problems'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
