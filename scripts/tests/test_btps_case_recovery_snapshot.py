"""Verify case audit consistency using a real replaced recovery path."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


WORKER = r'''
import importlib.machinery, importlib.util, json, os, sys
from pathlib import Path

scripts, archive, target, replacement = map(Path, sys.argv[1:])
sys.path.insert(0, str(scripts))
preimage = os.environ.get('BTPS_CASE_PREIMAGE')
if preimage:
    loader = importlib.machinery.SourceFileLoader('audit_btps_cases', preimage)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
else:
    import audit_btps_cases as module

archive_reads = 0
recovery_reads = 0
def observe(event, args):
    global archive_reads, recovery_reads
    if event != 'open' or args[1] is not None:
        return
    if args[0] == str(archive):
        archive_reads += 1
        if archive_reads == 2:
            replacement.replace(target)
    if args[0] == str(target):
        recovery_reads += 1

sys.addaudithook(observe)
try:
    source = module.load_case_sources(archive, target)
    module.validate_contracts(source['cases'], source['topics'], source['index'], source['work_orders'])
except module.core.SourceAuditError as error:
    result = {'outcome': 'rejected', 'error': str(error)}
else:
    result = {'outcome': 'accepted', 'latest_cases': len(source['cases']),
              'case_versions': len(source['case_versions']), 'pending_slots': len(source['work_orders']),
              'matched_payloads': source['core_result']['matched_payloads'],
              'human_review': source['core_result']['human_review'],
              'release_gate': source['core_result']['release_gate']}
print(json.dumps(dict(result, archive_reads=archive_reads, recovery_reads=recovery_reads,
                      pid=os.getpid(), replaced=not replacement.exists())))
'''


@pytest.mark.parametrize('initial_valid', [True, False])
def test_case_audit_uses_one_verified_recovery(tmp_path, initial_valid):
    original = Path(os.environ['BTPS_RECOVERED_EXPORT']).read_bytes()
    altered = json.loads(original)
    altered['rows'][0]['content_sha256'] = '0' * 64
    invalid = json.dumps(altered, ensure_ascii=False).encode('utf-8')
    target = tmp_path / 'owned-recovered.json'
    replacement = tmp_path / 'owned-replacement.json'
    target.write_bytes(original if initial_valid else invalid)
    replacement.write_bytes(invalid if initial_valid else original)
    run = subprocess.run([sys.executable, '-B', '-c', WORKER,
                          str(Path(__file__).resolve().parents[1]), os.environ['BTPS_V110_ARCHIVE'],
                          str(target), str(replacement)], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    observed = json.loads(run.stdout)
    print('CASE_RECOVERY_CONTROL ' + json.dumps(observed), flush=True)
    assert observed['pid'] > 0
    if initial_valid:
        assert observed['replaced'] and target.read_bytes() == invalid
        assert observed['outcome'] == 'accepted'
        assert observed['recovery_reads'] == 1
        assert (observed['latest_cases'], observed['case_versions'], observed['pending_slots']) == (300, 330, 1500)
        assert observed['matched_payloads'] == 857
        assert observed['human_review'] == 'NOT_RUN' and observed['release_gate'] == 'BLOCK'
    else:
        assert observed['outcome'] == 'rejected' and observed['error'] == 'Recovery hash field mismatch'
        assert observed['recovery_reads'] == 1 and not observed['replaced']
