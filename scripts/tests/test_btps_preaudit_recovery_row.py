"""Check the recovery row that the qualification preaudit actually consumes."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


WORKER = r'''
import importlib.machinery, importlib.util, json, os, sys
from pathlib import Path

scripts, archive, target, next_export = map(Path, sys.argv[1:])
sys.path[:0] = [str(scripts), str(scripts.parent / 'backend')]
preimage = os.environ.get('BTPS_PREAUDIT_PREIMAGE')
if preimage:
    loader = importlib.machinery.SourceFileLoader('run_btps_qualification_automation', preimage)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
else:
    import run_btps_qualification_automation as module

reads = 0
def replace_after_work_orders(event, args):
    global reads
    if event == 'open' and args[0] == str(target) and args[1] is None:
        reads += 1
        if reads == 2:
            next_export.replace(target)

sys.addaudithook(replace_after_work_orders)
try:
    report = module.execute_qualification_automation(
        archive=archive, recovered=target, candidate_commit='a32a1a5e39490d116cf7ad1999254cc0214ad9b6')
except module.core.SourceAuditError as error:
    observed = {'outcome': 'rejected', 'error': str(error)}
else:
    roles = report['five_role_work_orders']
    holdout = report['independent_blind_evaluation']
    observed = {'outcome': 'accepted', 'assets': roles['logical_assets'], 'slots': roles['total_slots'],
                'approved': roles['human_approved_slots'], 'blind': holdout['total_slots'],
                'rated': holdout['human_rated_slots'], 'release_gate': report['release_gate'],
                'persisted': report['database_persistence']['persisted']}
print(json.dumps(dict(observed, reads=reads, pid=os.getpid(), replaced=not next_export.exists())))
'''


@pytest.mark.parametrize(('field', 'value', 'error'), [
    ('content_sha256', '0' * 64, 'Recovery hash field mismatch'),
    ('source_package_sha256', 'X' * 64, 'Missing source-package digest'),
    ('source_package_sha256', None, 'Missing source-package digest'),
    (None, None, None),
], ids=['wrong-row-digest', 'malformed-package-digest', 'missing-package-digest', 'unchanged-export'])
def test_preaudit_checks_consumed_export_rows(tmp_path, field, value, error):
    original = Path(os.environ['BTPS_RECOVERED_EXPORT']).read_bytes()
    changed = json.loads(original)
    if field is not None:
        if value is None:
            del changed['rows'][0][field]
        else:
            changed['rows'][0][field] = value
    target = tmp_path / 'owned-export.json'
    next_export = tmp_path / 'owned-next-export.json'
    target.write_bytes(original)
    next_export.write_bytes(original if field is None else json.dumps(changed, ensure_ascii=False).encode())
    run = subprocess.run([sys.executable, '-B', '-c', WORKER, str(Path(__file__).resolve().parents[1]),
                          os.environ['BTPS_V110_ARCHIVE'], str(target), str(next_export)],
                         capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    print('PREAUDIT_RECOVERY_CONTROL ' + json.dumps(result), flush=True)
    assert result['pid'] > 0 and result['reads'] == 2 and result['replaced']
    if error is not None:
        assert result['outcome'] == 'rejected'
        assert result['error'] == error
    else:
        assert result['outcome'] == 'accepted'
        assert (result['assets'], result['slots'], result['blind']) == (827, 4135, 200)
        assert result['approved'] == result['rated'] == 0
        assert result['release_gate'] == 'BLOCK' and result['persisted'] is False
