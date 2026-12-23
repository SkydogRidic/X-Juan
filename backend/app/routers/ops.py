# -*- coding: utf-8 -*-
"""管理端运行设置：模型切换、豆包声线库、文本技能启停。"""
from __future__ import annotations

import logging
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.config import save_runtime_settings
from app.db import session
from app.security import require_role
from app.services import llm, skills, voice

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["管理端 · 运行设置"])


class LlmSettingsPatch(BaseModel):
    api_base: str | None = Field(default=None, max_length=500)
    model: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=1000)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=16, le=32768)
    timeout_sec: float | None = Field(default=None, ge=1, le=120)
    clear_api_key: bool = False


def _llm_updates(body: LlmSettingsPatch) -> dict:
    updates: dict = {}
    if body.api_base is not None:
        value = body.api_base.strip().rstrip("/")
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise HTTPException(status_code=400, detail="API 地址必须是 http(s):// 开头的完整地址")
        updates["api_base"] = value
    if body.model is not None:
        value = body.model.strip()
        if not value:
            raise HTTPException(status_code=400, detail="模型名不能为空")
        updates["model"] = value
    if body.api_key is not None and body.api_key.strip():
        updates["api_key"] = body.api_key.strip()
    if body.clear_api_key:
        updates["api_key"] = ""
    if body.temperature is not None:
        updates["temperature"] = body.temperature
    if body.max_tokens is not None:
        updates["max_tokens"] = body.max_tokens
    if body.timeout_sec is not None:
        updates["timeout_sec"] = body.timeout_sec
    return updates


@router.get("/settings/llm")
def get_llm_settings(_: dict = Depends(require_role("admin"))):
    return llm.settings_public()


@router.patch("/settings/llm")
def patch_llm_settings(body: LlmSettingsPatch, _: dict = Depends(require_role("admin"))):
    updates = _llm_updates(body)
    if not updates:
        raise HTTPException(status_code=400, detail="没有需要保存的模型设置")
    try:
        save_runtime_settings("llm", updates)
    except OSError as exc:
        logger.exception("保存模型设置失败")
        raise HTTPException(status_code=500, detail="保存模型设置失败，请检查数据目录权限") from exc
    return {**llm.settings_public(), "saved": True}


@router.post("/settings/llm/test")
def test_llm_settings(body: LlmSettingsPatch, _: dict = Depends(require_role("admin"))):
    overrides = _llm_updates(body)
    try:
        return llm.test_connection(overrides)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception as exc:  # noqa: BLE001 网络/鉴权/模型名错误原样告知管理员
        current = llm.settings_for_test(overrides).get("api_key") or ""
        message = str(exc)[:500]
        if current:
            message = message.replace(current, "***")
        raise HTTPException(status_code=502, detail="模型连通测试失败：" + message) from None


class VoiceSettingsPatch(BaseModel):
    api_key: str | None = Field(default=None, max_length=1000)
    app_id: str | None = Field(default=None, max_length=200)
    access_token: str | None = Field(default=None, max_length=1000)
    base_url: str | None = Field(default=None, max_length=500)
    clear_api_key: bool = False
    clear_legacy: bool = False


@router.get("/settings/voice")
def get_voice_settings(_: dict = Depends(require_role("admin"))):
    return voice.provider_status()


@router.patch("/settings/voice")
def patch_voice_settings(body: VoiceSettingsPatch, _: dict = Depends(require_role("admin"))):
    updates: dict = {}
    for field in ("api_key", "app_id", "access_token"):
        value = getattr(body, field)
        if value is not None and value.strip():
            updates[field] = value.strip()
    if body.clear_api_key:
        updates["api_key"] = ""
    if body.clear_legacy:
        updates["app_id"] = ""
        updates["access_token"] = ""
    if body.base_url is not None:
        value = body.base_url.strip().rstrip("/")
        parsed = urlparse(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise HTTPException(status_code=400, detail="豆包语音地址必须是 http(s):// 开头的完整地址")
        updates["base_url"] = value
    if not updates:
        raise HTTPException(status_code=400, detail="没有需要保存的豆包语音设置")
    try:
        save_runtime_settings("voice", updates)
    except OSError as exc:
        logger.exception("保存豆包语音设置失败")
        raise HTTPException(status_code=500, detail="保存豆包语音设置失败，请检查数据目录权限") from exc
    return {**voice.provider_status(), "saved": True}


# ---------------- 声线库 ----------------

@router.get("/voices")
def list_voices(_: dict = Depends(require_role("admin"))):
    with session() as conn:
        return {
            "items": voice.list_voices(conn),
            "provider": voice.provider_status(),
            "local": voice.local_tts_status(),
        }


@router.post("/voices/local", status_code=201)
async def create_local_voice(
    name: str = Form(...),
    sample: UploadFile = File(...),
    authorized: bool = Form(False),
    reference_text: str = Form(""),
    identity: dict = Depends(require_role("admin")),
):
    """开源 F5-TTS v1 Base 零样本克隆声线：参考音频/文字保存在本机，不改模型权重。"""
    data = await sample.read(50 * 1024 * 1024 + 1)
    with session() as conn:
        try:
            item = voice.create_local_voice(
                conn, name=name, sample=(data, sample.filename or ""),
                authorized=authorized, created_by=identity.get("username", ""),
                reference_text=reference_text)
        except voice.VoiceError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message) from None
    return item


class VoiceImportIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    speaker_id: str = Field(min_length=1, max_length=256)
    speaker_kind: str = "slot"
    authorized: bool = False


@router.post("/voices/import", status_code=201)
def import_voice(body: VoiceImportIn, identity: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            item = voice.create_import_voice(
                conn, name=body.name, speaker_id=body.speaker_id,
                speaker_kind=body.speaker_kind, authorized=body.authorized,
                created_by=identity.get("username", ""))
        except voice.VoiceError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message) from None
    return item


@router.post("/voices/train", status_code=201)
async def train_voice(
    name: str = Form(...),
    sample: UploadFile = File(...),
    authorized: bool = Form(False),
    speaker_slot: str = Form(""),
    reference_text: str = Form(""),
    identity: dict = Depends(require_role("admin")),
):
    if voice.auth_mode() == "none":
        raise HTTPException(status_code=503, detail="还没配置豆包语音凭据，无法训练新音色")
    data = await sample.read(voice.MAX_SAMPLE_BYTES + 1)
    with session() as conn:
        try:
            item = voice.create_training_voice(
                conn, name=name, sample=(data, sample.filename or ""),
                authorized=authorized, created_by=identity.get("username", ""),
                speaker_slot=speaker_slot, reference_text=reference_text)
        except voice.VoiceError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message) from None
    voice.start_training(item["id"])
    return item


def _voice_or_404(conn, voice_id: str) -> dict:
    try:
        return voice.get_voice_row(conn, voice_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.post("/voices/{voice_id}/check")
def check_voice(voice_id: str, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        _voice_or_404(conn, voice_id)
    try:
        return voice.check_voice(voice_id)
    except voice.VoiceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


class VoicePreviewIn(BaseModel):
    text: str = Field(default="你好，我是景区 AI 导游小娟。", max_length=300)


@router.post("/voices/{voice_id}/preview")
def preview_voice(voice_id: str, body: VoicePreviewIn,
                  _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            item = voice.get_voice_row(conn, voice_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
    try:
        audio, content_type = voice.synthesize(body.text, item)
    except voice.VoiceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    return Response(content=audio, media_type=content_type,
                    headers={"Cache-Control": "no-store"})


class VoiceAssignIn(BaseModel):
    area_id: str


@router.post("/voices/{voice_id}/activate")
def activate_voice(voice_id: str, body: VoiceAssignIn,
                   _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return voice.assign_to_active_avatar(conn, voice_id, body.area_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except voice.VoiceError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message) from None


@router.delete("/voices/{voice_id}")
def delete_voice(voice_id: str, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return voice.delete_voice(conn, voice_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except voice.VoiceError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message) from None


# ---------------- 文本技能 ----------------

@router.get("/skills")
def list_skills(_: dict = Depends(require_role("admin"))):
    with session() as conn:
        return skills.list_skills(conn, include_content=True)


class SkillPatch(BaseModel):
    enabled: bool


@router.patch("/skills/{name}")
def patch_skill(name: str, body: SkillPatch, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return skills.set_enabled(conn, name, body.enabled)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
