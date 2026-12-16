"""Replay custody and exact ACL witnesses from a genuine local PG17 observation."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROGRAM = Path(__file__).resolve().parents[1] / 'audit_btps_r1_02_evidence.py'
COMMIT = '09250e98c0bea690fb63d4ec39a33ce0db6cc5c8'
CHECKPOINT_SHA = '90a1f39e8fe34d63f0fb6a5880c180c4752dc0cb1a06f41ccfb7bed1ed0b9174'


class ColumnAclEvidenceTest(unittest.TestCase):
    def setUp(self):
        fixture = Path(os.environ['BTPS_R1_02_ACL_FIXTURE'])
        directory = tempfile.TemporaryDirectory(prefix='btps-acl-evidence-')
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.checkpoint = root / 'checkpoint.json'
        shutil.copyfile(fixture / 'checkpoint.json', self.checkpoint)
        self.origin = fixture / 'native-green-39374c2b'
        self.native = root / 'portable-native'
        shutil.copytree(self.origin, self.native)

    def cli(self, *, pin=CHECKPOINT_SHA, commit=COMMIT):
        command = [sys.executable, '-B']
        coverage_file = os.environ.get('BTPS_R1_02_EVIDENCE_COVERAGE')
        if coverage_file:
            command += ['-m', 'coverage', 'run', '--parallel-mode', '--data-file', coverage_file,
                        '--include', str(PROGRAM)]
        result = subprocess.run([
            *command, str(PROGRAM), '--checkpoint', str(self.checkpoint),
            '--column-acl-native-directory', str(self.native), '--checkpoint-sha256', pin,
            '--candidate-commit', commit,
        ], capture_output=True, text=True, timeout=15)
        self.assertTrue(result.stdout, result.stderr)
        return result.returncode, json.loads(result.stdout)

    @staticmethod
    def retag(entries, origin, current):
        ref = next(row for row in entries if row['path'] == str(origin))
        raw = current.read_bytes()
        ref.update(sha256=hashlib.sha256(raw).hexdigest(), byte_count=len(raw))
        return ref['sha256']

    def write_worker_and_repin(self, worker):
        worker_path = self.native / 'worker-result.json'
        worker_path.write_text(json.dumps(worker), encoding='utf-8')
        native_path = self.native / 'receipt.json'
        native = json.loads(native_path.read_bytes())
        self.retag(native['artifacts'], self.origin / worker_path.name, worker_path)
        native_path.write_text(json.dumps(native), encoding='utf-8')
        checkpoint = json.loads(self.checkpoint.read_bytes())
        self.retag(checkpoint['evidence'], self.origin / native_path.name, native_path)
        self.checkpoint.write_text(json.dumps(checkpoint), encoding='utf-8')
        return hashlib.sha256(self.checkpoint.read_bytes()).hexdigest()

    def test_relocated_six_case_observation_is_bound_to_the_commit(self):
        code, result = self.cli()
        self.assertEqual(code, 0)
        self.assertEqual(result['status'], 'LOCAL_R1_02_COLUMN_ACL_EVIDENCE_RECONCILED')
        self.assertEqual(result['candidate_commit'], COMMIT)
        self.assertEqual(result['column_grant_rejections_verified'], 6)
        self.assertTrue(result['post_revoke_row_sets_verified'])
        self.assertEqual(result['full_r1_02_acceptance'], 'NOT_RUN')
        self.assertEqual(result['independent_acceptance'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')

    def test_evidence_for_another_commit_is_rejected(self):
        code, result = self.cli(commit='0' * 40)
        self.assertEqual((code, result['reason']), (2, 'INVALID_CHECKPOINT_SCOPE'))

    def test_changed_case_log_breaks_the_native_receipt_pin(self):
        log = self.native / 'column-asset_draft.log'
        log.write_bytes(log.read_bytes() + b' ')
        code, result = self.cli()
        self.assertEqual((code, result['reason']), (2, 'ARTIFACT_BYTES_DO_NOT_MATCH_PIN'))

    def test_identical_symlinked_case_log_is_rejected(self):
        log = self.native / 'column-asset_draft.log'
        log.unlink()
        log.symlink_to(self.origin / log.name)
        code, result = self.cli()
        self.assertEqual((code, result['reason']), (2, 'INVALID_LOCAL_EVIDENCE'))

    def test_rehashed_duplicate_grant_cannot_replace_a_relation(self):
        worker = json.loads((self.native / 'worker-result.json').read_bytes())
        worker['column_grant_cases'][1] = worker['column_grant_cases'][0]
        code, result = self.cli(pin=self.write_worker_and_repin(worker))
        self.assertEqual((code, result['reason']), (2, 'INVALID_COLUMN_ACL_CASE_SET'))

    def test_rehashed_worker_must_join_post_revoke_rows_to_control(self):
        worker = json.loads((self.native / 'worker-result.json').read_bytes())
        worker['post_revoke_row_sets']['governance'] = '0' * 64
        code, result = self.cli(pin=self.write_worker_and_repin(worker))
        self.assertEqual((code, result['reason']), (2, 'ACL_REVOCATION_READBACK_MISMATCH'))
