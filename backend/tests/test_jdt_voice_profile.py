from types import SimpleNamespace

import pytest
import jdt_speech as speech

pytestmark = pytest.mark.no_db


@pytest.fixture(autouse=True)
def configuration(monkeypatch):
    monkeypatch.setattr(speech,'settings',SimpleNamespace(elevenlabs_api_key='protocol-fixture',elevenlabs_voice_id='XrExE9yKIg1WjnnlVkGX'))
    for name in ['JDT_ELEVENLABS_VOICE_ID','JDT_ELEVENLABS_MODEL','JDT_VOICE_DISPLAY_NAME']:monkeypatch.delenv(name,raising=False)


def test_known_default_is_preset_but_no_exclusivity_or_license_approval_is_fabricated():
    profile=speech.voice_profile()
    assert profile['voiceKind']=='PROVIDER_PRESET' and profile['clonedPerson'] is False
    assert profile['exclusive'] is None
    assert profile['rightsReviewState']=='OPERATOR_REVIEW_REQUIRED'
    digest = speech.profile_digest()
    display = speech.display_voice_profile()
    assert display == {**profile, 'name': '灵儿标准音色'}
    assert speech.profile_digest() == digest
    assert speech.voice_ready()


def test_custom_id_and_label_are_bound_to_profile_without_false_clone_claim(monkeypatch):
    before=speech.profile_digest()
    monkeypatch.setenv('JDT_ELEVENLABS_VOICE_ID','custom_voice_123')
    monkeypatch.setenv('JDT_VOICE_DISPLAY_NAME','小迪原创候选音色')
    profile=speech.voice_profile()
    assert profile['voiceId']=='custom_voice_123' and profile['name']=='小迪原创候选音色'
    assert speech.display_voice_profile() == {**profile, 'name': '灵儿原创候选音色'}
    assert profile['voiceKind']=='CONFIGURED_VOICE' and profile['clonedPerson'] is None
    assert speech.profile_digest()!=before
    first=speech.profile_digest();monkeypatch.setenv('JDT_ELEVENLABS_MODEL','eleven_turbo_v2_5')
    assert speech.profile_digest()!=first


@pytest.mark.parametrize('name,value',[('JDT_ELEVENLABS_VOICE_ID','../bad'),('JDT_ELEVENLABS_MODEL','../../other')])
def test_invalid_voice_or_model_is_not_ready(monkeypatch,name,value):
    monkeypatch.setenv(name,value)
    assert not speech.voice_ready()
