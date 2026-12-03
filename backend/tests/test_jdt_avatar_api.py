"""Real application identity/route and native SQL fixture; external vendor boundary."""
import httpx
import pytest
from test_jdt_runtime_api import client
from test_jdt_memory_schema import database
from test_jdt_avatar import reviewed
import jdt_avatar as avatar

pytestmark = pytest.mark.no_db


def test_avatar_runtime_does_not_equate_keys_with_approved_asset(client,monkeypatch):
    reviewed(monkeypatch)
    monkeypatch.delenv('DIGITAL_HUMAN_ASSET_MANIFEST_JSON')
    result=client.get('/api/agent/jdt/runtime',headers={'x-fixture-user':'one'})
    assert result.status_code==200
    assert result.json()['avatar']['lipSync']['configured'] is False
    assert result.json()['avatar']['lipSync']['runtimeVerified'] is False
    assert 'fixture-permanent-secret' not in result.text


def test_avatar_token_requires_auth_strict_consent_and_current_voice(client,monkeypatch):
    reviewed(monkeypatch)
    body={'avatarConsent':True,'voiceProfileSha256':avatar.profile_digest()}
    assert client.post('/api/agent/jdt/avatar/token',json=body).status_code==401
    headers={'x-fixture-user':'one'}
    assert client.post('/api/agent/jdt/avatar/token',headers=headers,json={**body,'avatarConsent':False}).status_code==403
    assert client.post('/api/agent/jdt/avatar/token',headers=headers,json={**body,'avatarConsent':'true'}).status_code==422
    assert client.post('/api/agent/jdt/avatar/token',headers=headers,json={**body,'tenant_id':'other'}).status_code==422
    assert client.post('/api/agent/jdt/avatar/token',headers=headers,json={**body,'voiceProfileSha256':'c'*64}).status_code==409


def test_avatar_route_fixed_provider_token_no_store_and_no_permanent_secret(client,monkeypatch):
    reviewed(monkeypatch)
    actual_client=httpx.AsyncClient
    def provider(request):
        assert str(request.url)==avatar.TOKEN_URL
        return httpx.Response(200,json={'access_token':'temporary-only','expires_in':3600,'token_type':'Bearer'})
    monkeypatch.setattr(avatar.httpx,'AsyncClient',lambda **kw:actual_client(transport=httpx.MockTransport(provider),**kw))
    result=client.post('/api/agent/jdt/avatar/token',headers={'x-fixture-user':'one'},json={'avatarConsent':True,'voiceProfileSha256':avatar.profile_digest()})
    assert result.status_code==200
    assert result.json()['accessToken']=='temporary-only'
    assert result.headers['cache-control']=='no-store' and result.headers['x-content-type-options']=='nosniff'
    assert 'fixture-permanent-secret' not in result.text
    assert 'mode=raw_stream' in result.json()['runtime']['embedUrl']
    assert result.json()['runtime']['asset']['reviewState']=='APPROVED'
