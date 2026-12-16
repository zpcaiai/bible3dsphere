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


@pytest.mark.parametrize("gender,preset", [("male", "AaOhDHYJ1XLZk74lXhdE"), ("female", "QtY3JBOUKEB5xzrRfOKc")])
def test_voice_slot_uses_its_own_preset_or_configured_voice(gender, preset):
    env = {"JDT_ELEVENLABS_VOICE_ID": "legacy_custom_voice",
           "JDT_ELEVENLABS_MALE_VOICE_ID": "  " if gender == "male" else "other_custom_voice",
           "JDT_ELEVENLABS_FEMALE_VOICE_ID": "  " if gender == "female" else "other_custom_voice"}
    original_digest = speech.profile_digest(environ=env)
    profile = speech.voice_profile(environ=env, gender=gender)
    assert profile["voiceId"] == preset and profile["voiceKind"] == "PROVIDER_PRESET"
    assert profile["gender"] == gender
    env[f"JDT_ELEVENLABS_{gender.upper()}_VOICE_ID"] = "selected_custom_voice"
    profile = speech.voice_profile(environ=env, gender=gender)
    assert profile["voiceId"] == "selected_custom_voice" and profile["voiceKind"] == "CONFIGURED_VOICE"
    assert speech.profile_digest(environ=env) == original_digest
    assert speech.profile_digest(environ=env, gender=gender) != original_digest


def test_operator_default_keeps_legacy_until_explicitly_set():
    env = {"JDT_ELEVENLABS_VOICE_ID": "legacy_custom_voice", "JDT_VOICE_GENDER": "女"}
    assert speech.voice_profile(environ=env)["gender"] == "female"
    assert speech.voice_profile(environ=env, gender="male")["gender"] == "male"
    del env["JDT_VOICE_GENDER"]
    assert speech.voice_profile(environ=env)["voiceId"] == "legacy_custom_voice"
    assert "gender" not in speech.voice_profile(environ=env)
