# -*- coding: utf-8 -*-
"""文本技能包加载（SKILL.md）。

技能只是说明文档，不执行代码。后台扫描 backend/skills/<name>/SKILL.md，以及
config.skills.external 指向的只读技能目录（可选，本项目不再配置）；管理员可启停，
启用后由 chat / llm 注入系统提示。知识库检索仍然是独立的工具。

默认启停优先读 DB 的 skill_setting；没有记录时看 config.skills.default_enabled。
带 kind: persona 的技能是讲解员的基础人设（多轮对话用 SKILL.md 正文，
单轮 /ask 用同目录 ask.md）；其余启用的技能只是人设风格补充。config.yaml
默认启用 guide-persona；技能若带 active.md，还会加载它指向的
profile / quotes / corrections / memory。
"""
from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path

import yaml

from app.config import BASE_DIR, get_config

logger = logging.getLogger(__name__)

PERSONA_KIND = "persona"
# 只有 persona 技能缺失或被停用时才用的极简兜底，不是给人改的人设。
PERSONA_FALLBACK = {
    "chat": "你是{area}的 AI 导游，只依据景区资料回答，资料里没有的不要编造。",
    "ask": "你是景区的 AI 导游，只依据给定的资料片段回答，资料里没有的不要编造。",
}


def _root() -> Path:
    section = getattr(get_config(), "skills", None)
    return Path(getattr(section, "dir", "") or (BASE_DIR / "skills"))


def _default_enabled() -> set[str]:
    section = getattr(get_config(), "skills", None)
    raw = getattr(section, "default_enabled", None) or []
    if isinstance(raw, str):
        raw = raw.split(",")
    return {str(item).strip() for item in raw if str(item).strip()}


def _external_dirs() -> list[Path]:
    """可选的只读技能目录：config.skills.external（支持 ~ 与相对 backend/ 的路径）。"""
    section = getattr(get_config(), "skills", None)
    raw = getattr(section, "external", None) or []
    if isinstance(raw, str):
        raw = [raw]
    found: list[Path] = []
    for item in raw:
        try:
            path = Path(str(item)).expanduser()
            if not path.is_absolute():
                path = (BASE_DIR / path).resolve()
            if path.is_dir() and path not in found:
                found.append(path)
        except OSError:
            continue
    return found


def _bundle_external_context(folder: Path, body: str) -> str:
    """把 skill 的 active.md 指向的人物资料一并放进提示词。

    问答不暴露文件读取工具，所以这里直接加载 profile/quotes 等文件一并放进提示词。
    本地技能和外部只读技能都走这一步。
    """
    active_path = folder / "active.md"
    if not active_path.is_file():
        return body
    try:
        active = active_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return body
    match = re.search(r"代号[：:]\s*([A-Za-z0-9_-]+)", active)
    if not match:
        return body
    person = folder / "persons" / match.group(1)
    labels = (
        ("profile.md", "原版人物档案 profile.md"),
        ("quotes.md", "原版人物原话 quotes.md"),
        ("corrections.md", "原版人物纠正 corrections.md"),
        ("memory.md", "原版人物记忆 memory.md"),
    )
    parts = [body]
    for filename, label in labels:
        path = person / filename
        if not path.is_file():
            continue
        try:
            parts.append(f"\n\n【{label}】\n{path.read_text(encoding='utf-8').strip()}")
        except (OSError, UnicodeError) as exc:
            logger.warning("读取外部技能资料失败 %s: %s", path, exc)
    return "".join(parts)


def _parse(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    meta, body = {}, text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            try:
                loaded = yaml.safe_load(parts[1])
                meta = loaded if isinstance(loaded, dict) else {}
            except yaml.YAMLError:
                meta = {}
            body = parts[2].strip()
    return {"meta": meta, "body": body}


def _load_disk() -> list[dict]:
    candidates: list[tuple[Path, bool]] = []
    root = _root()
    if root.is_dir():
        candidates.extend((folder, False) for folder in root.iterdir())
    for external in _external_dirs():
        if (external / "SKILL.md").is_file():
            # external 可以直接指向某个技能目录
            candidates.append((external, True))
        elif external.is_dir():
            candidates.extend((folder, True) for folder in external.iterdir())
    result = []
    seen: set[str] = set()
    for folder, external in sorted(candidates, key=lambda item: item[0].name.lower()):
        if not folder.is_dir() or folder.name in seen:
            continue
        path = folder / "SKILL.md"
        if not path.is_file():
            continue
        try:
            parsed = _parse(path)
        except (OSError, UnicodeError) as exc:
            logger.warning("读取技能失败 %s: %s", path, exc)
            continue
        seen.add(folder.name)
        meta = parsed["meta"]
        content = parsed["body"]
        # 本地技能若带 active.md，也要带上它指向的档案。
        content = _bundle_external_context(folder, content)
        result.append({
            "name": folder.name,
            "title": str(meta.get("title") or meta.get("name") or folder.name),
            "description": str(meta.get("description") or ""),
            "kind": str(meta.get("kind") or "skill"),
            "content": content,
            "path": str(path),
        })
    return result


def _setting(conn: sqlite3.Connection, name: str) -> int | None:
    try:
        row = conn.execute(
            "SELECT enabled FROM skill_setting WHERE name=?", (name,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return None if row is None else int(row["enabled"])


def list_skills(conn: sqlite3.Connection, *, include_content: bool = False) -> list[dict]:
    defaults = _default_enabled()
    items = []
    for item in _load_disk():
        setting = _setting(conn, item["name"])
        enabled = (item["name"] in defaults) if setting is None else bool(setting)
        data = {
            "name": item["name"], "title": item["title"], "description": item["description"],
            "kind": item["kind"], "enabled": enabled, "char_count": len(item["content"]),
        }
        if include_content:
            data["content"] = item["content"]
        items.append(data)
    return items


def get_skill(conn: sqlite3.Connection, name: str) -> dict:
    if not name or not all(ch.isalnum() or ch in "-_" for ch in name):
        raise LookupError("技能不存在")
    for item in _load_disk():
        if item["name"] == name:
            setting = _setting(conn, name)
            return {**item, "enabled": (name in _default_enabled()) if setting is None else bool(setting)}
    raise LookupError("技能不存在")


def set_enabled(conn: sqlite3.Connection, name: str, enabled: bool) -> dict:
    get_skill(conn, name)       # 先确认磁盘上确实有这个技能
    conn.execute(
        """INSERT INTO skill_setting(name, enabled, updated_at)
           VALUES (?, ?, datetime('now','localtime'))
           ON CONFLICT(name) DO UPDATE SET
               enabled=excluded.enabled, updated_at=excluded.updated_at""",
        (name, 1 if enabled else 0))
    return {**get_skill(conn, name), "enabled": bool(enabled)}


def enabled_items(conn: sqlite3.Connection) -> list[dict]:
    defaults = _default_enabled()
    items = []
    for item in _load_disk():
        setting = _setting(conn, item["name"])
        enabled = (item["name"] in defaults) if setting is None else bool(setting)
        if enabled:
            items.append(item)
    return items


def persona_text(mode: str = "chat", conn: sqlite3.Connection | None = None) -> str:
    """已启用的 kind: persona 技能正文，作为讲解员的基础系统提示词。

    mode="chat" 用 SKILL.md 正文（多轮对话）；mode="ask" 用同目录的 ask.md
    单轮 /ask 提示词（没有 ask.md 时退回 SKILL.md 正文）。没有启用任何
    persona 技能、或数据库未初始化时返回极简兜底提示词。
    """
    if conn is None:
        from app.db import session
        try:
            with session() as db:
                return persona_text(mode, db)
        except Exception as exc:  # noqa: BLE001 人设读取失败不能挡住问答
            logger.warning("讲解员人设读取失败：%s", exc)
            return PERSONA_FALLBACK.get(mode, "")
    parts: list[str] = []
    for item in enabled_items(conn):
        if item.get("kind") != PERSONA_KIND:
            continue
        content = item["content"]
        if mode == "ask":
            ask_path = Path(item["path"]).with_name("ask.md")
            if ask_path.is_file():
                try:
                    content = ask_path.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeError) as exc:
                    logger.warning("读取单轮人设失败 %s: %s", ask_path, exc)
        parts.append(content.strip())
    text = "\n\n".join(parts).strip()
    if not text:
        logger.warning("没有启用 kind: persona 的讲解员人设技能，使用极简兜底提示词")
        return PERSONA_FALLBACK.get(mode, "")
    return text


def prompt_text(conn: sqlite3.Connection | None = None, max_chars: int = 50000) -> str:
    """启用技能正文拼起来，直接追加到系统提示。数据库未初始化时静默返回空串。

    kind: persona 的基础人设不在这里拼接（由 persona_text 读取），否则会被当成
    风格补充重复注入。
    """
    own = conn is None
    if own:
        from app.db import session
        try:
            with session() as db:
                return prompt_text(db, max_chars=max_chars)
        except Exception as exc:  # noqa: BLE001 技能加载失败不能阻断问答
            logger.warning("技能加载失败：%s", exc)
            return ""
    parts = []
    for item in enabled_items(conn):
        if item.get("kind") == PERSONA_KIND:
            continue
        parts.append(f"【当前启用的技能：{item['title']}】\n{item['content'].strip()}")
    text = "\n\n".join(parts).strip()
    return text[:max_chars]
