"""Verify the receipt CLI against changes to a disposable submitted envelope."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_btps_execution_receipt import structure_fixture


ROOT = Path(__file__).resolve().parents[2]
WORKER = r'''
import json, os, runpy, sys
from pathlib import Path

program, path, root, mode = sys.argv[1:]
receipt = Path(path)
original = receipt.read_bytes()
before = receipt.stat()
triggered = False

def change_receipt(event, args):
    global triggered
    if triggered or event != 'open' or args[0] != 'R1-02.txt':
        return
    triggered = True
    if mode == 'rewrite':
        receipt.write_bytes(original[:-1] + b'\t')
        os.utime(receipt, ns=(before.st_atime_ns, before.st_mtime_ns))
    elif mode == 'copy':
        replacement = receipt.with_name('owned-copy.json')
        replacement.write_bytes(original)
        replacement.replace(receipt)
    elif mode in {'removed', 'symlink'}:
        parked = receipt.with_name('owned-parked.json')
        receipt.replace(parked)
        if mode == 'symlink':
            receipt.symlink_to(parked)

collector = None
if os.environ.get('BTPS_RECEIPT_ENVELOPE_COVERAGE'):
    import coverage
    collector = coverage.Coverage(data_file=os.environ['BTPS_RECEIPT_ENVELOPE_COVERAGE'],
                                  data_suffix=True, include=[program])
    collector.start()
sys.addaudithook(change_receipt)
sys.argv = [program, path, '--evidence-root', root]
try:
    runpy.run_path(program, run_name='__main__')
finally:
    if collector is not None:
        collector.stop()
        collector.save()
    current = receipt.lstat() if receipt.exists() or receipt.is_symlink() else None
    observed = {'pid': os.getpid(), 'triggered': triggered, 'mode': mode,
                'previous_inode': before.st_ino, 'current_inode': current.st_ino if current else None}
    print(json.dumps(observed), file=sys.stderr)
'''


@pytest.mark.parametrize(('mode', 'problem'), [
    ('copy', 'RECEIPT_INPUT_CHANGED_AFTER_READ'),
    ('rewrite', 'RECEIPT_INPUT_CHANGED_AFTER_READ'),
    ('removed', 'RECEIPT_INPUT_UNAVAILABLE_AFTER_READ'),
    ('symlink', 'RECEIPT_INPUT_UNAVAILABLE_AFTER_READ'),
    ('stable', None),
    ('invalid', 'RECEIPT_INPUT_UNREADABLE_OR_INVALID'),
])
def test_cli_binds_and_rechecks_submitted_receipt(tmp_path, mode, problem):
    root = tmp_path.resolve() / 'evidence'
    root.mkdir()
    receipt_path = root.parent / 'receipt.json'
    raw = (json.dumps(structure_fixture(root), indent=2) + '\n').encode()
    if mode == 'invalid':
        raw = b'{"gates":'
    receipt_path.write_bytes(raw)
    program = os.environ.get('BTPS_RECEIPT_ENVELOPE_PROGRAM', str(ROOT / 'scripts/audit_btps_execution_receipt.py'))
    run = subprocess.run([sys.executable, '-B', '-c', WORKER, program, str(receipt_path), str(root), mode],
                         capture_output=True, text=True, timeout=20)
    result = json.loads(run.stdout)
    observation = json.loads(run.stderr)
    print('RECEIPT_ENVELOPE_CONTROL ' + json.dumps({'exit':run.returncode, 'observation':observation, 'result':result}), flush=True)
    assert observation['pid'] > 0 and observation['triggered'] == (mode != 'invalid')
    assert result['release_gate'] == 'BLOCK' and result['execution_authentication'] == 'NOT_PERFORMED'
    if mode == 'copy':
        assert observation['previous_inode'] != observation['current_inode']
        assert receipt_path.read_bytes() == raw
    if mode == 'rewrite':
        assert receipt_path.read_bytes() == raw[:-1] + b'\t'
    assert run.returncode == (2 if problem else 0)
    assert result['problems'] == ([problem] if problem else [])
    assert result['structural_result'] == ('BLOCK' if problem else 'ELIGIBLE_FOR_INDEPENDENT_REVIEW')
    if mode != 'invalid':
        assert result['artifact_files_checked'] == 14
        assert result['receipt_sha256'] == hashlib.sha256(raw).hexdigest()
        assert result['receipt_byte_count'] == len(raw)
    else:
        assert 'receipt_sha256' not in result and 'receipt_byte_count' not in result
