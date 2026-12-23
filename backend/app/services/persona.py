# -*- coding: utf-8 -*-
"""数字人形象 / 音色配置与场景设置（SRS FR-08、FR-13）。

一个景区可以保存多套形象配置，但同一时刻只有一套 status='active'。
游客端 GET /api/public/areas/{id}/avatar 只读生效的那套；没有配置时用内置默认值，
保证新景区也能直接演示。

场景设置（scene_setting）记录场景是否开放、欢迎语与场景标签，供多场景切换使用。
"""
from __future__ import annotations

import sqlite3

from app.db import rows

_BUILTIN = {
    "name": "小娟",
    "appearance": "builtin://chan-yi-guide",
    "outfit": "素色禅意导览服",
    "voice_id": "zh-CN-XiaoxuanNeural",
    "speed": 1.0,
    "welcome_text": "你好呀，我是{area}的 AI 导游小娟。想先了解哪一处景点，或者要我帮你排一条路线？",
}
SPEED_RANGE = (0.8, 1.5)


def _clamp_speed(value: float) -> float:
    low, high = SPEED_RANGE
    return round(max(low, min(high, float(value))), 2)


def default_avatar(area_name: str) -> dict:
    return {key: (value.format(area=area_name) if isinstance(value, str) else value)
            for key, value in _BUILTIN.items()}


def ensure_area_defaults(conn: sqlite3.Connection, area_id: str | None = None) -> None:
    """给没有形象配置 / 场景设置的景区补一套默认值；幂等。"""
    clause, params = ("WHERE id=?", (area_id,)) if area_id else ("", ())
    areas = rows(conn, f"SELECT id, name FROM scenic_area {clause}", params)
    for area in areas:
        avatar = conn.execute(
            "SELECT 1 FROM avatar_config WHERE area_id=? LIMIT 1", (area["id"],)).fetchone()
        if not avatar:
            data = default_avatar(area["name"])
            conn.execute(
                """INSERT INTO avatar_config
                   (area_id, name, appearance, outfit, voice_id, speed, welcome_text,
                    status, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'active', 'builtin')""",
                (area["id"], data["name"], data["appearance"], data["outfit"],
                 data["voice_id"], data["speed"], data["welcome_text"]))
        scene = conn.execute(
            "SELECT 1 FROM scene_setting WHERE area_id=?", (area["id"],)).fetchone()
        if not scene:
            conn.execute(
                """INSERT INTO scene_setting (area_id, enabled, welcome_text, scene_label)
                   VALUES (?, 1, ?, ?)""",
                (area["id"], "", area["name"]))


def active_avatar(conn: sqlite3.Connection, area_id: str) -> dict:
    found = conn.execute(
        """SELECT * FROM avatar_config
           WHERE area_id=? AND status='active' ORDER BY id DESC LIMIT 1""",
        (area_id,)).fetchone()
    if found:
        return dict(found)
    area = conn.execute("SELECT name FROM scenic_area WHERE id=?", (area_id,)).fetchone()
    data = default_avatar(area["name"] if area else "景区")
    data.update({"id": None, "area_id": area_id, "status": "active", "source": "builtin"})
    return data


def active_avatar_runtime(conn: sqlite3.Connection, area_id: str) -> dict:
    """游客端读到的形象配置，带当前音色库条目的公开字段（不含供应商密钥）。"""
    avatar = active_avatar(conn, area_id)
    try:
        from app.services import voice as voice_service
        item = voice_service.voice_for_runtime(conn, avatar.get("voice_id", ""))
    except Exception:  # noqa: BLE001 老库 / 音色表未迁移时不能挡住形象接口
        item = None
    return {**avatar, "voice": item}


def list_avatars(conn: sqlite3.Connection, area_id: str | None = None) -> list[dict]:
    clause, params = ("WHERE area_id=?", (area_id,)) if area_id else ("", ())
    return rows(conn, f"SELECT * FROM avatar_config {clause} ORDER BY area_id, id", params)


def _check_area(conn: sqlite3.Connection, area_id: str) -> None:
    if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
        raise LookupError("景区不存在")


def create_avatar(conn: sqlite3.Connection, area_id: str, data: dict) -> dict:
    _check_area(conn, area_id)
    name = (data.get("name") or "").strip()
    if not name:
        raise ValueError("请填写形象名称")
    cur = conn.execute(
        """INSERT INTO avatar_config
           (area_id, name, appearance, outfit, voice_id, speed, welcome_text, status, source)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?)""",
        (area_id, name[:60], str(data.get("appearance") or "")[:200],
         str(data.get("outfit") or "")[:100], str(data.get("voice_id") or "")[:120],
         _clamp_speed(data.get("speed", 1.0)), str(data.get("welcome_text") or "")[:500],
         str(data.get("source") or "upload")[:20]))
    return dict(conn.execute(
        "SELECT * FROM avatar_config WHERE id=?", (cur.lastrowid,)).fetchone())


def update_avatar(conn: sqlite3.Connection, avatar_id: int, data: dict) -> dict:
    found = conn.execute(
        "SELECT * FROM avatar_config WHERE id=?", (avatar_id,)).fetchone()
    if not found:
        raise LookupError("形象配置不存在")
    fields = {
        "name": lambda v: str(v).strip()[:60],
        "appearance": lambda v: str(v)[:200],
        "outfit": lambda v: str(v)[:100],
        "voice_id": lambda v: str(v)[:120],
        "speed": _clamp_speed,
        "welcome_text": lambda v: str(v)[:500],
    }
    updates, params = [], []
    for key, convert in fields.items():
        if key in data and data[key] is not None:
            value = convert(data[key])
            if key == "name" and not value:
                raise ValueError("形象名称不能为空")
            updates.append(f"{key}=?")
            params.append(value)
    if not updates:
        return dict(found)
    updates.append("updated_at=datetime('now','localtime')")
    params.append(avatar_id)
    conn.execute(f"UPDATE avatar_config SET {', '.join(updates)} WHERE id=?", params)
    return dict(conn.execute(
        "SELECT * FROM avatar_config WHERE id=?", (avatar_id,)).fetchone())


def activate_avatar(conn: sqlite3.Connection, avatar_id: int) -> dict:
    found = conn.execute(
        "SELECT * FROM avatar_config WHERE id=?", (avatar_id,)).fetchone()
    if not found:
        raise LookupError("形象配置不存在")
    conn.execute(
        "UPDATE avatar_config SET status='inactive', updated_at=datetime('now','localtime') "
        "WHERE area_id=? AND id<>? AND status='active'", (found["area_id"], avatar_id))
    conn.execute(
        "UPDATE avatar_config SET status='active', updated_at=datetime('now','localtime') "
        "WHERE id=?", (avatar_id,))
    return dict(conn.execute(
        "SELECT * FROM avatar_config WHERE id=?", (avatar_id,)).fetchone())


def delete_avatar(conn: sqlite3.Connection, avatar_id: int) -> None:
    found = conn.execute(
        "SELECT * FROM avatar_config WHERE id=?", (avatar_id,)).fetchone()
    if not found:
        raise LookupError("形象配置不存在")
    if found["status"] == "active" and found["source"] == "builtin":
        raise ValueError("内置形象不能删除；可以新建一套并启用")
    conn.execute("DELETE FROM avatar_config WHERE id=?", (avatar_id,))
    # 删掉的是生效配置时，把该景区最近的一套设为生效；一套都没有就补默认
    if found["status"] == "active":
        fallback = conn.execute(
            "SELECT id FROM avatar_config WHERE area_id=? ORDER BY id DESC LIMIT 1",
            (found["area_id"],)).fetchone()
        if fallback:
            conn.execute(
                "UPDATE avatar_config SET status='active' WHERE id=?", (fallback["id"],))
        else:
            ensure_area_defaults(conn, found["area_id"])


def scene_setting(conn: sqlite3.Connection, area_id: str) -> dict:
    found = conn.execute(
        "SELECT * FROM scene_setting WHERE area_id=?", (area_id,)).fetchone()
    if found:
        return dict(found)
    area = conn.execute("SELECT name FROM scenic_area WHERE id=?", (area_id,)).fetchone()
    return {"area_id": area_id, "enabled": 1, "welcome_text": "",
            "scene_label": area["name"] if area else ""}


def update_scene(conn: sqlite3.Connection, area_id: str, *,
                 enabled: bool | None = None, welcome_text: str | None = None,
                 scene_label: str | None = None) -> dict:
    _check_area(conn, area_id)
    ensure_area_defaults(conn, area_id)
    updates, params = [], []
    if enabled is not None:
        updates.append("enabled=?")
        params.append(1 if enabled else 0)
    if welcome_text is not None:
        updates.append("welcome_text=?")
        params.append(str(welcome_text)[:500])
    if scene_label is not None:
        updates.append("scene_label=?")
        params.append(str(scene_label)[:100])
    if updates:
        updates.append("updated_at=datetime('now','localtime')")
        params.append(area_id)
        conn.execute(
            f"UPDATE scene_setting SET {', '.join(updates)} WHERE area_id=?", params)
    return scene_setting(conn, area_id)


def scene_list(conn: sqlite3.Connection) -> list[dict]:
    """游客端场景列表：景区 + 场景设置 + 生效形象 + 可用知识块数。"""
    ensure_area_defaults(conn)
    areas = rows(conn, "SELECT * FROM scenic_area ORDER BY created_at, id")
    result = []
    for area in areas:
        setting = scene_setting(conn, area["id"])
        avatar = active_avatar_runtime(conn, area["id"])
        chunks = conn.execute(
            """SELECT COUNT(*) FROM knowledge_chunk c
               JOIN knowledge_doc d ON d.id = c.doc_id
               WHERE c.area_id=? AND c.status='approved'
                 AND c.chunking_version = d.chunking_version""",
            (area["id"],)).fetchone()[0]
        result.append({
            "id": area["id"], "name": area["name"], "tag": area["tag"],
            "intro": area["intro"],
            "enabled": bool(setting["enabled"]),
            "scene_label": setting["scene_label"] or area["name"],
            "welcome_text": setting["welcome_text"] or avatar["welcome_text"],
            "avatar": avatar,
            "chunks": int(chunks),
        })
    return result


def switch_scene(conn: sqlite3.Connection, *, from_area_id: str | None,
                 to_area_id: str, session_id: str = "") -> dict:
    """切换场景并留痕。会话不跨场景复用，返回新的 session_id。"""
    import uuid

    area = conn.execute(
        "SELECT id, name FROM scenic_area WHERE id=?", (to_area_id,)).fetchone()
    if not area:
        raise LookupError("目标场景不存在")
    setting = scene_setting(conn, to_area_id)
    if not setting["enabled"]:
        raise PermissionError("该场景内容准备中，请先返回默认场景")
    new_session = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO scene_switch_log (session_id, from_area_id, to_area_id) VALUES (?, ?, ?)",
        (session_id or new_session, from_area_id, to_area_id))
    return {
        "session_id": new_session,
        "area_id": area["id"],
        "name": area["name"],
        "scene_label": setting["scene_label"] or area["name"],
        "welcome_text": setting["welcome_text"] or active_avatar(conn, to_area_id)["welcome_text"],
        "avatar": active_avatar_runtime(conn, to_area_id),
    }
