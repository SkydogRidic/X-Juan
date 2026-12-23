# -*- coding: utf-8 -*-
"""管理端扩展 API：登录 / 权限 / 审计 / 大屏 / 报告 / 数字人 / 克隆任务 / 场景 / 密钥。

对应 SRS FR-08 ~ FR-15。旧的 `/api/admin/*` 接口保持原样（知识库、切块、审核、热词），
这里只补新能力；权限校验统一走 require_role()，服务端强制，不靠前端隐藏按钮。
"""
from __future__ import annotations

import secrets
from datetime import date, timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.config import get_config
from app.db import rows, session
from app.security import make_token, require_role, verify_token
from app.services import accounts, clone, persona, reports
from app.services.retrieval import search as retrieval_search

router = APIRouter(prefix="/api/admin", tags=["管理端 · 扩展"])


class LoginIn(BaseModel):
    username: str
    password: str


class RefreshIn(BaseModel):
    refresh_token: str


class UserIn(BaseModel):
    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=6, max_length=128)
    role: str = "operator"


class UserPatch(BaseModel):
    role: str | None = None
    status: str | None = None
    password: str | None = Field(default=None, min_length=6, max_length=128)


class AvatarIn(BaseModel):
    area_id: str
    name: str = Field(min_length=1, max_length=60)
    appearance: str = ""
    outfit: str = ""
    voice_id: str = ""
    speed: float = Field(default=1.0, ge=0.8, le=1.5)
    welcome_text: str = ""


class AvatarPatch(BaseModel):
    name: str | None = None
    appearance: str | None = None
    outfit: str | None = None
    voice_id: str | None = None
    speed: float | None = Field(default=None, ge=0.8, le=1.5)
    welcome_text: str | None = None


class ScenePatch(BaseModel):
    enabled: bool | None = None
    welcome_text: str | None = None
    scene_label: str | None = None


class ReportIn(BaseModel):
    area_id: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    compare: bool = False
    save: bool = True


class ApiKeyIn(BaseModel):
    client_name: str = Field(min_length=1, max_length=60)
    daily_limit: int = Field(default=1000, ge=1, le=1_000_000)


class ApiKeyPatch(BaseModel):
    status: str | None = None
    daily_limit: int | None = Field(default=None, ge=1, le=1_000_000)


class SearchTestIn(BaseModel):
    area_id: str
    q: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=20)


def _token_bundle(user: dict) -> dict:
    role = user["role"]
    access = make_token(user["username"], role, kind="access")
    refresh = make_token(user["username"], role, kind="refresh")
    hours = float(getattr(get_config().app, "token_hours", 12))
    return {
        # token 保留旧字段名，现有页面不用改
        "token": access,
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": int(hours * 3600),
        "user": user["username"],
        "role": role,
    }


# ---------------- FR-11：登录 / 刷新 / 账号 ----------------

@router.post("/login")
def login(body: LoginIn):
    error = None
    user = None
    # 失败计数与审计必须在事务里提交，所以先在 with 内捕获、出了事务再抛 HTTPException
    with session() as conn:
        try:
            user = accounts.authenticate(conn, body.username, body.password)
        except accounts.AccountError as exc:
            error = exc
    if error:
        raise HTTPException(status_code=error.status, detail=str(error))
    return _token_bundle(user)


@router.post("/refresh")
def refresh(body: RefreshIn):
    identity = verify_token(body.refresh_token, kind="refresh")
    if not identity:
        raise HTTPException(status_code=401, detail="刷新令牌无效或已过期")
    with session() as conn:
        user = accounts.get_user(conn, identity["username"])
        if not user or user["status"] != "active":
            raise HTTPException(status_code=401, detail="账号不存在或已停用")
    return _token_bundle(user)


@router.get("/me")
def me(identity: dict = Depends(require_role("viewer"))):
    return {"user": identity["username"], "role": identity["role"]}


@router.get("/users")
def list_users(_: dict = Depends(require_role("super_admin"))):
    with session() as conn:
        return accounts.list_users(conn)


@router.post("/users", status_code=201)
def create_user(body: UserIn, identity: dict = Depends(require_role("super_admin"))):
    error, created = None, None
    with session() as conn:
        try:
            created = accounts.create_user(
                conn, body.username, body.password, body.role, actor=identity["username"])
        except accounts.AccountError as exc:
            error = exc
    if error:
        raise HTTPException(status_code=error.status, detail=str(error))
    return created


@router.patch("/users/{user_id}")
def patch_user(user_id: int, body: UserPatch,
               identity: dict = Depends(require_role("super_admin"))):
    error, updated = None, None
    with session() as conn:
        try:
            updated = accounts.update_user(
                conn, user_id, role=body.role, status=body.status,
                password=body.password, actor=identity["username"])
        except accounts.AccountError as exc:
            error = exc
    if error:
        raise HTTPException(status_code=error.status, detail=str(error))
    return updated


@router.delete("/users/{user_id}")
def delete_user(user_id: int, identity: dict = Depends(require_role("super_admin"))):
    error = None
    with session() as conn:
        try:
            accounts.delete_user(conn, user_id, actor=identity["username"])
        except accounts.AccountError as exc:
            error = exc
    if error:
        raise HTTPException(status_code=error.status, detail=str(error))
    return {"deleted": user_id}


@router.get("/audit")
def audit_log(actor: str | None = None, action: str | None = None,
              start: str | None = None, end: str | None = None,
              limit: int = Query(100, ge=1, le=500),
              _: dict = Depends(require_role("admin"))):
    with session() as conn:
        return accounts.list_audit(
            conn, actor=actor, action=action, start=start, end=end, limit=limit)


# ---------------- FR-07 / FR-15：知识库检索测试 ----------------

@router.post("/search-test")
def search_test(body: SearchTestIn, _: dict = Depends(require_role("operator"))):
    """发布前检索测试：看命中块与分数；召回不足时给出可执行的调整建议。"""
    import time

    with session() as conn:
        if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (body.area_id,)).fetchone():
            raise HTTPException(status_code=404, detail="景区不存在")
        started = time.perf_counter()
        hits = retrieval_search(conn, body.area_id, body.q, top_k=body.top_k, min_score=0.0)
        took_ms = int((time.perf_counter() - started) * 1000)
    top = hits[0]["score"] if hits else 0.0
    if not hits:
        suggestions = ["换个问法再试：补充景点名、时间或设施等具体词。",
                       "确认该景区已有审核通过的知识块（文档状态与切块版本）。"]
    elif top < 0.35:
        suggestions = ["最高分偏低：在资料里补充游客常用同义表述（如“几点开演”“票价”）。",
                       "检查切块是否过碎：可试表格 / 字段级或结构感知策略后对比召回。"]
    else:
        suggestions = ["召回正常；发布前再看一眼最高分块的原文是否回答了问题。"]
    return {"area_id": body.area_id, "q": body.q, "took_ms": took_ms,
            "top_score": top, "hits": hits, "suggestions": suggestions}


# ---------------- FR-10：运营数据大屏 ----------------

def _resolve_period(range_key: str | None, start: str | None, end: str | None) -> tuple[str, str]:
    today = date.today()
    if start or end:
        try:
            end_day = date.fromisoformat(end) if end else today
            start_day = date.fromisoformat(start) if start else end_day - timedelta(days=6)
        except ValueError:
            raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD") from None
    else:
        end_day = today
        start_day = today - timedelta(days={
            "today": 0, "week": 6, "month": 29, "7d": 6, "30d": 29,
        }.get(range_key or "week", 6))
    if start_day > end_day:
        raise HTTPException(status_code=400, detail="开始日期不能晚于结束日期")
    return start_day.isoformat(), end_day.isoformat()


@router.get("/dashboard")
def dashboard(area_id: str | None = None, range: str = "week",
              start: str | None = None, end: str | None = None,
              _: dict = Depends(require_role("viewer"))):
    start_day, end_day = _resolve_period(range, start, end)
    with session() as conn:
        if area_id and area_id != "all":
            if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
                raise HTTPException(status_code=404, detail="景区不存在")
        return reports.dashboard(conn, area_id=None if area_id in (None, "all") else area_id,
                                 start=start_day, end=end_day)


# ---------------- FR-09：游客感受度报告 ----------------

@router.post("/reports", status_code=201)
def create_report(body: ReportIn, identity: dict = Depends(require_role("operator"))):
    start_day, end_day = _resolve_period(None, body.start_date, body.end_date)
    area_id = None if body.area_id in (None, "all") else body.area_id
    with session() as conn:
        if area_id and not conn.execute(
                "SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
            raise HTTPException(status_code=404, detail="景区不存在")
        report = reports.build_report(
            conn, area_id=area_id, start=start_day, end=end_day, compare=body.compare)
        if body.save:
            return reports.save_report(conn, report, created_by=identity["username"])
    return report


@router.get("/stats/questions")
def question_samples(area_id: str | None = None, q: str | None = None,
                     limit: int = Query(20, ge=1, le=100),
                     _: dict = Depends(require_role("viewer"))):
    """大屏热点下钻：某条问题最近的问答样例与评价（UC-08 备选事件流 3a）。"""
    clauses, params = [], []
    if area_id and area_id != "all":
        clauses.append("area_id=?")
        params.append(area_id)
    if q:
        clauses.append("question LIKE ?")
        params.append(f"%{q.strip()}%")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with session() as conn:
        return rows(conn, f"""
            SELECT id, area_id, session_id, question, answer, model, latency_ms,
                   satisfied, created_at
            FROM qa_log {where} ORDER BY id DESC LIMIT ?
        """, params + [limit])


@router.get("/reports")
def list_reports(area_id: str | None = None, limit: int = Query(20, ge=1, le=100),
                 _: dict = Depends(require_role("viewer"))):
    with session() as conn:
        return reports.list_reports(
            conn, area_id=None if area_id in (None, "all") else area_id, limit=limit)


@router.get("/reports/{report_id}")
def get_report(report_id: int, _: dict = Depends(require_role("viewer"))):
    with session() as conn:
        try:
            return reports.get_report(conn, report_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


@router.get("/reports/{report_id}/export")
def export_report(report_id: int, format: str = "csv",
                  _: dict = Depends(require_role("viewer"))):
    with session() as conn:
        try:
            data = reports.get_report(conn, report_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        if format == "json":
            import json
            return Response(
                content=json.dumps(data["payload"], ensure_ascii=False, indent=2),
                media_type="application/json")
        csv_text = reports.report_csv(conn, report_id)
    # 带 BOM，Excel 打开中文不乱码
    return Response(content="﻿" + csv_text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="report-{report_id}.csv"'})


# ---------------- FR-08：数字人形象与音色配置 ----------------

@router.get("/avatars")
def list_avatars(area_id: str | None = None,
                 _: dict = Depends(require_role("admin"))):
    with session() as conn:
        return persona.list_avatars(conn, area_id)


@router.post("/avatars", status_code=201)
def create_avatar(body: AvatarIn, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return persona.create_avatar(conn, body.area_id, body.model_dump())
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None


@router.patch("/avatars/{avatar_id}")
def patch_avatar(avatar_id: int, body: AvatarPatch,
                 _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return persona.update_avatar(conn, avatar_id, body.model_dump())
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/avatars/{avatar_id}/activate")
def activate_avatar(avatar_id: int, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return persona.activate_avatar(conn, avatar_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


@router.delete("/avatars/{avatar_id}")
def delete_avatar(avatar_id: int, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            persona.delete_avatar(conn, avatar_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"deleted": avatar_id}


# ---------------- FR-13 / FR-15：场景设置 ----------------

@router.get("/areas/{area_id}/settings")
def scene_setting(area_id: str, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
            raise HTTPException(status_code=404, detail="景区不存在")
        return persona.scene_setting(conn, area_id)


@router.patch("/areas/{area_id}/settings")
def patch_scene_setting(area_id: str, body: ScenePatch,
                        _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return persona.update_scene(
                conn, area_id, enabled=body.enabled,
                welcome_text=body.welcome_text, scene_label=body.scene_label)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


# ---------------- FR-14：声纹克隆 / 面容复刻 ----------------

@router.get("/clone/tasks")
def list_clone_tasks(status: str | None = None, limit: int = Query(50, ge=1, le=200),
                     _: dict = Depends(require_role("admin"))):
    with session() as conn:
        return clone.list_tasks(conn, status=status, limit=limit)


@router.post("/clone/tasks", status_code=201)
async def create_clone_task(
    area_id: str = Form(...),
    task_type: str = Form("voice"),
    authorized: bool = Form(False),
    sample: UploadFile | None = File(default=None),
    photo: UploadFile | None = File(default=None),
    identity: dict = Depends(require_role("admin")),
):
    limit = clone.MAX_SAMPLE_BYTES + 1   # 多读 1 字节，服务层据此判断超限，避免把超大文件读进内存
    sample_data = ((await sample.read(limit)), sample.filename or "") if sample else None
    photo_data = ((await photo.read(limit)), photo.filename or "") if photo else None
    error, task = None, None
    with session() as conn:
        try:
            task = clone.create_task(
                conn, area_id=area_id, username=identity["username"],
                task_type=task_type, authorized=authorized,
                sample=sample_data, photo=photo_data)
        except clone.CloneError as exc:
            error = exc
    if error:
        raise HTTPException(status_code=error.status, detail=str(error))
    clone.start_task(task["id"])
    return task


@router.get("/clone/tasks/{task_id}")
def get_clone_task(task_id: str, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return clone.get_task(conn, task_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None


@router.post("/clone/tasks/{task_id}/cancel")
def cancel_clone_task(task_id: str, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            return clone.cancel_task(conn, task_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except clone.CloneError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None


@router.delete("/clone/tasks/{task_id}")
def delete_clone_task(task_id: str, _: dict = Depends(require_role("admin"))):
    with session() as conn:
        try:
            clone.delete_task(conn, task_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        except clone.CloneError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    return {"deleted": task_id}


# ---------------- 接口密钥（3.1.4 / AI 接入） ----------------

def _mask(key: str) -> str:
    return key[:6] + "…" + key[-4:] if len(key) > 12 else "…"


@router.get("/api-keys")
def list_api_keys(_: dict = Depends(require_role("admin"))):
    with session() as conn:
        found = rows(conn, """
            SELECT id, client_name, daily_limit, status, created_at, last_used_at, key
            FROM api_key ORDER BY id DESC
        """)
    for item in found:
        item["key"] = _mask(item["key"])
    return found


@router.post("/api-keys", status_code=201)
def create_api_key(body: ApiKeyIn, _: dict = Depends(require_role("admin"))):
    key = "xj_" + secrets.token_urlsafe(24)
    with session() as conn:
        cur = conn.execute(
            """INSERT INTO api_key (key, client_name, daily_limit, status)
               VALUES (?, ?, ?, 'active')""",
            (key, body.client_name.strip(), body.daily_limit))
        found = conn.execute(
            """SELECT id, client_name, daily_limit, status, created_at
               FROM api_key WHERE id=?""", (cur.lastrowid,)).fetchone()
        data = dict(found)
    # 完整密钥只在创建时返回一次
    data["key"] = key
    return data


@router.patch("/api-keys/{key_id}")
def patch_api_key(key_id: int, body: ApiKeyPatch,
                  _: dict = Depends(require_role("admin"))):
    updates, params = [], []
    if body.status is not None:
        if body.status not in ("active", "disabled"):
            raise HTTPException(status_code=400, detail="status 只能是 active / disabled")
        updates.append("status=?")
        params.append(body.status)
    if body.daily_limit is not None:
        updates.append("daily_limit=?")
        params.append(body.daily_limit)
    if not updates:
        raise HTTPException(status_code=400, detail="没有需要更新的字段")
    with session() as conn:
        found = conn.execute("SELECT id FROM api_key WHERE id=?", (key_id,)).fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="密钥不存在")
        params.append(key_id)
        conn.execute(f"UPDATE api_key SET {', '.join(updates)} WHERE id=?", params)
        data = dict(conn.execute(
            """SELECT id, client_name, daily_limit, status, created_at, last_used_at
               FROM api_key WHERE id=?""", (key_id,)).fetchone())
    return data
