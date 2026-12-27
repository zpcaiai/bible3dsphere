"""Actual owned filesystem changes during a receipt check; no subject/I/O mocks."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKER = r'''
from pathlib import Path
import hashlib
import json
import os
import sys
repository = Path(sys.argv[1])
root = Path(sys.argv[2])
mode = sys.argv[3]
sys.path[:0] = [str(repository / 'scripts'), str(repository / 'scripts/tests')]
from test_btps_execution_receipt import structure_fixture
collector = None
if os.environ.get('BTPS_STABILITY_COVERAGE'):
    import coverage
    collector = coverage.Coverage(data_file=os.environ['BTPS_STABILITY_COVERAGE'], data_suffix=True,
                                  include=[str(repository / 'scripts/audit_btps_execution_receipt.py')])
    collector.start()
from audit_btps_execution_receipt import check
receipt = structure_fixture(root)
target = root / 'R1-01.txt'
original = target.read_bytes()
before = target.stat()
outside = root.parent / 'owned-outside.txt'
outside.write_bytes(b'owned synthetic outside content')
triggered = False
def hook(event, args):
    global triggered
    if event != 'open' or args[0] != 'R1-02.txt' or triggered:
        return
    triggered = True
    if mode in {'replace', 'replace_same'}:
        candidate = root / 'owned-replacement'
        candidate.write_bytes(original if mode == 'replace_same' else b'replaced synthetic content')
        candidate.replace(target)
    elif mode == 'append':
        with target.open('ab') as stream:
            stream.write(b'changed after read')
    elif mode == 'delete':
        target.unlink()
    elif mode == 'symlink':
        target.unlink()
        target.symlink_to(outside)
    elif mode != 'stable':
        raise ValueError('Unknown controlled filesystem scenario')
sys.addaudithook(hook)
try:
    result = check(receipt, root)
finally:
    if collector is not None:
        collector.stop()
        collector.save()
after = target.lstat() if target.exists() or target.is_symlink() else None
digest = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() and not target.is_symlink() else None
print(json.dumps({'mode': mode, 'pid': os.getpid(), 'triggered': triggered,
                  'initial_inode': before.st_ino, 'final_inode': after.st_ino if after else None,
                  'original_sha256': hashlib.sha256(original).hexdigest(), 'final_sha256': digest,
                  'report': result}))
'''


class ReceiptStabilityTests(unittest.TestCase):
    def observe(self, mode):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / 'evidence'
            root.mkdir()
            run = subprocess.run([sys.executable, '-B', '-c', WORKER, str(ROOT), str(root), mode],
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
            result = json.loads(run.stdout)
            self.assertTrue(result['triggered'])
            self.assertGreater(result['pid'], 0)
            self.assertEqual(result['report']['release_gate'], 'BLOCK')
            self.assertEqual(result['report']['execution_authentication'], 'NOT_PERFORMED')
            print('RECEIPT_STABILITY_CONTROL ' + json.dumps(result), flush=True)
            return result

    def test_changed_files_cannot_retain_structural_eligibility(self):
        for mode in ['replace', 'append', 'delete', 'symlink']:
            with self.subTest(mode=mode):
                result = self.observe(mode)
                self.assertEqual(result['report']['structural_result'], 'BLOCK')
                self.assertTrue(result['report']['problems'])

    def test_stable_files_keep_the_original_structure_contract(self):
        result = self.observe('stable')
        self.assertEqual(result['report']['structural_result'], 'ELIGIBLE_FOR_INDEPENDENT_REVIEW')
        self.assertEqual(result['initial_inode'], result['final_inode'])
        self.assertEqual(result['report']['artifact_files_checked'], 14)

    def test_identical_bytes_replacement_still_breaks_file_identity_stability(self):
        result = self.observe('replace_same')
        self.assertEqual(result['original_sha256'], result['final_sha256'])
        self.assertNotEqual(result['initial_inode'], result['final_inode'])
        self.assertEqual(result['report']['structural_result'], 'BLOCK')


if __name__ == '__main__':
    unittest.main()
