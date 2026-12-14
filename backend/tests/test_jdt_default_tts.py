"""HTTP and provider contract tests for selecting public preset voices."""

import base64
import json
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from core.ratelimit import limiter
from routers import verse

pytestmark = pytest.mark.no_db
AUDIO = b"ID3" + b"fixture" * 20


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(verse, "_state", {
        "elevenlabs_api_key": "protocol-test-key",
        "elevenlabs_voice_id": "legacy_public_voice",
        "google_tts_api_key": "protocol-google-key",
    })
    monkeypatch.setenv("JDT_ELEVENLABS_MALE_VOICE_ID", "private_voice_restricted")
    limiter.reset()
    app = FastAPI()
    app.include_router(verse.router)
    with TestClient(app) as test_client:
        yield test_client


@pytest.mark.parametrize("gender,voice_id", [
    ("male", "AaOhDHYJ1XLZk74lXhdE"), ("female", "QtY3JBOUKEB5xzrRfOKc"), (None, "legacy_public_voice"),
])
def test_ordinary_tts_only_sends_a_server_selected_preset(client, monkeypatch, gender, voice_id):
    paths = []
    async_client = httpx.AsyncClient

    def transport(request):
        paths.append(request.url.path)
        return httpx.Response(200, content=AUDIO)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: async_client(transport=httpx.MockTransport(transport), **kwargs))
    body = {"text": "每天练习一句。", "voice_name": "private_voice_restricted"}
    if gender:
        body["voice_gender"] = gender
    response = client.post("/api/tts", json=body)
    assert response.status_code == 200 and response.content == AUDIO
    assert paths == [f"/v1/text-to-speech/{voice_id}"]


def test_failed_male_synthesis_uses_male_edge_then_male_google(client, monkeypatch):
    calls = []
    async_client = httpx.AsyncClient

    def transport(request):
        if request.url.host == "api.elevenlabs.io":
            return httpx.Response(403)
        calls.append(json.loads(request.content)["voice"])
        return httpx.Response(200, json={"audioContent": base64.b64encode(AUDIO).decode()})

    class Edge:
        def __init__(self, text, voice, **kwargs):
            calls.append(voice)

        async def stream(self):
            yield {"type": "metadata"}

    def reject_gtts(**kwargs):
        pytest.fail("A gender-neutral fallback must not replace an explicit male voice")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: async_client(transport=httpx.MockTransport(transport), **kwargs))
    monkeypatch.setitem(sys.modules, "edge_tts", SimpleNamespace(Communicate=Edge))
    monkeypatch.setitem(sys.modules, "gtts", SimpleNamespace(gTTS=reject_gtts))
    response = client.post("/api/tts", json={"text": "每天练习一句。", "voice_gender": "male"})
    assert response.status_code == 200 and response.content == AUDIO
    assert calls == ["zh-CN-YunxiNeural", {"languageCode": "cmn-CN", "name": "cmn-CN-Wavenet-B", "ssmlGender": "MALE"}]
    assert client.post("/api/tts", json={"text": "短句", "voice_gender": "unknown"}).status_code == 422
