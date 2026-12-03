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
