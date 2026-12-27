"""Bounded local Git metadata admission; never a complete R1-01 acceptance."""
from __future__ import annotations

import argparse
from collections import deque
from contextlib import ExitStack, contextmanager
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
from typing import Callable

OBSERVER = Path('/Users/stephen/DevProjects/AIProjects/elmos/tooling/bytecode_owned_process.py')
# elmos 08b632fd9c, tooling/bytecode_owned_process.py. Only the POSIX path is qualified.
OBSERVER_SHA256 = '93ed9723f35608ce2de29affe1d824abff42c9ac8760f27f3bab48b9afd27736'
OBSERVER_BYTES = 15523
_OBSERVER_LOCK = threading.Lock()
GIT = '/usr/bin/git'
R1_BASE_COMMIT = '1c85c2d02cc23d50815d7e09f04a81a78d1fe41f'
R1_ROUTER_PATH = 'backend/routers/ai_formation.py'
R1_ROUTER_BLOB = '49cdd37b59d4d986d07dffe34ccdab1002e18783'
R1_ROUTER_BYTES = 49321


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


@lru_cache(maxsize=1)
def _pinned_observer(source: bytes) -> Callable[..., dict]:
    # Retain the helper's unreconciled process groups across repeated observations.
    if hashlib.sha256(source).hexdigest() != OBSERVER_SHA256:
        raise ValueError('HOST_OBSERVER_DRIFT')
    namespace = {'__name__': 'btps_pinned_observer', '__file__': str(OBSERVER)}
    exec(compile(source, str(OBSERVER), 'exec', dont_inherit=True), namespace)
    return namespace['observe_owned_phase']


def load_owned_observer() -> Callable[..., dict]:
    """Recheck the file on every call. Never import a cached module or reopen it after hashing."""
    if os.name != 'posix' or OBSERVER != OBSERVER.resolve(strict=True):
        raise ValueError('HOST_OBSERVER_DRIFT')
    with _OBSERVER_LOCK:
        fd = os.open(OBSERVER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode) or before.st_size != OBSERVER_BYTES:
                raise ValueError('HOST_OBSERVER_DRIFT')
            source = stream.read(before.st_size + 1)
            if len(source) != before.st_size or _identity(before) != _identity(os.fstat(fd)):
                raise ValueError('HOST_OBSERVER_DRIFT')
        return _pinned_observer(source)


def _index_flags(raw):
    if raw and not raw.endswith(b'\0'):
        raise ValueError('INVALID_INDEX_FLAG_TERMINATOR')
    records = raw.split(b'\0')[:-1]
    unchecked = []
    for record in records:
        if len(record) < 3 or record[1:2] != b' ':
            raise ValueError('INVALID_INDEX_FLAG_RECORD')
        tag = chr(record[0])
        if tag.upper() not in {'H', 'S', 'M', 'R', 'C', 'K', '?'}:
            raise ValueError('UNSUPPORTED_INDEX_FLAG')
        if tag.islower() or tag == 'S':
            unchecked.append({'tag': tag, 'path': os.fsdecode(record[2:])})
    return {'index_entries_checked': len(records), 'index_paths_uninspected': unchecked}


def _snapshot(root, output, head, query):
    paths = []
    for name in ('index', 'objects'):
        _, raw = query(['rev-parse', '--git-path', name])
        path = Path(os.fsdecode(raw.rstrip(b'\n')))
        paths.append(path if path.is_absolute() else root / path)
    index, objects = paths
    fd = os.open(index, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > 8 * 1024 * 1024:
            raise ValueError('UNSAFE_INDEX_SIZE_OR_TYPE')
        data = stream.read(8 * 1024 * 1024 + 1)
        after = os.fstat(stream.fileno())
    if len(data) != before.st_size or _identity(before) != _identity(after):
        raise ValueError('INDEX_CHANGED_WHILE_READING')
    objects = objects.resolve()
    if not objects.is_dir() or '\n' in str(objects) or '\r' in str(objects):
        raise ValueError('UNSAFE_OBJECT_DIRECTORY')
    gitdir = output / 'git-snapshot'
    (gitdir / 'objects/info').mkdir(parents=True)
    (gitdir / 'refs').mkdir()
    (gitdir / 'config').write_text('[core]\n repositoryformatversion = 0\n bare = false\n')
    (gitdir / 'HEAD').write_text(head + '\n')
    (gitdir / 'index').write_bytes(data)
    os.utime(gitdir / 'index', ns=(after.st_atime_ns, after.st_mtime_ns), follow_symlinks=False)
    (gitdir / 'objects/info/alternates').write_text(str(objects) + '\n')
    report = {'source_index_sha256': hashlib.sha256(data).hexdigest(), 'source_index_bytes': len(data),
              'status_metadata_scope': 'COPIED_INDEX_FIXED_CONFIG_RAW_WORKTREE_CHECK'}
    return report, (index, _identity(after))


def _recheck_index(root, expected, query):
    index, identity = expected
    _, raw = query(['rev-parse', '--git-path', 'index'])
    path = Path(os.fsdecode(raw.rstrip(b'\n')))
    path = path if path.is_absolute() else root / path
    problem = None
    if path != index:
        problem = 'SOURCE_INDEX_PATH_CHANGED_AFTER_SNAPSHOT'
    else:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                current = os.fstat(fd)
                if not stat.S_ISREG(current.st_mode) or _identity(current) != identity:
                    problem = 'SOURCE_INDEX_CHANGED_AFTER_SNAPSHOT'
            finally:
                os.close(fd)
        except OSError:
            problem = 'SOURCE_INDEX_UNAVAILABLE_AFTER_SNAPSHOT'
    return {'source_index_rechecked': True, 'source_index_stable': problem is None,
            'source_index_problem': problem}


def _git_blob_id(content):
    header = f'blob {len(content)}\0'.encode('ascii')
    return hashlib.sha1(header + content, usedforsecurity=False).hexdigest()


def _check_r1_baseline(query, evidence):
    checks = (
        (['rev-parse', '--verify', R1_BASE_COMMIT + '^{commit}'],
         'observed_commit', R1_BASE_COMMIT, 'R1_BASELINE_COMMIT_UNAVAILABLE_OR_MISMATCHED'),
        (['rev-parse', '--verify', R1_BASE_COMMIT + ':' + R1_ROUTER_PATH],
         'observed_router_blob', R1_ROUTER_BLOB, 'R1_BASELINE_ROUTER_BLOB_UNAVAILABLE_OR_MISMATCHED'),
        (['cat-file', '-t', R1_ROUTER_BLOB],
         'observed_router_object_type', 'blob', 'R1_BASELINE_ROUTER_OBJECT_UNAVAILABLE_OR_WRONG_TYPE'),
    )
    evidence['status'] = 'BLOCK'
    for args, field, expected, problem in checks:
        code, raw = query(args, allowed=(0, 128))
        if code == 0:
            evidence[field] = raw.decode('ascii').rstrip('\n')
        if code != 0 or raw != (expected + '\n').encode('ascii'):
            return problem
    code, content = query(['cat-file', 'blob', R1_ROUTER_BLOB], allowed=(0, 128))
    if code != 0:
        return 'R1_BASELINE_ROUTER_OBJECT_UNAVAILABLE_OR_WRONG_TYPE'
    observed = _git_blob_id(content)
    evidence['observed_router_content_blob'] = observed
    if len(content) != R1_ROUTER_BYTES or observed != R1_ROUTER_BLOB:
        return 'R1_BASELINE_ROUTER_CONTENT_MISMATCH'
    evidence['status'] = 'LOCAL_OBJECTS_MATCH'
    return None


@contextmanager
def _open_r1_router(root):
    parts = Path(R1_ROUTER_PATH).parts
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        directory = os.open(root, flags)
        stack.callback(os.close, directory)
        for part in parts[:-1]:
            directory = os.open(part, flags, dir_fd=directory)
            stack.callback(os.close, directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, 'rb') as stream:
            yield stream


def _check_r1_router_preimage(root, evidence):
    evidence['status'] = 'BLOCK'
    try:
        with _open_r1_router(root) as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                return 'R1_ROUTER_PREIMAGE_UNSAFE_OR_UNAVAILABLE'
            evidence['size_bytes'] = before.st_size
            if before.st_size != R1_ROUTER_BYTES:
                return 'R1_ROUTER_PREIMAGE_SIZE_MISMATCH'
            content = stream.read(R1_ROUTER_BYTES + 1)
            after = os.fstat(stream.fileno())
            with _open_r1_router(root) as current:
                path_identity = _identity(os.fstat(current.fileno()))
            if len(content) != before.st_size or _identity(before) != _identity(after):
                return 'R1_ROUTER_PREIMAGE_CHANGED_DURING_READ'
            if path_identity != _identity(after):
                return 'R1_ROUTER_PREIMAGE_CHANGED_DURING_READ'
    except OSError:
        return 'R1_ROUTER_PREIMAGE_UNSAFE_OR_UNAVAILABLE'

    observed = _git_blob_id(content)
    evidence['observed_blob'] = observed
    if observed != R1_ROUTER_BLOB:
        return 'R1_ROUTER_PREIMAGE_BLOB_MISMATCH'
    evidence['status'] = 'LOCAL_WORKTREE_BLOB_MATCH'
    return None


def inspect_checkout(repository, expected_commit, output, *, require_r1_baseline=False,
                     require_r1_router_preimage=False):
    if not isinstance(expected_commit, str) or re.fullmatch('[0-9a-f]{40}', expected_commit) is None:
        raise ValueError('EXACT_EXPECTED_COMMIT_REQUIRED')
    root, output = Path(repository).absolute(), Path(output).absolute()
    if root != root.resolve() or not root.is_dir():
        raise ValueError('CANONICAL_REPOSITORY_DIRECTORY_REQUIRED')
    if output != output.resolve() or output.exists() or output.is_relative_to(root):
        raise ValueError('FRESH_CANONICAL_OUTPUT_OUTSIDE_REPOSITORY_REQUIRED')
    observe_owned_phase = load_owned_observer()

    output.mkdir(mode=0o700)
    phases, problems = [], []
    result = {'status': 'BLOCK', 'repository': str(root), 'expected_commit': expected_commit,
              'observer_sha256': OBSERVER_SHA256,
              'source_index_rechecked': False, 'source_index_stable': False, 'source_index_problem': 'NOT_CHECKED',
              'problems': problems, 'phases': phases, 'r1_01_acceptance': 'NOT_RUN',
              'native_execution': 'NOT_RUN', 'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED',
              'limitations': ['Git metadata is not a frozen content snapshot or proof of LFS/submodule hydration.',
                              'Web/admin, dependencies, environment and independent source acceptance are not verified.']}
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(output), 'LC_ALL': 'C',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
           'GIT_TERMINAL_PROMPT': '0', 'GIT_OPTIONAL_LOCKS': '0'}
    require_r1_baseline = require_r1_baseline or require_r1_router_preimage
    if require_r1_baseline:
        env['GIT_NO_REPLACE_OBJECTS'] = '1'
        env['GIT_NO_LAZY_FETCH'] = '1'
        result['r1_baseline'] = {'status': 'NOT_CHECKED', 'expected_commit': R1_BASE_COMMIT,
                                 'router_path': R1_ROUTER_PATH, 'expected_router_blob': R1_ROUTER_BLOB,
                                 'observed_commit': None, 'observed_router_blob': None,
                                 'observed_router_object_type': None,
                                 'observed_router_content_blob': None}
    if require_r1_router_preimage:
        result['r1_router_preimage'] = {'status': 'NOT_CHECKED', 'router_path': R1_ROUTER_PATH,
                                        'expected_blob': R1_ROUTER_BLOB, 'size_bytes': None,
                                        'observed_blob': None}

    def query(args, *, allowed=(0,), snapshot=False):
        log = output / ('git-' + str(len(phases)) + '.log')
        argv = [GIT, '--no-optional-locks', '-c', 'core.fsmonitor=false', '-c',
                'core.hooksPath=/dev/null', '-c', 'core.untrackedCache=false', '-C', str(root)]
        if snapshot:
            argv += ['--git-dir', str(output / 'git-snapshot'), '--work-tree', str(root)]
        argv += args
        row = observe_owned_phase(argv, log, cwd=output, env=env,
                                  phase_seconds=5, cleanup_seconds=2, log_bytes=1_000_000)
        row['log_sha256'] = hashlib.sha256(log.read_bytes()).hexdigest()
        row['log'] = str(log)
        phases.append(row)
        if (row['exitCode'] not in allowed or row['timedOut'] or row['logBudgetExceeded']
                or row['cleanup'] != 'CONFIRMED_ABSENT' or row['cleanupErrors']):
            raise ValueError('GIT_OBSERVATION_FAILED_OR_INCONCLUSIVE')
        return row['exitCode'], log.read_bytes()

    try:
        # Include per-worktree configuration; never copy credential-bearing values.
        _, keys = query(['config', '--includes', '--name-only', '--null', '--list'])
        names = keys.decode('utf-8').lower().split('\0')
        if any(name.startswith('filter.') for name in names):
            problems.append('LOCAL_FILTER_EXECUTION_NOT_ALLOWED')
        if any(name == 'extensions.partialclone' or name.endswith('.promisor') for name in names):
            problems.append('PARTIAL_CLONE_NOT_QUALIFIED')
        if problems:
            return result
        _, bare = query(['rev-parse', '--is-bare-repository'])
        if bare != b'false\n':
            problems.append('NON_WORKTREE_REPOSITORY')
            return result
        _, top = query(['rev-parse', '--show-toplevel'])
        if Path(os.fsdecode(top.rstrip(b'\n'))) != root:
            problems.append('REPOSITORY_ROOT_MISMATCH')
        _, shallow = query(['rev-parse', '--is-shallow-repository'])
        if shallow != b'false\n':
            problems.append('SHALLOW_CHECKOUT')
        _, sparse = query(['config', '--type=bool', '--default=false', '--get', 'core.sparseCheckout'])
        if sparse != b'false\n':
            problems.append('SPARSE_CHECKOUT')
        _, head = query(['rev-parse', '--verify', 'HEAD'])
        actual = head.decode('ascii').strip()
        result['actual_commit'] = actual
        if actual != expected_commit:
            problems.append('EXPECTED_COMMIT_MISMATCH')
        code, branch = query(['symbolic-ref', '--quiet', 'HEAD'], allowed=(0, 1))
        result['branch'] = branch.decode('utf-8').strip() if code == 0 else None
        if code != 0 or not branch.startswith(b'refs/heads/'):
            problems.append('DETACHED_OR_UNKNOWN_BRANCH')
        if require_r1_baseline:
            problem = _check_r1_baseline(query, result['r1_baseline'])
            if problem:
                problems.append(problem)
                return result
        snapshot_report, expected_index = _snapshot(root, output, actual, query)
        result.update(snapshot_report)
        _, flags = query(['ls-files', '-v', '-z'], snapshot=True)
        result.update(_index_flags(flags))
        if result['index_paths_uninspected']:
            problems.append('INDEX_PATHS_NOT_INSPECTED')
        _, status = query(['status', '--porcelain=v1', '-z', '--untracked-files=all', '--ignore-submodules=all'],
                          snapshot=True)
        result['status_sha256'] = hashlib.sha256(status).hexdigest()
        result['status_bytes'] = len(status)
        if status:
            problems.append('DIRTY_CHECKOUT')
        if status and not status.endswith(b'\0'):
            raise ValueError('INVALID_STATUS_TERMINATOR')
        records = deque(status.split(b'\0')[:-1])
        paths = []
        while records:
            record = records.popleft()
            if len(record) < 4 or record[2:3] != b' ':
                raise ValueError('INVALID_STATUS_RECORD')
            state = record[:2]
            if b'U' in state or state in (b'AA', b'DD'):
                problems.append('UNMERGED_INDEX')
            paths.append(os.fsdecode(record[3:]))
            if b'R' in state or b'C' in state:
                if not records or not records[0]:
                    raise ValueError('INVALID_RENAME_RECORD')
                paths.append(os.fsdecode(records.popleft()))
        result['dirty_paths'] = paths
        if require_r1_router_preimage:
            problem = _check_r1_router_preimage(root, result['r1_router_preimage'])
            if problem:
                problems.append(problem)
        _, final_head = query(['rev-parse', '--verify', 'HEAD'])
        if final_head != head:
            problems.append('HEAD_CHANGED_DURING_INSPECTION')
        final_branch_code, final_branch = query(['symbolic-ref', '--quiet', 'HEAD'], allowed=(0, 1))
        if (final_branch_code, final_branch) != (code, branch):
            problems.append('BRANCH_CHANGED_DURING_INSPECTION')
        result.update(_recheck_index(root, expected_index, query))
        if not result['source_index_stable']:
            problems.append(result['source_index_problem'])
        result['status'] = 'LOCAL_GIT_METADATA_CANDIDATE' if not problems else 'BLOCK'
        return result
    except (ValueError, OSError, UnicodeError):
        problems.append('CHECKOUT_INSPECTION_INCONCLUSIVE')
        return result
    finally:
        (output / 'receipt.json').write_text(json.dumps(result, ensure_ascii=True, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repository', type=Path)
    parser.add_argument('--expected-commit', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--require-r1-baseline', action='store_true',
                        help='verify the fixed original R1 commit and router blob in the local Git store')
    parser.add_argument('--require-r1-router-preimage', action='store_true',
                        help='verify the fixed R1 baseline and the current checkout router bytes')
    args = parser.parse_args()
    try:
        result = inspect_checkout(args.repository, args.expected_commit, args.output,
                                  require_r1_baseline=args.require_r1_baseline,
                                  require_r1_router_preimage=args.require_r1_router_preimage)
    except (ValueError, OSError):
        result = {'status': 'BLOCK', 'problems': ['CHECKOUT_INPUT_OR_HOST_TOOL_UNAVAILABLE'],
                  'r1_01_acceptance': 'NOT_RUN', 'release_gate': 'BLOCK', 'certification': 'NOT_CERTIFIED'}
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0 if result['status'] == 'LOCAL_GIT_METADATA_CANDIDATE' else 2


if __name__ == '__main__':
    raise SystemExit(main())
