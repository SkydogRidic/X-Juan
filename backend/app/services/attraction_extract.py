# -*- coding: utf-8 -*-
"""从资料里用大模型拆出“景点”，填进 attraction / performance 表。

游客端的“景点导览”读 attraction 表，而这张表原本只有 seed 时从
《景点结构化数据集》（含“景点ID”表头的表格）生成过行——管理端新建的景区
无论传多少资料都不会有景点。一般资料拿不到那种表格，所以这里让模型读
该景区已审核的知识块，输出景点清单后落库。

写库规则（对 seed / 人工维护过的内容安全）：
  * 按景点名去重：同名视为同一个景点；
  * 已存在的只补空字段，绝不覆盖已有内容；
  * 新景点才插 performance（parse_performances 与 seed 共用一套正则）。

模块不负责事务：generate() 不碰库，collect()/save() 各自用调用方给的连接，
run() 按“读 → 调模型 → 写”三段各开一个连接，模型调用不占着写事务。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re

from app.db import rows, session
from app.services import llm
from app.services.importers import parse_performances

logger = logging.getLogger(__name__)

# 一次最多让模型拆多少个景点、最多带多少字的知识块（deepseek-chat 上下文余量内）
MAX_ITEMS = 25
MAX_CONTEXT_CHARS = 28000

# 输出 JSON 的体量比问答大得多，单独放宽；温度与超时沿用问答配置
_EXTRACT_SETTINGS_OVERRIDES = {"max_tokens": 6000}

FIELDS = ("location", "params", "core_function", "culture",
          "detail", "highlights", "performance_info", "remark")
# 每个字段的落库上限：资料里本来不会有一屏长的“文化内涵”，太长多半是模型跑偏
FIELD_LIMITS = {"detail": 1500, **{name: 500 for name in FIELDS if name != "detail"},
                "name": 80}

EXTRACT_SYSTEM_PROMPT = (
    "你是景区资料整理员，负责从资料里整理“景点导览”卡片。只依据给定的资料片段，"
    "不得编造资料之外的内容；资料里没有的信息一律留空字符串。\n"
    "从中识别“景点 / 景观 / 建筑 / 体验项目”级别的条目（如一座佛、一条街、一场演出），"
    "不要把整个景区本身作为条目，不要把门票、交通这类通用信息单独成条。\n"
    f"最多输出 {MAX_ITEMS} 个景点。每个景点是一个 JSON 对象，字段固定为：\n"
    'name（景点名，必填，短语）、location（位置）、params（建筑/景观参数）、'
    "core_function（核心功能）、culture（文化内涵）、detail（详细介绍，不超过 200 字）、"
    "highlights（游玩亮点）、performance_info（演艺/开放信息，照抄含时间的原句）、"
    "remark（备注）。\n"
    "只输出 JSON 数组，不要输出任何解释、不要用 Markdown 代码块。"
    "资料里识别不出任何景点时输出 []。"
)


def collect(conn, area_id: str) -> tuple[dict | None, list[dict]]:
    """取景区信息和它“生效版本里已审核”的知识块，与检索认的范围一致。"""
    area = conn.execute(
        "SELECT id, name FROM scenic_area WHERE id=?", (area_id,)).fetchone()
    if not area:
        return None, []
    chunks = rows(conn, """
        SELECT c.title, c.content
        FROM knowledge_chunk c JOIN knowledge_doc d ON d.id = c.doc_id
        WHERE c.area_id = ? AND c.status='approved'
          AND c.chunking_version = d.chunking_version
        ORDER BY d.uploaded_at, c.id
    """, (area_id,))
    return dict(area), chunks


def _context(chunks: list[dict]) -> tuple[str, int, bool]:
    """知识块拼成 “[n]（标题）正文”；超过预算就截断，返回（文本, 实际块数, 是否截断）。"""
    parts: list[str] = []
    used = 0
    total = 0
    for chunk in chunks:
        block = f"[{used + 1}]（{chunk.get('title') or ''}）{chunk.get('content') or ''}"
        if total + len(block) > MAX_CONTEXT_CHARS and used:
            break
        parts.append(block)
        used += 1
        total += len(block)
    return "\n\n".join(parts), used, used < len(chunks)


def build_messages(area_name: str, chunks: list[dict]) -> tuple[list[dict], int, bool]:
    context, used, truncated = _context(chunks)
    user = (f"景区名称：{area_name}\n\n资料片段：\n{context}\n\n"
            "请整理出这个景区的景点，输出 JSON 数组。")
    return [{"role": "system", "content": EXTRACT_SYSTEM_PROMPT},
            {"role": "user", "content": user}], used, truncated


def _json_array(text: str) -> list:
    """从模型输出里抠出 JSON 数组；容忍代码围栏和前后多余的话。"""
    if not text:
        return []
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _clean(value) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalize(item) -> dict | None:
    """模型的一条输出 → 落库字段；name 缺失或整个条目没有实际内容时丢弃。"""
    if not isinstance(item, dict):
        return None
    record = {}
    for field in ("name", *FIELDS):
        limit = FIELD_LIMITS[field]
        record[field] = _clean(item.get(field))[:limit]
    if not record["name"]:
        return None
    if not any(record[field] for field in FIELDS):
        return None
    return record


def generate(area_name: str, chunks: list[dict]) -> tuple[list[dict], dict]:
    """调模型拆景点。返回（规范化后的景点列表, 元信息）；模型异常向上抛。"""
    if not llm.is_configured():
        return [], {"ok": False, "reason": "未配置大模型"}
    settings = {**llm._settings(), **_EXTRACT_SETTINGS_OVERRIDES}
    messages, used, truncated = build_messages(area_name, chunks)
    answer = llm._chat(settings, messages)
    records = []
    seen: set[str] = set()
    for item in _json_array(answer):
        record = _normalize(item)
        if record and record["name"] not in seen:
            seen.add(record["name"])
            records.append(record)
    return records, {"ok": True, "model": settings["model"],
                     "used_chunks": used, "truncated": truncated}


def save(conn, area_id: str, records: list[dict]) -> dict:
    """落库：同名只补空字段，新景点插入并带出演出场次。返回计数。"""
    existing = {row["name"].strip(): row
                for row in rows(conn, "SELECT * FROM attraction WHERE area_id=?", (area_id,))}
    next_order = int(conn.execute(
        "SELECT COALESCE(MAX(sort_order), -1) FROM attraction WHERE area_id=?",
        (area_id,)).fetchone()[0]) + 1
    created = updated = performances = 0
    for record in records:
        hit = existing.get(record["name"])
        if hit:
            fills = {field: record[field] for field in FIELDS
                     if record.get(field) and not (hit[field] or "").strip()}
            if fills:
                assignments = ", ".join(f"{field}=?" for field in fills)
                conn.execute(
                    f"UPDATE attraction SET {assignments} WHERE id=?",
                    (*fills.values(), hit["id"]))
                updated += 1
            continue
        att_id = "att-" + hashlib.md5(
            f"{area_id}|{record['name']}".encode("utf-8")).hexdigest()[:10]
        conn.execute(
            """INSERT INTO attraction
               (id, area_id, name, location, params, core_function, culture,
                detail, highlights, performance_info, remark, sort_order)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (att_id, area_id, record["name"],
             *(record.get(field, "") for field in FIELDS), next_order))
        next_order += 1
        created += 1
        rows_perf = parse_performances(record["performance_info"])
        for perf in rows_perf:
            conn.execute(
                """INSERT INTO performance (attraction_id, show_time, duration_min, note)
                   VALUES (?, ?, ?, ?)""",
                (att_id, perf["show_time"], perf["duration_min"], perf["note"]))
        performances += len(rows_perf)
    return {"created": created, "updated": updated, "performances": performances}


def run(area_id: str) -> dict:
    """对外入口：读块 → 调模型 → 落库。任何一步失败都返回 ok=False 的原因，不抛异常。"""
    with session() as conn:
        area, chunks = collect(conn, area_id)
    if not area:
        return {"ok": False, "reason": "景区不存在"}
    if not chunks:
        return {"ok": False, "reason": "还没有审核通过的知识块"}
    try:
        records, meta = generate(area["name"], chunks)
    except Exception as exc:  # 网络 / 密钥 / 模型不可用：不阻断调用方
        logger.warning("景点拆分的大模型调用失败：%s", exc)
        return {"ok": False, "reason": f"大模型调用失败：{exc}"}
    if not meta.get("ok"):
        return {**meta, "reason": meta.get("reason", "未配置大模型")}
    if not records:
        return {"ok": False, "reason": "模型没有从资料里识别出景点",
                "model": meta.get("model"), "used_chunks": meta["used_chunks"]}
    with session() as conn:
        counts = save(conn, area_id, records)
    logger.info("景点拆分完成 %s：新增 %d，补全 %d（资料块 %d/%d）",
                area_id, counts["created"], counts["updated"],
                meta["used_chunks"], len(chunks))
    return {"ok": True, "found": len(records), **counts, **meta}
