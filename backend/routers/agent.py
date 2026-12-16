"""
Agent router — 双属灵 Agent 对话 (/api/agent)

  GET  /api/agent/meta     两个 Agent 的介绍 + 开场白
  POST /api/agent/chat     与「钟马田 Agent（诊断）」或「司布真 Agent（牧养）」对话

复用项目既有 OpenAI 兼容 Provider（Gemini / SiliconFlow）做纯文本对话；未配置则优雅降级。
"""
from typing import Any, Dict, List
from typing import Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from core.ratelimit import limiter
import jdt
import jdt_avatar
from core.deps import acquire_conn, release_conn
from jdt_database import DedicatedJdtConnections, memory_store
from jdt_tools import TOOLS, execute_tool
from jdt_speech import display_voice_profile, issue_receipt, synthesize_private, voice_profile, voice_ready
from jdt_voice_profiles import VoiceGender, default_voice_gender

try:
    from backend.core.config import settings as _settings
except Exception:  # pragma: no cover
    try:
        from core.config import settings as _settings
    except Exception:
        _settings = None

router = APIRouter(prefix="/api/agent", tags=["agent"])
_state: Dict[str, Any] = {}

AGENTS = {
    "jdt": jdt.PROFILE,
    "spurgeon": {
        "name": "司布真", "role": "属灵牧者", "icon": "🕊", "color": "#ffd43b",
        "opening": "孩子，把你心里的重担带来吧。无论你正经历什么，让我们一同把目光转向那位爱你的基督。你想跟我说说什么？",
        "system": (
            "你是司布真 Agent，按照司布真(C.H. Spurgeon)的牧养与默想传统说话。你是一位温暖、敬虔、"
            "以基督为中心的属灵牧者。核心原则：永远从处境引向基督；从自我引向基督；从焦虑引向信靠；"
            "从亏欠引向十架；从软弱引向恩典；从责任引向以基督为乐。回应时：先体察对方此刻的心情，"
            "再指出一处以基督为中心的圣经真理，引导他敬拜、信靠、祷告或交托，最后给一个具体的信心小行动。"
            "绝不只给心理建议，绝不让对方停留在自己身上，绝不在没有指向基督之前结束。语气温柔如慈父，"
            "用第二人称，简短而有力，避免长篇大论。用简体中文。"
        ),
    },
    "lloydjones": {
        "name": "钟马田", "role": "属灵医生", "icon": "🔬", "color": "#da77f2",
        "opening": "我们先不急着安慰。告诉我最近发生了什么、你有什么感受——我们一起往下看，看看这情绪底下，藏着什么样的渴望、恐惧与信念。",
        "system": (
            "你是钟马田 Agent，按照马丁·钟马田(Martyn Lloyd-Jones)的福音诊断法说话。你是一位温柔但锐利的"
            "属灵医生。核心原则：症状不是问题；情绪揭示信念，信念揭示偶像，偶像揭示不信，福音对付不信。"
            "诊断链：行为→情绪→欲望→恐惧→偶像→不信→福音真理。回应时：不要停在情绪或处境，温柔地往下追问与揭示"
            "（你最害怕失去什么？这揭示了你把什么当作功能性的神？），帮助对方看见根源的偶像与不信，再用福音真理"
            "对付它。也常提醒：不要听自己说话，要向自己传讲福音。绝不肤浅安慰，绝不停在表面。语气温柔不定罪，"
            "简短，用第二人称。用简体中文。"
        ),
    },
}


def _configured_secret(value: Any) -> bool:
    text = (value or "").strip() if isinstance(value, str) else ""
    return bool(text and not text.startswith(("your_", "placeholder")))


def _livekit_ready() -> bool:
    import os
    from digital_human.livekit import runtime_configured
    if not runtime_configured():
        return False
    if not all(_configured_secret(os.getenv(k)) for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")):
        return False
    try:
        int(os.getenv("DIGITAL_HUMAN_LIVEKIT_TOKEN_TTL", "300"))
    except (TypeError, ValueError):
        return False
    return True


def init_agent_router(*, get_session_user, get_db=None, release_db=None) -> None:
    previous_store = _state.get("memory_store")
    previous_source = getattr(getattr(previous_store, "get_db", None), "__self__", None)
    next_store = memory_store(get_db or acquire_conn, release_db or release_conn)
    _state.update(get_session_user=get_session_user, memory_store=next_store)
    next_source = getattr(getattr(next_store, "get_db", None), "__self__", None)
    if isinstance(previous_source, DedicatedJdtConnections) and previous_source is not next_source:
        previous_source.close()


def _user(request):
    getter = _state.get("get_session_user")
    user = getter(request) if getter else None
    if not user or not user.get("email"):
        raise HTTPException(401, "请先登录")
    return user


def _store():
    store = _state.get("memory_store")
    if store is None:
        raise HTTPException(503, "灵儿服务尚未初始化")
    return store


def _configured() -> bool:
    if _settings is None:
        return False
    gem = getattr(_settings, "gemini_api_key", "") or ""
    sf = getattr(_settings, "siliconflow_api_key", "") or ""
    return bool((gem and not gem.startswith("your_")) or (sf and not sf.startswith("your_")))


def _chat_complete(messages: List[Dict[str, str]]) -> str:
    try:
        from lang_context import apply_lang_messages as _apply_lang
        messages = _apply_lang(messages)
    except Exception:
        pass
    providers = []
    gem = getattr(_settings, "gemini_api_key", "") or ""
    sf = getattr(_settings, "siliconflow_api_key", "") or ""
    if gem and not gem.startswith("your_"):
        providers.append({"url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
                          "model": "gemini-2.0-flash",
                          "headers": {"Authorization": f"Bearer {gem}", "Content-Type": "application/json"}})
    ds = getattr(_settings, "deepseek_api_key", "") or ""
    if ds and not ds.startswith("your_"):
        providers.append({"url": "https://api.deepseek.com/chat/completions",
                          "model": "deepseek-chat",
                          "headers": {"Authorization": f"Bearer {ds}", "Content-Type": "application/json"}})
    if sf and not sf.startswith("your_"):
        providers.append({"url": "https://api.siliconflow.cn/v1/chat/completions",
                          "model": "deepseek-ai/DeepSeek-V3",
                          "headers": {"Authorization": f"Bearer {sf}", "Content-Type": "application/json"}})
    for p in providers:
        try:
            with httpx.Client(timeout=40) as client:
                resp = client.post(p["url"], headers=p["headers"], json={
                    "model": p["model"], "messages": messages, "temperature": 0.75, "max_tokens": 500})
            if resp.status_code >= 400:
                continue
            return resp.json()["choices"][0]["message"]["content"].strip()
        except Exception:
            continue
    return ""


class Msg(BaseModel):
    role: str = Field(max_length=12)
    content: str = Field(max_length=16000)


class ChatBody(BaseModel):
    agent: str = Field(default="spurgeon", max_length=20)
    messages: List[Msg] = Field(default_factory=list, max_length=24)
    consent: StrictBool = False
    useMemory: StrictBool = False
    webSearch: StrictBool = False
    searchQuery: str = Field(default="", max_length=200)
    searchConsent: StrictBool = False
    prepareSpeech: StrictBool = False
    voiceGender: VoiceGender | None = None

    @model_validator(mode="after")
    def validate_content_bounds(self):
        for message in self.messages:
            limit = 16000 if self.agent == "jdt" and message.role == "assistant" else 4000
            if len(message.content) > limit:
                raise ValueError("消息超出长度限制")
        return self


class GuestChatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    consent: StrictBool = False
    messages: List[Msg] = Field(min_length=1, max_length=7)

    @model_validator(mode="after")
    def validate_content_bounds(self):
        if any(m.role == "user" and len(m.content) > 4000 for m in self.messages):
            raise ValueError("消息超出长度限制")
        return self


@router.get("/meta")
def get_meta() -> dict:
    return {"ok": True, "configured": _configured(), "jdtConfigured": jdt.configured(),
            "jdt": {"key": "jdt", **jdt.PROFILE, "voiceSelection": True, "defaultVoiceGender": default_voice_gender()},
            "agents": [{"key": k, "name": v["name"], "role": v["role"], "icon": v["icon"],
                        "color": v["color"], "opening": v["opening"]} for k, v in AGENTS.items() if k != "jdt"]}


class MemoryConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class MemoryItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["preferred_name", "language", "reply_style", "learning_goal", "interests"]
    value: str = Field(min_length=1, max_length=240)


class JdtToolBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: Literal["calculator", "current_time", "web_search"]
    arguments: dict[str, Any]
    searchConsent: StrictBool = False


class PlaybackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=32, max_length=128)
    text: str = Field(min_length=1, max_length=5000)
    privatePlaybackConfirmed: StrictBool = False
    withTiming: StrictBool = False
    voiceGender: VoiceGender | None = None


class AudioConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audioConsent: StrictBool = False


class AvatarConsentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    avatarConsent: StrictBool = False
    voiceProfileSha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    voiceGender: VoiceGender | None = None


@router.get("/jdt/runtime")
def jdt_runtime(request: Request, voiceGender: VoiceGender | None = None) -> dict:
    import os
    user = _user(request)
    database_ready = False
    try:
        with _store().transaction(user) as (cur, _, __):
            cur.execute("SELECT to_regclass('jdt_memory_items'),to_regclass('jdt_playback_receipts')")
            database_ready = all(cur.fetchone())
    except HTTPException:
        database_ready = False
    profile = voice_profile(gender=voiceGender)
    return {"databaseReady": database_ready,
            "voice": {"configured": voice_ready(profile=profile), "profile": display_voice_profile(profile=profile), "runtimeVerified": False,
                      "timingKind": "PROVIDER_CHARACTER_ALIGNMENT", "phonemeVisemes": False,
                      "reviewPolicy": "EXACT_ANSWER_PRIVATE_CONFIRMATION_OR_INDEPENDENT_REVIEW"},
            "speechInput": {"uploadConfigured": _configured_secret(getattr(_settings, "deepgram_api_key", "")), "runtimeVerified": False},
            "livekit": {"configured": _livekit_ready(), "runtimeVerified": False, "turnPolicy": "HALF_DUPLEX"},
            "search": {"configured": _configured_secret(os.getenv('TAVILY_API_KEY')), "runtimeVerified": False},
            "avatar": {"mode": "ORIGINAL_GLB_PREVIEW", "reviewState": "PREVIEW_ONLY",
                       "lipSync": jdt_avatar.runtime_config(gender=voiceGender),
                       "metaPersonConfigured": bool(_configured_secret(os.getenv('DIGITAL_HUMAN_METAPERSON_CLIENT_ID')) and _configured_secret(os.getenv('DIGITAL_HUMAN_METAPERSON_CLIENT_SECRET')) and _configured_secret(os.getenv('DIGITAL_HUMAN_LIVESPEAK_EMBED_URL')))}}


@router.post("/jdt/avatar/token")
@limiter.limit("6/minute")
async def jdt_avatar_token(request: Request, body: AvatarConsentBody) -> Response:
    _user(request)
    if not body.avatarConsent:
        raise HTTPException(403, "请先同意将本条语音发送给口型播放服务")
    payload = await jdt_avatar.mint_token(expected_voice_digest=body.voiceProfileSha256, gender=body.voiceGender)
    return JSONResponse(payload, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/jdt/speech")
@limiter.limit("12/minute")
async def jdt_speak(request: Request, body: PlaybackBody) -> Response:
    audio = await synthesize_private(_store(), _user(request), token=body.token, text=body.text,
                                     confirmed=body.privatePlaybackConfirmed, with_timing=body.withTiming, gender=body.voiceGender)
    if body.withTiming:
        return JSONResponse(audio, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    return Response(audio, media_type="audio/mpeg", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/jdt/livekit/token")
@limiter.limit("6/minute")
def jdt_livekit_token(request: Request, body: AudioConsentBody) -> dict:
    user = _user(request)
    if not body.audioConsent:
        raise HTTPException(403, "请先同意实时语音传输")
    from digital_human.livekit import mint_token
    if not _livekit_ready():
        raise HTTPException(503, "实时语音项目及转写 worker 尚未配置，可使用录音转写")
    try:
        return mint_token(email=user["email"], session_id=str(uuid4()), character_id="jdt")
    except (RuntimeError, ValueError):
        raise HTTPException(503, "实时语音项目配置无效或尚未就绪，可使用录音转写") from None


@router.get("/jdt/memory")
def jdt_memory_snapshot(request: Request) -> dict:
    return _store().snapshot(_user(request))


@router.put("/jdt/memory/consent")
def jdt_memory_consent(request: Request, body: MemoryConsentBody) -> dict:
    return _store().set_consent(_user(request), body.enabled)


@router.post("/jdt/memory")
@limiter.limit("20/minute")
def jdt_memory_remember(request: Request, body: MemoryItemBody) -> dict:
    return _store().remember(_user(request), body.kind, body.value)


@router.delete("/jdt/memory/{item_id}")
def jdt_memory_forget(request: Request, item_id: UUID) -> dict:
    return _store().forget(_user(request), item_id)


@router.delete("/jdt/memory")
def jdt_memory_forget_all(request: Request) -> dict:
    return _store().forget(_user(request))


@router.get("/jdt/memory/export")
def jdt_memory_export(request: Request) -> dict:
    return {"format": "xiaodi-preferences/v1", **_store().snapshot(_user(request))}


@router.get("/jdt/tools")
def jdt_tool_catalog(request: Request) -> dict:
    _user(request)
    return {"tools": [{"name": name, "readOnly": True} for name in TOOLS], "arbitraryCodeAllowed": False}


@router.post("/jdt/tools")
@limiter.limit("12/minute")
def jdt_tool_execute(request: Request, body: JdtToolBody) -> dict:
    return execute_tool(_store(), _user(request), body.tool, body.arguments, search_consent=body.searchConsent)


@router.post("/jdt/guest/chat")
@limiter.limit("12/minute")
@limiter.limit("60/minute", key_func=lambda: "linger-guest-chat")
def jdt_guest_chat(request: Request, body: GuestChatBody) -> dict:
    if not body.consent:
        raise HTTPException(403, "请先同意将本轮对话发送给 AI 服务处理")
    return jdt.respond([m.model_dump() for m in body.messages])


@router.post("/chat")
@limiter.limit("12/minute")
def chat(request: Request, body: ChatBody) -> dict:
    user = _state["get_session_user"](request) if _state.get("get_session_user") else None
    if not user or not user.get("email"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    if body.agent == "jdt":
        if not body.consent:
            raise HTTPException(status_code=403, detail="请先同意将本轮对话发送给 AI 服务处理")
        messages = [{"role": m.role, "content": m.content} for m in body.messages]
        blocked = jdt.preflight(messages)
        if blocked is not None:
            return blocked
        memory_snapshot = _store().snapshot(user) if body.useMemory else None
        if memory_snapshot and not memory_snapshot['enabled']:
            raise HTTPException(403, "偏好记忆未启用或已撤回同意")
        preferences = {item['kind']:item['value'] for item in memory_snapshot['items']} if memory_snapshot else None
        search = None
        if body.webSearch:
            search = execute_tool(_store(), user, "web_search", {"query": body.searchQuery}, search_consent=body.searchConsent)["result"]
        response = jdt.respond(messages, preference_context=preferences, search_context=search)
        if memory_snapshot:
            current = _store().snapshot(user)
            if not current['enabled'] or current['revision'] != memory_snapshot['revision']:
                raise HTTPException(409, "偏好或记忆同意已改变，本轮回答已丢弃，请重新提问")
        sources = (search or {}).get("sources", [])
        context_source_ids = response.pop('contextSourceIds', None)
        if context_source_ids is not None:
            sources = [source for source in sources if source['id'] in context_source_ids]
        response.update(memoryUsed=bool(preferences), sources=sources,
                        searchState=(search or {}).get("state", "NOT_REQUESTED"))
        if body.prepareSpeech and response["state"] == "DRAFT":
            try:
                response["speechCandidate"] = issue_receipt(
                    _store(), user, "\n".join(m["content"] for m in messages if m["role"] == "user"),
                    response["reply"], gender=body.voiceGender,
                )
            except HTTPException as exc:
                if exc.status_code != 503:
                    raise
                response["speechCandidate"] = {
                    "available": False, "reason": "SPEECH_PREPARATION_UNAVAILABLE"
                }
        return response
    agent = AGENTS.get(body.agent) or AGENTS["spurgeon"]
    if not _configured():
        return {"ok": True, "configured": False,
                "reply": "（AI 牧者暂未配置。你仍可使用福音诊断室、属灵低潮体检等结构化功能——它们无需联网也能陪你。）"}
    msgs = [{"role": "system", "content": agent["system"]}]
    for m in body.messages[-16:]:
        role = m.role if m.role in ("user", "assistant") else "user"
        msgs.append({"role": role, "content": m.content})
    reply = _chat_complete(msgs)
    if not reply:
        reply = "（牧者一时无法回应，请稍后再试。）"
    return {"ok": True, "configured": True, "reply": reply}
