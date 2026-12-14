"""Production configuration/token logic, external HTTP protocol boundary only."""
import json
from dataclasses import replace

import httpx
import pytest
from fastapi import HTTPException
import jdt_avatar as avatar
import jdt_speech

pytestmark = pytest.mark.no_db


def reviewed(monkeypatch):
    monkeypatch.setattr(jdt_speech, 'settings', replace(jdt_speech.settings, elevenlabs_api_key='fixture-tts-key'))
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_ID', 'fixture-client')
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET', 'fixture-permanent-secret')
    monkeypatch.setenv('DIGITAL_HUMAN_LIVESPEAK_EMBED_URL', avatar.ORIGIN+'/livespeak/index.html?mode=chatbot&lang=en_m&framing=bust')
    asset = {'characterId': 'jdt', 'version': '1', 'reviewState': 'APPROVED',
             'modelUrl': 'https://cdn.holiness.uk/xiaodi/formal.glb',
             'portraitUrl': 'https://cdn.holiness.uk/xiaodi/formal.webp',
             'modelSha256': 'a'*64, 'portraitSha256': 'b'*64,
             'voiceProfileSha256': avatar.profile_digest(),
             'voiceId': avatar.voice_profile()['voiceId'], 'voiceProvider': 'elevenlabs',
             'theologyReviewId': 'human-content', 'rightsReviewId': 'human-rights',
             'accessibilityReviewId': 'human-accessibility', 'visemeBlendshapes': True}
    monkeypatch.setenv('DIGITAL_HUMAN_ASSET_MANIFEST_JSON', json.dumps({'schemaVersion':'digital-human-assets/v1', 'characters':{'jdt':asset}}))
    return asset


def test_config_requires_review_exact_voice_and_explicit_viseme_export(monkeypatch):
    monkeypatch.delenv('DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET', raising=False)
    assert avatar.runtime_config()['configured'] is False
    asset = reviewed(monkeypatch)
    config = avatar.runtime_config()
    assert config['configured'] and config['runtimeVerified'] is False
    assert 'mode=raw_stream' in config['embedUrl'] and 'chatbot' not in config['embedUrl'] and 'lang=' not in config['embedUrl']
    assert 'fixture-permanent-secret' not in json.dumps(config)
    for key, value in [('visemeBlendshapes', False), ('rightsReviewId', ''), ('voiceProfileSha256', 'c'*64), ('voiceId', 'different-voice')]:
        changed={**asset,key:value}
        monkeypatch.setenv('DIGITAL_HUMAN_ASSET_MANIFEST_JSON',json.dumps({'schemaVersion':'digital-human-assets/v1','characters':{'jdt':changed}}))
        assert avatar.runtime_config()['configured'] is False


@pytest.mark.parametrize('url', ['http://metaperson.avatarsdk.com/livespeak/index.html',
    'https://metaperson.avatarsdk.com.evil.test/livespeak/index.html',
    'https://metaperson.avatarsdk.com/other', 'https://user:secret@metaperson.avatarsdk.com/livespeak/index.html'])
def test_config_rejects_untrusted_provider_url(monkeypatch,url):
    reviewed(monkeypatch);monkeypatch.setenv('DIGITAL_HUMAN_LIVESPEAK_EMBED_URL',url)
    assert not avatar.runtime_config()['configured']


@pytest.mark.asyncio
async def test_fixed_token_exchange_and_redacted_errors(monkeypatch):
    reviewed(monkeypatch)
    def provider(request):
        assert str(request.url)==avatar.TOKEN_URL
        assert request.method=='POST' and b'grant_type=client_credentials' in request.content
        assert request.headers['authorization'].startswith('Basic ')
        return httpx.Response(200,json={'access_token':'temporary-provider-token','token_type':'Bearer','expires_in':3600})
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        result=await avatar.mint_token(expected_voice_digest=avatar.profile_digest(),client=client)
        assert result['accessToken']=='temporary-provider-token' and result['expiresIn']==3600
        assert 'fixture-permanent-secret' not in json.dumps(result)
        with pytest.raises(HTTPException) as mismatch:
            await avatar.mint_token(expected_voice_digest='changed',client=client)
        assert mismatch.value.status_code==409
    for payload in [{'access_token':'secret-in-response','expires_in':True,'token_type':'Bearer'}, {'access_token':'secret-in-response','expires_in':999999,'token_type':'Bearer'}]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request:httpx.Response(200,json=payload))) as client:
            with pytest.raises(HTTPException) as invalid:
                await avatar.mint_token(expected_voice_digest=avatar.profile_digest(),client=client)
            assert invalid.value.status_code==503 and 'secret-in-response' not in str(invalid.value.detail)


def test_blank_optional_model_and_origins_preserve_defaults_while_placeholders_fail_closed(monkeypatch):
    asset = reviewed(monkeypatch)
    monkeypatch.setenv('JDT_ELEVENLABS_MODEL', '   ')
    monkeypatch.setenv('DIGITAL_HUMAN_LIVESPEAK_ALLOWED_ORIGINS', '   ')
    asset['voiceProfileSha256'] = avatar.profile_digest()
    monkeypatch.setenv('DIGITAL_HUMAN_ASSET_MANIFEST_JSON', json.dumps({'schemaVersion': 'digital-human-assets/v1', 'characters': {'jdt': asset}}))
    assert jdt_speech.voice_profile()['model'] == 'eleven_multilingual_v2'
    assert jdt_speech.voice_ready() is True
    assert avatar.runtime_config()['configured'] is True
    monkeypatch.setattr(jdt_speech, 'settings', replace(jdt_speech.settings, elevenlabs_api_key='your_elevenlabs_api_key'))
    assert jdt_speech.voice_ready() is False
    assert avatar.runtime_config()['configured'] is False


@pytest.mark.asyncio
async def test_explicit_environ_isolates_voice_and_metaperson_credentials_without_global_bleed(monkeypatch):
    import base64
    monkeypatch.setenv('JDT_ELEVENLABS_VOICE_ID', 'global_mismatched_voice')
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_ID', 'global-wrong-id')
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET', 'global-wrong-secret')
    isolated_env = {
        'ELEVENLABS_API_KEY': 'isolated-tts-key',
        'JDT_ELEVENLABS_VOICE_ID': 'isolated_voice_01',
        'JDT_ELEVENLABS_MODEL': '',
        'JDT_VOICE_DISPLAY_NAME': '小迪隔离校验',
        'DIGITAL_HUMAN_METAPERSON_CLIENT_ID': 'isolated-client',
        'DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET': 'isolated-secret',
        'DIGITAL_HUMAN_LIVESPEAK_EMBED_URL': avatar.ORIGIN + '/livespeak/index.html',
        'DIGITAL_HUMAN_LIVESPEAK_ALLOWED_ORIGINS': '',
    }
    isolated_digest = jdt_speech.profile_digest(environ=isolated_env)
    asset = {
        'characterId': 'jdt', 'version': 'xiaodi-v1', 'reviewState': 'APPROVED',
        'modelUrl': 'https://cdn.holiness.uk/xiaodi/formal.glb',
        'portraitUrl': 'https://cdn.holiness.uk/xiaodi/formal.webp',
        'modelSha256': 'a' * 64, 'portraitSha256': 'b' * 64,
        'voiceProfileSha256': isolated_digest,
        'voiceId': 'isolated_voice_01', 'voiceProvider': 'elevenlabs',
        'theologyReviewId': 'human-content', 'rightsReviewId': 'human-rights',
        'accessibilityReviewId': 'human-accessibility', 'visemeBlendshapes': True,
    }
    isolated_env['DIGITAL_HUMAN_ASSET_MANIFEST_JSON'] = json.dumps({'schemaVersion': 'digital-human-assets/v1', 'characters': {'jdt': asset}})
    cfg = avatar.runtime_config(environ=isolated_env)
    assert cfg['configured'] is True and cfg['voiceProfileSha256'] == isolated_digest

    observed_auth = []
    def provider(request):
        observed_auth.append(request.headers['authorization'])
        return httpx.Response(200, json={'access_token': 'isolated-temp-token', 'token_type': 'Bearer', 'expires_in': 900})

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        minted = await avatar.mint_token(expected_voice_digest=isolated_digest, client=client, environ=isolated_env)
    expected_basic = 'Basic ' + base64.b64encode(b'isolated-client:isolated-secret').decode()
    assert observed_auth == [expected_basic]
    assert minted['accessToken'] == 'isolated-temp-token'
    assert 'isolated-secret' not in json.dumps(minted)

    selected = jdt_speech.voice_profile(environ=isolated_env, gender="male")
    selected_digest = jdt_speech.profile_digest(profile=selected)
    asset.update(voiceId=selected["voiceId"], voiceProfileSha256=selected_digest)
    isolated_env['DIGITAL_HUMAN_ASSET_MANIFEST_JSON'] = json.dumps({'schemaVersion': 'digital-human-assets/v1', 'characters': {'jdt': asset}})
    assert avatar.runtime_config(environ=isolated_env, gender="male")['configured'] is True
    assert avatar.runtime_config(environ=isolated_env, gender="female")['state'] == 'VOICE_REVIEW_MISMATCH'
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        with pytest.raises(HTTPException) as mismatch:
            await avatar.mint_token(expected_voice_digest=selected_digest, client=client, environ=isolated_env, gender="female")
    assert mismatch.value.status_code == 503
    assert observed_auth == [expected_basic]

