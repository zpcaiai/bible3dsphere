"""Actual mutations of owned source files during their bounded read; no I/O mocks."""
import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKER = r'''
import errno,hashlib,importlib.machinery,importlib.util,json,os,pathlib,sys
program,target,mode=pathlib.Path(sys.argv[1]),pathlib.Path(sys.argv[2]),sys.argv[3]
collector=None
if os.environ.get('BTPS_SOURCE_STABILITY_COVERAGE'):
    import coverage
    collector=coverage.Coverage(data_file=os.environ['BTPS_SOURCE_STABILITY_COVERAGE'],data_suffix=True,
                               include=[str(program)])
    collector.start()
loader=importlib.machinery.SourceFileLoader('source_read_subject',str(program))
spec=importlib.util.spec_from_loader(loader.name,loader)
module=importlib.util.module_from_spec(spec);loader.exec_module(module)
original=target.read_bytes();before=target.stat();triggered=False;descriptor=None
def profile(frame,event,arg):
    global triggered,descriptor
    stage='c_return' if mode=='after' else 'c_call'
    if (not triggered and event==stage and getattr(arg,'__name__','')=='read' and
        frame.f_code.co_name=='read_bytes' and frame.f_code.co_filename==str(program)):
        triggered=True
        descriptor=arg.__self__.fileno()
        if mode in ['same','after','mtime','identical']:
            target.write_bytes(original if mode=='identical' else b'B'*len(original))
            if mode in ['mtime','identical']:
                os.utime(target,ns=(before.st_atime_ns,before.st_mtime_ns))
        elif mode=='append':
            with target.open('ab') as stream:stream.write(b'owned appended bytes')
        elif mode=='truncate':
            target.write_bytes(b'')
        elif mode!='stable':raise ValueError('Unknown owned control')
sys.setprofile(profile)
try:
    captured=module.read_bytes(target);outcome='ACCEPTED';message=None
except module.SourceAuditError as error:
    captured=None;outcome='REJECTED';message=str(error)
finally:
    sys.setprofile(None)
    if collector is not None:collector.stop();collector.save()
closed=False
if descriptor is not None:
    try:os.fstat(descriptor)
    except OSError as error:closed=error.errno==errno.EBADF
after=target.stat();current=target.read_bytes()
print(json.dumps({'pid':os.getpid(),'mode':mode,'triggered':triggered,'outcome':outcome,'message':message,
                  'closed':closed,'initial_size':before.st_size,'final_size':after.st_size,
                  'initial_mtime':before.st_mtime_ns,'final_mtime':after.st_mtime_ns,
                  'initial_ctime':before.st_ctime_ns,'final_ctime':after.st_ctime_ns,
                  'original_sha256':hashlib.sha256(original).hexdigest(),
                  'final_sha256':hashlib.sha256(current).hexdigest(),
                  'captured_sha256':hashlib.sha256(captured).hexdigest() if captured is not None else None}))
'''


class SourceReadStabilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()

    def observe(self, mode, content=b'owned original source bytes'):
        target = self.base / 'owned-source.json'
        target.write_bytes(content)
        program = os.environ.get('BTPS_SOURCE_STABILITY_PROGRAM', str(ROOT / 'scripts/audit_btps_sources.py'))
        run = subprocess.run([sys.executable, '-B', '-c', WORKER, program, str(target), mode],
                             capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        value = json.loads(run.stdout)
        self.assertTrue(value['triggered'])
        self.assertGreater(value['pid'], 0)
        self.assertTrue(value['closed'])
        print('SOURCE_READ_CONTROL ' + json.dumps(value), flush=True)
        return value

    def assert_rejected(self, mode):
        result = self.observe(mode)
        self.assertEqual(result['outcome'], 'REJECTED')
        self.assertIsNone(result['captured_sha256'])
        return result

    def test_stable_empty_and_nonempty_inputs_preserve_exact_bytes(self):
        for content in [b'', b'owned bytes\x00\xff']:
            with self.subTest(content=content):
                value = self.observe('stable', content)
                self.assertEqual(value['outcome'], 'ACCEPTED')
                self.assertEqual(value['captured_sha256'], hashlib.sha256(content).hexdigest())

    def test_same_size_change_before_read_is_rejected(self):
        row = self.assert_rejected('same')
        self.assertEqual(row['initial_size'], row['final_size'])
        self.assertNotEqual(row['original_sha256'], row['final_sha256'])

    def test_restored_mtime_does_not_hide_a_changed_file(self):
        row = self.assert_rejected('mtime')
        self.assertEqual(row['initial_mtime'], row['final_mtime'])
        self.assertNotEqual(row['initial_ctime'], row['final_ctime'])

    def test_identical_rewrite_still_invalidates_read_identity(self):
        row = self.assert_rejected('identical')
        self.assertEqual(row['original_sha256'], row['final_sha256'])
        self.assertEqual(row['initial_mtime'], row['final_mtime'])
        self.assertNotEqual(row['initial_ctime'], row['final_ctime'])

    def test_append_before_read_is_rejected(self):
        row = self.assert_rejected('append')
        self.assertGreater(row['final_size'], row['initial_size'])

    def test_truncation_before_read_is_rejected(self):
        row = self.assert_rejected('truncate')
        self.assertEqual(row['final_size'], 0)

    def test_change_after_read_before_return_is_rejected(self):
        self.assert_rejected('after')

    def test_symlink_directory_and_fifo_are_not_accepted(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        import audit_btps_sources as core
        target = self.base / 'target'
        target.write_bytes(b'owned regular bytes')
        link = self.base / 'link'
        link.symlink_to(target)
        fifo = self.base / 'fifo'
        os.mkfifo(fifo)
        for path in [link, self.base, fifo]:
            with self.subTest(path=path.name), self.assertRaises((OSError, ValueError)):
                core.read_bytes(path)
        self.assertEqual(target.read_bytes(), b'owned regular bytes')

    def test_actual_size_limit_is_preserved(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        import audit_btps_sources as core
        target = self.base / 'bounded'
        payload = b'A' * core.MAX_BYTES
        target.write_bytes(payload)
        self.assertEqual(core.read_bytes(target), payload)
        with target.open('ab') as stream:
            stream.write(b'B')
        with self.assertRaisesRegex(ValueError, 'Unsafe input size/type'):
            core.read_bytes(target)

    def test_actual_original_source_cli_remains_complete_and_blocked(self):
        command = [sys.executable, '-B']
        if os.environ.get('BTPS_SOURCE_STABILITY_COVERAGE'):
            command += ['-m', 'coverage', 'run', '--parallel-mode', '--data-file',
                        os.environ['BTPS_SOURCE_STABILITY_COVERAGE'], '--include', str(ROOT / 'scripts/audit_btps_sources.py')]
        command += [str(ROOT / 'scripts/audit_btps_sources.py'), '--archive', os.environ['BTPS_V110_ARCHIVE'],
                    '--recovered-export', os.environ['BTPS_RECOVERED_EXPORT'], '--require-complete']
        run = subprocess.run(command, capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['matched_payloads'], 857)
        self.assertEqual(result['logical_assets'], 827)
        self.assertFalse(result['database_connection_performed'])
        self.assertEqual(result['human_review'], 'NOT_RUN')
        self.assertEqual(result['release_gate'], 'BLOCK')
