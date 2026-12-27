"""Observe qualification CLI report creation on real, disposable paths."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
WORKER = r'''
import os, runpy, sys
from pathlib import Path

program, root, *arguments = sys.argv[1:]
sys.path[:0] = [str(Path(root) / 'scripts'), str(Path(root) / 'backend')]
destination = str(Path(arguments[arguments.index('--output-report') + 1]).absolute())
triggered = False

def create_competing_file(event, args):
    global triggered
    before_open = event == 'open' and args[0] == destination and args[1] == 'w'
    before_link = event == 'os.link' and os.path.abspath(args[1]) == destination
    if not triggered and (before_open or before_link):
        triggered = True
        Path(destination).write_bytes(b'concurrent evidence\n')

if os.environ.get('BTPS_TEST_CONCURRENT_REPORT'):
    sys.addaudithook(create_competing_file)
coverage_data = os.environ.get('BTPS_REPORT_COVERAGE')
collector = None
if coverage_data:
    import coverage
    collector = coverage.Coverage(data_file=coverage_data, data_suffix=True, include=[program])
    collector.start()
sys.argv = [program, *arguments]
try:
    runpy.run_path(program, run_name='__main__')
finally:
    if collector is not None:
        collector.stop()
        collector.save()
'''


def run_cli(output, *, recovered=None, concurrent=False, candidate='a32a1a5e39490d116cf7ad1999254cc0214ad9b6'):
    program = os.environ.get('BTPS_PREAUDIT_REPORT_PROGRAM', str(ROOT / 'scripts/run_btps_qualification_automation.py'))
    env = dict(os.environ)
    if concurrent:
        env['BTPS_TEST_CONCURRENT_REPORT'] = '1'
    return subprocess.run([sys.executable, '-B', '-c', WORKER, program, str(ROOT),
                           '--archive', os.environ['BTPS_V110_ARCHIVE'],
                           '--recovered-export', str(recovered or os.environ['BTPS_RECOVERED_EXPORT']),
                           '--candidate-commit', candidate, '--output-report', str(output)],
                          capture_output=True, env=env, timeout=25, umask=0o022)


@pytest.mark.parametrize('destination', ['previous-report', 'recovered-input', 'dangling-link'])
def test_cli_preserves_existing_paths(tmp_path, destination):
    if destination == 'recovered-input':
        output = tmp_path / 'recovered.json'
        original = Path(os.environ['BTPS_RECOVERED_EXPORT']).read_bytes()
    else:
        output = tmp_path / 'evidence.json'
        original = b'earlier evidence\n'
    if destination == 'dangling-link':
        link_target = tmp_path / 'missing'
        output.symlink_to(link_target)
    else:
        output.write_bytes(original)
    run = run_cli(output, recovered=output if destination == 'recovered-input' else None)
    assert run.returncode == 1, (run.returncode, run.stdout, run.stderr)
    assert json.loads(run.stderr)['status'] == 'REJECTED'
    assert not run.stdout
    if destination == 'dangling-link':
        assert output.is_symlink() and not link_target.exists()
    else:
        assert output.read_bytes() == original


def test_cli_atomically_creates_private_report(tmp_path):
    output = tmp_path / 'new-parent' / 'evidence.json'
    run = run_cli(output)
    assert run.returncode == 0, run.stderr
    assert output.read_bytes() == run.stdout
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert list(output.parent.iterdir()) == [output]
    report = json.loads(run.stdout)
    assert report['five_role_work_orders']['total_slots'] == 4135
    assert report['independent_blind_evaluation']['total_slots'] == 200
    assert report['database_persistence']['persisted'] is False
    assert report['release_gate'] == 'BLOCK'


def test_cli_does_not_replace_concurrent_report(tmp_path):
    output = tmp_path / 'race.json'
    run = run_cli(output, concurrent=True)
    assert run.returncode == 1, (run.returncode, run.stdout, run.stderr)
    rejection = json.loads(run.stderr)
    assert rejection['status'] == 'REPORT_WRITE_FAILED'
    assert rejection['database_persisted'] is False
    assert rejection['release_gate'] == 'BLOCK' and not run.stdout
    assert output.read_bytes() == b'concurrent evidence\n'
    assert list(tmp_path.iterdir()) == [output]


def test_rejected_qualification_leaves_no_report(tmp_path):
    output = tmp_path / 'new-parent' / 'never.json'
    run = run_cli(output, candidate='invalid')
    assert run.returncode == 1 and json.loads(run.stderr)['status'] == 'REJECTED'
    assert not output.parent.exists()
