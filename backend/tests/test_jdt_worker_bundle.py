import hashlib
import os
from pathlib import Path
import subprocess
import sys

import pytest
from scripts.prepare_xiaodi_worker import prepare,ROOT,FILES

pytestmark=pytest.mark.no_db


def test_allowlisted_bundle_preserves_original_source_and_refuses_overwrite(tmp_path):
    output=tmp_path/'worker';manifest=prepare(output)
    assert manifest['deployed'] is False and len(manifest['files'])==4
    for source,target in FILES.items():
        assert hashlib.sha256((ROOT/source).read_bytes()).digest()==hashlib.sha256((output/target).read_bytes()).digest()
    assert not any(p.name=='.env' for p in output.rglob('*'))
    assert 'CMD ["python", "-P", "/app/backend/digital_human/agent_worker.py", "start"]' in (output/'Dockerfile').read_text()
    with pytest.raises(FileExistsError):prepare(output)
    assert (output/'worker-bundle.json').exists()


def test_bundle_has_digest_bound_root_dependency_entrypoint_for_livekit_cli(tmp_path):
    output = tmp_path / 'worker'
    manifest = prepare(output)
    entrypoint = output / 'requirements.txt'
    assert entrypoint.is_file() and not entrypoint.is_symlink()
    assert entrypoint.read_bytes() == (
        ROOT / 'backend/digital_human/requirements-agent.txt'
    ).read_bytes()
    assert manifest['dependencyEntrypoint'] == {
        'path': 'requirements.txt',
        'sha256': hashlib.sha256(entrypoint.read_bytes()).hexdigest(),
    }
    assert (output / 'backend/digital_human/requirements-agent.txt').read_bytes() == (
        ROOT / 'backend/digital_human/requirements-agent.txt'
    ).read_bytes()


def test_actual_packaged_worker_cli_imports_sdk_without_cloud_credentials(tmp_path):
    output=tmp_path/'worker';prepare(output)
    env={k:v for k,v in os.environ.items() if not k.startswith('LIVEKIT')}
    env['PYTHONPATH']=str(output)
    command=[sys.executable,'-P',str(output/'backend/digital_human/agent_worker.py'),'--help']
    process=subprocess.Popen(command,cwd=output,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    try:
        text,_=process.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        # Reconcile this finite owned CLI before surfacing the original deadline
        # failure. Never orphan it or call a late result a passed deadline.
        process.communicate()
        raise
    assert process.pid>0 and process.returncode==0,text
    assert 'start' in text.lower() and 'dev' in text.lower()
    print(f'actual_packaged_worker_pid={process.pid} exit_code={process.returncode}')
