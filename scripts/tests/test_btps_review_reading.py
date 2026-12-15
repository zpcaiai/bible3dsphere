"""Real checked-source reading companions; no reviewer or approval effects."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import prepare_btps_review_materials as source


class ReviewReadingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Path(os.environ['BTPS_V110_ARCHIVE'])
        cls.recovered = Path(os.environ['BTPS_RECOVERED_EXPORT'])
        cls.bundle = Path('/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110/source14-review-materials-20261212/btps-r1-review-materials.zip')
        cls.commit = 'a32a1a5e39490d116cf7ad1999254cc0214ad9b6'
        with zipfile.ZipFile(cls.bundle) as z:
            cls.original = {n: z.read(n) for n in z.namelist()}

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.output = self.base / 'reading.zip'

    def render(self, **kwargs):
        module = importlib.import_module('render_btps_review_materials')
        return module.render(self.archive, self.recovered, kwargs.get('bundle', self.bundle),
                             kwargs.get('output', self.output), self.commit)

    def test_all_payloads_and_role_navigation_are_exact_and_pending(self):
        result = self.render()
        self.assertEqual(result['prepared_assets'], 827)
        self.assertEqual(result['pending_review_slots'], 4135)
        self.assertEqual(result['human_approved_slots'], 0)
        with zipfile.ZipFile(self.output) as z:
            names = z.namelist()
            self.assertEqual(len(names), 834)
            manifest = json.loads(z.read('manifest.json'))
            self.assertEqual(manifest['source_bundle_sha256'], hashlib.sha256(self.bundle.read_bytes()).hexdigest())
            self.assertEqual(set(names), {r['path'] for r in manifest['files']} | {'manifest.json'})
            for row in manifest['files']:
                raw = z.read(row['path'])
                self.assertEqual(len(raw), row['byte_count'])
                self.assertEqual(hashlib.sha256(raw).hexdigest(), row['sha256'])
            missing_flags = 0
            for name, raw in self.original.items():
                if not name.startswith('assets/'):
                    continue
                packet = json.loads(raw)
                text = z.read(name.removesuffix('.json') + '.md').decode()
                blocks = re.findall(r'(?m)^(`{3,})json\n(.*?)\n\1$', text, flags=re.DOTALL)
                self.assertEqual(len(blocks), 2)
                self.assertEqual(json.loads(blocks[0][1]), {k: v for k, v in packet.items() if k != 'payload'})
                payload = json.loads(blocks[1][1])
                self.assertEqual(payload, packet['payload'])
                missing_flags += 'publication_allowed' not in payload
                self.assertNotIn('<', text)
            self.assertEqual(missing_flags, 107)
            links = []
            for name in names:
                if name.startswith('roles/'):
                    text = z.read(name).decode()
                    self.assertIn('PENDING_UNASSIGNED', text)
                    role_links = re.findall(r'\]\(\.\./(assets/[0-9a-f]{64}\.md)\)', text)
                    self.assertEqual(len(role_links), 827)
                    self.assertTrue(all(p in names for p in role_links))
                    links.extend(role_links)
            self.assertEqual(len(links), 4135)

    def test_source_bundle_is_unchanged_and_output_is_private(self):
        raw, mtime = self.bundle.read_bytes(), self.bundle.stat().st_mtime_ns
        self.render()
        self.assertEqual(self.bundle.read_bytes(), raw)
        self.assertEqual(self.bundle.stat().st_mtime_ns, mtime)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.base.iterdir()), [self.output])

    def test_reading_exports_are_deterministic(self):
        self.render()
        other = self.base / 'other.zip'
        self.render(output=other)
        self.assertEqual(self.output.read_bytes(), other.read_bytes())

    def test_literal_json_handles_backticks_html_and_table_delimiters(self):
        module = importlib.import_module('render_btps_review_materials')
        value = {'text': '```\n<script>owned & value</script>\n' + '`' * 20 + '|end'}
        text = module.literal_json(value)
        first, body, last = text.split('\n', 1)[0], text.split('\n', 1)[1].rsplit('\n', 2)[0], text.rstrip().split('\n')[-1]
        self.assertEqual(first, last + 'json')
        self.assertGreater(len(last), 20)
        self.assertEqual(json.loads(body), value)
        self.assertNotIn('<', text)
        self.assertNotIn('|', text)
        inline = module.inline_identity(['owned|<tag>', '`' * 12])
        self.assertNotIn('|', inline)
        self.assertNotIn('<', inline)

    def test_tampered_unverified_bundle_cannot_render(self):
        changed = self.base / 'changed.zip'
        with zipfile.ZipFile(self.bundle) as old, zipfile.ZipFile(changed, 'w') as new:
            for info in old.infolist():
                raw = old.read(info)
                if info.filename == 'manifest.json':
                    data = json.loads(raw)
                    data['release_gate'] = 'PASS'
                    raw = source._json(data)
                new.writestr(info, raw)
        with self.assertRaises(ValueError):
            self.render(bundle=changed)
        self.assertFalse(self.output.exists())

    def test_invalid_or_existing_outputs_are_not_overwritten(self):
        with self.assertRaises(ValueError):
            self.render(output=ROOT / 'forbidden-reading.zip')
        self.output.write_bytes(b'owned original')
        with self.assertRaises(ValueError):
            self.render()
        link = self.base / 'link.zip'
        link.symlink_to(self.output)
        with self.assertRaises(ValueError):
            self.render(output=link)
        self.assertEqual(self.output.read_bytes(), b'owned original')

    def test_render_uses_captured_bytes_if_original_path_changes(self):
        original = self.base / 'original.zip'
        original.write_bytes(self.bundle.read_bytes())
        worker = r'''
import hashlib,json,pathlib,sys,os
sys.path.insert(0,sys.argv[1])
from render_btps_review_materials import render
original=pathlib.Path(sys.argv[4])
digest=hashlib.sha256(original.read_bytes()).hexdigest()
triggered=False
def hook(event,args):
    global triggered
    if event=='open' and str(args[0]).endswith('captured.zip') and args[1] is None and not triggered:
        triggered=True
        original.write_bytes(b'owned replaced original path')
sys.addaudithook(hook)
result=render(pathlib.Path(sys.argv[2]),pathlib.Path(sys.argv[3]),original,pathlib.Path(sys.argv[5]),sys.argv[6])
print(json.dumps({'pid':os.getpid(),'triggered':triggered,'captured':result['source_bundle_sha256']==digest,
                  'original_changed':hashlib.sha256(original.read_bytes()).hexdigest()!=digest}))
'''
        run = subprocess.run([sys.executable, '-B', '-c', worker, str(ROOT / 'scripts'), str(self.archive),
                              str(self.recovered), str(original), str(self.output), self.commit],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        value = json.loads(run.stdout)
        print('READING_CAPTURE_CONTROL ' + json.dumps(value), flush=True)
        self.assertGreater(value['pid'], 0)
        self.assertTrue(value['triggered'] and value['captured'] and value['original_changed'])

    def test_actual_cli_prepares_reading_only(self):
        program = os.environ.get('BTPS_READING_PROGRAM', str(ROOT / 'scripts/render_btps_review_materials.py'))
        command = [sys.executable, '-B']
        if os.environ.get('BTPS_READING_COVERAGE'):
            command += ['-m', 'coverage', 'run', '--parallel-mode', '--data-file',
                        os.environ['BTPS_READING_COVERAGE'], '--include', str(ROOT / 'scripts/render_btps_review_materials.py')]
        command += [program, '--archive', str(self.archive), '--recovered-export', str(self.recovered),
                    '--bundle', str(self.bundle), '--candidate-commit', self.commit, '--output', str(self.output)]
        run = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        value = json.loads(run.stdout)
        self.assertEqual(value['prepared_assets'], 827)
        self.assertEqual(value['human_approved_slots'], 0)
        self.assertEqual(value['native_execution'], 'NOT_RUN')
        self.assertEqual(value['release_gate'], 'BLOCK')
        command[-1] = str(ROOT / 'forbidden-reading.zip')
        run = subprocess.run(command, capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 1)

    def test_concurrent_output_creation_is_never_replaced(self):
        worker = r'''
import json,pathlib,sys
sys.path.insert(0,sys.argv[1])
from render_btps_review_materials import render
output=pathlib.Path(sys.argv[5])
triggered=False
def hook(event,args):
    global triggered
    if event=='os.link' and pathlib.Path(args[1])==output and not triggered:
        triggered=True
        output.write_bytes(b'owned concurrent file')
sys.addaudithook(hook)
try:
    render(pathlib.Path(sys.argv[2]),pathlib.Path(sys.argv[3]),pathlib.Path(sys.argv[4]),output,sys.argv[6])
except FileExistsError:
    print(json.dumps({'triggered':triggered,'preserved':output.read_bytes()==b'owned concurrent file'}))
else:
    raise AssertionError('Concurrent output was overwritten')
'''
        run = subprocess.run([sys.executable, '-B', '-c', worker, str(ROOT / 'scripts'), str(self.archive),
                              str(self.recovered), str(self.bundle), str(self.output), self.commit],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(run.stdout), {'triggered': True, 'preserved': True})
