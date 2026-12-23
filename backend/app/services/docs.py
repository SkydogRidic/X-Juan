# -*- coding: utf-8 -*-
"""知识文档与知识块的落库操作，导入器与管理端共用。

两条规定：
  * 向量编码什么文本，只由 compose_embed_text() 决定，并把实际编码的文本记在
    knowledge_chunk.embed_text 里——向量是否过期，拿它比一下就知道；
  * 一个文档同一时刻只有一个生效版本（knowledge_doc.chunking_version），
    status 只表示审核状态。检索只认“生效版本里已审核通过”的块。
"""
from __future__ import annotations

import sqlite3
from typing import Iterable

from app.config import get_config
from app.services.embedding import get_embedder, to_blob

_EMBED_BATCH = 256


# ---------------- 向量编码的文本 ----------------

def compose_embed_text(title: str, content: str) -> str:
    """向量实际编码的文本：默认“标题 + 换行 + 正文”。

    标题里有“景点名 + 字段名”，是消解指代最便宜的上下文；
    chunking.embed_title 设为 false 时退回只编码正文。
    """
    include_title = bool(getattr(get_config().chunking, "embed_title", True))
    title = (title or "").strip()
    if include_title and title:
        return f"{title}\n{content or ''}"
    return content or ""


def embed_text_for(chunk) -> str:
    """这个块应当编码进向量的文本。"""
    return compose_embed_text(getattr(chunk, "title", ""), getattr(chunk, "content", ""))


# ---------------- 文档 ----------------

def create_doc(conn: sqlite3.Connection, area_id: str, name: str, doc_type: str,
               source_file: str = "", file_size: int = 0,
               status: str = "approved", note: str = "", version: str = "") -> int:
    cur = conn.execute(
        """INSERT INTO knowledge_doc
           (area_id, name, doc_type, source_file, file_size, status, note, chunking_version)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (area_id, name, doc_type, source_file, file_size, status, note, version))
    return int(cur.lastrowid)


def doc_version(conn: sqlite3.Connection, doc_id: int) -> str:
    """文档当前生效的切块版本；文档不存在时返回空串。"""
    found = conn.execute(
        "SELECT chunking_version FROM knowledge_doc WHERE id=?", (doc_id,)).fetchone()
    return found[0] if found else ""


# ---------------- 知识块 ----------------

def _known_attractions(conn: sqlite3.Connection, ids: set[str]) -> set[str]:
    """ids 里确实是已有景点的那些。"""
    known: set[str] = set()
    order = sorted(ids)
    for start in range(0, len(order), 500):
        batch = order[start:start + 500]
        placeholders = ",".join("?" * len(batch))
        known.update(row[0] for row in conn.execute(
            f"SELECT id FROM attraction WHERE id IN ({placeholders})", batch))
    return known


def scope_chunks(conn: sqlite3.Connection, area_id: str,
                 chunks: Iterable,
                 document_ids: Iterable[str] | None = None) -> tuple[list, int]:
    """只保留属于该景区的块，返回 (保留的块, 被忽略的个数)。

    一份文件里可能同时有多张表、分属不同景区（示范资料包的景点数据集就是灵山与
    拈花湾各一张表）。块带着 attraction_id 时景点归属是明确的：别的景区的块不能
    挂到这个景区的文档下。

    反过来，如果这份文件里出现了别的景区的数据，说明它是一份多景区文件；此时
    没有 attraction_id 的块（S0 的纯文本块、没识别出 ID 列的行块）也无法确定归属，
    一律丢弃——宁可少切，也不把乙景区的内容挂到甲景区文档下被游客搜到。

    document_ids：整份文档表格里出现过的实体编号（chunking.table_entity_ids）。
    S0 的块一个 ID 都不带，只看块判断不了多景区文件，必须由调用方把文档级的 ID 传进来。
    """
    foreign = {
        row[0] for row in conn.execute(
            "SELECT id FROM attraction WHERE area_id != ?", (area_id,))
    }
    chunks = list(chunks)
    if document_ids is not None:
        multi_area = bool(set(document_ids) & foreign)
    else:
        multi_area = any(getattr(chunk, "attraction_id", None) in foreign for chunk in chunks)
    kept = []
    for chunk in chunks:
        rid = getattr(chunk, "attraction_id", None)
        if rid:
            if rid not in foreign:
                kept.append(chunk)
        elif not multi_area:
            kept.append(chunk)
    return kept, len(chunks) - len(kept)


def _effective_version(chunks: list, version: str) -> str:
    if version:
        return version
    for chunk in chunks:
        own = (getattr(chunk, "version", "") or "").strip()
        if own:
            return own
    return ""


def add_chunks(conn: sqlite3.Connection, doc_id: int, area_id: str,
               chunks: Iterable, start_seq: int = 0, status: str = "pending",
               version: str = "", activate: bool | None = None) -> int:
    """把切块结果落库并批量向量化，返回写入的块数。

    chunk 只需带 title / content / parent_text / attraction_id；有 strategy / version
    就一并记下（getattr 读取，旧切块器的 Chunk 没有这两个属性也能用）。
    version 留空时用块自带的版本。attraction_id 先确认是已有景点，不是就存 NULL——
    表上开着外键，任意表格“编号”列的值直接写进去会违反约束。

    activate 决定要不要把文档的生效版本切到本次版本：
      True   强制切换；
      None   文档还没有生效版本时才切（首次切块）；
      False  不动（重切出的新版本先待审，不影响线上）。
    """
    chunks = list(chunks)
    if not chunks:
        return 0
    version = _effective_version(chunks, version)

    wanted = {str(rid) for rid in (getattr(c, "attraction_id", None) for c in chunks) if rid}
    known = _known_attractions(conn, wanted)

    embedder = get_embedder()
    embed_texts = [embed_text_for(c) for c in chunks]
    vectors = embedder.encode_many(embed_texts)
    rows = []
    for offset, (chunk, text, vector) in enumerate(zip(chunks, embed_texts, vectors)):
        rid = getattr(chunk, "attraction_id", None)
        rid = str(rid) if rid and str(rid) in known else None
        rows.append((
            doc_id, area_id, rid, start_seq + offset,
            chunk.title or "", chunk.content, getattr(chunk, "parent_text", "") or "",
            to_blob(vector), embedder.name, len(chunk.content), status,
            getattr(chunk, "strategy", "") or "", version, text,
        ))
    conn.executemany(
        """INSERT INTO knowledge_chunk
           (doc_id, area_id, attraction_id, seq, title, content, parent_text,
            vector, embed_model, char_count, status,
            strategy, chunking_version, embed_text)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )

    if activate or (activate is None and not doc_version(conn, doc_id)):
        conn.execute(
            "UPDATE knowledge_doc SET chunking_version=? WHERE id=?", (version, doc_id))
    refresh_doc_status(conn, doc_id)
    return len(rows)


def refresh_doc_status(conn: sqlite3.Connection, doc_id: int) -> str:
    """按生效版本的知识块状态汇总文档状态：有待审 -> pending；有通过 -> approved；否则 offline。

    只统计生效版本的块，chunk_count 同——与检索认的范围一致。
    """
    version = doc_version(conn, doc_id)
    counts = {
        row["status"]: row["n"]
        for row in conn.execute(
            "SELECT status, COUNT(*) AS n FROM knowledge_chunk "
            "WHERE doc_id=? AND chunking_version=? GROUP BY status",
            (doc_id, version),
        ).fetchall()
    }
    total = sum(counts.values())
    if total == 0:
        current = conn.execute(
            "SELECT status FROM knowledge_doc WHERE id=?", (doc_id,)).fetchone()
        return current["status"] if current else "offline"
    if counts.get("pending"):
        status = "pending"
    elif counts.get("approved"):
        status = "approved"
    else:
        status = "offline"
    conn.execute(
        "UPDATE knowledge_doc SET status=?, chunk_count=? WHERE id=?",
        (status, total, doc_id),
    )
    return status


def doc_versions(conn: sqlite3.Connection, doc_id: int) -> list[dict]:
    """文档的各个切块版本及各状态的块数。生效版本排最前，其余按产生时间倒序。"""
    active = doc_version(conn, doc_id)
    groups: dict[str, dict] = {}
    grouped = conn.execute("""
        SELECT chunking_version AS version, status, strategy, COUNT(*) AS n,
               MIN(id) AS first_id, MIN(created_at) AS created_at
        FROM knowledge_chunk WHERE doc_id=?
        GROUP BY chunking_version, status, strategy""", (doc_id,)).fetchall()
    for row in grouped:
        item = groups.setdefault(row["version"], {
            "version": row["version"],
            "active": row["version"] == active,
            "chunks": 0, "approved": 0, "pending": 0, "offline": 0,
            "strategies": {}, "first_id": row["first_id"],
            "created_at": row["created_at"],
        })
        item["chunks"] += row["n"]
        if row["status"] in ("approved", "pending", "offline"):
            item[row["status"]] += row["n"]
        if row["strategy"]:
            item["strategies"][row["strategy"]] = item["strategies"].get(row["strategy"], 0) + row["n"]
    return sorted(groups.values(), key=lambda item: (not item["active"], -item["first_id"]))


def activate_version(conn: sqlite3.Connection, doc_id: int, version: str) -> dict:
    """把文档的生效版本切到 version：重切出的新版本上线，或回滚到旧版本。

    只改 knowledge_doc.chunking_version，各版本块的审核状态原样保留，
    所以回滚之后原来审核通过的块立刻恢复可检索。
    文档不存在抛 LookupError；该文档没有这个版本的块抛 ValueError。
    """
    if not conn.execute("SELECT 1 FROM knowledge_doc WHERE id=?", (doc_id,)).fetchone():
        raise LookupError("文档不存在")
    found = conn.execute(
        "SELECT 1 FROM knowledge_chunk WHERE doc_id=? AND chunking_version=? LIMIT 1",
        (doc_id, version)).fetchone()
    if not found:
        raise ValueError("该文档没有这个版本的知识块")
    conn.execute(
        "UPDATE knowledge_doc SET chunking_version=? WHERE id=?", (version, doc_id))
    status = refresh_doc_status(conn, doc_id)
    return {"doc_id": doc_id, "version": version, "status": status,
            "versions": doc_versions(conn, doc_id)}


# ---------------- 重新向量化 ----------------

def stale_chunk_ids(conn: sqlite3.Connection) -> list[int]:
    """向量已过期的块：embed_text 没记录，或与现在应当编码的文本不一致。

    只看 vector 非空、且 embed_model 与当前 embedder 相同的块。换过提供方的旧向量
    不在这里动：维度不同，检索时本来就会被跳过，需要整体重新向量化，不能只补一部分。
    """
    embedder = get_embedder()
    stale = []
    for row in conn.execute("""
            SELECT id, title, content, embed_text
            FROM knowledge_chunk WHERE vector IS NOT NULL AND embed_model=?""",
            (embedder.name,)):
        if row["embed_text"] != compose_embed_text(row["title"], row["content"]):
            stale.append(int(row["id"]))
    return stale


def reembed_chunks(conn: sqlite3.Connection, ids: list[int] | None = None) -> int:
    """按 compose_embed_text() 重新向量化，返回更新的块数。

    ids=None：只处理过期块（见 stale_chunk_ids），迁移和启动时用；
    指定 ids：无条件重算这些块（管理端改了标题或正文之后）。
    """
    ids = stale_chunk_ids(conn) if ids is None else [int(i) for i in ids]
    if not ids:
        return 0
    embedder = get_embedder()
    updated = 0
    for start in range(0, len(ids), _EMBED_BATCH):
        batch = ids[start:start + _EMBED_BATCH]
        placeholders = ",".join("?" * len(batch))
        found = conn.execute(
            f"SELECT id, title, content FROM knowledge_chunk WHERE id IN ({placeholders})",
            batch).fetchall()
        texts = [compose_embed_text(r["title"], r["content"]) for r in found]
        vectors = embedder.encode_many(texts)
        conn.executemany(
            """UPDATE knowledge_chunk
               SET vector=?, embed_text=?, embed_model=? WHERE id=?""",
            [(to_blob(vector), text, embedder.name, r["id"])
             for r, text, vector in zip(found, texts, vectors)],
        )
        updated += len(found)
    return updated


def doc_payload(row: sqlite3.Row | dict) -> dict:
    data = dict(row)
    return data
