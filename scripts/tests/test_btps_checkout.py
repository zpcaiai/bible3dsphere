"""Real disposable Git state transitions, without SCM or native acceptance."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from audit_btps_checkout import inspect_checkout


class CheckoutAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.repo = self.base / 'repository'
        self.repo.mkdir()
        self.git('init', '-b', 'candidate')
        self.git('config', 'user.email', 'synthetic@example.invalid')
        self.git('config', 'user.name', 'Synthetic fixture')
        (self.repo / 'source.txt').write_text('original\n')
        self.git('add', 'source.txt')
        self.git('commit', '-m', 'owned synthetic source')
        self.head = self.git('rev-parse', 'HEAD').stdout.strip()

    def git(self, *args, check=True):
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.base), 'LC_ALL': 'C',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0'}
        run = subprocess.run(['/usr/bin/git', '-c', 'core.fsmonitor=false', '-c',
                              'core.hooksPath=/dev/null', '-C', str(self.repo), *args],
                             capture_output=True, text=True, timeout=5, env=env)
        if check:
            self.assertEqual(run.returncode, 0, run.stderr)
        return run

    def inspect(self, *, repo=None, expected=None):
        result = inspect_checkout(repo or self.repo, expected or self.head, self.base / 'observation')
        self.assertEqual(result['r1_01_acceptance'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')
        self.assertEqual(result['certification'], 'NOT_CERTIFIED')
        self.assertTrue(all(p['pid'] > 0 and p['cleanup'] == 'CONFIRMED_ABSENT' for p in result['phases']))
        return result

    def run_cli(self, *, expected=None):
        program = os.environ.get('BTPS_CHECKOUT_PROGRAM', str(ROOT / 'scripts/audit_btps_checkout.py'))
        command = [sys.executable, '-B']
        if os.environ.get('BTPS_CHECKOUT_COVERAGE'):
            command += ['-m', 'coverage', 'run', '--parallel-mode', '--data-file',
                        os.environ['BTPS_CHECKOUT_COVERAGE'], '--include', str(ROOT / 'scripts/audit_btps_checkout.py')]
        command += [program, str(self.repo), '--expected-commit', expected or self.head,
                    '--output', str(self.base / 'cli-observation')]
        return subprocess.run(command, capture_output=True, text=True, timeout=30)

    def test_clean_checkout_actual_cli_is_only_metadata_candidate(self):
        run = self.run_cli()
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['status'], 'LOCAL_GIT_METADATA_CANDIDATE')
        self.assertEqual(result['actual_commit'], self.head)
        self.assertEqual(result['branch'], 'refs/heads/candidate')
        self.assertEqual(result['dirty_paths'], [])
        self.assertEqual(result['r1_01_acceptance'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')

    def test_wrong_expected_commit_blocks(self):
        result = self.inspect(expected='0' * 40)
        self.assertEqual(result['status'], 'BLOCK')
        self.assertIn('EXPECTED_COMMIT_MISMATCH', result['problems'])

    def test_dirty_paths_preserve_nul_separated_rename_and_newline(self):
        self.git('mv', 'source.txt', 'renamed\nsource.txt')
        (self.repo / 'untracked\nsource.py').write_text('owned synthetic content')
        result = self.inspect()
        self.assertIn('DIRTY_CHECKOUT', result['problems'])
        self.assertEqual(set(result['dirty_paths']), {'source.txt', 'renamed\nsource.txt', 'untracked\nsource.py'})
        self.assertEqual(self.git('rev-parse', 'HEAD').stdout.strip(), self.head)

    def test_sparse_checkout_blocks(self):
        self.git('sparse-checkout', 'init', '--cone')
        result = self.inspect()
        self.assertIn('SPARSE_CHECKOUT', result['problems'])
        self.assertEqual(result['status'], 'BLOCK')

    def test_actual_local_shallow_clone_blocks(self):
        clone = self.base / 'shallow'
        self.git('clone', '--depth=1', '--no-local', self.repo.as_uri(), str(clone))
        result = self.inspect(repo=clone)
        self.assertIn('SHALLOW_CHECKOUT', result['problems'])
        self.assertEqual(result['status'], 'BLOCK')

    def test_detached_head_blocks(self):
        self.git('checkout', '--detach', self.head)
        result = self.inspect()
        self.assertIn('DETACHED_OR_UNKNOWN_BRANCH', result['problems'])
        self.assertEqual(result['status'], 'BLOCK')

    def test_actual_merge_conflict_blocks(self):
        self.git('checkout', '-b', 'other')
        (self.repo / 'source.txt').write_text('other\n')
        self.git('commit', '-am', 'other change')
        self.git('checkout', 'candidate')
        (self.repo / 'source.txt').write_text('candidate\n')
        self.git('commit', '-am', 'candidate change')
        self.head = self.git('rev-parse', 'HEAD').stdout.strip()
        self.assertNotEqual(self.git('merge', 'other', check=False).returncode, 0)
        result = self.inspect()
        self.assertIn('UNMERGED_INDEX', result['problems'])
        self.assertEqual(result['status'], 'BLOCK')

    def test_linked_worktree_is_observed_without_changes(self):
        linked = self.base / 'linked'
        self.git('worktree', 'add', '-b', 'linked-candidate', str(linked))
        result = self.inspect(repo=linked)
        self.assertEqual(result['status'], 'LOCAL_GIT_METADATA_CANDIDATE')
        self.assertEqual(result['branch'], 'refs/heads/linked-candidate')

    def test_local_filter_is_rejected_before_status_can_execute_it(self):
        (self.repo / '.gitattributes').write_text('source.txt filter=owned-canary\n')
        self.git('add', '.gitattributes')
        self.git('commit', '-m', 'owned attribute fixture')
        self.head = self.git('rev-parse', 'HEAD').stdout.strip()
        marker = self.base / 'filter-executed'
        self.git('config', 'filter.owned-canary.clean', 'touch ' + shlex.quote(str(marker)))
        result = self.inspect()
        self.assertIn('LOCAL_FILTER_EXECUTION_NOT_ALLOWED', result['problems'])
        self.assertEqual(len(result['phases']), 1)
        self.assertFalse(marker.exists())

    def test_configured_fsmonitor_is_disabled(self):
        marker = self.base / 'fsmonitor-executed'
        script = self.base / 'owned-fsmonitor'
        script.write_text('#!/bin/sh\ntouch ' + shlex.quote(str(marker)) + '\n')
        script.chmod(0o700)
        self.git('config', 'core.fsmonitor', str(script))
        result = self.inspect()
        self.assertEqual(result['status'], 'LOCAL_GIT_METADATA_CANDIDATE')
        self.assertFalse(marker.exists())

    def test_invalid_inputs_cannot_create_or_reuse_outputs(self):
        for commit in ['bad', 'A' * 40, True]:
            with self.assertRaisesRegex(ValueError, 'EXACT_EXPECTED_COMMIT_REQUIRED'):
                inspect_checkout(self.repo, commit, self.base / 'not-created')
        link = self.base / 'link'
        link.symlink_to(self.repo, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'CANONICAL_REPOSITORY_DIRECTORY_REQUIRED'):
            inspect_checkout(link, self.head, self.base / 'not-created')
        for output in [self.base, self.repo / 'output']:
            with self.assertRaisesRegex(ValueError, 'FRESH_CANONICAL_OUTPUT'):
                inspect_checkout(self.repo, self.head, output)
        self.assertFalse((self.base / 'not-created').exists())

    def test_nonrepository_git_failure_is_recorded_as_inconclusive(self):
        empty = self.base / 'empty'
        empty.mkdir()
        result = self.inspect(repo=empty)
        self.assertEqual(result['status'], 'BLOCK')
        self.assertIn('CHECKOUT_INSPECTION_INCONCLUSIVE', result['problems'])
        self.assertEqual(result['phases'][0]['exitCode'], 0)
        self.assertEqual(result['phases'][-1]['argv'][-2:], ['rev-parse', '--is-bare-repository'])
        self.assertNotEqual(result['phases'][-1]['exitCode'], 0)

    def test_bare_repository_cannot_be_worktree_candidate(self):
        bare = self.base / 'bare.git'
        self.git('init', '--bare', str(bare))
        result = self.inspect(repo=bare)
        self.assertIn('NON_WORKTREE_REPOSITORY', result['problems'])
        self.assertEqual(result['status'], 'BLOCK')

    def test_promisor_declaration_stops_before_any_hydration(self):
        self.git('config', 'remote.owned.promisor', 'true')
        result = self.inspect()
        self.assertIn('PARTIAL_CLONE_NOT_QUALIFIED', result['problems'])
        self.assertEqual(len(result['phases']), 1)

    def test_subdirectory_cannot_claim_repository_root(self):
        nested = self.repo / 'nested'
        nested.mkdir()
        result = self.inspect(repo=nested)
        self.assertIn('REPOSITORY_ROOT_MISMATCH', result['problems'])
        self.assertEqual(result['status'], 'BLOCK')

    def test_actual_cli_invalid_commit_blocks_without_output(self):
        run = self.run_cli(expected='invalid')
        self.assertEqual(run.returncode, 2, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['status'], 'BLOCK')
        self.assertEqual(result['problems'], ['CHECKOUT_INPUT_OR_HOST_TOOL_UNAVAILABLE'])
        self.assertFalse((self.base / 'cli-observation').exists())

    def test_linked_worktree_filter_config_is_checked_before_status(self):
        (self.repo / '.gitattributes').write_text('source.txt filter=owned-canary\n')
        self.git('add', '.gitattributes')
        self.git('commit', '-m', 'owned linked attribute fixture')
        self.head = self.git('rev-parse', 'HEAD').stdout.strip()
        self.git('config', 'extensions.worktreeConfig', 'true')
        linked = self.base / 'linked'
        self.git('worktree', 'add', '-b', 'linked-candidate', str(linked))
        marker = self.base / 'linked-filter-executed'
        self.git('-C', str(linked), 'config', '--worktree', 'filter.owned-canary.clean',
                 'touch ' + shlex.quote(str(marker)) + '; cat')
        (linked / 'source.txt').write_text('changed owned fixture\n')
        result = self.inspect(repo=linked)
        print('WORKTREE_FILTER_CONTROL ' + json.dumps({'marker_exists': marker.exists(),
              'phase_count': len(result['phases']), 'problems': result['problems']}), flush=True)
        self.assertIn('LOCAL_FILTER_EXECUTION_NOT_ALLOWED', result['problems'])
        self.assertEqual(len(result['phases']), 1)
        self.assertFalse(marker.exists())

    def test_late_filter_configuration_cannot_execute_during_status(self):
        (self.repo / '.gitattributes').write_text('source.txt filter=late-owned\n')
        self.git('add', '.gitattributes')
        self.git('commit', '-m', 'owned late-filter fixture')
        self.head = self.git('rev-parse', 'HEAD').stdout.strip()
        (self.repo / 'source.txt').write_text('changed!\n')
        worker = r'''
import json, pathlib, shlex, sys
sys.path.insert(0, sys.argv[1])
from audit_btps_checkout import inspect_checkout
root = pathlib.Path(sys.argv[2])
marker = root.parent / 'late-filter-executed'
triggered = False
def hook(event, args):
    global triggered
    if event == 'subprocess.Popen' and 'status' in args[1] and not triggered:
        triggered = True
        command = 'touch ' + shlex.quote(str(marker)) + '; cat'
        with (root / '.git/config').open('a') as stream:
            stream.write('\n[filter "late-owned"]\n clean = ' + json.dumps(command) + '\n')
sys.addaudithook(hook)
result = inspect_checkout(root, sys.argv[3], pathlib.Path(sys.argv[4]))
status = next(p for p in result['phases'] if 'status' in p['argv'])
print(json.dumps({'triggered': triggered, 'marker_exists': marker.exists(),
                  'status_argv': status['argv'], 'result': result}))
'''
        run = subprocess.run([sys.executable, '-B', '-c', worker, str(ROOT / 'scripts'), str(self.repo),
                              self.head, str(self.base / 'late-observation')],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        print('LATE_FILTER_CONTROL ' + json.dumps(result), flush=True)
        self.assertTrue(result['triggered'])
        self.assertFalse(result['marker_exists'])
        self.assertIn('--git-dir', result['status_argv'])
        self.assertIn('DIRTY_CHECKOUT', result['result']['problems'])
        self.assertEqual(result['result']['release_gate'], 'BLOCK')


if __name__ == '__main__':
    unittest.main()
