# -*- coding: utf-8 -*-
"""主动式陪伴导览（SRS FR-12 / UC-10）。

触发判据只有四类，全部可解释：
  emotion    游客刚表达了疲惫 / 不满 → 关怀 + 休息建议
  time       当前景点 60 分钟内有演出 → 提醒场次
  dwell      在同一点位停留 ≥ 2 分钟 → 讲一个亮点
  arrival    到达新点位（或按路线顺序）→ 一句话引导

限频：同一会话、同一景区 10 分钟内最多 2 次（SRS 业务规则①）；游客可在
visitor_pref 里一键关闭（业务规则②）。定位不可用时由前端传 route_id，按路线当前站触发
（异常事件流 1b）。候选主题为空时不打扰（备选事件流 2a）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

RATE_WINDOW_MIN = 10
RATE_MAX = 2
DWELL_SECONDS = 120
PERFORMANCE_WINDOW_MIN = 60


def _pref_enabled(conn: sqlite3.Connection, session_id: str, area_id: str) -> bool:
    found = conn.execute(
        "SELECT proactive_enabled FROM visitor_pref WHERE session_id=? AND area_id=?",
        (session_id, area_id)).fetchone()
    return True if not found else bool(found["proactive_enabled"])


def set_pref(conn: sqlite3.Connection, session_id: str, area_id: str,
             enabled: bool) -> dict:
    conn.execute(
        """INSERT INTO visitor_pref (session_id, area_id, proactive_enabled, updated_at)
           VALUES (?, ?, ?, datetime('now','localtime'))
           ON CONFLICT(session_id, area_id) DO UPDATE SET
               proactive_enabled=excluded.proactive_enabled,
               updated_at=datetime('now','localtime')""",
        (session_id, area_id, 1 if enabled else 0))
    return {"session_id": session_id, "area_id": area_id, "proactive_enabled": enabled}


def get_pref(conn: sqlite3.Connection, session_id: str, area_id: str) -> dict:
    return {"session_id": session_id, "area_id": area_id,
            "proactive_enabled": _pref_enabled(conn, session_id, area_id)}


def _rate_used(conn: sqlite3.Connection, session_id: str, area_id: str) -> int:
    since = (datetime.now() - timedelta(minutes=RATE_WINDOW_MIN)).strftime(
        "%Y-%m-%d %H:%M:%S")
    return int(conn.execute(
        """SELECT COUNT(*) FROM proactive_log
           WHERE session_id=? AND area_id=? AND created_at >= ?""",
        (session_id, area_id, since)).fetchone()[0])


def _current_attraction(conn: sqlite3.Connection, route_id: str | None) -> str | None:
    if not route_id:
        return None
    import json
    found = conn.execute(
        "SELECT stops_json, current_index FROM route_plan WHERE id=?",
        (route_id,)).fetchone()
    if not found:
        return None
    try:
        stops = json.loads(found["stops_json"] or "[]")
        index = max(0, min(len(stops) - 1, int(found["current_index"])))
        return stops[index]["attraction_id"] if stops else None
    except (ValueError, KeyError, IndexError):
        return None


def _next_performance(conn: sqlite3.Connection, attraction_id: str) -> str | None:
    now = datetime.now()
    found = conn.execute(
        "SELECT show_time FROM performance WHERE attraction_id=? ORDER BY show_time",
        (attraction_id,)).fetchall()
    for item in found:
        try:
            show = datetime.strptime(item["show_time"], "%H:%M").replace(
                year=now.year, month=now.month, day=now.day)
        except ValueError:
            continue
        minutes = int((show - now).total_seconds() // 60)
        if 0 <= minutes <= PERFORMANCE_WINDOW_MIN:
            return item["show_time"]
    return None


def _first_sentence(text: str, limit: int = 80) -> str:
    return (str(text or "").replace("；", "。").split("。")[0].strip())[:limit]


def trigger(conn: sqlite3.Connection, *, area_id: str, session_id: str,
            attraction_id: str | None = None, route_id: str | None = None,
            dwell_sec: int = 0, emotion: dict | None = None) -> dict:
    if not _pref_enabled(conn, session_id, area_id):
        return {"triggered": False, "reason": "guest_disabled"}
    used = _rate_used(conn, session_id, area_id)
    if used >= RATE_MAX:
        return {"triggered": False, "reason": "rate_limited",
                "limit": RATE_MAX, "window_min": RATE_WINDOW_MIN}
    if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
        raise LookupError("景区不存在")

    attraction_id = attraction_id or _current_attraction(conn, route_id)
    attr = None
    if attraction_id:
        found = conn.execute(
            "SELECT * FROM attraction WHERE id=? AND area_id=?",
            (attraction_id, area_id)).fetchone()
        attr = dict(found) if found else None

    trigger_type = ""
    content = ""
    expression = "friendly"

    if emotion and emotion.get("should_comfort"):
        trigger_type = "emotion"
        expression = emotion.get("expression") or "caring"
        content = emotion.get("reply") or "先歇一歇吧，附近有休息区，需要我帮你缩短路线吗？"
        if attr:
            content += f" 你现在在{attr['name']}附近，不用急着赶路。"
    elif attr:
        show_time = _next_performance(conn, attr["id"])
        if show_time:
            trigger_type = "time"
            content = (f"小提醒：{attr['name']} 接下来 {show_time} 有一场演出，"
                       f"现在过去正好能赶上，记得提前几分钟到。")
        elif dwell_sec >= DWELL_SECONDS:
            trigger_type = "dwell"
            content = (f"看你在这儿停留了一会儿。{attr['name']}有一处细节值得留意："
                       f"{_first_sentence(attr.get('highlights')) or _first_sentence(attr.get('culture'))}")
        else:
            trigger_type = "arrival"
            content = (f"我们现在到{attr['name']}了。"
                       f"{_first_sentence(attr.get('core_function') or attr.get('highlights'))}")
        if not content.strip():
            return {"triggered": False, "reason": "empty_topic"}

    if not content:
        return {"triggered": False, "reason": "empty_topic"}

    cur = conn.execute(
        """INSERT INTO proactive_log
           (area_id, session_id, attraction_id, trigger_type, content, expression)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (area_id, session_id, attraction_id, trigger_type, content[:500], expression))
    return {
        "triggered": True,
        "id": int(cur.lastrowid),
        "trigger_type": trigger_type,
        "attraction_id": attraction_id,
        "attraction_name": attr["name"] if attr else "",
        "content": content,
        "expression": expression,
        "cooldown_sec": RATE_WINDOW_MIN * 60,
        "remaining_today": max(0, RATE_MAX - used - 1),
    }


def respond(conn: sqlite3.Connection, log_id: int, action: str) -> dict:
    if action not in ("accepted", "dismissed"):
        raise ValueError("action 只能是 accepted / dismissed")
    found = conn.execute("SELECT id FROM proactive_log WHERE id=?", (log_id,)).fetchone()
    if not found:
        raise LookupError("主动导览记录不存在")
    conn.execute(
        """UPDATE proactive_log SET status=?, responded_at=datetime('now','localtime')
           WHERE id=?""", (action, log_id))
    return {"id": log_id, "status": action}
