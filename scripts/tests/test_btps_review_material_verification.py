"""Source-bound checks of actual and self-consistently tampered local bundles."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import struct
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import prepare_btps_review_materials as materials


class ReviewMaterialVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Path(os.environ['BTPS_V110_ARCHIVE'])
        cls.recovered = Path(os.environ['BTPS_RECOVERED_EXPORT'])
        cls.bundle = Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110/source14-review-materials-20261212/btps-r1-review-materials.zip')
        cls.commit = 'a32a1a5e39490d116cf7ad1999254cc0214ad9b6'
        with zipfile.ZipFile(cls.bundle) as z:
            cls.infos = {i.filename: i for i in z.infolist()}
            cls.original = {n: z.read(n) for n in z.namelist()}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()

    def write_changed(self, change, *, name='changed.zip', special=None):
        rows = dict(self.original)
        change(rows)
        manifest = json.loads(rows['manifest.json'])
        manifest['files'] = [{'path': n, 'sha256': hashlib.sha256(raw).hexdigest(), 'byte_count': len(raw)}
                             for n, raw in sorted(rows.items()) if n != 'manifest.json']
        rows['manifest.json'] = materials._json(manifest)
        output = self.base / name
        with zipfile.ZipFile(output, 'w') as z:
            for n, raw in rows.items():
                info = self.infos.get(n, zipfile.ZipInfo(n))
                if special == 'symlink' and n == next(k for k in rows if k.startswith('assets/')):
                    info = zipfile.ZipInfo(n)
                    info.create_system = 3
                    info.external_attr = 0o120777 << 16
                elif special == 'unsupported' and n == next(k for k in rows if k.startswith('assets/')):
                    info = zipfile.ZipInfo(n)
                    info.create_system = 3
                    info.external_attr = 0o100600 << 16
                    info.compress_type = zipfile.ZIP_BZIP2
                z.writestr(info, raw)
            if special == 'duplicate':
                z.writestr('manifest.json', rows['manifest.json'])
        if special in {'encrypted', 'expanded'}:
            with zipfile.ZipFile(output) as z:
                central, local = z.start_dir, z.infolist()[0].header_offset
            raw = bytearray(output.read_bytes())
            if special == 'encrypted':
                struct.pack_into('<H', raw, central + 8, struct.unpack_from('<H', raw, central + 8)[0] | 1)
                struct.pack_into('<H', raw, local + 6, struct.unpack_from('<H', raw, local + 6)[0] | 1)
            else:
                struct.pack_into('<I', raw, central + 24, materials.MAX_BUNDLE_BYTES + 1)
                struct.pack_into('<I', raw, local + 22, materials.MAX_BUNDLE_BYTES + 1)
            output.write_bytes(raw)
        return output

    def verify(self, bundle=None, **kwargs):
        return materials.verify(kwargs.get('archive', self.archive), kwargs.get('recovered', self.recovered),
                                bundle or self.bundle, kwargs.get('candidate', self.commit))

    def test_existing_prepared_bundle_matches_source_without_approval(self):
        before = self.bundle.read_bytes()
        result = self.verify()
        self.assertEqual(result['status'], 'LOCAL_REVIEW_MATERIALS_MATCHED_SOURCE')
        self.assertEqual(result['verified_assets'], 827)
        self.assertEqual(result['verified_review_slots'], 4135)
        self.assertEqual(result['human_approved_slots'], 0)
        self.assertEqual(result['native_execution'], 'NOT_RUN')
        self.assertEqual(result['independent_verification'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')
        self.assertEqual(self.bundle.read_bytes(), before)

    def test_refactored_producer_retains_original_bundle_bytes(self):
        output = self.base / 'reproduced.zip'
        materials.prepare(self.archive, self.recovered, output, self.commit)
        self.assertEqual(output.read_bytes(), self.bundle.read_bytes())
        self.verify(output)

    def test_forged_role_approval_is_rejected_after_hash_rebinding(self):
        def change(rows):
            name = next(n for n in rows if n.startswith('roles/'))
            value = json.loads(rows[name])
            value['human_approved_slots'] = 827
            value['orders'][0].update(reviewer_id='owned-forged-reviewer', decision='APPROVED', evidence_receipt_id='forged')
            rows[name] = materials._json(value)
        with self.assertRaises(ValueError):
            self.verify(self.write_changed(change))

    def test_source_change_is_rejected_even_with_consistent_new_hashes(self):
        def change(rows):
            name = next(n for n in rows if n.startswith('assets/'))
            value = json.loads(rows[name])
            value['payload']['title'] = 'owned altered source title'
            canonical = json.dumps({k: v for k, v in value['payload'].items() if k != 'content_sha256'},
                                   ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
            digest = hashlib.sha256(canonical).hexdigest()
            value['payload']['content_sha256'] = digest
            value['source_content_sha256'] = digest
            rows[name] = materials._json(value)
            for role in [n for n in rows if n.startswith('roles/')]:
                data = json.loads(rows[role])
                for order in data['orders']:
                    if order['asset_path'] == name:
                        order.update(content_sha256=digest, asset_file_sha256=hashlib.sha256(rows[name]).hexdigest(),
                                     asset_file_byte_count=len(rows[name]))
                rows[role] = materials._json(data)
        with self.assertRaises(ValueError):
            self.verify(self.write_changed(change))

    def test_cross_asset_and_stale_version_joins_are_rejected(self):
        for mode in ['cross', 'stale']:
            def change(rows):
                name = next(n for n in rows if n.startswith('roles/'))
                data = json.loads(rows[name])
                if mode == 'cross':
                    for field in ['asset_path', 'asset_file_sha256', 'asset_file_byte_count']:
                        data['orders'][0][field] = data['orders'][1][field]
                else:
                    data['orders'][0]['version'] = '999'
                rows[name] = materials._json(data)
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.verify(self.write_changed(change, name=mode + '.zip'))

    def test_missing_duplicate_unsafe_and_symlink_members_are_rejected(self):
        for mode in ['missing', 'duplicate', 'escape', 'symlink', 'unsupported', 'encrypted', 'expanded']:
            def change(rows):
                if mode == 'missing':
                    del rows[next(n for n in rows if n.startswith('assets/'))]
                elif mode == 'escape':
                    rows['../owned-escape.json'] = b'{}'
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.verify(self.write_changed(change, name=mode + '.zip', special=mode))
        self.assertFalse((self.base.parent / 'owned-escape.json').exists())

    def test_duplicate_json_keys_and_manifest_authority_claims_are_rejected(self):
        def duplicate(rows):
            name = next(n for n in rows if n.startswith('roles/'))
            raw = rows[name]
            rows[name] = raw.replace(b'"human_approved_slots":0', b'"human_approved_slots":1,"human_approved_slots":0', 1)
            self.assertNotEqual(rows[name], raw)
        def claim(rows):
            value = json.loads(rows['manifest.json'])
            value.update(human_approved_slots=4135, release_gate='PASS')
            rows['manifest.json'] = materials._json(value)
        for i, change in enumerate([duplicate, claim]):
            with self.subTest(i=i), self.assertRaises(ValueError):
                self.verify(self.write_changed(change, name=str(i) + '.zip'))

    def test_wrong_candidate_or_source_is_rejected(self):
        with self.assertRaises(ValueError):
            self.verify(candidate='0' * 40)
        with self.assertRaises(ValueError):
            self.verify(candidate='invalid')
        changed = self.base / 'recovered.json'
        data = json.loads(self.recovered.read_bytes())
        data['rows'][0]['payload']['title'] = 'owned changed recovery'
        changed.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            self.verify(recovered=changed)

    def test_actual_readonly_cli_action_verifies_existing_bundle(self):
        prefix = [sys.executable, '-B']
        if os.environ.get('BTPS_MATERIALS_COVERAGE'):
            prefix += ['-m', 'coverage', 'run', '--parallel-mode', '--data-file',
                       os.environ['BTPS_MATERIALS_COVERAGE'], '--include', str(ROOT / 'scripts/prepare_btps_review_materials.py')]
        command = prefix + [str(ROOT / 'scripts/prepare_btps_review_materials.py'), '--archive', str(self.archive),
                            '--recovered-export', str(self.recovered), '--candidate-commit', self.commit,
                            '--verify-bundle', str(self.bundle)]
        run = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['verified_assets'], 827)
        self.assertEqual(result['release_gate'], 'BLOCK')
        self.assertEqual(list(self.base.iterdir()), [])
        def claim(rows):
            value = json.loads(rows['manifest.json'])
            value['release_gate'] = 'PASS'
            rows['manifest.json'] = materials._json(value)
        changed = self.write_changed(claim)
        command[-1] = str(changed)
        before = set(self.base.iterdir())
        run = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 1)
        self.assertEqual(json.loads(run.stderr), {'status': 'REJECTED', 'release_gate': 'BLOCK', 'human_approved_slots': 0})
        self.assertEqual(set(self.base.iterdir()), before)

    def test_symlink_fifo_and_oversized_bundle_inputs_fail_closed(self):
        link = self.base / 'link.zip'
        link.symlink_to(self.bundle)
        with self.assertRaises((OSError, ValueError)):
            self.verify(link)
        large = self.base / 'large.zip'
        with large.open('wb') as f:
            f.truncate(materials.MAX_BUNDLE_BYTES + 1)
        with self.assertRaises(ValueError):
            self.verify(large)
        fifo = self.base / 'fifo.zip'
        os.mkfifo(fifo)
        code = ('import sys;sys.path.insert(0,sys.argv[1]);from prepare_btps_review_materials import verify;'
                'verify(sys.argv[2],sys.argv[3],sys.argv[4],sys.argv[5])')
        run = subprocess.run([sys.executable, '-B', '-c', code, str(ROOT / 'scripts'), str(self.archive),
                              str(self.recovered), str(fifo), self.commit], capture_output=True, text=True, timeout=3)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('BUNDLE_REGULAR_FILE_REQUIRED', run.stderr)
        unstable = self.base / 'unstable.zip'
        unstable.write_bytes(self.bundle.read_bytes())
        worker = r'''
import json, os, pathlib, sys
sys.path.insert(0, sys.argv[1])
from prepare_btps_review_materials import _bundle_bytes
target = pathlib.Path(sys.argv[2])
triggered = False
def change(frame, event, function):
    global triggered
    if event == 'c_call' and getattr(function, '__name__', None) == 'read' and not triggered:
        triggered = True
        with target.open('ab') as stream:
            stream.write(b'owned changed bytes')
sys.setprofile(change)
try:
    _bundle_bytes(target)
except ValueError as error:
    print(json.dumps({'pid':os.getpid(), 'triggered':triggered, 'reason':str(error)}))
else:
    raise AssertionError('Changed bundle was accepted')
finally:
    sys.setprofile(None)
'''
        run = subprocess.run([sys.executable, '-B', '-c', worker, str(ROOT / 'scripts'), str(unstable)],
                             capture_output=True, text=True, timeout=5)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        print('BUNDLE_CHANGE_CONTROL ' + json.dumps(result), flush=True)
        self.assertTrue(result['triggered'])
        self.assertGreater(result['pid'], 0)
        self.assertEqual(result['reason'], 'BUNDLE_CHANGED_WHILE_READING')
