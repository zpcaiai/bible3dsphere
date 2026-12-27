"""Exercise the receipt audit against changes to an owned fixture directory."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
WORKER = r'''
import hashlib, importlib.machinery, importlib.util, json, os, shutil, sys
from pathlib import Path

checkout, root, mode, program = sys.argv[1:]
checkout, root = Path(checkout), Path(root)
sys.path[:0] = [str(checkout / 'scripts'), str(checkout / 'scripts/tests')]
from test_btps_execution_receipt import structure_fixture

collector = None
if os.environ.get('BTPS_RECEIPT_ROOT_COVERAGE'):
    import coverage
    collector = coverage.Coverage(data_file=os.environ['BTPS_RECEIPT_ROOT_COVERAGE'],
                                  data_suffix=True, include=[program])
    collector.start()
loader = importlib.machinery.SourceFileLoader('receipt_subject', program)
spec = importlib.util.spec_from_loader(loader.name, loader)
subject = importlib.util.module_from_spec(spec)
loader.exec_module(subject)
receipt = structure_fixture(root)
before = root.stat()
parked = root.with_name('owned-parked')
replacement = root.with_name('owned-copy')
baseline = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()}
if mode == 'copy':
    shutil.copytree(root, replacement)

triggered = False
root_opens = 0
def observe(event, args):
    global triggered, root_opens
    if event != 'open' or triggered:
        return
    opening_root = args[0] in (str(root), root.name)
    if opening_root:
        root_opens += 1
    if mode == 'late_remove':
        if not opening_root or root_opens != 2:
            return
    elif args[0] != 'R1-02.txt':
        return
    triggered = True
    if mode == 'stable':
        return
    root.replace(parked)
    if mode == 'copy':
        replacement.replace(root)
    elif mode == 'symlink':
        root.symlink_to(parked, target_is_directory=True)

sys.addaudithook(observe)
try:
    report = subject.check(receipt, root)
finally:
    if collector is not None:
        collector.stop()
        collector.save()

current = root.lstat() if root.exists() or root.is_symlink() else None
current_hashes = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir()} if root.is_dir() else None
print(json.dumps({'pid':os.getpid(), 'triggered':triggered, 'mode':mode,
                  'previous_inode':before.st_ino, 'current_inode':current.st_ino if current else None,
                  'same_member_hashes':current_hashes==baseline, 'is_symlink':root.is_symlink(),
                  'report':report}))
'''


@pytest.mark.parametrize(('mode', 'problem'), [
    ('copy', 'EVIDENCE_ROOT_CHANGED_AFTER_READ'),
    ('removed', 'EVIDENCE_ROOT_UNAVAILABLE_AFTER_READ'),
    ('symlink', 'EVIDENCE_ROOT_UNAVAILABLE_AFTER_READ'),
    ('late_remove', 'EVIDENCE_ROOT_UNAVAILABLE_AFTER_READ'),
    ('stable', None),
])
def test_recheck_submitted_evidence_root(tmp_path, mode, problem):
    root = tmp_path.resolve() / 'evidence'
    root.mkdir()
    program = os.environ.get('BTPS_RECEIPT_ROOT_PROGRAM', str(ROOT / 'scripts/audit_btps_execution_receipt.py'))
    run = subprocess.run([sys.executable, '-B', '-c', WORKER, str(ROOT), str(root), mode, program],
                         capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    observed = json.loads(run.stdout)
    print('RECEIPT_ROOT_CONTROL ' + json.dumps(observed), flush=True)
    assert observed['triggered'] and observed['pid'] > 0
    report = observed['report']
    assert report['artifact_files_checked'] == report['gate_denominator'] == 14
    assert report['release_gate'] == 'BLOCK' and report['execution_authentication'] == 'NOT_PERFORMED'
    if mode == 'copy':
        assert observed['same_member_hashes'] and observed['previous_inode'] != observed['current_inode']
    if mode == 'symlink':
        assert observed['is_symlink']
    if problem:
        assert report['structural_result'] == 'BLOCK'
        assert report['problems'] == [problem]
    else:
        assert observed['same_member_hashes'] and observed['previous_inode'] == observed['current_inode']
        assert report['structural_result'] == 'ELIGIBLE_FOR_INDEPENDENT_REVIEW'
        assert report['problems'] == []
