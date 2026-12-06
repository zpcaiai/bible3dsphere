"""Native SQL + external HTTP protocol boundary; real service proof is separate."""
import asyncio
import base64
import copy

import httpx
import pytest
from fastapi import HTTPException
from jdt_alignment import parse_timed_audio
import jdt_speech as speech
from test_jdt_memory import ONE, store_for
from test_jdt_memory_schema import database

pytestmark = pytest.mark.no_db


@pytest.fixture(autouse=True)
def _hermetic_voice(monkeypatch):
    from dataclasses import replace
    if not speech.voice_ready():
        monkeypatch.setattr(speech, "settings", replace(speech.settings, elevenlabs_api_key="hermetic-protocol-fixture"))


def payload():
    return {'audio_base64':base64.b64encode(b'ID3'+b'a'*128).decode(),
            'alignment':{'characters':['你','好'], 'character_start_times_seconds':[0,0.2], 'character_end_times_seconds':[0.2,0.4]}}


def normalized_payload():
    data = payload()
    data['normalized_alignment'] = {'characters':['Ni','Hao'],
        'character_start_times_seconds':[0,0.2], 'character_end_times_seconds':[0.2,0.4]}
    return data


def test_original_characters_are_retained_when_provider_normalizes_to_pinyin():
    data = normalized_payload()
    result = parse_timed_audio(data)
    assert result['timing']['characters'] == ['Ni','Hao']
    assert result['timing']['normalization'] == 'PROVIDER_NORMALIZED'
    assert result['originalTiming']['characters'] == ['你','好']
    assert result['originalTiming']['starts'] == data['alignment']['character_start_times_seconds']
    assert result['originalTiming']['ends'] == data['alignment']['character_end_times_seconds']
    assert result['originalTiming']['normalization'] == 'PROVIDER_ORIGINAL'
    assert result['originalTiming']['phonemeVisemes'] is False
    del data['alignment']
    assert parse_timed_audio(data)['originalTiming'] is None


@pytest.mark.parametrize('field,value', [('characters',[]),
    ('character_start_times_seconds',[0,float('nan')]),('character_end_times_seconds',[0.4,0.2])])
def test_invalid_original_alignment_is_rejected_even_with_valid_normalization(field,value):
    data = normalized_payload()
    data['alignment'][field] = value
    with pytest.raises(ValueError):
        parse_timed_audio(data)


def test_real_audio_decode_and_exact_provider_arrays_without_claiming_visemes():
    result = parse_timed_audio(payload())
    assert base64.b64decode(result['audioBase64']).startswith(b'ID3')
    assert result['timing']['starts'] == [0,0.2]
    assert result['timing']['phonemeVisemes'] is False


@pytest.mark.parametrize('field,value', [('characters',[]),('characters',['你']),('character_start_times_seconds',[0,float('nan')]),('character_start_times_seconds',[0,True]),('character_start_times_seconds',[0.3,0.2]),('character_end_times_seconds',[0.2,601])])
def test_invalid_timings_fail_closed(field,value):
    data=payload();data['alignment'][field]=value
    with pytest.raises(ValueError):parse_timed_audio(data)


def test_missing_alignment_or_bad_base64_is_not_a_successful_fallback():
    for data in [{'audio_base64':'@@@'}, {**payload(),'alignment':None}]:
        with pytest.raises(ValueError):parse_timed_audio(data)


def test_timed_private_speech_uses_one_exact_grant_and_persists_actual_outcome(database):
    store=store_for(database);text='你好。';grant=speech.issue_receipt(store,ONE,'问候',text)
    sent=[]
    def transport(request):
        sent.append(request)
        return httpx.Response(200,json=payload())
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            return await speech.synthesize_private(store,ONE,token=grant['token'],text=text,confirmed=True,with_timing=True,client=client)
    result=asyncio.run(run());assert result['timing']['kind']=='PROVIDER_CHARACTER_ALIGNMENT'
    assert sent[0].url.path.endswith('/with-timestamps')
    with store.transaction(ONE) as (cur,*_):
        cur.execute('SELECT state FROM jdt_playback_receipts WHERE id=%s',(grant['receiptId'],))
        assert cur.fetchone()==('CONSUMED',)
    with pytest.raises(HTTPException) as denied:asyncio.run(run())
    assert denied.value.status_code==409 and len(sent)==1


def test_invalid_timed_payload_marks_sql_grant_failed(database):
    store=store_for(database);grant=speech.issue_receipt(store,ONE,'问候','你好。')
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request:httpx.Response(200,json={'audio_base64':'@@@'}))) as client:
            await speech.synthesize_private(store,ONE,token=grant['token'],text='你好。',confirmed=True,with_timing=True,client=client)
    with pytest.raises(HTTPException) as failed:asyncio.run(run())
    assert failed.value.status_code==502
    with store.transaction(ONE) as (cur,*_):
        cur.execute('SELECT state FROM jdt_playback_receipts WHERE id=%s',(grant['receiptId'],))
        assert cur.fetchone()==('FAILED',)


def test_alignment_grant_is_hermetic_without_ambient_voice_env(database, monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    store = store_for(database)
    grant = speech.issue_receipt(store, ONE, "问候", "你好。")
    assert grant["available"] is True and grant["token"]
