# -*- coding: utf-8 -*-
"""情绪识别与快捷反馈（SRS FR-05 / UC-03）。

识别只做体验层面的轻量判断：文本关键词 + 简单否定/强度规则，**不做医疗或心理诊断**。
结果给数字人一个表情标识（expression）和一句拟人化回话；置信度低时按通用友好话术处理
（UC-03 异常事件流 1b）。摄像头表情属于前端权限，后端只接收前端传来的 emotion_hint 作为补充。

快捷反馈（点赞 / 点踩 / 表情）写入 emotion_log；点赞点踩同时回写 qa_log.satisfied，
与既有的 PATCH /api/public/qa/{id} 保持一致的口径。
"""
from __future__ import annotations

import sqlite3

# 顺序有意义：感谢、负面先判，避免“太好了，谢谢”被归到高兴后漏掉感谢
RULES = (
    ("grateful", (
        "谢谢", "感谢", "多谢", "辛苦了", "麻烦你了", "太好了谢谢",
    ), "grateful", "不客气呀，能帮上你就好。前面还有几处值得慢慢看，需要我接着讲吗？"),
    ("unhappy", (
        "太贵", "排队", "失望", "投诉", "生气", "差评", "骗人", "不值", "太挤", "吵",
        "不耐烦", "难吃", "态度不好",
    ), "sorry", "不好意思呀，让你有不舒服的体验。你可以告诉我具体是哪一处，我记下来反馈给景区。"),
    ("tired", (
        "好累", "走不动", "腿疼", "脚疼", "太晒", "饿了", "渴了", "想休息", "歇一会",
    ), "caring", "辛苦啦，先找个地方坐一坐吧。附近有休息区，也可以慢一点，路线我帮你缩短。"),
    ("confused", (
        "怎么走", "在哪", "找不到", "迷路", "不知道", "看不懂", "哪个方向", "怎么去",
    ), "thinking", "别急，我陪你找。告诉我你现在看到哪一处建筑，或者想先去哪个景点？"),
    ("surprised", (
        "哇", "竟然", "没想到", "好高", "好大", "好壮观", "太震撼", "惊了",
    ), "surprised", "是呀，第一次看到都会这样。要不要我讲讲它背后的故事？"),
    ("happy", (
        "太好了", "开心", "喜欢", "真美", "漂亮", "好玩", "棒", "满意", "不错", "值得",
    ), "happy", "听你这么说我也开心。前面还有一处很适合拍照的地方，要继续逛吗？"),
)
NEGATIVE = {"unhappy", "tired", "confused"}
REACTIONS = {"like", "dislike", "emoji"}


def analyze(text: str, *, emotion_hint: str | None = None) -> dict:
    """返回 {emotion, expression, confidence, reply, should_comfort}。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("text 不能为空")

    best = ("neutral", 0, "neutral", "我在呢，想了解哪一处景点，或者要我帮你安排路线？")
    for emotion, keywords, expression, reply in RULES:
        hits = [word for word in keywords if word in text]
        if len(hits) > best[1]:
            best = (emotion, len(hits), expression, reply)
        if hits and emotion in {"grateful", "unhappy", "tired"}:
            break   # 这三类优先，命中即返回

    emotion, hit_count, expression, reply = best
    if emotion_hint in {"happy", "surprised", "sad", "angry", "neutral"} and hit_count == 0:
        # 前端有摄像头/语音韵律信号时作为补充；后端不保存原始图像
        mapped = {"sad": "tired", "angry": "unhappy"}.get(emotion_hint, emotion_hint)
        if mapped in {item[0] for item in RULES}:
            emotion, expression = mapped, mapped
            reply = next(item[3] for item in RULES if item[0] == mapped)

    confidence = 0.3 if hit_count == 0 else min(0.95, 0.55 + 0.12 * hit_count)
    return {
        "emotion": emotion,
        "expression": expression,
        "confidence": round(confidence, 2),
        "reply": reply,
        "should_comfort": emotion in NEGATIVE and confidence >= 0.55,
    }


def log_emotion(conn: sqlite3.Connection, *, area_id: str | None, qa_id: int | None,
                session_id: str, emotion: dict, text: str = "") -> int:
    cur = conn.execute(
        """INSERT INTO emotion_log
           (area_id, qa_id, session_id, kind, emotion, expression, confidence, text)
           VALUES (?, ?, ?, 'emotion', ?, ?, ?, ?)""",
        (area_id, qa_id, session_id, emotion["emotion"], emotion["expression"],
         emotion["confidence"], text[:500]))
    return int(cur.lastrowid)


def add_reaction(conn: sqlite3.Connection, *, reaction: str, area_id: str | None = None,
                 qa_id: int | None = None, session_id: str = "", emoji: str = "") -> dict:
    if reaction not in REACTIONS:
        raise ValueError("reaction 只能是 like / dislike / emoji")
    if reaction == "emoji" and not emoji.strip():
        raise ValueError("表情反馈需要提供 emoji")
    if qa_id is not None:
        found = conn.execute("SELECT id FROM qa_log WHERE id=?", (qa_id,)).fetchone()
        if not found:
            raise LookupError("问答记录不存在")
        if reaction in {"like", "dislike"}:
            conn.execute("UPDATE qa_log SET satisfied=? WHERE id=?",
                         (1 if reaction == "like" else 0, qa_id))
    cur = conn.execute(
        """INSERT INTO emotion_log
           (area_id, qa_id, session_id, kind, emotion, expression, reaction, emoji)
           VALUES (?, ?, ?, 'reaction', ?, ?, ?, ?)""",
        (area_id, qa_id, session_id,
         "happy" if reaction == "like" else ("unhappy" if reaction == "dislike" else "neutral"),
         "happy" if reaction == "like" else ("sorry" if reaction == "dislike" else "neutral"),
         reaction, emoji.strip()[:8]))
    return {"id": int(cur.lastrowid), "reaction": reaction, "qa_id": qa_id,
            "emoji": emoji.strip()[:8] if emoji else ""}


def emotion_summary(conn: sqlite3.Connection, *, area_id: str | None,
                    start: str, end: str) -> dict:
    clause, params = "", []
    if area_id:
        clause, params = " AND area_id=?", [area_id]
    found = conn.execute(
        f"""SELECT emotion, COUNT(*) AS count FROM emotion_log
            WHERE kind='emotion' AND date(created_at) BETWEEN date(?) AND date(?){clause}
            GROUP BY emotion ORDER BY count DESC""",
        [start, end] + params).fetchall()
    distribution = [dict(row) for row in found]
    total = sum(item["count"] for item in distribution)
    return {
        "total": total,
        "distribution": distribution,
        "negative_share": round(
            sum(item["count"] for item in distribution
                if item["emotion"] in NEGATIVE) / total, 3) if total else 0.0,
    }
