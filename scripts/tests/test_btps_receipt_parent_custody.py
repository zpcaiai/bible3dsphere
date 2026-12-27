"""Real filesystem custody controls for the submitted receipt CLI."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_btps_execution_receipt import structure_fixture


ROOT = Path(__file__).resolve().parents[2]
WORKER = r'''
import json
import os
from pathlib import Path
import runpy
import sys

program, receipt_path, evidence, mode = sys.argv[1:]
receipt = Path(receipt_path)
parent = receipt.parent
parked = parent.with_name('owned-parked-input')
alternate = parent.with_name('owned-alternate-input')
seen = 0
changed = False

def change_parent(event, args):
    global seen, changed
    if event != 'open' or changed or args[0] not in (receipt_path, parent.name):
        return
    seen += 1
    if (mode == 'initial' and seen == 1) or (mode == 'recheck' and seen == 2):
        changed = True
        parent.replace(parked)
        parent.symlink_to(alternate if mode == 'initial' else parked, target_is_directory=True)

collector = None
if os.environ.get('BTPS_RECEIPT_CUSTODY_COVERAGE'):
    import coverage
    collector = coverage.Coverage(data_file=os.environ['BTPS_RECEIPT_CUSTODY_COVERAGE'],
                                  data_suffix=True, include=[program])
    collector.start()
sys.addaudithook(change_parent)
sys.argv = [program, receipt_path, '--evidence-root', evidence]
try:
    runpy.run_path(program, run_name='__main__')
finally:
    if collector is not None:
        collector.stop()
        collector.save()
    print(json.dumps({'pid': os.getpid(), 'changed': changed, 'parent_open_events': seen,
                      'parent_is_symlink': parent.is_symlink()}), file=sys.stderr)
'''


class ReceiptParentCustodyTests(unittest.TestCase):
    def observe(self, mode):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            submitted = root / 'submitted-receipt-input'
            submitted.mkdir()
            alternate = root / 'owned-alternate-input'
            alternate.mkdir()
            evidence = root / 'evidence'
            evidence.mkdir()
            receipt = structure_fixture(evidence)
            original = json.dumps(receipt).encode()
            receipt['independent_acceptance']['record'] = 'owned synthetic alternate receipt'
            other = json.dumps(receipt).encode()
            (submitted / 'receipt.json').write_bytes(original)
            (alternate / 'receipt.json').write_bytes(other)
            program = os.environ.get('BTPS_RECEIPT_CUSTODY_PROGRAM',
                                     str(ROOT / 'scripts/audit_btps_execution_receipt.py'))
            run = subprocess.run(
                [sys.executable, '-B', '-c', WORKER, program, str(submitted / 'receipt.json'),
                 str(evidence), mode], capture_output=True, text=True, timeout=20,
            )
            report = json.loads(run.stdout)
            observation = json.loads(run.stderr)
            self.assertGreater(observation['pid'], 0)
            self.assertEqual(observation['changed'], mode != 'stable')
            self.assertEqual(observation['parent_is_symlink'], mode != 'stable')
            self.assertEqual(report['release_gate'], 'BLOCK')
            self.assertEqual(report['execution_authentication'], 'NOT_PERFORMED')
            return run.returncode, report, hashlib.sha256(original).hexdigest(), hashlib.sha256(other).hexdigest()

    def test_initial_receipt_open_rejects_parent_symlink_substitution(self):
        code, report, _, alternate_digest = self.observe('initial')
        self.assertNotEqual(report.get('receipt_sha256'), alternate_digest,
                            'redirected receipt digest was observed')
        self.assertNotIn('receipt_sha256', report)
        self.assertEqual(report['problems'], ['RECEIPT_INPUT_UNREADABLE_OR_INVALID'])
        self.assertEqual(code, 2)

    def test_final_recheck_rejects_parent_symlink_to_same_inode(self):
        code, report, expected, _ = self.observe('recheck')
        self.assertEqual(code, 2)
        self.assertEqual(report['problems'], ['RECEIPT_INPUT_UNAVAILABLE_AFTER_READ'])
        self.assertEqual(report['receipt_sha256'], expected)

    def test_stable_nested_receipt_preserves_the_original_cli_contract(self):
        code, report, expected, _ = self.observe('stable')
        self.assertEqual(code, 0)
        self.assertEqual(report['structural_result'], 'ELIGIBLE_FOR_INDEPENDENT_REVIEW')
        self.assertEqual(report['artifact_files_checked'], 14)
        self.assertEqual(report['receipt_sha256'], expected)
