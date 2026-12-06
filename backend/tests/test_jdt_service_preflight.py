import json
from types import SimpleNamespace

import httpx
import pytest
from scripts import check_xiaodi_services as preflight

pytestmark=pytest.mark.no_db


def test_readonly_projection_does_not_expose_keys_invoices_or_claim_cloud_acceptance(monkeypatch):
    monkeypatch.setattr(preflight,'settings',SimpleNamespace(elevenlabs_api_key='fixture-secret-key',deepgram_api_key='fixture-stt-secret'))
    def provider(request):
        assert request.method=='GET'
        if request.url.path.endswith('/subscription'):
            return httpx.Response(200,json={'tier':'free','voice_limit':3,'can_use_instant_voice_cloning':False,'open_invoices':[{'private':'invoice-secret'}]})
        return httpx.Response(200,json={'voices':[{'voice_id':preflight.voice_profile()['voiceId'],'category':'premade'}]})
    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        report=preflight.check_services(client=client,environ={'LIVEKIT_API_SECRET':'fixture-livekit-secret'})
    encoded=json.dumps(report)
    assert all(value not in encoded for value in ['fixture-secret-key','fixture-stt-secret','fixture-livekit-secret','invoice-secret'])
    assert report['account']['tier']=='free' and report['voice']['accessible'] is True
    assert report['livekit']['configured'] is False
    assert report['livekit']['remoteRuntimeAcceptance']=='NOT_RUN'
    assert report['precision']['phonemeVisemesImplemented'] is False
    assert report['precision']['sameAudioAvatarIntegrated'] is True
    assert report['precision']['avatar']['runtimeVerified'] is False
    assert report['precision']['avatar']['configured'] is False
    assert len(report['voice']['voiceProfileSha256'])==64


def test_permission_failure_is_observed_without_fabricating_voice_access(monkeypatch):
    monkeypatch.setattr(preflight,'settings',SimpleNamespace(elevenlabs_api_key='fixture-key',deepgram_api_key=''))
    with httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(403,json={'detail':'not permitted'}))) as client:
        report=preflight.check_services(client=client,environ={})
    assert report['account']=={'state':'HTTP_ERROR','httpStatus':403}
    assert 'accessible' not in report['voice']
    assert report['voice']['accessCheck']['state']=='HTTP_ERROR'


def test_offline_mode_never_constructs_provider_client_or_claims_remote_observation(monkeypatch):
    monkeypatch.setattr(preflight,'settings',SimpleNamespace(elevenlabs_api_key='offline-private-key',deepgram_api_key=''))
    def forbidden_client(*args, **kwargs):
        raise AssertionError('Offline preflight must not create any HTTP client')
    monkeypatch.setattr(preflight.httpx,'Client',forbidden_client)
    report=preflight.check_services(offline=True,environ={})
    assert report['account']=={'state':'NOT_CHECKED_OFFLINE'}
    assert report['voice']['accessCheck']=={'state':'NOT_CHECKED_OFFLINE'}
    assert 'accessible' not in report['voice']
    assert report['configurationIsAcceptance'] is False
    assert report['livekit']['remoteRuntimeAcceptance']=='NOT_RUN'
    assert report['precision']['avatar']['runtimeVerified'] is False
    assert report['livekit']['missing']==['LIVEKIT_URL','LIVEKIT_API_KEY','LIVEKIT_API_SECRET']
    assert 'offline-private-key' not in json.dumps(report)


def test_offline_cli_writes_the_same_safe_report_without_provider_access(monkeypatch,tmp_path,capsys):
    import sys
    monkeypatch.setattr(preflight,'settings',SimpleNamespace(elevenlabs_api_key='offline-cli-private-key',deepgram_api_key=''))
    output=tmp_path/'status.json'
    monkeypatch.setattr(sys,'argv',['check_xiaodi_services','--offline','--output',str(output)])
    def forbidden_client(*args, **kwargs):
        raise AssertionError('Offline CLI must not create any HTTP client')
    monkeypatch.setattr(preflight.httpx,'Client',forbidden_client)
    preflight.main()
    emitted=capsys.readouterr().out
    assert emitted==output.read_text()
    report=json.loads(emitted)
    assert report['readOnly'] is True
    assert report['account']['state']=='NOT_CHECKED_OFFLINE'
    assert 'offline-cli-private-key' not in emitted


def test_template_placeholders_never_report_ready_or_trigger_provider_http(monkeypatch):
    monkeypatch.setattr(preflight, 'settings', SimpleNamespace(
        elevenlabs_api_key='your_elevenlabs_api_key',
        deepgram_api_key='your_deepgram_api_key',
    ))
    def forbidden_client(*args, **kwargs):
        raise AssertionError('Placeholder ElevenLabs key must never contact provider')
    monkeypatch.setattr(preflight.httpx, 'Client', forbidden_client)
    report = preflight.check_services(environ={
        'ELEVENLABS_API_KEY': 'your_elevenlabs_api_key',
        'DEEPGRAM_API_KEY': 'your_deepgram_api_key',
        'TAVILY_API_KEY': 'your_tavily_api_key',
        'LIVEKIT_URL': 'wss://livekit.example.test',
        'LIVEKIT_API_KEY': 'your_livekit_key',
        'LIVEKIT_API_SECRET': 'placeholder_secret',
        'DIGITAL_HUMAN_METAPERSON_CLIENT_ID': 'your_client_id',
        'DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET': 'placeholder_secret',
        'DIGITAL_HUMAN_LIVESPEAK_EMBED_URL': 'https://metaperson.avatarsdk.com/livespeak/index.html',
    })
    assert report['account'] == {'state': 'UNCONFIGURED'}
    assert report['voice']['configured'] is False
    assert report['uploadSttConfigured'] is False
    assert report['searchConfigured'] is False
    assert report['livekit']['configured'] is False
    assert report['livekit']['missing'] == ['LIVEKIT_API_KEY', 'LIVEKIT_API_SECRET']
    assert report['metaPerson']['configured'] is False
    assert report['metaPerson']['missing'] == ['DIGITAL_HUMAN_METAPERSON_CLIENT_ID', 'DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET']


def test_preflight_threads_explicit_environ_voice_overrides_without_global_mutation(monkeypatch):
    monkeypatch.setenv('JDT_ELEVENLABS_VOICE_ID', 'ambient_global_voice')
    monkeypatch.setenv('JDT_VOICE_DISPLAY_NAME', '全局音色')
    isolated = {
        'ELEVENLABS_API_KEY': 'isolated-preflight-key',
        'JDT_ELEVENLABS_VOICE_ID': 'isolated_preflight_voice',
        'JDT_ELEVENLABS_MODEL': '',
        'JDT_VOICE_DISPLAY_NAME': '小迪隔离预检',
    }
    report = preflight.check_services(environ=isolated, offline=True)
    assert report['voice']['configured'] is True
    assert report['voice']['profile']['voiceId'] == 'isolated_preflight_voice'
    assert report['voice']['profile']['model'] == 'eleven_multilingual_v2'
    assert report['voice']['profile']['name'] == '小迪隔离预检'
    assert 'isolated-preflight-key' not in json.dumps(report)

