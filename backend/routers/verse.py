"""
Verse retrieval & AI generation router.
Covers: /api/query, /api/guidance, /api/biblical-example, /api/verse-prayer,
        /api/meditation-questions, /api/translate, /api/sermon, /api/faith-qa,
        /api/tts, /api/punctuation
"""
import logging
logger = logging.getLogger(__name__)

import asyncio
import time
import traceback
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from core.ratelimit import limiter
from fastapi.responses import Response
from pydantic import BaseModel, Field
from jdt_voice_profiles import PRESET_VOICE_IDS, VoiceGender

router = APIRouter(prefix="/api", tags=["verse"])

_state: dict[str, Any] = {}


def init_verse_router(
    *,
    query_emotion_verses=None,
    assess_psychological_state=None,
    fetch_biblical_example=None,
    generate_sermon=None,
    generate_faith_qa=None,
    generate_faith_qa_fn=None,
    call_chat=None,
    save_history_entry=None,
    get_session_user=None,
    get_user_tags=None,
    build_user_context_prompt=None,
    startup_check=None,
    handle_exc=None,
    features_file=None,
    matches_file=None,
    embedding_cache_file=None,
    root_dir=None,
    debug: bool = False,
    google_tts_api_key: str = "",
    elevenlabs_api_key: str = "",
    elevenlabs_voice_id: str = "XrExE9yKIg1WjnnlVkGX",
    elevenlabs_model: str = "eleven_multilingual_v2",
    default_rerank_candidates: int = 20,
    default_rerank_weight: float = 0.7,
    **kwargs,
) -> None:
    _state.update(locals())


# ── Request models ────────────────────────────────────────────────────────────

class QueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    topFeatures: int = Field(default=5, ge=1, le=20)
    topVerses: int = Field(default=5, ge=1, le=20)
    languageFilter: str = Field(default="both")
    includeGuidance: bool = False
    enableRerank: bool = False
    rerankCandidates: int = Field(default=20, ge=5, le=50)
    rerankWeight: float = Field(default=0.7, ge=0.0, le=1.0)
    rerankMode: str = Field(default="llm")


class GuidanceRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)


class SermonRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)


class FaithQARequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


class VersePrayerRequest(BaseModel):
    reference: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=1000)


class MeditationQuestionsRequest(BaseModel):
    reference: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=2000)


class TranslateRequest(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    target_language: str = Field(default="zh-Hans")


class PunctuationRequest(BaseModel):
    text: str = Field(min_length=1, max_length=10000)


class TTSRequest(BaseModel):
    text: str = Field(..., max_length=5000)
    language_code: str = Field(default="cmn-CN")
    voice_name: str = Field(default="zh-CN-XiaoxiaoNeural")
    voice_gender: VoiceGender | None = None


# ── Routes ────────────────────────────────────────────────────────────────────

def _wants_english(request: Request) -> bool:
    return (request.headers.get("X-Lang") or "zh").lower().startswith("en")


def _with_language_instruction(text: str, request: Request, *, bible_refs: bool = False) -> str:
    if not _wants_english(request):
        return text
    suffix = "Please respond entirely in natural English."
    if bible_refs:
        suffix += " Use standard English Bible references."
    return f"{text}\n\n({suffix})"


def _theological_review(text: str) -> dict:
    """Best-effort review against theological red lines (no legalism/prosperity/shaming)."""
    try:
        from theological_safety import TheologicalSafetyService
        rev = TheologicalSafetyService().review(text)
        return {"passed": rev.verdict != "blocked", "verdict": rev.verdict, "flags": rev.flags}
    except Exception:
        return {"passed": True, "verdict": "pass", "flags": []}


@router.post("/query")
async def post_query(payload: QueryRequest, request: Request) -> dict:
    query_text = payload.query.strip()
    if not query_text:
        raise HTTPException(status_code=400, detail="Missing query")

    # 危机优先防御 (Crisis-First Guard)
    _crisis_info = None
    try:
        from safety_scan import scan_crisis
        _crisis_info = scan_crisis(query_text)
    except Exception:
        _crisis_info = None

    if _crisis_info and (_crisis_info.get("is_crisis") or _crisis_info.get("riskLevel") in ("orange", "red", "high", "critical")):
        return {
            "ok": True,
            "crisis": True,
            "is_crisis": True,
            "crisis_level": _crisis_info.get("riskLevel", "high"),
            "crisis_info": _crisis_info,
            "message": _crisis_info.get("message", "我们听见你字里行间的痛苦与重担。此刻你的生命安全与被真实陪伴，比任何经文检索都更重要。"),
            "resources": [
                {"name": "24小时心理危机干预热线", "phone": "400-161-9995"},
                {"name": "希望24热线", "phone": "400-161-9995"},
            ],
            "features": [],
            "results": [],
            "guidance": None,
            "suggested_actions": [
                {"label": "联系危机援助热线", "route": "/api/crisis/resources"},
                {"label": "制定个人安全计划", "route": "/api/crisis/safety-plan/template"},
                {"label": "寻求代祷与陪伴", "route": "/api/prayers"},
            ],
        }

    _state["startup_check"]()
    user = _state["get_session_user"](request)
    enriched_query = query_text
    if user and user.get("email"):
        tags = _state["get_user_tags"](user["email"])
        if tags:
            ctx = _state["build_user_context_prompt"](tags)
            enriched_query = f"{ctx}\n\n【用户当前提问】\n{query_text}"
    enriched_query = _with_language_instruction(enriched_query, request, bible_refs=True)
    try:
        t0 = time.perf_counter()
        # Personalised retrieval: load user preference vector if available
        _pref_vec = None
        if user:
            try:
                from preference_vector import get_user_preference_vector
                from core.deps import get_db_pool
                _uid = str(user.get("user_id") or user.get("email") or "")
                _pref_vec = get_user_preference_vector(_uid, get_db_pool())
            except Exception as _pv_err:
                logger.debug(f"[verse] preference vector unavailable: {_pv_err}")
        result = await asyncio.to_thread(
            _state["query_emotion_verses"],
            enriched_query,
            payload.topFeatures, payload.topVerses,
            _state["features_file"],
            str(_state["root_dir"] / "emotion_exemplar_verse_matches.json"),
            str(_state["root_dir"] / "emotion_feature_embedding_cache.json"),
            False,
            payload.enableRerank, payload.rerankCandidates,
            payload.rerankWeight, payload.rerankMode,
            _pref_vec,
        )
        result["query_latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if _crisis_info:
            result["crisis"] = _crisis_info
        await asyncio.to_thread(
            _state["save_history_entry"],
            query_text, payload.topFeatures, payload.topVerses,
            payload.languageFilter, result,
        )
        # Attach cache status as response header for observability
        cache_status = result.pop("_cache", "MISS")
        from fastapi.responses import JSONResponse as _JSONResponse
        return _JSONResponse(
            content=result,
            headers={"X-Cache": cache_status},
        )
    except Exception as exc:
        _state["handle_exc"](exc)
        detail = {"error": str(exc), "traceback": traceback.format_exc()} if _state["debug"] else str(exc)
        raise HTTPException(status_code=500, detail=detail) from exc


@router.post("/guidance")
def get_guidance(payload: GuidanceRequest, request: Request) -> dict:
    query_text = payload.query.strip()
    _crisis_info = None
    try:
        from safety_scan import scan_crisis
        _crisis_info = scan_crisis(query_text)
    except Exception:
        _crisis_info = None

    if _crisis_info and (_crisis_info.get("is_crisis") or _crisis_info.get("riskLevel") in ("orange", "red", "high", "critical")):
        return {
            "ok": True,
            "crisis": True,
            "is_crisis": True,
            "crisis_level": _crisis_info.get("riskLevel", "high"),
            "crisis_info": _crisis_info,
            "resources": [
                {"name": "24小时心理危机干预热线", "phone": "400-161-9995"},
                {"name": "希望24热线", "phone": "400-161-9995"},
            ],
            "core_emotions": ["危机与重担", "急需陪伴"],
            "psychological_assessment": _crisis_info.get("message", "我们听见你字里行间的痛苦与重担。此刻你的生命安全与被真实陪伴，比任何文字建议都更重要。"),
            "coping_suggestions": [
                "立即联系信任的牧者、同工或家人",
                "拨打24小时免费心理危机热线（台湾1925 / 大陆400-161-9995 / 香港2389 2222）",
                "前往系统「危机守护」页面获取即时支持",
            ],
            "spiritual_guidance": "神是我们的避难所，是我们的力量，是我们在患难中随时的帮助。（诗篇 46:1）",
            "core_need": "即时安全与真实肢体的关爱陪伴",
        }

    try:
        res = _state["assess_psychological_state"](
            query_text,
            language="en" if _wants_english(request) else "zh",
        )
        if _crisis_info and isinstance(res, dict):
            res["crisis"] = _crisis_info
        return res
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


@router.post("/biblical-example")
def get_biblical_example(payload: GuidanceRequest, request: Request) -> dict:
    try:
        return _state["fetch_biblical_example"](
            _with_language_instruction(payload.query.strip(), request, bible_refs=True)
        )
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


@router.post("/verse-prayer")
def generate_verse_prayer(payload: VersePrayerRequest, request: Request) -> dict:
    try:
        from query_emotion_verses import generate_verse_prayer as _gen  # type: ignore
        language = "en" if _wants_english(request) else "zh"
        res = _gen(payload.reference.strip(), payload.text.strip(), language=language)
        if isinstance(res, dict):
            rev = _theological_review(str(res))
            if not rev["passed"]:
                res["theological_warning"] = "此祷告经过合规修正，以基督恩典为本。"
        return res
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


@router.post("/meditation-questions")
async def get_meditation_questions(payload: MeditationQuestionsRequest, request: Request) -> dict:
    try:
        from query_emotion_verses import generate_meditation_questions as _gen  # type: ignore
        language = "en" if _wants_english(request) else "zh"
        result = await asyncio.to_thread(_gen, payload.reference.strip(), payload.text.strip(), language=language)
        return result
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


@router.post("/translate")
@limiter.limit("60/minute")
async def translate_text(payload: TranslateRequest = Body(...), request: Request = None) -> dict:
    try:
        result = await asyncio.to_thread(
            _state["call_chat"],
            f"You are a professional translator. Translate the user's text into {payload.target_language}. "
            f"Return only the translation itself, with no explanation, quotes, or extra commentary.",
            payload.text,
        )
        return {"translation": result}
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


@router.post("/sermon")
async def post_sermon(payload: SermonRequest, request: Request) -> dict:
    query_text = payload.query.strip()
    if not query_text:
        raise HTTPException(status_code=400, detail="Missing query")
    query_text = _with_language_instruction(query_text, request, bible_refs=True)
    try:
        t0 = time.perf_counter()
        result = await asyncio.to_thread(_state["generate_sermon"], query_text)
        result["latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if isinstance(result, dict):
            rev = _theological_review(str(result))
            if not rev["passed"]:
                result["theological_warning"] = "讲章内容已经过神学红线提醒：坚守纯正福音，拒绝定罪与功利主义。"
        return result
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


@router.post("/faith-qa")
async def post_faith_qa(payload: FaithQARequest, request: Request) -> dict:
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="Missing question")
    question = _with_language_instruction(question, request, bible_refs=True)
    try:
        t0 = time.perf_counter()
        result = await asyncio.to_thread(_state["generate_faith_qa"], question)
        result["latency_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        if isinstance(result, dict):
            rev = _theological_review(str(result))
            if not rev["passed"]:
                result["theological_warning"] = "问答建议结合历史大公信条与堂会牧者教导共同辨析。"
        return result
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


@router.post("/punctuation")
@limiter.limit("30/minute")
async def add_punctuation(payload: PunctuationRequest = Body(...), request: Request = None) -> dict:
    try:
        result = await asyncio.to_thread(
            _state["call_chat"],
            "你是中文标点助手。请为用户提供的文本添加标点符号，保持原文意思不变，只返回添加标点后的文本，不要解释。",
            payload.text,
        )
        return {"text": result}
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


# ── TTS 文本清洗：去掉 markdown/emoji/多余空白，把换行变成自然停顿，
# 让任何引擎读起来都更像真人朗读而非"播报符号"。────────────────────────────
import re as _re_tts

_TTS_EMOJI_RE = _re_tts.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF"
    "\U0001F1E6-\U0001F1FF\u2190-\u21FF\u2300-\u23FF\uFE0F]"
)

def _is_english_text(text: str) -> bool:
    """中文字符占比很低则判为英文（EN 模式内容）。"""
    if not text:
        return False
    cjk = len(_re_tts.findall(r"[\u4e00-\u9fff]", text))
    total = len(_re_tts.sub(r"\s", "", text)) or 1
    return (cjk / total) < 0.15


def _clean_for_tts(text: str) -> str:
    if not text:
        return text
    t = text
    t = _re_tts.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)   # [文字](url) → 文字
    t = _re_tts.sub(r"[#>`*_~|]+", "", t)                       # markdown 符号
    t = _re_tts.sub(r"(?m)^\s*[-•·]\s*", "", t)               # 列表项符号
    t = _TTS_EMOJI_RE.sub("", t)
    t = t.replace("——", "，").replace("—", "，").replace("--", "，")
    t = _re_tts.sub(r"[ \t]+", " ", t)
    t = _re_tts.sub(r"\n{2,}", "。", t)                         # 空行 → 句末停顿
    t = _re_tts.sub(r"\n", "，", t)                             # 换行 → 轻停顿
    t = _re_tts.sub(r"\s+([，。！？、；：,.!?;:])", r"\1", t)
    t = _re_tts.sub(r"([，。！？、；：])\1+", r"\1", t)          # 合并重复标点
    return t.strip()


# 给中文 TTS 增加「短语换气」节奏：在常见连接词前补逗号（仅当前面是汉字、且尚无标点时），
# edge-tts/gTTS 这类按标点停顿的引擎即可读出停顿与节奏；不改变语义、是规范中文标点。
_ZH_BREATH_WORDS = (
    "但是", "然而", "不过", "可是", "因此", "所以", "于是", "因为",
    "虽然", "如果", "并且", "而且", "不但", "然后", "接着", "随后",
    "进而", "从而", "以致", "以至", "只是", "况且", "何况", "否则",
)
def _pace_zh(text: str) -> str:
    if not text:
        return text
    t = text
    for w in _ZH_BREATH_WORDS:
        t = _re_tts.sub(r"(?<=[\u4e00-\u9fff])(" + w + r")", r"，\1", t)
    t = _re_tts.sub(r"，{2,}", "，", t)                       # 合并重复逗号
    t = _re_tts.sub(r"([。！？；：、（「『《])，", r"\1", t)   # 标点/开引号后不留逗号
    return t


# ── 共用 TTS 合成器：/api/tts 与 /api/tts/script（routers/media.py）都走这一条兜底链，
# 避免第二处实现引擎顺序/文本清洗与这里不一致。──────────────────────────────
async def synthesize_speech(
    text: str,
    *,
    voice_name: str = "zh-CN-XiaoxiaoNeural",
    voice_gender: VoiceGender | None = None,
) -> bytes:
    """多级 TTS 合成器 —— 返回 mp3 字节，越靠前的引擎越像真人。

    1) ElevenLabs（配置 ELEVENLABS_API_KEY 时优先）—— 最接近真人的优美嗓音。
    2) Microsoft Edge TTS（edge-tts，免费，温柔女声，轻放慢语速）。
    3) Google Cloud TTS（需 GOOGLE_TTS_API_KEY）。
    所有引擎读的都是清洗后的文本（去 markdown/emoji、换行转自然停顿）。
    """
    speak_text = _clean_for_tts(text) or text
    is_en = _is_english_text(speak_text)
    if not is_en:
        speak_text = _pace_zh(speak_text)   # 中文：连接词前补逗号，制造短语换气（全引擎共用）

    # ── 引擎 1：ElevenLabs（最像真人，有 key 才启用）─────────────────────────
    el_key = _state.get("elevenlabs_api_key", "")
    if el_key:
        try:
            import os
            import httpx
            voice_id = (PRESET_VOICE_IDS[voice_gender] if voice_gender else
                        _state.get("elevenlabs_voice_id") or "XrExE9yKIg1WjnnlVkGX")
            el_model = _state.get("elevenlabs_model") or "eleven_multilingual_v2"
            # 韵律可用环境变量微调，无需改代码；默认偏温暖、有情感、稳定。
            def _f(name, dflt):
                try:
                    return float(os.environ.get(name, dflt))
                except Exception:
                    return dflt
            el_url = (
                f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
                "?output_format=mp3_44100_128"
            )
            async with httpx.AsyncClient(timeout=60) as client:
                r = await client.post(
                    el_url,
                    headers={
                        "xi-api-key": el_key,
                        "accept": "audio/mpeg",
                        "content-type": "application/json",
                    },
                    json={
                        "text": speak_text,
                        "model_id": el_model,
                        "voice_settings": {
                            "stability": _f("ELEVENLABS_STABILITY", 0.45),
                            "similarity_boost": _f("ELEVENLABS_SIMILARITY", 0.8),
                            "style": _f("ELEVENLABS_STYLE", 0.35),
                            "speed": _f("ELEVENLABS_SPEED", 0.94),
                            "use_speaker_boost": True,
                        },
                    },
                )
                r.raise_for_status()
                if r.content:
                    logger.debug("[tts] elevenlabs ok voice=%s bytes=%d", voice_id, len(r.content))
                    return r.content
            logger.warning("[tts] elevenlabs returned empty audio, falling back to edge-tts")
        except Exception as _el_err:  # noqa: BLE001
            logger.warning("[tts] elevenlabs failed (%s), falling back to edge-tts", _el_err)

    # ── 引擎 2：edge-tts（Microsoft Neural，免费，温柔慢读）──────────────────
    voice = voice_name or "zh-CN-XiaoxiaoNeural"
    # Normalise Google-style voice names → Edge TTS names
    _VOICE_MAP = {
        "cmn-CN-Wavenet-A": "zh-CN-XiaoxiaoNeural",
        "cmn-CN-Wavenet-B": "zh-CN-YunxiNeural",
        "cmn-CN-Neural2-A": "zh-CN-XiaoxiaoNeural",
        "cmn-CN-Neural2-C": "zh-CN-XiaohanNeural",
    }
    edge_voice = _VOICE_MAP.get(voice, voice)
    if voice_gender == "male":
        edge_voice = "en-US-GuyNeural" if is_en else "zh-CN-YunxiNeural"
    elif voice_gender == "female":
        edge_voice = "en-US-AriaNeural" if is_en else "zh-CN-XiaoxiaoNeural"
    # EN 模式内容：用温暖的英文女声，别把英文喂给中文/无效嗓音。
    if is_en and not str(edge_voice).lower().startswith("en-"):
        edge_voice = "en-US-AriaNeural"
    import os
    # 中文用更慢、停顿更分明的语速；英文略慢即可。均可 env 微调。speak_text 已按中文补过逗号。
    edge_rate = os.environ.get("EDGE_TTS_RATE_EN", "-6%") if is_en else os.environ.get("EDGE_TTS_RATE_ZH", "-12%")
    try:
        import edge_tts  # type: ignore
        import io
        communicate = edge_tts.Communicate(
            speak_text,
            edge_voice,
            rate=edge_rate,   # 中文默认 -12%，停顿/节奏更分明；英文 -6%
            volume="+0%",
            pitch="+0Hz",
        )
        buf = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                buf.write(chunk["data"])
        audio_bytes = buf.getvalue()
        if audio_bytes:
            logger.debug("[tts] edge-tts ok voice=%s bytes=%d", edge_voice, len(audio_bytes))
            return audio_bytes
        logger.warning("[tts] edge-tts returned empty audio, falling back to Google TTS")
    except ImportError:
        logger.info("[tts] edge-tts not installed, falling back to Google TTS")
    except Exception as _edge_err:
        logger.warning("[tts] edge-tts failed (%s), falling back to Google TTS", _edge_err)

    # ── 引擎 3：gTTS（Google 翻译 TTS，免费·无需 key，与 edge-tts 不同网络路径）──
    if not voice_gender:
        try:
            import io
            from gtts import gTTS  # type: ignore
            def _gtts_bytes():
                buf = io.BytesIO()
                gTTS(text=speak_text, lang=("en" if is_en else "zh-CN")).write_to_fp(buf)
                return buf.getvalue()
            audio_bytes = await asyncio.to_thread(_gtts_bytes)
            if audio_bytes:
                logger.debug("[tts] gTTS ok lang=%s bytes=%d", "en" if is_en else "zh-CN", len(audio_bytes))
                return audio_bytes
            logger.warning("[tts] gTTS returned empty audio, falling back to Google Cloud TTS")
        except ImportError:
            logger.info("[tts] gTTS not installed, falling back to Google Cloud TTS")
        except Exception as _gtts_err:  # noqa: BLE001
            logger.warning("[tts] gTTS failed (%s), falling back to Google Cloud TTS", _gtts_err)

    # ── Fallback: Google Cloud TTS ────────────────────────────────────────────
    api_key = _state.get("google_tts_api_key", "")
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="TTS unavailable: edge-tts failed and Google TTS API Key not configured.",
        )
    try:
        import base64
        import httpx
        import os
        try:
            _google_rate = float(os.environ.get("GOOGLE_TTS_RATE", "0.86"))
        except Exception:
            _google_rate = 0.86
        # Map Edge voice names back to Google names for fallback
        _GOOGLE_VOICE_MAP = {
            "zh-CN-XiaoxiaoNeural": "cmn-CN-Wavenet-A",
            "zh-CN-XiaohanNeural": "cmn-CN-Wavenet-A",
        }
        if voice_gender == "male":
            google_lang, google_voice = ("en-US", "en-US-Neural2-D") if is_en else ("cmn-CN", "cmn-CN-Wavenet-B")
        elif voice_gender == "female" and not is_en:
            google_lang, google_voice = "cmn-CN", "cmn-CN-Wavenet-A"
        elif is_en:
            google_lang, google_voice = "en-US", "en-US-Neural2-F"
        else:
            google_lang = "cmn-CN"
            google_voice = _GOOGLE_VOICE_MAP.get(voice, voice if voice.startswith("cmn-") else "cmn-CN-Wavenet-A")
        url = f"https://texttospeech.googleapis.com/v1/text:synthesize?key={api_key}"
        body = {
            "input": {"text": speak_text},
            "voice": {
                "languageCode": google_lang,
                "name": google_voice,
                "ssmlGender": "MALE" if voice_gender == "male" else "FEMALE",
            },
            "audioConfig": {"audioEncoding": "MP3", "speakingRate": _google_rate},
        }
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(url, json=body)
            r.raise_for_status()
            audio_b64 = r.json().get("audioContent", "")
        audio_bytes = base64.b64decode(audio_b64)
        return audio_bytes
    except httpx.HTTPStatusError as exc:
        logger.warning("Google TTS request failed with status %s", exc.response.status_code)
        raise HTTPException(status_code=503, detail="TTS is temporarily unavailable.") from exc
    except httpx.RequestError as exc:
        logger.warning("Google TTS request failed: %s", exc.__class__.__name__)
        raise HTTPException(status_code=503, detail="TTS is temporarily unavailable.") from exc
    except Exception as exc:
        _state["handle_exc"](exc)
        raise HTTPException(status_code=500, detail="internal error") from exc


@router.post("/tts")
@limiter.limit("30/minute")
async def text_to_speech(payload: TTSRequest = Body(...), request: Request = None) -> Response:
    """TTS endpoint —— 合成逻辑见 synthesize_speech()（ElevenLabs → edge-tts → gTTS → Google Cloud）。"""
    audio_bytes = await synthesize_speech(payload.text, voice_name=payload.voice_name, voice_gender=payload.voice_gender)
    return Response(content=audio_bytes, media_type="audio/mpeg")
