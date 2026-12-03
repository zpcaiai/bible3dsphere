"""Deployment examples must match the actual Xiaodi configuration consumers."""
import ast
import io
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream
import pytest

from core.config import Settings
import jdt_speech
from jdt_avatar import runtime_config
from scripts import check_xiaodi_services

pytestmark = pytest.mark.no_db
ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / '.env.example'


def template_values():
    return dotenv_values(TEMPLATE, interpolate=False)


def test_template_covers_actual_xiaodi_consumers_without_duplicate_keys():
    bindings = list(parse_stream(io.StringIO(TEMPLATE.read_text())))
    assert not any(binding.error for binding in bindings)
    keys = [binding.key for binding in bindings if binding.key is not None]
    assert len(keys) == len(set(keys))
    required = set()
    for name in ('jdt.py', 'jdt_speech.py', 'jdt_tools.py', 'jdt_avatar.py',
                 'scripts/purge_xiaodi_expired.py'):
        tree = ast.parse((ROOT / 'backend' / name).read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            receiver = node.func.value
            environment_read = (
                node.func.attr == 'getenv' and isinstance(receiver, ast.Name)
                and receiver.id == 'os'
            ) or (
                node.func.attr == 'get' and isinstance(receiver, ast.Name)
                and receiver.id == 'env'
            )
            if environment_read and node.args and isinstance(node.args[0], ast.Constant):
                required.add(node.args[0].value)
    assert required
    assert required <= set(keys), sorted(required - set(keys))


def test_empty_optional_template_preserves_existing_voice_and_fails_closed(monkeypatch):
    values = template_values()
    for key, value in values.items():
        if value is not None:
            monkeypatch.setenv(key, value)
    # This is a local configuration test: never make a paid or account request.
    monkeypatch.setenv('ELEVENLABS_API_KEY', '')
    actual_settings = Settings()
    monkeypatch.setattr(jdt_speech, 'settings', actual_settings)
    monkeypatch.setattr(check_xiaodi_services, 'settings', actual_settings)
    profile = jdt_speech.voice_profile()
    assert profile['voiceId'] == values['ELEVENLABS_VOICE_ID']
    assert profile['voiceKind'] == 'PROVIDER_PRESET'
    assert profile['model'] == 'eleven_multilingual_v2'
    assert runtime_config(environ=values)['configured'] is False
    report = check_xiaodi_services.check_services(environ=values)
    assert report['account']['state'] == 'UNCONFIGURED'
    assert report['voice']['configured'] is False
    assert report['livekit']['configured'] is False
    assert report['livekit']['workerReadyFlag'] is False
    assert report['precision']['avatar']['runtimeVerified'] is False
    assert values['JDT_MAINTENANCE_DATABASE_URL'] == ''
    assert values['DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET'] == ''
    assert not any(key.startswith('VITE_') for key in values)


def test_configured_voice_override_is_consumed_without_becoming_an_approval(monkeypatch):
    values = template_values()
    assert {'JDT_ELEVENLABS_VOICE_ID', 'JDT_ELEVENLABS_MODEL',
            'JDT_VOICE_DISPLAY_NAME'} <= set(values)
    monkeypatch.setenv('JDT_ELEVENLABS_VOICE_ID', 'configuration-test-voice')
    monkeypatch.setenv('JDT_ELEVENLABS_MODEL', 'eleven_multilingual_v2')
    monkeypatch.setenv('JDT_VOICE_DISPLAY_NAME', '小迪配置校验')
    monkeypatch.setenv('ELEVENLABS_API_KEY', '')
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_ID', '')
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET', 'private-canary-not-for-output')
    actual_settings = Settings()
    monkeypatch.setattr(jdt_speech, 'settings', actual_settings)
    monkeypatch.setattr(check_xiaodi_services, 'settings', actual_settings)
    report = check_xiaodi_services.check_services()
    assert report['voice']['profile']['voiceId'] == 'configuration-test-voice'
    assert report['voice']['profile']['name'] == '小迪配置校验'
    assert report['voice']['profile']['rightsReviewState'] == 'OPERATOR_REVIEW_REQUIRED'
    assert report['voice']['exclusiveRightsVerified'] is False
    assert report['precision']['avatar']['configured'] is False
    assert 'private-canary-not-for-output' not in str(report)
