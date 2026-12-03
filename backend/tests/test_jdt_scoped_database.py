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
