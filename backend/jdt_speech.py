"""Server-bound private playback grants, not publication or theological approval."""
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
from uuid import uuid4

from fastapi import HTTPException
import httpx

from core.config import settings
from crisis_engine import triage
from jdt_memory import SENSITIVE
from jdt import _RESTRICTED, _RELATIONSHIP
from theological_safety import TheologicalSafetyService
from jdt_alignment import parse_timed_audio
from jdt_voice_profiles import PRESET_VOICE_IDS, VoiceGender, default_voice_gender

REVIEW_REQUIRED = re.compile(
    r"圣经|经文|信仰|上帝|耶稣|基督|神学|牧养|牧师|祷告|教会|呼召|"
    r"儿童|未成年|青春期|孩子|性教育|医疗|用药|疾病|法律|投资|理财|"
    r"\b(god|jesus|christ|bible|church|prayer|pastor|theolog\w*|child\w*|minor\w*|teen\w*|medical|legal|invest\w*|sex\w*)\b", re.I,
)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _configured_key(value):
    key = (value or "").strip()
    return bool(key and not key.startswith(("your_", "placeholder")))


def voice_profile(environ=None, *, gender: VoiceGender | None = None):
    env = os.environ if environ is None else environ
    gender = gender or default_voice_gender(env)
    override = (env.get("JDT_ELEVENLABS_VOICE_ID") or "").strip()
    default_voice = (
        (env.get("ELEVENLABS_VOICE_ID") or "").strip() or "XrExE9yKIg1WjnnlVkGX"
        if environ is not None and "ELEVENLABS_VOICE_ID" in env
        else settings.elevenlabs_voice_id
    )
    voice_id = override or default_voice
    custom = bool(override) or voice_id != 'XrExE9yKIg1WjnnlVkGX'
    raw_model = env.get("JDT_ELEVENLABS_MODEL")
    model = (raw_model.strip() if isinstance(raw_model, str) else "") or "eleven_multilingual_v2"
    label = (env.get('JDT_VOICE_DISPLAY_NAME') or '').strip()[:40]
    if gender:
        slot = gender.upper()
        override = (env.get(f"JDT_ELEVENLABS_{slot}_VOICE_ID") or "").strip()
        custom = bool(override)
        voice_id = override or PRESET_VOICE_IDS[gender]
        label = (env.get(f"JDT_VOICE_{slot}_DISPLAY_NAME") or "").strip()[:40] if custom else ""
        label = label or f"灵儿{'专属' if custom else '默认'}{'男声' if gender == 'male' else '女声'}"
    return {"id": "xiaodi-configured-v1" if custom else "xiaodi-standard-v1",
            "name": label or ("小迪配置音色" if custom else "小迪标准音色"), "provider": "elevenlabs",
            "voiceId": voice_id, "model": model, "voiceKind": "CONFIGURED_VOICE" if custom else "PROVIDER_PRESET",
            "clonedPerson": None if custom else False, "exclusive": None,
            "rightsReviewState": "OPERATOR_REVIEW_REQUIRED",
            "voiceSettings": {"stability": 0.6, "similarity_boost": 0.8, "style": 0.2, "speed": 0.96},
            **({"gender": gender} if gender else {})}


def display_voice_profile(*, gender: VoiceGender | None = None, profile=None):
    # A display name change must leave signed playback and reviewed voice bindings valid.
    profile = dict(voice_profile(gender=gender) if profile is None else profile)
    if profile["name"].startswith("小迪"):
        profile["name"] = profile["name"].replace("小迪", "灵儿", 1)
    return profile


def voice_ready(environ=None, *, gender: VoiceGender | None = None, profile=None):
    env = os.environ if environ is None else environ
    api_key = (
        env.get("ELEVENLABS_API_KEY", "")
        if environ is not None and "ELEVENLABS_API_KEY" in env
        else settings.elevenlabs_api_key
    )
    profile = voice_profile(environ=environ, gender=gender) if profile is None else profile
    return bool(_configured_key(api_key) and re.fullmatch(r"[A-Za-z0-9_-]{8,100}", profile["voiceId"] or "")
                and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", profile['model']))


def profile_digest(environ=None, *, gender: VoiceGender | None = None, profile=None):
    profile = voice_profile(environ=environ, gender=gender) if profile is None else profile
    return digest(json.dumps(profile, sort_keys=True))


def owner_review_allowed(question, answer):
    text = question + "\n" + answer
    return (len(answer) <= 5000 and not SENSITIVE.search(text)
            and not REVIEW_REQUIRED.search(text) and not _RESTRICTED.search(text)
            and not _RELATIONSHIP.search(text) and triage(text)["riskLevel"] == "green"
            and TheologicalSafetyService().review(answer, agent_name="jdt", log=False).verdict == "pass")


def issue_receipt(store, user, question, answer, *, gender: VoiceGender | None = None):
    profile = voice_profile(gender=gender)
    if not voice_ready(profile=profile):
        return {"available": False, "reason": "VOICE_NOT_CONFIGURED"}
    allowed = owner_review_allowed(question, answer)
    token = secrets.token_urlsafe(32)
    receipt_id = str(uuid4())
    review = "OWNER_REVIEW_ALLOWED" if allowed else "INDEPENDENT_REVIEW_REQUIRED"
    with store.transaction(user) as (cur, email, tenant):
        cur.execute("DELETE FROM jdt_playback_receipts WHERE owner_email=%s AND tenant_id=%s AND expires_at<=now()", (email, tenant))
        cur.execute("""INSERT INTO jdt_playback_receipts
            (id,token_sha256,owner_email,tenant_id,answer_sha256,voice_sha256,review_state)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""", (receipt_id, digest(token), email, tenant, digest(answer), profile_digest(profile=profile), review))
    return {"available": allowed, "receiptId": receipt_id, "token": token,
            "reviewState": review, "expiresIn": 300, "voiceProfile": display_voice_profile(profile=profile),
            "scope": "PRIVATE_PLAYBACK_ONLY", "contentPublished": False}


def consume_receipt(store, user, *, token, text, confirmed, profile=None):
    if confirmed is not True:
        raise HTTPException(403, "请先核对这一条回答，并明确同意将它发送给语音服务朗读")
    if not isinstance(token, str) or not 32 <= len(token) <= 128 or not isinstance(text, str) or not 1 <= len(text) <= 5000:
        raise HTTPException(422, "无效的朗读请求")
    if not owner_review_allowed("", text):
        raise HTTPException(403, "这条内容仍需独立人工审核，不能用私有朗读确认代替")
    with store.transaction(user) as (cur, email, tenant):
        cur.execute("""UPDATE jdt_playback_receipts SET state='RENDERING'
            WHERE token_sha256=%s AND owner_email=%s AND tenant_id=%s
            AND answer_sha256=%s AND voice_sha256=%s AND review_state='OWNER_REVIEW_ALLOWED'
            AND state='ISSUED' AND expires_at>now() RETURNING id""",
                    (digest(token), email, tenant, digest(text), profile_digest(profile=profile)))
        row = cur.fetchone()
        if not row:
            raise HTTPException(409, "朗读凭证已失效、内容不匹配或不属于当前会话")
    return str(row[0])


def finish_receipt(store, user, receipt_id, state):
    if state not in ("CONSUMED", "FAILED"):
        raise ValueError("invalid playback state")
    with store.transaction(user) as (cur, email, tenant):
        cur.execute("UPDATE jdt_playback_receipts SET state=%s WHERE id=%s AND owner_email=%s AND tenant_id=%s AND state='RENDERING'", (state, receipt_id, email, tenant))


async def synthesize_private(store, user, *, token, text, confirmed, client=None, with_timing=False,
                             gender: VoiceGender | None = None):
    profile = voice_profile(gender=gender)
    if not voice_ready(profile=profile):
        raise HTTPException(503, "灵儿音色服务尚未配置")
    receipt_id = consume_receipt(store, user, token=token, text=text, confirmed=confirmed, profile=profile)
    preset_gender = profile.get("gender") if profile["voiceKind"] == "PROVIDER_PRESET" else None
    owned = client is None
    client = client or httpx.AsyncClient(timeout=6 if preset_gender else 30, follow_redirects=False)
    try:
        try:
            response = await client.post(
                f"https://api.elevenlabs.io/v1/text-to-speech/{profile['voiceId']}" + ('/with-timestamps' if with_timing else ''),
                params={"output_format": "mp3_44100_128"},
                headers={"xi-api-key": settings.elevenlabs_api_key, "Accept": "application/json" if with_timing else "audio/mpeg"},
                json={"text": text, "model_id": profile["model"], "voice_settings": profile["voiceSettings"]},
            )
            response.raise_for_status()
        except httpx.HTTPError:
            if not preset_gender:
                raise
            from routers.verse import synthesize_speech
            audio = await asyncio.wait_for(
                synthesize_speech(text, voice_gender=preset_gender, allow_elevenlabs=False), timeout=12,
            )
            if not 64 <= len(audio) <= 8 * 1024 * 1024:
                raise ValueError("invalid fallback audio payload")
            result = {
                "renderMode": "SAME_GENDER_PRESET_FALLBACK", "contentType": "audio/mpeg",
                "audioBase64": base64.b64encode(audio).decode("ascii"),
                "audioSha256": hashlib.sha256(audio).hexdigest(), "timing": None, "originalTiming": None,
            } if with_timing else audio
        else:
            content_type = response.headers.get("content-type", "").split(";")[0]
            if with_timing:
                if content_type != 'application/json' or len(response.content) > 14 * 1024 * 1024:
                    raise ValueError('invalid timed audio response')
                result = parse_timed_audio(response.json())
            elif content_type not in ("audio/mpeg", "audio/mp3") or not 64 <= len(response.content) <= 8 * 1024 * 1024:
                raise ValueError("invalid audio payload")
            else:
                result = response.content
        finish_receipt(store, user, receipt_id, "CONSUMED")
        return result
    except asyncio.CancelledError as cancelled:
        try:
            finish_receipt(store, user, receipt_id, "FAILED")
        except Exception as cleanup_error:
            raise cancelled from cleanup_error
        raise
    except (httpx.HTTPError, HTTPException, TimeoutError, ValueError):
        finish_receipt(store, user, receipt_id, "FAILED")
        raise HTTPException(502, "语音生成失败，请保留文字；本次没有可播放音频") from None
    finally:
        if owned:
            await client.aclose()
