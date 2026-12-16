"""Verify the actual review-bundle CLI under a real owned directory switch."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110')
DEFAULT_FIXTURES = EVIDENCE / 'source30-review-bundle-input-custody-20261213/readonly-bundle-inputs'
BUNDLE_SHA256 = 'a69700ae65faa15d4cdcd7d7465d1a117db6014e2d99e6d841e452bd2c96b355'
ALTERNATE_SHA256 = 'aedea475be0f20987f59a583c627b62dae276a55e30a9f366be4d341edd5b5b4'
WORKER = r'''
import json
import os
from pathlib import Path
import runpy
import sys

checkout, program, bundle, archive, recovery, mode = sys.argv[1:]
sys.path.insert(0, str(Path(checkout) / 'scripts'))
parent = Path(bundle).parent
alternate = parent.with_name('owned-alternate')
parked = parent.with_name('owned-original')
triggered = False

def observe(event, args):
    global triggered
    if event != 'open' or triggered or mode != 'switch' or args[0] not in (bundle, parent.name):
        return
    triggered = True
    parent.replace(parked)
    parent.symlink_to(alternate, target_is_directory=True)

collector = None
if os.environ.get('BTPS_BUNDLE_CUSTODY_COVERAGE'):
    import coverage
    collector = coverage.Coverage(data_file=os.environ['BTPS_BUNDLE_CUSTODY_COVERAGE'],
                                  data_suffix=True, include=[program])
    collector.start()
sys.addaudithook(observe)
sys.argv = [program, '--archive', archive, '--recovered-export', recovery,
            '--candidate-commit', 'a32a1a5e39490d116cf7ad1999254cc0214ad9b6',
            '--verify-bundle', bundle]
try:
    runpy.run_path(program, run_name='__main__')
finally:
    if collector is not None:
        collector.stop()
        collector.save()
    print('BUNDLE_CUSTODY_CONTROL ' + json.dumps({
        'pid': os.getpid(), 'triggered': triggered, 'parent_is_symlink': parent.is_symlink(),
    }), file=sys.stderr)
'''


class ReviewBundleCustodyTests(unittest.TestCase):
    def observe(self, mode):
        fixtures = Path(os.environ.get('BTPS_BUNDLE_CUSTODY_FIXTURES', str(DEFAULT_FIXTURES)))
        with tempfile.TemporaryDirectory(dir=fixtures) as directory:
            root = Path(directory).resolve()
            parent = root / 'submitted-btps-bundle-parent'
            parent.mkdir()
            submitted = parent / 'materials.zip'
            # Link prepared immutable ZIPs so lease workers only read the full archives.
            os.link(fixtures / 'submitted.zip', submitted, follow_symlinks=False)
            self.assertEqual(hashlib.sha256(submitted.read_bytes()).hexdigest(), BUNDLE_SHA256)
            alternate = root / 'owned-alternate'
            alternate.mkdir()
            swapped = alternate / submitted.name
            os.link(fixtures / 'alternate.zip', swapped, follow_symlinks=False)
            different_sha = hashlib.sha256(swapped.read_bytes()).hexdigest()
            self.assertEqual(different_sha, ALTERNATE_SHA256)
            self.assertNotEqual(different_sha, BUNDLE_SHA256)
            target = os.environ.get('BTPS_BUNDLE_CUSTODY_PROGRAM',
                                    str(ROOT / 'scripts/prepare_btps_review_materials.py'))
            archive = os.environ.get('BTPS_V110_ARCHIVE',
                                     '/Users/stephen/Downloads/BTPS-Complete-Codex-Skills-v1.1.0.zip')
            recovery = os.environ.get('BTPS_RECOVERED_EXPORT', str(EVIDENCE / 'db-original-207.json'))
            run = subprocess.run([sys.executable, '-B', '-c', WORKER, str(ROOT), target, str(submitted),
                                  archive, recovery, mode], capture_output=True, text=True, timeout=25)
            diagnostics = run.stderr.splitlines()
            prefix = 'BUNDLE_CUSTODY_CONTROL '
            self.assertTrue(diagnostics and diagnostics[-1].startswith(prefix), run.stderr)
            control = json.loads(diagnostics[-1][len(prefix):])
            self.assertGreater(control['pid'], 0)
            self.assertEqual(control['triggered'], mode == 'switch')
            self.assertEqual(control['parent_is_symlink'], mode == 'switch')
            return run, different_sha, diagnostics[:-1]

    def test_cli_does_not_verify_alternate_bundle_through_ancestor_symlink(self):
        run, different_sha, diagnostics = self.observe('switch')
        report = json.loads(run.stdout) if run.stdout else {}
        self.assertNotEqual(report.get('bundle_sha256'), different_sha,
                            'alternate bundle digest was accepted')
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout, '')
        self.assertEqual(json.loads(diagnostics[-1]),
                         {'status': 'REJECTED', 'release_gate': 'BLOCK', 'human_approved_slots': 0})

    def test_stable_bundle_keeps_original_byte_and_review_denominators(self):
        run, _, diagnostics = self.observe('stable')
        self.assertEqual(run.returncode, 0, diagnostics)
        report = json.loads(run.stdout)
        self.assertEqual(report['bundle_sha256'], BUNDLE_SHA256)
        self.assertEqual(report['status'], 'LOCAL_REVIEW_MATERIALS_MATCHED_SOURCE')
        self.assertEqual(report['verified_assets'], 827)
        self.assertEqual(report['verified_review_slots'], 4135)
        self.assertEqual(report['human_approved_slots'], 0)
        self.assertEqual(report['release_gate'], 'BLOCK')
