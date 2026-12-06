"""Actual PostgreSQL pool, role guards and router integration."""
import os

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from test_jdt_database_preflight import ordinary_login, database

pytestmark = pytest.mark.no_db


def test_preserves_global_callbacks_when_no_dedicated_configuration(monkeypatch):
    from jdt_database import memory_store
    from core.deps import acquire_conn, release_conn
    monkeypatch.delenv('JDT_DATABASE_URL', raising=False)
    store = memory_store(acquire_conn, release_conn)
    assert store.get_db is acquire_conn and store.release_db is release_conn


def test_real_dedicated_pool_isolates_owners_and_does_not_use_global_callbacks(ordinary_login, monkeypatch):
    from jdt_database import memory_store
    dsn, _ = ordinary_login
    monkeypatch.setenv('JDT_DATABASE_URL', dsn)
    store = memory_store(None, None)
    source = store.get_db.__self__
    one = {'email':'one@example.test','tenant_id':'one'}
    two = {'email':'one@example.test','tenant_id':'two'}
    try:
        store.set_consent(one, True)
        store.remember(one, 'language', '中文')
        assert store.snapshot(one)['items'][0]['value'] == '中文'
        assert store.snapshot(two)['items'] == []
        conn = source.acquire()
        with conn.cursor() as cur:
            cur.execute('SELECT pg_backend_pid(), current_user')
            pid, role = cur.fetchone()
        assert pid > 0 and role == ordinary_login[1]['role']
        source.release(conn)
    finally:
        source.close()
    assert source.pool.closed


def test_invalid_or_privileged_dedicated_connection_fails_without_global_fallback(monkeypatch):
    from jdt_database import memory_store
    for dsn in ['private-invalid-dsn-canary', os.environ['JDT_TEST_DATABASE_URL']]:
        monkeypatch.setenv('JDT_DATABASE_URL', dsn)
        store = memory_store(None, None)
        source = store.get_db.__self__
        try:
            with pytest.raises(HTTPException) as failure:
                store.snapshot({'email':'one@example.test'})
            assert failure.value.status_code == 503
            assert 'private-invalid-dsn-canary' not in str(failure.value.detail)
        finally:
            source.close()


def test_existing_router_uses_dedicated_database_for_real_memory_requests(ordinary_login, monkeypatch):
    from routers import agent
    monkeypatch.setenv('JDT_DATABASE_URL', ordinary_login[0])
    original = dict(agent._state)
    app = FastAPI()
    agent.init_agent_router(get_session_user=lambda request: {'email':'one@example.test','tenant_id':'one'})
    source = agent._state['memory_store'].get_db.__self__
    app.include_router(agent.router)
    try:
        with TestClient(app) as client:
            response = client.get('/api/agent/jdt/memory')
            assert response.status_code == 200
            assert response.json()['items'] == []
    finally:
        source.close()
        agent._state.clear()
        agent._state.update(original)


def test_reinitializing_router_closes_previous_dedicated_pool_without_leaking_connections(ordinary_login, monkeypatch):
    from routers import agent
    monkeypatch.setenv('JDT_DATABASE_URL', ordinary_login[0])
    original = dict(agent._state)
    first_source = None
    second_source = None
    try:
        agent.init_agent_router(get_session_user=lambda request: {'email': 'one@example.test', 'tenant_id': 'one'})
        first_source = agent._state['memory_store'].get_db.__self__
        conn = first_source.acquire()
        first_source.release(conn)
        assert not first_source.pool.closed

        agent.init_agent_router(get_session_user=lambda request: {'email': 'two@example.test', 'tenant_id': 'two'})
        second_source = agent._state['memory_store'].get_db.__self__
        assert first_source is not second_source
        assert first_source.pool.closed
        assert not second_source.pool.closed
    finally:
        if first_source is not None:
            first_source.close()
        if second_source is not None:
            second_source.close()
        agent._state.clear()
        agent._state.update(original)


def test_blank_deepseek_model_and_runtime_template_or_ttl_edges_fail_closed(ordinary_login, monkeypatch):
    from types import SimpleNamespace
    import jdt
    from core.ratelimit import limiter
    from routers import agent

    monkeypatch.setenv('JDT_DEEPSEEK_MODEL', '   ')
    monkeypatch.setattr(jdt, 'get_provider', lambda: jdt.MockLLMProvider())
    monkeypatch.setattr(jdt, 'settings', SimpleNamespace(deepseek_api_key='fixture-deepseek-key'))
    assert jdt.real_provider().model == 'deepseek-flash'

    monkeypatch.setenv('JDT_DATABASE_URL', ordinary_login[0])
    monkeypatch.setenv('TAVILY_API_KEY', 'your_tavily_api_key')
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_ID', 'your_client_id')
    monkeypatch.setenv('DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET', 'placeholder_secret')
    monkeypatch.setenv('DIGITAL_HUMAN_LIVESPEAK_EMBED_URL', 'https://metaperson.avatarsdk.com/livespeak/index.html')
    monkeypatch.setenv('LIVEKIT_URL', 'wss://livekit.example.test')
    monkeypatch.setenv('LIVEKIT_API_KEY', 'livekit-fixture-key')
    monkeypatch.setenv('LIVEKIT_API_SECRET', 'livekit-fixture-secret')
    monkeypatch.setenv('DIGITAL_HUMAN_LIVEKIT_AGENT_READY', 'true')
    monkeypatch.setenv('DIGITAL_HUMAN_LIVEKIT_TOKEN_TTL', '')
    monkeypatch.setattr(agent, '_settings', SimpleNamespace(deepgram_api_key='your_deepgram_api_key'))

    original = dict(agent._state)
    limiter.reset()
    app = FastAPI()
    app.state.limiter = limiter
    agent.init_agent_router(get_session_user=lambda request: {'email': 'one@example.test', 'tenant_id': 'one'})
    source = agent._state['memory_store'].get_db.__self__
    app.include_router(agent.router)
    try:
        with TestClient(app) as client:
            runtime = client.get('/api/agent/jdt/runtime')
            assert runtime.status_code == 200
            body = runtime.json()
            assert body['databaseReady'] is True
            assert body['speechInput']['uploadConfigured'] is False
            assert body['search']['configured'] is False
            assert body['avatar']['metaPersonConfigured'] is False
            assert body['livekit']['configured'] is False

            token_resp = client.post('/api/agent/jdt/livekit/token', json={'audioConsent': True})
            assert token_resp.status_code == 503

            monkeypatch.setenv('DIGITAL_HUMAN_LIVEKIT_TOKEN_TTL', '300')
            monkeypatch.setenv('LIVEKIT_API_KEY', 'your_livekit_key')
            monkeypatch.setenv('LIVEKIT_API_SECRET', 'placeholder_secret_12345678901234567890')
            placeholder_runtime = client.get('/api/agent/jdt/runtime').json()
            assert placeholder_runtime['livekit']['configured'] is False
            placeholder_token = client.post('/api/agent/jdt/livekit/token', json={'audioConsent': True})
            assert placeholder_token.status_code == 503
    finally:
        source.close()
        agent._state.clear()
        agent._state.update(original)

