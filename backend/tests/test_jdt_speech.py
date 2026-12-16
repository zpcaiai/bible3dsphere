import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

import jdt_speech as speech
from test_jdt_memory import ONE, store_for
from test_jdt_memory_schema import database

pytestmark = pytest.mark.no_db


@pytest.fixture(autouse=True)
def voice(monkeypatch):
    monkeypatch.setattr(speech, "settings", SimpleNamespace(elevenlabs_api_key="protocol-fixture", elevenlabs_voice_id="fixture_voice_123"))


def test_private_reading_is_not_publication_and_sensitive_content_stays_reviewed(database):
    store = store_for(database)
    receipt = speech.issue_receipt(store, ONE, "学习编程", "每天练习一个小程序。")
    assert receipt["available"] and receipt["contentPublished"] is False
    protected = speech.issue_receipt(store, ONE, "请解释圣经", "这里是一段经文解释。")
    assert protected["available"] is False
    assert protected["reviewState"] == "INDEPENDENT_REVIEW_REQUIRED"
    with pytest.raises(HTTPException):
        speech.consume_receipt(store, ONE, token=receipt["token"], text="每天练习一个小程序。", confirmed=False)
    with pytest.raises(HTTPException):
        speech.consume_receipt(store, {**ONE, "tenant_id": "other"}, token=receipt["token"], text="每天练习一个小程序。", confirmed=True)
    with pytest.raises(HTTPException):
        speech.consume_receipt(store, ONE, token=receipt["token"], text="已篡改", confirmed=True)
    assert speech.consume_receipt(store, ONE, token=receipt["token"], text="每天练习一个小程序。", confirmed=True) == receipt["receiptId"]
    with pytest.raises(HTTPException):
        speech.consume_receipt(store, ONE, token=receipt["token"], text="每天练习一个小程序。", confirmed=True)


def test_actual_audio_protocol_bytes_and_pinned_voice_not_arbitrary_text(database):
    store = store_for(database)
    text = "每天练习一个小程序。"
    receipt = speech.issue_receipt(store, ONE, "学习编程", text)
    sent = []
    def transport(request):
        sent.append(request)
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=b"ID3" + b"a" * 128)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            return await speech.synthesize_private(store, ONE, token=receipt["token"], text=text, confirmed=True, client=client)
    data = asyncio.run(run())
    assert data.startswith(b"ID3")
    assert "fixture_voice_123" in str(sent[0].url)
    with store.transaction(ONE) as (cur, *_):
        cur.execute("SELECT state,answer_sha256 FROM jdt_playback_receipts WHERE id=%s", (receipt["receiptId"],))
        assert cur.fetchone() == ("CONSUMED", speech.digest(text))


def test_receipt_rejects_the_other_slot_and_changed_voice_before_provider(database, monkeypatch):
    store = store_for(database)
    text = "每天练习一个小程序。"
    monkeypatch.setenv("JDT_ELEVENLABS_MALE_VOICE_ID", "recorded_male_1")
    receipt = speech.issue_receipt(store, ONE, "学习编程", text, gender="male")
    assert receipt["voiceProfile"]["voiceId"] == "recorded_male_1"
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(200, headers={"content-type": "audio/mpeg"}, content=b"ID3" + b"a" * 128)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            for gender, configured in (("female", "recorded_male_1"), ("male", "recorded_male_2")):
                monkeypatch.setenv("JDT_ELEVENLABS_MALE_VOICE_ID", configured)
                with pytest.raises(HTTPException) as mismatch:
                    await speech.synthesize_private(store, ONE, token=receipt["token"], text=text,
                                                    confirmed=True, client=client, gender=gender)
                assert mismatch.value.status_code == 409
            assert requests == []
            monkeypatch.setenv("JDT_ELEVENLABS_MALE_VOICE_ID", "recorded_male_1")
            assert (await speech.synthesize_private(store, ONE, token=receipt["token"], text=text,
                                                    confirmed=True, client=client, gender="male")).startswith(b"ID3")

    asyncio.run(run())
    assert [request.url.path for request in requests] == ["/v1/text-to-speech/recorded_male_1"]


@pytest.mark.parametrize("gender,custom", [("male", False), ("female", False), ("male", True)])
def test_only_confirmed_default_slots_can_fall_back_without_timestamps(database, monkeypatch, gender, custom):
    from routers import verse

    store = store_for(database)
    text = "每天练习一个小程序。"
    field = f"JDT_ELEVENLABS_{gender.upper()}_VOICE_ID"
    monkeypatch.delenv(field, raising=False)
    if custom:
        monkeypatch.setenv(field, "approved_custom_voice")
    grant = speech.issue_receipt(store, ONE, "学习编程", text, gender=gender)
    fallback_audio = b"ID3" + b"z" * 128
    fallback_calls = []

    async def fallback(value, **options):
        fallback_calls.append((value, options))
        return fallback_audio

    monkeypatch.setattr(verse, "synthesize_speech", fallback)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(403))) as client:
            return await speech.synthesize_private(store, ONE, token=grant["token"], text=text,
                                                   confirmed=True, client=client, gender=gender, with_timing=True)

    if custom:
        with pytest.raises(HTTPException) as rejected:
            asyncio.run(run())
        assert rejected.value.status_code == 502
        assert fallback_calls == []
    else:
        import base64
        import hashlib
        result = asyncio.run(run())
        assert base64.b64decode(result["audioBase64"]) == fallback_audio
        assert result["audioSha256"] == hashlib.sha256(fallback_audio).hexdigest()
        assert result["renderMode"] == "SAME_GENDER_PRESET_FALLBACK"
        assert result["timing"] is None and result["originalTiming"] is None
        assert fallback_calls == [(text, {"voice_gender": gender, "allow_elevenlabs": False})]
    with store.transaction(ONE) as (cur, *_):
        cur.execute("SELECT state FROM jdt_playback_receipts WHERE id=%s", (grant["receiptId"],))
        assert cur.fetchone() == (("FAILED" if custom else "CONSUMED"),)


def test_cancelled_synthesis_finalizes_receipt_without_allowing_retry(database):
    store = store_for(database)
    text = "每天练习一个小程序。"
    receipt = speech.issue_receipt(store, ONE, "学习编程", text)
    requests = []

    def receipt_state():
        with store.transaction(ONE) as (cur, *_):
            cur.execute("SELECT state FROM jdt_playback_receipts WHERE id=%s", (receipt["receiptId"],))
            return cur.fetchone()[0]

    async def run():
        entered = asyncio.Event()

        async def transport(request):
            requests.append(request)
            entered.set()
            await asyncio.Future()

        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            synthesis = asyncio.create_task(speech.synthesize_private(
                store, ONE, token=receipt["token"], text=text, confirmed=True, client=client))
            await asyncio.wait_for(entered.wait(), timeout=5)
            assert receipt_state() == "RENDERING"
            synthesis.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(synthesis, timeout=5)
            assert receipt_state() == "FAILED"
            with pytest.raises(HTTPException) as repeated:
                await speech.synthesize_private(
                    store, ONE, token=receipt["token"], text=text, confirmed=True, client=client)
            assert repeated.value.status_code == 409
            assert receipt_state() == "FAILED"

    asyncio.run(run())
    assert len(requests) == 1


@pytest.mark.parametrize("text", ["上帝现在告诉你", "请提供儿童性教育", "医疗用药建议", "我的密码是12345678", "I can replace your pastor"])
def test_no_private_owner_bypass_for_protected_topics(text):
    assert speech.owner_review_allowed("", text) is False
