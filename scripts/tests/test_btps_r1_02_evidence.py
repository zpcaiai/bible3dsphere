"""Verify relocation and rejection against the observed R1-02 native evidence."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))

from audit_btps_r1_02_evidence import FRESH, HEALTHY, HELD, HELD_STDERR

COMMIT = '11767ef2bf1b52b6c5f612ce0d7d8043f41de7ad'
CHECKPOINT_SHA = 'e6a1af69230a28b0f06ab223a8f9caee15141861cbb7249652f07eecda5a3ff7'
ARTIFACTS = ('receipt.json', 'worker-result.json', HEALTHY, HELD, HELD_STDERR, FRESH)


class EvidenceReconciliationTest(unittest.TestCase):
    def setUp(self):
        self.fixture = Path(os.environ['BTPS_R1_02_EVIDENCE_FIXTURE'])
        directory = tempfile.TemporaryDirectory(prefix='btps-r1-02-evidence-')
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.checkpoint = root / 'checkpoint.json'
        self.native = root / 'relocated-native'
        self.native.mkdir()
        shutil.copyfile(self.fixture / 'checkpoint.json', self.checkpoint)
        for name in ARTIFACTS:
            shutil.copyfile(self.fixture / 'native-7ba6a64f' / name, self.native / name)

    def cli(self, *, pin=CHECKPOINT_SHA, commit=COMMIT):
        command = [sys.executable, '-B']
        program = ROOT / 'scripts/audit_btps_r1_02_evidence.py'
        coverage_file = os.environ.get('BTPS_R1_02_EVIDENCE_COVERAGE')
        if coverage_file:
            command += ['-m', 'coverage', 'run', '--parallel-mode',
                        '--data-file', coverage_file, '--include', str(program)]
        result = subprocess.run([
            *command, str(program),
            '--checkpoint', str(self.checkpoint), '--native-directory', str(self.native),
            '--checkpoint-sha256', pin, '--candidate-commit', commit,
        ], capture_output=True, text=True, timeout=15)
        return result.returncode, json.loads(result.stdout)

    def test_relocated_genuine_bytes_reconcile_at_the_local_boundary(self):
        code, result = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(result['status'], 'LOCAL_R1_02_EVIDENCE_RECONCILED')
        self.assertEqual(result['native_files_verified'], len(ARTIFACTS))
        self.assertEqual(len(set(result['held_reader_pids'])), 2)
        self.assertTrue(result['fresh_snapshot_rejection_verified'])
        self.assertEqual(result['independent_acceptance'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')

    def test_checkpoint_bytes_must_match_the_separate_pin(self):
        self.checkpoint.write_bytes(self.checkpoint.read_bytes() + b' ')
        code, result = self.cli()
        self.assertEqual((code, result['reason']), (2, 'CHECKPOINT_SHA256_MISMATCH'))

    def test_receipt_cannot_move_to_a_different_candidate(self):
        code, result = self.cli(commit='0' * 40)
        self.assertEqual((code, result['reason']), (2, 'INVALID_CHECKPOINT_SCOPE'))

    def test_altered_fresh_snapshot_bytes_block(self):
        changed = self.native / FRESH
        changed.write_bytes(changed.read_bytes() + b' ')
        code, result = self.cli()
        self.assertEqual((code, result['reason']), (2, 'ARTIFACT_BYTES_DO_NOT_MATCH_PIN'))

    def test_held_snapshot_symlink_cannot_supply_bytes(self):
        path = self.native / HELD
        path.unlink()
        path.symlink_to(self.fixture / 'native-7ba6a64f' / HELD)
        code, result = self.cli()
        self.assertEqual((code, result['reason']), (2, 'INVALID_LOCAL_EVIDENCE'))

    def test_consistently_rehashed_witness_still_requires_an_observed_waiting_reader(self):
        def retag(entries, path):
            raw = path.read_bytes()
            matches = [row for row in entries if Path(row['path']).name == path.name
                       and Path(row['path']).parent.name == 'native-7ba6a64f']
            self.assertEqual(len(matches), 1)
            matches[0].update(sha256=hashlib.sha256(raw).hexdigest(), byte_count=len(raw))

        checkpoint = json.loads(self.checkpoint.read_bytes())
        worker_path = self.native / 'worker-result.json'
        receipt_path = self.native / 'receipt.json'
        worker = json.loads(worker_path.read_bytes())
        receipt = json.loads(receipt_path.read_bytes())
        wrong_pid = max(worker['concurrent_commit']['reader_pids']) + 1
        for obj in (checkpoint, worker):
            obj['concurrent_commit']['wait_pid'] = wrong_pid
        worker_path.write_text(json.dumps(worker), encoding='utf-8')
        retag(receipt['artifacts'], worker_path)
        receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
        retag(checkpoint['evidence'], worker_path)
        retag(checkpoint['evidence'], receipt_path)
        self.checkpoint.write_text(json.dumps(checkpoint), encoding='utf-8')
        code, result = self.cli(pin=hashlib.sha256(self.checkpoint.read_bytes()).hexdigest())
        self.assertEqual((code, result['reason']), (2, 'CONCURRENT_COMMIT_WITNESS_MISMATCH'))
