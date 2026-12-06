"""Real route/SQL boundaries; provider protocol tests live in test_jdt_speech."""
import pytest
from test_jdt_runtime_api import client
from test_jdt_memory_schema import database
from routers import agent
from jdt_speech import issue_receipt

pytestmark = pytest.mark.no_db


@pytest.fixture(autouse=True)
def _hermetic_voice(monkeypatch):
    from dataclasses import replace
    import jdt_speech
    if not jdt_speech.voice_ready():
        monkeypatch.setattr(jdt_speech, "settings", replace(jdt_speech.settings, elevenlabs_api_key="hermetic-protocol-fixture"))


def test_runtime_requires_auth_and_observes_actual_schema(client, monkeypatch):
    monkeypatch.delenv("LIVEKIT_URL", raising=False)
    assert client.get('/api/agent/jdt/runtime').status_code == 401
    result = client.get('/api/agent/jdt/runtime', headers={'x-fixture-user': 'one'})
    assert result.status_code == 200
    assert result.json()['databaseReady'] is True
    assert result.json()['livekit']['configured'] is False
    assert result.json()['voice']['runtimeVerified'] is False
    assert client.post('/api/agent/jdt/livekit/token', headers={'x-fixture-user': 'one'}, json={'audioConsent': True}).status_code == 503


def test_runtime_uses_existing_vendor_config_names_and_bounds_source_urls(client, monkeypatch):
    from jdt_tools import public_https_url
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_ID', 'protocol-test-id')
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET', 'protocol-test-secret')
    monkeypatch.setenv('DIGITAL_HUMAN_LIVESPEAK_EMBED_URL', 'https://vendor.example.test/play')
    assert client.get('/api/agent/jdt/runtime', headers={'x-fixture-user':'one'}).json()['avatar']['metaPersonConfigured'] is True
    assert public_https_url('https://docs.python.org/3/')
    assert not public_https_url('https://docs.python.org/' + 'x'*2048)
    assert not public_https_url('https://docs.python.org/\nprivate')
    assert not public_https_url('https://user:secret@example.com/')


def test_playback_rejects_unconfirmed_tampered_or_wrong_scope_before_provider(client):
    user = {'email': 'one@example.test', 'tenant_id': 'tenant-one'}
    text = '今天一起学习一个新概念。'
    receipt = issue_receipt(agent._store(), user, '聊聊学习', text)
    assert receipt['available']
    body = {'token': receipt['token'], 'text': text, 'privatePlaybackConfirmed': False}
    assert client.post('/api/agent/jdt/speech', json=body).status_code == 401
    assert client.post('/api/agent/jdt/speech', headers={'x-fixture-user':'one'}, json=body).status_code == 403
    body['privatePlaybackConfirmed'] = True
    assert client.post('/api/agent/jdt/speech', headers={'x-fixture-user':'two'}, json=body).status_code == 409
    assert client.post('/api/agent/jdt/speech', headers={'x-fixture-user':'one'}, json={**body, 'text':'不同的回答'}).status_code == 409
    assert client.post('/api/agent/jdt/speech', headers={'x-fixture-user':'one'}, json={**body, 'tenant_id':'other'}).status_code == 422


def test_timed_audio_json_route_preserves_single_use_review_and_no_store(client, monkeypatch):
    import base64
    import httpx
    import jdt_speech
    from test_jdt_alignment import payload
    user={'email':'one@example.test','tenant_id':'tenant-one'}
    grant=issue_receipt(agent._store(),user,'问候','你好。')
    real_async_client=httpx.AsyncClient
    def provider(request):
        assert request.url.path.endswith('/with-timestamps')
        return httpx.Response(200,json=payload())
    monkeypatch.setattr(jdt_speech.httpx,'AsyncClient',lambda **kwargs:real_async_client(transport=httpx.MockTransport(provider),**kwargs))
    body={'token':grant['token'],'text':'你好。','privatePlaybackConfirmed':True,'withTiming':True}
    result=client.post('/api/agent/jdt/speech',headers={'x-fixture-user':'one'},json=body)
    assert result.status_code==200
    assert result.headers['cache-control']=='no-store'
    assert result.json()['timing']['phonemeVisemes'] is False
    assert base64.b64decode(result.json()['audioBase64']).startswith(b'ID3')
    assert client.post('/api/agent/jdt/speech',headers={'x-fixture-user':'one'},json=body).status_code==409
    assert client.post('/api/agent/jdt/speech',headers={'x-fixture-user':'one'},json={**body,'withTiming':'true'}).status_code==422


@pytest.fixture
def model_protocol(monkeypatch):
    """Only the external model HTTP response is a fixture; route/policy/SQL are real."""
    from dataclasses import replace
    import httpx
    import jdt
    import jdt_speech
    import llm_provider
    calls = []
    answer = '今天一起学习一个新概念。'
    provider = llm_provider.OpenAICompatibleProvider(api_key='external-protocol-fixture',
        base_url='https://provider.example.test', model='protocol', max_retries=0)
    monkeypatch.setattr(jdt, 'get_provider', lambda: provider)
    monkeypatch.setattr(jdt_speech, 'settings', replace(jdt_speech.settings,
        elevenlabs_api_key='external-protocol-fixture', elevenlabs_voice_id='fixturevoice123'))
    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(200, json={'choices': [{'message': {'content': answer}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as external:
        monkeypatch.setattr(llm_provider, '_HTTP_CLIENT', external)
        yield calls, answer


def use_real_privileged_connection(database, monkeypatch):
    from jdt_memory import JdtMemoryStore
    connect, admin = database
    leased_pids = []
    def acquire():
        conn = connect()
        with conn.cursor() as cur:
            cur.execute('RESET ROLE')
            cur.execute('SELECT pg_backend_pid(),rolsuper OR rolbypassrls FROM pg_catalog.pg_roles WHERE rolname=current_user')
            pid, privileged = cur.fetchone()
            assert pid > 0 and privileged is True
            leased_pids.append(pid)
        conn.commit()
        return conn
    monkeypatch.setitem(agent._state, 'memory_store', JdtMemoryStore(acquire, lambda conn: conn.close()))
    return admin, leased_pids


def test_optional_speech_storage503_retains_text_without_grant_or_model_retry(client, database, monkeypatch, model_protocol):
    admin, pids = use_real_privileged_connection(database, monkeypatch)
    calls, answer = model_protocol
    result = client.post('/api/agent/chat', headers={'x-fixture-user': 'one'}, json={
        'agent': 'jdt', 'consent': True, 'prepareSpeech': True,
        'messages': [{'role': 'user', 'content': '聊聊学习'}]})
    assert result.status_code == 200
    assert result.json()['reply'] == answer and result.json()['state'] == 'DRAFT'
    assert result.json()['speechCandidate'] == {'available': False, 'reason': 'SPEECH_PREPARATION_UNAVAILABLE'}
    assert len(calls) == 1 and len(pids) == 1
    assert 'token' not in result.json()['speechCandidate']
    with admin.cursor() as cur:
        cur.execute('SELECT count(*) FROM jdt_playback_receipts')
        assert cur.fetchone()[0] == 0


def test_optional_speech_does_not_swallow_real_identity403(client, database, monkeypatch, model_protocol):
    original = agent._state['get_session_user']
    def invalid_tenant(request):
        user = original(request)
        return {**user, 'tenant_id': 'x' * 301} if user else None
    monkeypatch.setitem(agent._state, 'get_session_user', invalid_tenant)
    calls, answer = model_protocol
    result = client.post('/api/agent/chat', headers={'x-fixture-user': 'one'}, json={
        'agent': 'jdt', 'consent': True, 'prepareSpeech': True,
        'messages': [{'role': 'user', 'content': '聊聊学习'}]})
    assert result.status_code == 403 and answer not in result.text
    assert len(calls) == 1
    with database[1].cursor() as cur:
        cur.execute('SELECT count(*) FROM jdt_playback_receipts')
        assert cur.fetchone()[0] == 0


def test_plain_text_skips_privileged_database_and_speech_preparation(client, database, monkeypatch, model_protocol):
    admin, pids = use_real_privileged_connection(database, monkeypatch)
    calls, answer = model_protocol
    result = client.post('/api/agent/chat', headers={'x-fixture-user': 'one'}, json={
        'agent': 'jdt', 'consent': True, 'prepareSpeech': False,
        'messages': [{'role': 'user', 'content': '聊聊学习'}]})
    assert result.status_code == 200 and result.json()['reply'] == answer
    assert 'speechCandidate' not in result.json() and len(calls) == 1 and pids == []
    with admin.cursor() as cur:
        cur.execute('SELECT count(*) FROM jdt_playback_receipts')
        assert cur.fetchone()[0] == 0


def test_speech_route_is_hermetic_without_ambient_voice_env(client, monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    user = {"email": "one@example.test", "tenant_id": "tenant-one"}
    receipt = issue_receipt(agent._store(), user, "聊聊学习", "今天一起学习一个新概念。")
    assert receipt["available"] is True and receipt["token"]
