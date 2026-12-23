# -*- coding: utf-8 -*-
"""游客交互端 API：路线 / 伴随讲解 / 情绪 / 主动导览 / 场景 / 数字人配置。

这些接口对应 SRS FR-03、FR-04、FR-05、FR-08、FR-12、FR-13，前端（数字人、语音、页面）
只调用这里，不在客户端保存状态：讲解进度、主动导览限频、场景切换都以后端为准。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.db import session
from app.services import emotion as emotion_service
from app.services import persona, proactive, routing, voice as voice_service
from app.services.chat import SESSION_ID

router = APIRouter(prefix="/api/public", tags=["游客端 · 导览能力"])


class RouteIn(BaseModel):
    area_id: str
    session_id: str = Field(default="", max_length=64)
    interests: list[str] = Field(default_factory=list, max_length=10)
    duration_min: int = Field(default=180, ge=30, le=600)
    pace: str = Field(default="normal", pattern="^(relaxed|normal|packed)$")
    start_attraction_id: str | None = None


class ProgressIn(BaseModel):
    action: str
    index: int | None = Field(default=None, ge=0, le=200)


class EmotionIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    area_id: str | None = None
    qa_id: int | None = None
    session_id: str = Field(default="", max_length=64)
    emotion_hint: str | None = None


class ReactionIn(BaseModel):
    reaction: str
    area_id: str | None = None
    qa_id: int | None = None
    session_id: str = Field(default="", max_length=64)
    emoji: str = ""


class ProactiveIn(BaseModel):
    area_id: str
    session_id: str = Field(min_length=1, max_length=64)
    attraction_id: str | None = None
    route_id: str | None = None
    dwell_sec: int = Field(default=0, ge=0, le=86400)
    emotion_text: str | None = Field(default=None, max_length=500)


class PrefIn(BaseModel):
    enabled: bool


class RespondIn(BaseModel):
    action: str


class SceneSwitchIn(BaseModel):
    to_area_id: str
    from_area_id: str | None = None
    session_id: str = Field(default="", max_length=64)


class VoicePreviewIn(BaseModel):
    area_id: str
    text: str = Field(min_length=1, max_length=300)


class VoiceAudioIn(BaseModel):
    area_id: str
    text: str = Field(min_length=1, max_length=1500)
    speed: float | None = Field(default=None, ge=0.8, le=1.5)


class LocateIn(BaseModel):
    area_id: str
    mode: str = Field(default="auto", pattern="^(auto|qr|manual|route)$")
    attraction_id: str | None = None
    code: str | None = Field(default=None, max_length=200)
    route_id: str | None = None


def _check_area(conn, area_id: str) -> None:
    if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
        raise HTTPException(status_code=404, detail="景区不存在")


def _session_id(value: str) -> str:
    if value and not SESSION_ID.fullmatch(value):
        raise HTTPException(status_code=422, detail="session_id 格式不正确")
    return value


# ---------------- FR-03 / FR-04：路线与伴随讲解 ----------------

@router.post("/routes/recommend", status_code=201)
def recommend_routes(body: RouteIn):
    """按兴趣与可游时长生成 1~3 条路线；返回的 id 用于选定与讲解。"""
    _session_id(body.session_id)
    with session() as conn:
        _check_area(conn, body.area_id)
        try:
            routes = routing.recommend(
                conn, body.area_id, interests=body.interests,
                duration_min=body.duration_min, start_id=body.start_attraction_id,
                pace=body.pace, session_id=body.session_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        return {"area_id": body.area_id, "interests": routing.normalize_interests(body.interests),
                "duration_min": body.duration_min, "routes": routes}


@router.post("/locate")
def locate(body: LocateIn):
    """弱定位降级（SRS 3.5（2））：扫码 / 手动选点 / 按路线顺序，全部不可用时盲导。"""
    with session() as conn:
        _check_area(conn, body.area_id)
        try:
            return routing.locate(
                conn, body.area_id, mode=body.mode, attraction_id=body.attraction_id,
                code=body.code, route_id=body.route_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/routes/{route_id}")
def get_route(route_id: str):
    with session() as conn:
        try:
            return routing.get_route(conn, route_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


@router.post("/routes/{route_id}/select")
def select_route(route_id: str):
    with session() as conn:
        try:
            return routing.select_route(conn, route_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


@router.get("/routes/{route_id}/narration")
def route_narration(route_id: str, index: int | None = None):
    with session() as conn:
        try:
            route = routing.get_route(conn, route_id)
            return routing.narration_for(conn, route, index)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


@router.post("/routes/{route_id}/progress")
def route_progress(route_id: str, body: ProgressIn):
    """start / pause / resume / next / prev / skip / goto / finish。"""
    with session() as conn:
        try:
            return routing.advance(conn, route_id, body.action, body.index)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/routes/{route_id}/state")
def route_state(route_id: str):
    with session() as conn:
        try:
            return routing.route_state(conn, route_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


# ---------------- FR-05：情绪与快捷反馈 ----------------

@router.post("/emotion/analyze")
def analyze_emotion(body: EmotionIn):
    try:
        result = emotion_service.analyze(body.text, emotion_hint=body.emotion_hint)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    with session() as conn:
        if body.area_id:
            _check_area(conn, body.area_id)
        emotion_id = emotion_service.log_emotion(
            conn, area_id=body.area_id, qa_id=body.qa_id, session_id=body.session_id,
            emotion=result, text=body.text)
    return {"id": emotion_id, **result}


@router.post("/reactions", status_code=201)
def submit_reaction(body: ReactionIn):
    with session() as conn:
        if body.area_id:
            _check_area(conn, body.area_id)
        try:
            return emotion_service.add_reaction(
                conn, reaction=body.reaction, area_id=body.area_id, qa_id=body.qa_id,
                session_id=body.session_id, emoji=body.emoji)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None


# ---------------- FR-12：主动式陪伴导览 ----------------

@router.post("/proactive/trigger")
def proactive_trigger(body: ProactiveIn):
    with session() as conn:
        emotion = None
        if body.emotion_text:
            emotion = emotion_service.analyze(body.emotion_text)
        try:
            return proactive.trigger(
                conn, area_id=body.area_id, session_id=body.session_id,
                attraction_id=body.attraction_id, route_id=body.route_id,
                dwell_sec=body.dwell_sec, emotion=emotion)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


@router.post("/proactive/{log_id}/respond")
def proactive_respond(log_id: int, body: RespondIn):
    with session() as conn:
        try:
            return proactive.respond(conn, log_id, body.action)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/proactive/pref")
def proactive_pref(area_id: str, session_id: str):
    with session() as conn:
        _check_area(conn, area_id)
        return proactive.get_pref(conn, session_id, area_id)


@router.put("/proactive/pref")
def set_proactive_pref(area_id: str, session_id: str, body: PrefIn):
    with session() as conn:
        _check_area(conn, area_id)
        return proactive.set_pref(conn, session_id, area_id, body.enabled)


# ---------------- FR-13 / FR-15：场景与切换 ----------------

@router.get("/scenes")
def list_scenes():
    with session() as conn:
        return persona.scene_list(conn)


@router.post("/scenes/switch")
def switch_scene(body: SceneSwitchIn):
    _session_id(body.session_id)
    with session() as conn:
        try:
            return persona.switch_scene(
                conn, from_area_id=body.from_area_id,
                to_area_id=body.to_area_id, session_id=body.session_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None


# ---------------- FR-08：数字人形象与音色 ----------------

@router.get("/areas/{area_id}/avatar")
def area_avatar(area_id: str):
    with session() as conn:
        _check_area(conn, area_id)
        return persona.active_avatar_runtime(conn, area_id)


@router.post("/voice/preview")
def voice_preview(body: VoicePreviewIn):
    """试听预览不在这里合成音频：返回音色参数与文本，由前端 TTS/播放器落地。"""
    with session() as conn:
        _check_area(conn, body.area_id)
        avatar = persona.active_avatar(conn, body.area_id)
    return {
        "text": body.text,
        "voice_id": avatar.get("voice_id", ""),
        "speed": avatar.get("speed", 1.0),
        "expression": "happy",
        "note": "audio 由前端 TTS 服务按 voice_id 与 speed 合成",
    }


@router.post("/voice/audio")
def voice_audio(body: VoiceAudioIn):
    """按当前启用形象绑定的豆包复刻音色合成音频。

    XMOV 正常路径下由 XMOV 内部 TTS 发声，不经过这里；这个接口供 2D 后备渲染器使用，
    也可作为“把声线库接到本系统声音”的公开入口。未绑定可用声线时返回明确错误，
    不偷偷退回无关的浏览器声线。
    """
    with session() as conn:
        _check_area(conn, body.area_id)
        avatar = persona.active_avatar(conn, body.area_id)
        voice_ref = str(avatar.get("voice_id") or "")
        if not voice_ref:
            raise HTTPException(status_code=409, detail="当前形象还没有绑定声线，请先在管理后台声音库中设置")
        try:
            item = voice_service.get_voice_row(conn, voice_ref)
        except LookupError:
            raise HTTPException(status_code=409, detail="当前形象绑定的是旧音色字符串，请先在声音库中导入或选择一条可用声线") from None
    try:
        audio, content_type = voice_service.synthesize(
            body.text, item,
            speed=float(body.speed if body.speed is not None else avatar.get("speed") or 1.0),
            max_chars=1500)
    except voice_service.VoiceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    return Response(content=audio, media_type=content_type,
                    headers={"Cache-Control": "no-store"})
