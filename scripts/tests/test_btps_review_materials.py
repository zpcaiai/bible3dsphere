"""Actual pinned-source review-material export; no approvals or provider calls."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import run_btps_qualification_automation as loader


class ReviewMaterialsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Path(os.environ['BTPS_V110_ARCHIVE'])
        cls.recovered = Path(os.environ['BTPS_RECOVERED_EXPORT'])
        cls.commit = 'a32a1a5e39490d116cf7ad1999254cc0214ad9b6'
        cls.meta, cls.latest = loader.load_all_latest_payloads(cls.archive, cls.recovered)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.output = self.base / 'materials.zip'

    def prepare(self, **kwargs):
        module = importlib.import_module('prepare_btps_review_materials')
        return module.prepare(self.archive, self.recovered, kwargs.get('output', self.output),
                              kwargs.get('candidate', self.commit))

    def test_complete_bundle_binds827_assets_and4135_pending_role_slots(self):
        result = self.prepare()
        self.assertEqual(result['status'], 'PREPARED_UNASSIGNED_REVIEW_MATERIALS')
        self.assertEqual(result['human_approved_slots'], 0)
        self.assertFalse(result['database_connection_performed'])
        self.assertFalse(result['source_programs_executed'])
        self.assertEqual(result['native_execution'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')
        self.assertEqual(hashlib.sha256(self.output.read_bytes()).hexdigest(), result['bundle_sha256'])
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        with zipfile.ZipFile(self.output) as bundle:
            manifest = json.loads(bundle.read('manifest.json'))
            self.assertEqual(manifest['source_versions_audited'], 857)
            self.assertEqual(manifest['prepared_assets'], 827)
            self.assertEqual(manifest['prepared_review_slots'], 4135)
            self.assertEqual(manifest['archive_input_sha256'], hashlib.sha256(self.archive.read_bytes()).hexdigest())
            self.assertEqual(manifest['recovered_input_sha256'], hashlib.sha256(self.recovered.read_bytes()).hexdigest())
            self.assertEqual(manifest['native_execution'], 'NOT_RUN')
            self.assertEqual(len(bundle.namelist()), 833)
            self.assertEqual(len(bundle.namelist()), len(set(bundle.namelist())))
            files = {r['path']: r for r in manifest['files']}
            self.assertEqual(set(files) | {'manifest.json'}, set(bundle.namelist()))
            assets = {}
            slots = set()
            for name, row in files.items():
                raw = bundle.read(name)
                self.assertEqual(len(raw), row['byte_count'])
                self.assertEqual(hashlib.sha256(raw).hexdigest(), row['sha256'])
                value = json.loads(raw)
                if name.startswith('assets/'):
                    logical = value['asset_kind'], value['asset_id']
                    self.assertNotIn(logical, assets)
                    version, digest, payload = self.latest[logical]
                    self.assertEqual(value['version'], version)
                    self.assertEqual(value['source_content_sha256'], digest)
                    self.assertEqual(value['payload'], payload)
                    self.assertFalse(value['publication_authority'])
                    assets[logical] = value
                else:
                    role = value['required_role']
                    self.assertIn(role, loader.FIVE_CORE_ROLES)
                    self.assertEqual(len(value['orders']), 827)
                    for order in value['orders']:
                        self.assertEqual(order['required_role'], role)
                        self.assertEqual(order['reviewer_id'], '')
                        self.assertEqual(order['decision'], 'PENDING_UNASSIGNED')
                        self.assertEqual(order['evidence_receipt_id'], '')
                        self.assertIn(order['asset_path'], files)
                        self.assertEqual(order['asset_file_sha256'], files[order['asset_path']]['sha256'])
                        self.assertEqual(order['asset_file_byte_count'], files[order['asset_path']]['byte_count'])
                        material = json.loads(bundle.read(order['asset_path']))
                        self.assertEqual((material['asset_kind'], material['asset_id'], str(material['version']),
                                          material['source_content_sha256']),
                                         (order['asset_kind'], order['asset_id'], order['version'], order['content_sha256']))
                        identity = order['asset_kind'], order['asset_id'], order['version'], role, order['content_sha256']
                        self.assertNotIn(identity, slots)
                        slots.add(identity)
            self.assertEqual(len(assets), 827)
            self.assertEqual(len(slots), 4135)
            self.assertEqual(slots, {(r['asset_kind'], r['asset_id'], r['version'], r['required_role'], r['content_sha256'])
                                     for r in self.meta['sources']['asset_orders']})
            self.assertEqual(sum(s[0] == 'cases' for s in slots), 1500)

    def test_repeated_exports_are_deterministic(self):
        self.prepare()
        second = self.base / 'second.zip'
        self.prepare(output=second)
        self.assertEqual(self.output.read_bytes(), second.read_bytes())

    def test_latest_versions_and_historical_omissions_remain_original(self):
        self.prepare()
        with zipfile.ZipFile(self.output) as bundle:
            rows = [json.loads(bundle.read(n)) for n in bundle.namelist() if n.startswith('assets/')]
        case = next(r for r in rows if (r['asset_kind'], r['asset_id']) == ('cases', 'CASE-001'))
        self.assertEqual(case['version'], 2)
        self.assertFalse(any(r['asset_kind'] == 'cases' and r['asset_id'] == 'CASE-001' and r['version'] == 1 for r in rows))
        self.assertEqual(sum('publication_allowed' not in r['payload'] for r in rows), 107)
        self.assertTrue(all(r['payload']['review_status'] == 'DRAFT' for r in rows))

    def test_invalid_candidate_and_output_paths_fail_before_export(self):
        for value in ['bad', 'A' * 40, True]:
            with self.assertRaises(ValueError):
                self.prepare(candidate=value)
        with self.assertRaises(ValueError):
            self.prepare(output=ROOT / 'forbidden-materials.zip')
        self.assertFalse(self.output.exists())

    def test_existing_and_symlink_output_are_never_overwritten(self):
        self.output.write_bytes(b'owned existing content')
        with self.assertRaises(ValueError):
            self.prepare()
        link = self.base / 'link.zip'
        link.symlink_to(self.output)
        with self.assertRaises(ValueError):
            self.prepare(output=link)
        self.assertEqual(self.output.read_bytes(), b'owned existing content')

    def test_changed_recovered_payload_cannot_enter_review_materials(self):
        module = importlib.import_module('prepare_btps_review_materials')
        data = json.loads(self.recovered.read_bytes())
        data['rows'][0]['payload']['review_status'] = 'APPROVED'
        changed = self.base / 'changed.json'
        changed.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            module.prepare(self.archive, changed, self.output, self.commit)
        self.assertFalse(self.output.exists())

    def test_altered_archive_cannot_supply_materials(self):
        module = importlib.import_module('prepare_btps_review_materials')
        changed = self.base / 'changed.zip'
        raw = self.archive.read_bytes()
        changed.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with self.assertRaises(ValueError):
            module.prepare(changed, self.recovered, self.output, self.commit)
        self.assertFalse(self.output.exists())

    def run_cli(self, *, candidate=None, output=None):
        program = os.environ.get('BTPS_MATERIALS_PROGRAM', str(ROOT / 'scripts/prepare_btps_review_materials.py'))
        command = [sys.executable, '-B']
        if os.environ.get('BTPS_MATERIALS_COVERAGE'):
            command += ['-m', 'coverage', 'run', '--parallel-mode', '--data-file',
                        os.environ['BTPS_MATERIALS_COVERAGE'], '--include', str(ROOT / 'scripts/prepare_btps_review_materials.py')]
        command += [program, '--archive', str(self.archive), '--recovered-export', str(self.recovered),
                    '--candidate-commit', candidate or self.commit, '--output', str(output or self.output)]
        return subprocess.run(command, capture_output=True, text=True, timeout=30)

    def test_actual_cli_prepares_without_human_or_database_authority(self):
        run = self.run_cli()
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['prepared_review_slots'], 4135)
        self.assertEqual(result['human_approved_slots'], 0)
        self.assertEqual(result['blind_authored_slots'], 0)
        self.assertFalse(result['publication_authority'])
        self.assertEqual(result['certification'], 'NOT_CERTIFIED')
        invalid = self.base / 'invalid.zip'
        run = self.run_cli(candidate='bad', output=invalid)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(json.loads(run.stderr), {'status': 'REJECTED', 'release_gate': 'BLOCK', 'human_approved_slots': 0})
        self.assertFalse(invalid.exists())

    def test_concurrent_output_creation_is_preserved_by_exclusive_commit(self):
        worker = r'''
import json, pathlib, sys
sys.path.insert(0, sys.argv[1])
from prepare_btps_review_materials import prepare
output = pathlib.Path(sys.argv[4])
triggered = False
def hook(event, args):
    global triggered
    if event == 'os.link' and pathlib.Path(args[1]) == output and not triggered:
        triggered = True
        output.write_bytes(b'owned concurrent file')
sys.addaudithook(hook)
try:
    prepare(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), output, sys.argv[5])
except FileExistsError:
    print(json.dumps({'triggered':triggered, 'preserved':output.read_bytes()==b'owned concurrent file'}))
else:
    raise AssertionError('Concurrent output was overwritten')
'''
        run = subprocess.run([sys.executable, '-B', '-c', worker, str(ROOT / 'scripts'),
                              str(self.archive), str(self.recovered), str(self.output), self.commit],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), {'triggered': True, 'preserved': True})
