"""Synthetic structure controls only: no native/human/independent acceptance."""
import copy
import csv
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = Path('/Users/stephen/Downloads/BTPS-Complete-Codex-Skills-v1.1.0.zip')
sys.path.insert(0, str(ROOT / 'scripts'))


def source_documents():
    with zipfile.ZipFile(ARCHIVE) as archive:
        template = json.loads(archive.read(next(n for n in archive.namelist() if n.endswith('run-receipt.template.json'))))
        raw = archive.read(next(n for n in archive.namelist() if n.endswith('templates/gate-register.csv')))
        scopes = {r['gate_id']: r['required_scope'] for r in csv.DictReader(io.StringIO(raw.decode()))}
    return template, scopes


def structure_fixture(root):
    receipt, scopes = source_documents()
    receipt.update(kind='ACTUAL_EXECUTION_RECEIPT', candidate_commit='1' * 40,
                   repositories={k: '1' * 40 for k in ['backend', 'web', 'admin']},
                   ci_run_url='https://ci.example.invalid/structural-control')
    receipt['environment'].update(database='btps_kae_nic02_test', pg_version='17.5',
                                  project_id='structure-only', branch_id='local-fixture', isolated_confirmed=True)
    for gate in receipt['gates']:
        name = gate['id'] + '.txt'
        raw = ('Synthetic structure control, NOT runtime evidence: ' + gate['id']).encode()
        (root / name).write_bytes(raw)
        gate.update(status='PASS', scope=scopes[gate['id']], command='synthetic-structure-control',
                    exit_code=0, candidate_commit=receipt['candidate_commit'],
                    start_utc='2026-12-01T00:00:00Z', end_utc='2026-12-01T00:00:01Z',
                    artifacts=[{'path': name, 'sha256': hashlib.sha256(raw).hexdigest(), 'byte_count': len(raw)}])
    receipt['human'].update(content_approved_slots=4135, blind_evaluated_slots=200,
                            oracle_sha256='a' * 64, thresholds_approved=True)
    receipt['independent_acceptance'] = {k: 'synthetic-structure-control' for k in receipt['independent_acceptance']}
    return receipt


class EntrypointTests(unittest.TestCase):
    def test_real_cli_checks_bytes_without_authenticating_submitted_claims(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            receipt = root / 'receipt.json'
            receipt.write_text(json.dumps(structure_fixture(root)))
            run = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/audit_btps_execution_receipt.py'),
                                  str(receipt), '--evidence-root', str(root)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stderr)
            result = json.loads(run.stdout)
            self.assertEqual(result['structural_result'], 'ELIGIBLE_FOR_INDEPENDENT_REVIEW')
            self.assertEqual(result['release_gate'], 'BLOCK')
            self.assertEqual(result['execution_authentication'], 'NOT_PERFORMED')
            self.assertEqual(result['identity_authentication'], 'NOT_PERFORMED')
            self.assertEqual(result['production_certification'], 'NOT_CERTIFIED_BY_THIS_TOOL')


class ReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.subject = importlib.import_module('audit_btps_execution_receipt')

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name).resolve()
        self.root = self.directory / 'evidence'
        self.root.mkdir()
        self.receipt = structure_fixture(self.root)

    def check(self, receipt=None):
        return self.subject.check(self.receipt if receipt is None else receipt, self.root)

    def blocked(self):
        result = self.check()
        self.assertEqual(result['structural_result'], 'BLOCK')
        self.assertTrue(result['problems'])
        self.assertEqual(result['release_gate'], 'BLOCK')
        return result

    def test_exact_source14_scope_registry(self):
        _, scopes = source_documents()
        self.assertEqual(self.subject.REQUIRED, scopes)
        self.assertEqual(len(scopes), 14)

    def test_template_stays_blocked_and_unapproved(self):
        template, _ = source_documents()
        result = self.check(template)
        self.assertEqual(result['structural_result'], 'BLOCK')
        self.assertEqual(template['human']['content_approved_slots'], 0)
        self.assertEqual(result['identity_authentication'], 'NOT_PERFORMED')

    def test_complete_structure_observes_actual_byte_counts(self):
        result = self.check()
        self.assertEqual(result['structural_result'], 'ELIGIBLE_FOR_INDEPENDENT_REVIEW')
        self.assertEqual(result['gate_denominator'], 14)
        self.assertEqual(result['artifact_files_checked'], 14)
        self.assertEqual(result['artifact_bytes_checked'], sum(p.stat().st_size for p in self.root.iterdir()))
        self.assertEqual(result['execution_authentication'], 'NOT_PERFORMED')

    def test_missing_duplicate_and_unknown_gate_never_shrink_denominator(self):
        baseline = copy.deepcopy(self.receipt)
        for gates in [baseline['gates'][:-1], baseline['gates'] + [baseline['gates'][0]],
                      baseline['gates'][:-1] + [dict(baseline['gates'][0])]]:
            self.receipt = copy.deepcopy(baseline)
            self.receipt['gates'] = gates
            self.assertEqual(self.blocked()['gate_denominator'], 14)
        self.receipt = copy.deepcopy(baseline)
        self.receipt['gates'][0]['id'] = 'R2-01'
        self.blocked()

    def test_wrong_scope_and_nonpass_states_fail_closed(self):
        baseline = copy.deepcopy(self.receipt)
        for field, value in [('scope', 'STATIC_SOURCE'), ('status', 'NOT_RUN'),
                             ('status', 'BLOCKED'), ('status', 'FAIL'), ('status', None)]:
            self.receipt = copy.deepcopy(baseline)
            self.receipt['gates'][2][field] = value
            self.blocked()

    def test_boolean_or_missing_exit_cannot_mean_zero(self):
        for value in [False, True, None, '0', 0.0, 1, -1]:
            self.receipt['gates'][0]['exit_code'] = value
            self.blocked()

    def test_candidate_and_repository_binding(self):
        baseline = copy.deepcopy(self.receipt)
        for edit in [('candidate_commit', 'f' * 40), ('candidate_commit', None)]:
            self.receipt = copy.deepcopy(baseline)
            self.receipt['gates'][0][edit[0]] = edit[1]
            self.blocked()
        self.receipt = copy.deepcopy(baseline)
        self.receipt['repositories']['backend'] = 'f' * 40
        self.blocked()

    def test_utc_and_order_are_validated(self):
        for value in ['2026-12-01T00:00:00', '2026-12-01T00:00:00+02:00',
                      '2026-13-01T00:00:00Z', '', None, True, '2026-12-02T00:00:00Z']:
            self.receipt['gates'][0]['start_utc'] = value
            self.blocked()

    def test_environment_and_claim_metadata_types(self):
        baseline = copy.deepcopy(self.receipt)
        for key, value in [('isolated_confirmed', 1), ('database', 'production'),
                           ('pg_version', '17.unknown'), ('project_id', ''), ('branch_id', False)]:
            self.receipt = copy.deepcopy(baseline)
            self.receipt['environment'][key] = value
            self.blocked()

    def test_human_counts_never_accept_coercion_or_wrong_denominators(self):
        baseline = copy.deepcopy(self.receipt)
        for key, value in [('content_approved_slots', '4135'), ('content_approved_slots', 0),
                           ('blind_evaluated_slots', 199), ('thresholds_approved', 1), ('oracle_sha256', None)]:
            self.receipt = copy.deepcopy(baseline)
            self.receipt['human'][key] = value
            self.blocked()

    def test_missing_independent_metadata_and_auto_release_rejected(self):
        self.receipt['independent_acceptance']['reviewer'] = True
        self.blocked()
        self.receipt['independent_acceptance']['reviewer'] = 'synthetic-structure-control'
        self.receipt['release_gate'] = 'ALLOW'
        self.blocked()

    def test_ci_reference_rejects_credentials_spaces_and_invalid_ports(self):
        for url in ['http://ci.example.invalid/run', 'https://user:secret@ci.example.invalid/run',
                    'https://ci example.invalid/run', 'https://ci.example.invalid:bad/run',
                    'https://ci.example.invalid:0/run', 'https://ci.example.invalid:65536/run']:
            with self.subTest(url=url):
                self.receipt['ci_run_url'] = url
                self.assertIn('CI_REFERENCE_REQUIRED', self.blocked()['problems'])

    def test_real_file_hash_and_declared_size_must_match(self):
        artifact = self.receipt['gates'][0]['artifacts'][0]
        (self.root / artifact['path']).write_bytes(b'changed')
        self.blocked()
        artifact['sha256'] = hashlib.sha256(b'changed').hexdigest()
        artifact['byte_count'] = True
        self.blocked()

    def test_path_escape_absolute_and_noncanonical_paths(self):
        for value in ['../outside.txt', str(self.directory / 'outside.txt'), './R1-01.txt',
                      'dir/../R1-01.txt', 'a\\b', '']:
            self.receipt['gates'][0]['artifacts'][0]['path'] = value
            self.blocked()

    def test_file_and_directory_symlinks_are_rejected(self):
        outside = self.directory / 'outside.txt'
        outside.write_bytes(b'synthetic-owned-outside')
        (self.root / 'linked').symlink_to(outside)
        self.receipt['gates'][0]['artifacts'][0]['path'] = 'linked'
        self.blocked()
        (self.root / 'linked-dir').symlink_to(self.directory, target_is_directory=True)
        self.receipt['gates'][0]['artifacts'][0]['path'] = 'linked-dir/outside.txt'
        self.blocked()

    def test_missing_nonregular_and_oversized_artifacts(self):
        artifact = self.receipt['gates'][0]['artifacts'][0]
        artifact['path'] = 'missing'
        self.blocked()
        os.mkfifo(self.root / 'fifo')
        artifact['path'] = 'fifo'
        self.blocked()
        artifact['path'] = 'large'
        with (self.root / 'large').open('wb') as stream:
            stream.truncate(self.subject.MAX_ARTIFACT_BYTES + 1)
        self.blocked()

    def test_malformed_container_shapes_do_not_crash_or_pass(self):
        for value in [None, [], True, 'receipt']:
            self.assertEqual(self.subject.check(value, self.root)['structural_result'], 'BLOCK')
        for key in ['environment', 'repositories', 'human', 'independent_acceptance', 'gates']:
            changed = copy.deepcopy(self.receipt)
            changed[key] = True
            self.assertEqual(self.check(changed)['structural_result'], 'BLOCK')
        self.receipt['gates'][0]['artifacts'] = [None]
        self.blocked()

    def test_strict_json_rejects_duplicate_keys_nonfinite_and_oversize(self):
        path = self.directory / 'input.json'
        for raw in [b'{"phase":1,"phase":2}', b'{"number":NaN}', b'not json', b'\xff']:
            path.write_bytes(raw)
            with self.assertRaises(ValueError): self.subject.load_receipt(path)
        with path.open('wb') as stream:
            stream.truncate(self.subject.MAX_RECEIPT_BYTES + 1)
        with self.assertRaises(ValueError): self.subject.load_receipt(path)

    def test_shared_file_is_counted_once_and_reference_budget_is_bounded(self):
        artifact = copy.deepcopy(self.receipt['gates'][0]['artifacts'][0])
        for gate in self.receipt['gates']:
            gate['artifacts'] = [copy.deepcopy(artifact)]
        result = self.check()
        self.assertEqual(result['structural_result'], 'ELIGIBLE_FOR_INDEPENDENT_REVIEW')
        self.assertEqual(result['artifact_files_checked'], 1)
        self.assertEqual(result['artifact_bytes_checked'], artifact['byte_count'])
        self.receipt['gates'][0]['artifacts'] *= self.subject.MAX_ARTIFACT_REFERENCES + 1
        self.assertIn('ARTIFACT_REFERENCE_LIMIT', self.blocked()['problems'])

    def test_real_sparse_files_cannot_exceed_aggregate_read_budget(self):
        size = self.subject.MAX_ARTIFACT_BYTES
        digest = hashlib.sha256(b'\0' * size).hexdigest()
        count = self.subject.MAX_TOTAL_BYTES // size + 1
        for gate in self.receipt['gates'][:count]:
            artifact = gate['artifacts'][0]
            with (self.root / artifact['path']).open('wb') as stream:
                stream.truncate(size)
            artifact.update(sha256=digest, byte_count=size)
        result = self.blocked()
        self.assertLessEqual(result['artifact_bytes_checked'], self.subject.MAX_TOTAL_BYTES)

    def test_bad_receipt_cli_rejects_without_echoing_payload(self):
        path = self.directory / 'bad.json'
        marker = 'synthetic-private-marker'
        path.write_text('{"' + marker + '":1,"' + marker + '":2}')
        run = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/audit_btps_execution_receipt.py'),
                              str(path), '--evidence-root', str(self.root)],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(json.loads(run.stdout)['structural_result'], 'BLOCK')
        self.assertNotIn(marker, run.stdout + run.stderr)


if __name__ == '__main__':
    unittest.main()
