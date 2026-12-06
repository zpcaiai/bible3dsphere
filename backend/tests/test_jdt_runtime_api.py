"""Actual route + PostgreSQL tests with an explicit local identity fixture."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.ratelimit import limiter
from routers import agent
from test_jdt_memory_schema import database

pytestmark = pytest.mark.no_db


@pytest.fixture(autouse=True)
def _hermetic_voice(monkeypatch):
    from dataclasses import replace
    import jdt_speech
    if not jdt_speech.voice_ready():
        monkeypatch.setattr(jdt_speech, "settings", replace(jdt_speech.settings, elevenlabs_api_key="hermetic-protocol-fixture"))


@pytest.fixture
def client(database):
    connect, _ = database
    previous = agent._state.copy()
    def user(request):
        role = request.headers.get("x-fixture-user")
        if role not in ("one", "two", "tenant-two"):
            return None
        return {"email": "two@example.test" if role == "two" else "one@example.test",
                "tenant_id": "tenant-two" if role == "tenant-two" else "tenant-one"}
    agent.init_agent_router(get_session_user=user, get_db=connect, release_db=lambda c: c.close())
    limiter.reset()
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(agent.router)
    with TestClient(app) as value:
        yield value
    agent._state.clear()
    agent._state.update(previous)


def test_memory_requires_trusted_identity_and_is_real_persistent_sql(client):
    h = {"x-fixture-user": "one"}
    assert client.get("/api/agent/jdt/memory").status_code == 401
    assert client.post("/api/agent/jdt/memory", headers=h, json={"kind": "language", "value": "中文"}).status_code == 403
    assert client.put("/api/agent/jdt/memory/consent", headers=h, json={"enabled": True}).status_code == 200
    saved = client.post("/api/agent/jdt/memory", headers=h, json={"kind": "language", "value": "中文"})
    assert saved.status_code == 200
    assert client.get("/api/agent/jdt/memory", headers=h).json()["items"][0]["value"] == "中文"
    assert client.get("/api/agent/jdt/memory", headers={"x-fixture-user": "two"}).json()["items"] == []
    assert client.get("/api/agent/jdt/memory", headers={"x-fixture-user": "tenant-two"}).json()["items"] == []
    assert client.post("/api/agent/jdt/memory", headers=h, json={"kind": "language", "value": "English", "tenant_id": "tenant-two"}).status_code == 422
    export = client.get("/api/agent/jdt/memory/export", headers=h).json()
    assert export["format"] == "xiaodi-preferences/v1" and len(export["items"]) == 1
    assert client.delete("/api/agent/jdt/memory/" + saved.json()["id"], headers=h).status_code == 200
    assert client.get("/api/agent/jdt/memory", headers=h).json()["items"] == []


def test_tool_registry_executes_only_declared_readonly_actions(client):
    h = {"x-fixture-user": "one"}
    assert client.get("/api/agent/jdt/tools", headers=h).json()["arbitraryCodeAllowed"] is False
    result = client.post("/api/agent/jdt/tools", headers=h, json={"tool": "calculator", "arguments": {"expression": "(19+2)*3"}})
    assert result.status_code == 200
    assert result.json()["result"]["value"] == "63"
    assert client.post("/api/agent/jdt/tools", headers=h, json={"tool": "shell", "arguments": {}}).status_code == 422
    assert client.post("/api/agent/jdt/tools", headers=h, json={"tool": "web_search", "arguments": {"query": "Python"}}).status_code == 403


def test_revocation_during_provider_request_discards_answer_and_prior_playback_grants(client, monkeypatch):
    # External HTTP protocol boundary fixture; all policy and SQL code executes.
    import httpx
    import jdt, llm_provider
    from jdt_speech import issue_receipt, consume_receipt
    from fastapi import HTTPException
    user = {'email':'one@example.test', 'tenant_id':'tenant-one'}
    store = agent._store()
    store.set_consent(user, True); store.remember(user, 'language', '中文')
    grant = issue_receipt(store, user, '学习', '今天学习新的知识。')
    def provider_response(request):
        store.set_consent(user, False)
        return httpx.Response(200, json={'choices':[{'message':{'content':'晚到的回答'}}]})
    provider = llm_provider.OpenAICompatibleProvider(api_key='boundary-fixture', base_url='https://provider.example.test', model='protocol', max_retries=0)
    monkeypatch.setattr(jdt, 'get_provider', lambda: provider)
    with httpx.Client(transport=httpx.MockTransport(provider_response)) as external:
        monkeypatch.setattr(llm_provider, '_HTTP_CLIENT', external)
        response = client.post('/api/agent/chat', headers={'x-fixture-user':'one'}, json={
            'agent':'jdt', 'consent':True, 'useMemory':True, 'prepareSpeech':True,
            'messages':[{'role':'user','content':'安排学习'}]})
    assert response.status_code == 409
    assert '晚到的回答' not in response.text
    with pytest.raises(HTTPException) as denied:
        consume_receipt(store, user, token=grant['token'], text='今天学习新的知识。', confirmed=True)
    assert denied.value.status_code == 409


def test_revocation_grant_is_hermetic_without_ambient_voice_env(client, monkeypatch):
    from jdt_speech import issue_receipt
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    grant = issue_receipt(agent._store(), {"email": "one@example.test", "tenant_id": "tenant-one"}, "学习", "今天学习新的知识。")
    assert grant["available"] is True and grant["token"]
