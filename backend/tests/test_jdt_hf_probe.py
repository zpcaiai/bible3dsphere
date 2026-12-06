import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.xiaodi_runtime_probe import PREFIX, digest, inspect_runtime
from test_jdt_database_preflight import ordinary_login, database

pytestmark = pytest.mark.no_db


def test_actual_ordinary_login_observation_is_readonly_and_does_not_export_identity(ordinary_login):
    dsn, expected = ordinary_login
    report = inspect_runtime({'DATABASE_URL': dsn, 'SPACE_ID': 'fixture/space', 'LIVEKIT_API_KEY': 'private-key-canary'})
    assert report['state'] == 'OBSERVED'
    assert report['backendPid'] > 0 and report['probePid'] == os.getpid()
    assert report['transactionReadOnly'] is True and report['ordinaryRole'] is True
    for key in ['host', 'port', 'database', 'schema']:
        assert report['identitySha256'][key] == digest(expected[key])
    assert report['identitySha256']['loginRole'] == digest(expected['role'])
    assert report['identitySha256']['effectiveRole'] == digest(expected['role'])
    assert report['migration0250']['state'] == 'PRESENT'
    assert report['bindingState'] == 'NOT_ATTESTED' and report['runtimeAcceptance'] == 'NOT_RUN'
    assert report['configurationPresent']['LIVEKIT_API_KEY'] is True
    encoded = json.dumps(report)
    assert all(value not in encoded for value in [dsn, expected['role'], expected['schema'], 'task-owned-password-canary', 'private-key-canary'])


def test_privileged_connection_is_observed_without_approving_it(database):
    _, admin = database
    # psycopg connection.dsn deliberately masks its password as 'xxx'.
    report = inspect_runtime({'DATABASE_URL': os.environ['JDT_TEST_DATABASE_URL']})
    assert report['state'] == 'OBSERVED'
    assert report['loginRoleBypassesRls'] is True
    assert report['ordinaryRole'] is False
    assert report['transactionReadOnly'] is True


def test_missing_or_invalid_configuration_never_exports_credentials():
    assert inspect_runtime({})['state'] == 'DATABASE_NOT_CONFIGURED'
    report = inspect_runtime({'DATABASE_URL': 'private-dsn-canary invalid syntax'})
    assert report['state'] == 'DATABASE_CHECK_FAILED'
    assert 'private-dsn-canary' not in json.dumps(report)


def test_livekit_endpoint_identity_is_exact_hashed_and_never_exports_credentials():
    url = 'wss://owned-project.example.test'
    report = inspect_runtime({'LIVEKIT_URL': url, 'LIVEKIT_API_KEY': 'private-key-canary',
                              'LIVEKIT_API_SECRET': 'private-secret-canary'})
    assert report['serviceIdentitySha256']['livekitUrl'] == digest(url)
    assert inspect_runtime({})['serviceIdentitySha256']['livekitUrl'] is None
    encoded = json.dumps(report)
    assert all(value not in encoded for value in [url, 'private-key-canary', 'private-secret-canary'])
    assert report['bindingState'] == 'NOT_ATTESTED' and report['runtimeAcceptance'] == 'NOT_RUN'


def test_exec_preserves_original_process_and_exit_status_when_probe_is_unconfigured():
    root = Path(__file__).resolve().parents[2]
    env = {k: v for k, v in os.environ.items() if k not in ['DATABASE_URL', 'JDT_DATABASE_URL']}
    env['PYTHONPATH'] = str(root / 'backend')
    command = [sys.executable, '-m', 'scripts.xiaodi_runtime_probe', '--exec', sys.executable,
               '-c', "import os,json;print(json.dumps({'originalCommandPid':os.getpid()}))"]
    child = subprocess.Popen(command, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    output, error = child.communicate(timeout=15)
    assert child.returncode == 0 and error == ''
    lines = output.splitlines()
    assert lines[0].startswith(PREFIX)
    report = json.loads(lines[0][len(PREFIX):])
    assert report['state'] == 'DATABASE_NOT_CONFIGURED'
    assert report['probePid'] == child.pid == json.loads(lines[1])['originalCommandPid']


def test_dockerfile_wraps_the_existing_application_command_only():
    dockerfile = (Path(__file__).resolve().parents[2] / 'Dockerfile').read_text()
    command = json.loads(next(line[4:] for line in dockerfile.splitlines() if line.startswith('CMD ')))
    assert command == ['python', '-m', 'scripts.xiaodi_runtime_probe', '--exec',
                       'uvicorn', 'main:app', '--host', '0.0.0.0', '--port', '7860']


def test_template_placeholders_are_not_reported_present_or_hashed_in_probe():
    report = inspect_runtime({
        'DEEPSEEK_API_KEY': 'your_deepseek_api_key',
        'ELEVENLABS_API_KEY': 'your_elevenlabs_api_key',
        'DEEPGRAM_API_KEY': 'your_deepgram_api_key',
        'TAVILY_API_KEY': 'placeholder_tavily_key',
        'LIVEKIT_URL': 'your_livekit_url',
        'LIVEKIT_API_KEY': 'your_livekit_key',
        'LIVEKIT_API_SECRET': 'placeholder_livekit_secret',
        'DIGITAL_HUMAN_METAPERSON_CLIENT_ID': 'your_client_id',
        'DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET': 'placeholder_client_secret',
        'JDT_DATABASE_URL': 'your_jdt_database_url',
    })
    assert report['state'] == 'DATABASE_NOT_CONFIGURED'
    assert report['serviceIdentitySha256']['livekitUrl'] is None
    assert all(present is False for present in report['configurationPresent'].values())
    assert 'your_' not in json.dumps(report) and 'placeholder_' not in json.dumps(report)

