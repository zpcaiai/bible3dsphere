"""Real Git index flags must never hide uninspected source paths."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit_btps_checkout as checkout
import test_btps_checkout as fixtures


class IndexInspectionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.CheckoutAdmissionTests('test_clean_checkout_actual_cli_is_only_metadata_candidate')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def observe_flags(self, flags, *, changed=False, name='source.txt'):
        f = self.fixture
        before = hashlib.sha256((f.repo / name).read_bytes()).hexdigest()
        f.git('update-index', *flags, name)
        if changed:
            (f.repo / name).write_text('changed!\n')
            self.assertNotEqual(hashlib.sha256((f.repo / name).read_bytes()).hexdigest(), before)
        result = f.inspect()
        print('INDEX_FLAG_CONTROL ' + json.dumps({'flags': flags, 'changed': changed,
              'file': name, 'result': result}), flush=True)
        self.assertEqual(result['status'], 'BLOCK')
        self.assertIn('INDEX_PATHS_NOT_INSPECTED', result['problems'])
        self.assertEqual(result['index_entries_checked'], 1)
        self.assertEqual(len(result['index_paths_uninspected']), 1)
        self.assertEqual(result['index_paths_uninspected'][0]['path'], name)
        return result

    def test_changed_skip_worktree_path_blocks(self):
        self.observe_flags(['--skip-worktree'], changed=True)

    def test_changed_assume_unchanged_path_blocks(self):
        self.observe_flags(['--assume-unchanged'], changed=True)

    def test_unchanged_skip_worktree_still_needs_inspection(self):
        result = self.observe_flags(['--skip-worktree'])
        self.assertEqual(result['index_paths_uninspected'][0]['tag'], 'S')

    def test_unchanged_assume_unchanged_still_needs_inspection(self):
        result = self.observe_flags(['--assume-unchanged'])
        self.assertEqual(result['index_paths_uninspected'][0]['tag'], 'h')

    def test_combined_flags_preserve_newline_filename(self):
        f = self.fixture
        name = 'hidden\nsource.py'
        f.git('mv', 'source.txt', name)
        f.git('commit', '-m', 'owned newline fixture')
        f.head = f.git('rev-parse', 'HEAD').stdout.strip()
        f.git('update-index', '--skip-worktree', name)
        result = self.observe_flags(['--assume-unchanged'], changed=True, name=name)
        self.assertEqual(result['index_paths_uninspected'][0]['tag'], 's')

    def test_clearing_flags_and_restoring_bytes_allows_inspection(self):
        f = self.fixture
        original = (f.repo / 'source.txt').read_bytes()
        self.observe_flags(['--skip-worktree'], changed=True)
        f.git('update-index', '--no-skip-worktree', 'source.txt')
        (f.repo / 'source.txt').write_bytes(original)
        result = fixtures.inspect_checkout(f.repo, f.head, f.base / 'after-cleared')
        self.assertEqual(result['status'], 'LOCAL_GIT_METADATA_CANDIDATE')
        self.assertEqual(result['index_entries_checked'], 1)
        self.assertEqual(result['index_paths_uninspected'], [])
        self.assertEqual(result['r1_01_acceptance'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')

    def test_ordinary_clean_index_reports_exact_inspection_count(self):
        result = self.fixture.inspect()
        self.assertEqual(result['status'], 'LOCAL_GIT_METADATA_CANDIDATE')
        self.assertEqual(result['index_entries_checked'], 1)
        self.assertEqual(result['index_paths_uninspected'], [])
        for raw, reason in [(b'H source.txt', 'INVALID_INDEX_FLAG_TERMINATOR'),
                            (b'H\0', 'INVALID_INDEX_FLAG_RECORD'),
                            (b'X source.txt\0', 'UNSUPPORTED_INDEX_FLAG')]:
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(ValueError, reason):
                    checkout._index_flags(raw)

    def test_actual_cli_blocks_hidden_index_path(self):
        f = self.fixture
        f.git('update-index', '--assume-unchanged', 'source.txt')
        (f.repo / 'source.txt').write_text('changed!\n')
        program = Path(fixtures.ROOT) / 'scripts/audit_btps_checkout.py'
        run = subprocess.run([sys.executable, '-B', str(program), str(f.repo), '--expected-commit',
                              f.head, '--output', str(f.base / 'cli-observation')],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 2, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['status'], 'BLOCK')
        self.assertIn('INDEX_PATHS_NOT_INSPECTED', result['problems'])
        self.assertEqual(result['index_paths_uninspected'], [{'tag': 'h', 'path': 'source.txt'}])
        self.assertEqual(result['r1_01_acceptance'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')


if __name__ == '__main__':
    unittest.main()
