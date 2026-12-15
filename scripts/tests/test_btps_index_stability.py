"""Actual post-copy source-index changes, in disposable owned Git fixtures."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

import test_btps_checkout as fixtures

WORKER = r'''
import hashlib, json, os, pathlib, subprocess, sys
scripts, root, head, output, mode = sys.argv[1:6]
root, output = pathlib.Path(root), pathlib.Path(output)
collector = None
if os.environ.get('BTPS_INDEX_STABILITY_COVERAGE'):
    import coverage
    collector = coverage.Coverage(data_file=os.environ['BTPS_INDEX_STABILITY_COVERAGE'],
                                  data_suffix=True, include=[str(pathlib.Path(scripts) / 'audit_btps_checkout.py')])
    collector.start()
sys.path.insert(0, scripts)
from audit_btps_checkout import inspect_checkout
marker = root / '.git'
gitdir = marker if marker.is_dir() else pathlib.Path(marker.read_text().strip()[8:])
index = gitdir / 'index'
original = index.read_bytes()
before = index.stat()
owned = root.parent / 'owned-index'
owned.write_bytes(original)
triggered = False
def hook(event, args):
    global triggered
    if event != 'subprocess.Popen' or 'status' not in args[1] or triggered:
        return
    triggered = True
    if mode == 'gitflag':
        subprocess.run(['/usr/bin/git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
                        '-C', str(root), 'update-index', '--skip-worktree', 'source.txt'],
                       check=True, capture_output=True, timeout=5,
                       env={'PATH':'/usr/bin:/bin', 'HOME':str(root.parent), 'GIT_CONFIG_NOSYSTEM':'1',
                            'GIT_CONFIG_GLOBAL':'/dev/null', 'GIT_TERMINAL_PROMPT':'0'})
    elif mode == 'replace_same':
        replacement = root.parent / 'replacement-index'
        replacement.write_bytes(original)
        replacement.replace(index)
    elif mode == 'append':
        with index.open('ab') as stream:
            stream.write(b'owned-late-index-data')
    elif mode in {'delete', 'symlink', 'fifo'}:
        index.unlink()
        if mode == 'symlink':
            index.symlink_to(owned)
        elif mode == 'fifo':
            os.mkfifo(index)
    elif mode == 'relocate':
        marker.write_text(pathlib.Path(sys.argv[6]).read_text())
    elif mode != 'stable':
        raise ValueError('Unknown owned index scenario')
sys.addaudithook(hook)
try:
    report = inspect_checkout(root, head, output)
finally:
    if collector is not None:
        collector.stop()
        collector.save()
after = index.lstat() if index.exists() or index.is_symlink() else None
digest = hashlib.sha256(index.read_bytes()).hexdigest() if index.is_file() and not index.is_symlink() else None
print(json.dumps({'mode':mode, 'pid':os.getpid(), 'triggered':triggered,
                  'initial_inode':before.st_ino, 'final_inode':after.st_ino if after else None,
                  'original_sha256':hashlib.sha256(original).hexdigest(), 'final_sha256':digest,
                  'report':report}))
'''


class IndexStabilityTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CheckoutAdmissionTests('test_clean_checkout_actual_cli_is_only_metadata_candidate')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def observe(self, mode):
        f = self.fixture
        root, extra = f.repo, []
        if mode == 'relocate':
            root, other = f.base / 'left', f.base / 'right'
            f.git('worktree', 'add', '-b', 'left-candidate', str(root))
            f.git('worktree', 'add', '-b', 'right-candidate', str(other))
            extra = [str(other / '.git')]
        run = subprocess.run([sys.executable, '-B', '-c', WORKER, str(fixtures.ROOT / 'scripts'),
                              str(root), f.head, str(f.base / 'observation'), mode, *extra],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        print('INDEX_STABILITY_CONTROL ' + json.dumps(result), flush=True)
        self.assertTrue(result['triggered'])
        self.assertGreater(result['pid'], 0)
        self.assertEqual(result['report']['release_gate'], 'BLOCK')
        self.assertEqual(result['report']['r1_01_acceptance'], 'NOT_RUN')
        self.assertTrue(all(p['cleanup'] == 'CONFIRMED_ABSENT' for p in result['report']['phases']))
        return result

    def assert_blocked(self, mode, problem):
        result = self.observe(mode)
        self.assertEqual(result['report']['status'], 'BLOCK')
        self.assertTrue(result['report']['source_index_rechecked'])
        self.assertFalse(result['report']['source_index_stable'])
        self.assertEqual(result['report']['source_index_problem'], problem)
        self.assertIn(problem, result['report']['problems'])
        return result

    def test_late_git_index_flag_update_blocks(self):
        self.assert_blocked('gitflag', 'SOURCE_INDEX_CHANGED_AFTER_SNAPSHOT')

    def test_identical_bytes_replacement_still_blocks(self):
        result = self.assert_blocked('replace_same', 'SOURCE_INDEX_CHANGED_AFTER_SNAPSHOT')
        self.assertEqual(result['original_sha256'], result['final_sha256'])
        self.assertNotEqual(result['initial_inode'], result['final_inode'])

    def test_late_index_content_change_blocks(self):
        self.assert_blocked('append', 'SOURCE_INDEX_CHANGED_AFTER_SNAPSHOT')

    def test_deleted_source_index_blocks(self):
        self.assert_blocked('delete', 'SOURCE_INDEX_UNAVAILABLE_AFTER_SNAPSHOT')

    def test_source_index_symlink_substitution_blocks(self):
        self.assert_blocked('symlink', 'SOURCE_INDEX_UNAVAILABLE_AFTER_SNAPSHOT')

    def test_source_index_fifo_substitution_never_waits_for_writer(self):
        self.assert_blocked('fifo', 'SOURCE_INDEX_CHANGED_AFTER_SNAPSHOT')

    def test_worktree_index_locator_change_blocks_with_unchanged_head(self):
        self.assert_blocked('relocate', 'SOURCE_INDEX_PATH_CHANGED_AFTER_SNAPSHOT')

    def test_stable_source_index_remains_metadata_candidate(self):
        result = self.observe('stable')
        self.assertEqual(result['report']['status'], 'LOCAL_GIT_METADATA_CANDIDATE')
        self.assertTrue(result['report']['source_index_rechecked'])
        self.assertTrue(result['report']['source_index_stable'])
        self.assertIsNone(result['report']['source_index_problem'])

    def test_copied_index_preserves_original_mtime_for_git_racy_detection(self):
        f = self.fixture
        index = f.repo / '.git/index'
        before = index.stat()
        os.utime(index, ns=(before.st_atime_ns, 4_000_000_000))
        result = fixtures.inspect_checkout(f.repo, f.head, f.base / 'timestamp-observation')
        self.assertEqual(result['status'], 'LOCAL_GIT_METADATA_CANDIDATE')
        self.assertTrue(result['source_index_stable'])
        self.assertEqual(index.stat().st_mtime_ns, 4_000_000_000)
        copied = f.base / 'timestamp-observation/git-snapshot/index'
        self.assertEqual(copied.stat().st_mtime_ns, index.stat().st_mtime_ns)
