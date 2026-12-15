"""Exercise evidence-root custody with real directory changes in an owned checkout."""
import json
import os
from pathlib import Path
import shutil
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

program, evidence, receipt, mode = sys.argv[1:]
root = Path(evidence)
parent = root.parent
parked = parent.with_name('owned-parked-parent') if mode != 'filesystem-root' else None
alternate = parent.with_name('owned-alternate-parent') if parked else None
seen = 0
changed = False

def change_ancestor(event, args):
    global seen, changed
    if mode == 'filesystem-root' or changed or event != 'open':
        return
    if args[0] not in (evidence, parent.name):
        return
    seen += 1
    if (mode == 'initial' and seen == 1) or (mode == 'recheck' and seen == 2):
        changed = True
        parent.replace(parked)
        parent.symlink_to(alternate if mode == 'initial' else parked, target_is_directory=True)

collector = None
if os.environ.get('BTPS_EVIDENCE_ANCESTOR_COVERAGE'):
    import coverage
    collector = coverage.Coverage(data_file=os.environ['BTPS_EVIDENCE_ANCESTOR_COVERAGE'],
                                  data_suffix=True, include=[program])
    collector.start()
sys.addaudithook(change_ancestor)
sys.argv = [program, receipt, '--evidence-root', evidence]
try:
    runpy.run_path(program, run_name='__main__')
finally:
    if collector is not None:
        collector.stop()
        collector.save()
    print(json.dumps({'pid': os.getpid(), 'changed': changed, 'parent_is_symlink': parent.is_symlink()}),
          file=sys.stderr)
'''


class EvidenceAncestorCustodyTests(unittest.TestCase):
    def observe(self, mode):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            evidence = base / 'owned-evidence-parent' / 'evidence'
            evidence.mkdir(parents=True)
            value = structure_fixture(evidence)
            if mode == 'initial':
                alternate = base / 'owned-alternate-parent' / evidence.name
                shutil.copytree(evidence, alternate)
                (alternate / 'R1-01.txt').write_bytes(b'synthetic file outside submitted evidence root')
            if mode == 'filesystem-root':
                for gate in value['gates']:
                    for artifact in gate['artifacts']:
                        artifact['path'] = (evidence / artifact['path']).relative_to('/').as_posix()
                evidence = Path('/')
            receipt = base / 'receipt.json'
            receipt.write_text(json.dumps(value))
            program = os.environ.get('BTPS_EVIDENCE_ANCESTOR_PROGRAM',
                                     str(ROOT / 'scripts/audit_btps_execution_receipt.py'))
            run = subprocess.run(
                [sys.executable, '-B', '-c', WORKER, program, str(evidence), str(receipt), mode],
                capture_output=True, text=True, timeout=20,
            )
            report = json.loads(run.stdout)
            obs = json.loads(run.stderr)
            self.assertGreater(obs['pid'], 0)
            self.assertEqual(obs['changed'], mode != 'filesystem-root')
            self.assertEqual(obs['parent_is_symlink'], mode != 'filesystem-root')
            self.assertEqual(report['gate_denominator'], 14)
            self.assertEqual(report['release_gate'], 'BLOCK')
            self.assertEqual(report['execution_authentication'], 'NOT_PERFORMED')
            return run.returncode, report

    def test_initial_evidence_open_does_not_read_through_swapped_ancestor(self):
        code, report = self.observe('initial')
        self.assertEqual(report['artifact_files_checked'], 0, 'files were read from a substituted evidence root')
        self.assertEqual(report['problems'], ['EVIDENCE_ROOT_UNAVAILABLE'])
        self.assertEqual(code, 2)

    def test_recheck_rejects_ancestor_symlink_back_to_same_evidence_inode(self):
        code, report = self.observe('recheck')
        self.assertEqual(code, 2)
        self.assertEqual(report['artifact_files_checked'], 14)
        self.assertEqual(report['problems'], ['EVIDENCE_ROOT_UNAVAILABLE_AFTER_READ'])

    def test_filesystem_root_remains_supported_for_explicit_artifact_paths(self):
        code, report = self.observe('filesystem-root')
        self.assertEqual(code, 0)
        self.assertEqual(report['artifact_files_checked'], 14)
        self.assertEqual(report['structural_result'], 'ELIGIBLE_FOR_INDEPENDENT_REVIEW')
