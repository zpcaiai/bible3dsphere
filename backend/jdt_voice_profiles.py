"""Voice slots selected by the character operator or the conversation UI."""

import os
from typing import Literal

VoiceGender = Literal["male", "female"]

# ElevenLabs Infinity voices. These replace the retiring legacy preset IDs.
PRESET_VOICE_IDS: dict[VoiceGender, str] = {
    "male": "AaOhDHYJ1XLZk74lXhdE",
    "female": "QtY3JBOUKEB5xzrRfOKc",
}


def default_voice_gender(environ=None) -> VoiceGender | None:
    env = os.environ if environ is None else environ
    value = (env.get("JDT_VOICE_GENDER") or "").strip().lower()
    if value in {"male", "男"}:
        return "male"
    if value in {"female", "女"}:
        return "female"
    return None
