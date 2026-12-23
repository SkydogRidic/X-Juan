# -*- coding: utf-8 -*-
"""SQLite 连接与初始化。

每张表都定义在 schema.sql 里，方便直接作为课程交付的建表 SQL。
schema.sql 定稿之后新增的列不回写建表语句，由 migrate() 增量补齐：
老库启动时自动升级，新库建表后立即补齐，两条路径得到同一套结构。
"""
from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.config import get_config

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
logger = logging.getLogger(__name__)

# schema.sql 定稿后增补的列：(表, 列名, 列定义)。
ADDED_COLUMNS = (
    ("knowledge_chunk", "strategy",
     "TEXT NOT NULL DEFAULT ''"),       # 切块策略：s0_fixed / s1_structure / s2_table
    ("knowledge_chunk", "chunking_version",
     "TEXT NOT NULL DEFAULT ''"),       # 切块版本，如 v1/500/pair
    ("knowledge_chunk", "embed_text",
     "TEXT"),                           # 算这个向量时实际编码的文本；NULL = 旧向量，文本未记录
    ("knowledge_doc", "chunking_version",
     "TEXT NOT NULL DEFAULT ''"),       # 文档当前生效的版本
    ("qa_log", "session_id",
     "TEXT NOT NULL DEFAULT ''"),       # 多轮对话的会话标识；单轮问答与检索日志是空串
)
ADDED_INDEXES = (
    ("idx_chunk_doc_version",
     "CREATE INDEX IF NOT EXISTS idx_chunk_doc_version "
     "ON knowledge_chunk(doc_id, chunking_version)"),
    ("idx_qa_session",
     "CREATE INDEX IF NOT EXISTS idx_qa_session ON qa_log(session_id, id)"),
)

# 迁移之前切的块：来源只能按文档类型推断，版本统一记作 legacy-v0。
LEGACY_VERSION = "legacy-v0"
_LEGACY_STRATEGY = {"structured": "s2_table", "long_doc": "s1_structure"}


def connect(path: str | None = None) -> sqlite3.Connection:
    db_path = path or get_config().app.db_path
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _backfill_chunks(conn: sqlite3.Connection) -> int:
    """给迁移前切的块补上来源：版本记 legacy-v0，策略按文档类型推断。"""
    rows = conn.execute("""
        SELECT c.id, c.strategy, d.doc_type
        FROM knowledge_chunk c JOIN knowledge_doc d ON d.id = c.doc_id
        WHERE c.chunking_version = ''""").fetchall()
    updates = [
        (LEGACY_VERSION, row["strategy"] or _LEGACY_STRATEGY.get(row["doc_type"], ""), row["id"])
        for row in rows
    ]
    if updates:
        conn.executemany(
            "UPDATE knowledge_chunk SET chunking_version=?, strategy=? WHERE id=?", updates)
    return len(updates)


def _backfill_doc_versions(conn: sqlite3.Connection, default: str) -> int:
    """文档没有生效版本时，沿用它块的版本，保证这批块能按“生效版本”检索到。

    default 只在刚把旧块统一标成 legacy-v0 的那一次传 legacy-v0；其它情况传空串，
    即只沿用块已有的版本、绝不替没有版本的块编一个版本（那会让文档与块对不上）。
    只填空版本、只处理有块的文档，重复执行是安全的。
    """
    return int(conn.execute("""
        UPDATE knowledge_doc
        SET chunking_version = COALESCE(
            (SELECT c.chunking_version FROM knowledge_chunk c
             WHERE c.doc_id = knowledge_doc.id AND c.chunking_version != ''
             ORDER BY c.id LIMIT 1), ?)
        WHERE chunking_version = ''
          AND EXISTS (SELECT 1 FROM knowledge_chunk WHERE doc_id = knowledge_doc.id)""",
        (default,)).rowcount or 0)


def migrate(conn: sqlite3.Connection) -> dict:
    """把老库升级到当前结构。幂等，可重复调用；不提交事务，由调用方决定。

    返回本次实际做了什么：
      added_columns / added_indexes     补了哪些列和索引
      backfilled_chunks / backfilled_docs   给迁移前的块和文档补了来源
                                         （只在补上版本列的那一次执行）
      reembedded_chunks                 按“标题 + 正文”重新算了多少个过期向量
    """
    # 延迟导入：docs 依赖向量层，迁移是 db 里唯一需要它的地方
    from app.services.docs import reembed_chunks

    report: dict = {"added_columns": [], "added_indexes": [],
                    "backfilled_chunks": 0, "backfilled_docs": 0, "reembedded_chunks": 0}
    for table, column, definition in ADDED_COLUMNS:
        if column in _columns(conn, table):
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        except sqlite3.OperationalError:
            # 多个进程同时启动时，另一个进程可能刚加过这一列
            if column in _columns(conn, table):
                continue
            raise
        report["added_columns"].append(f"{table}.{column}")
    for name, ddl in ADDED_INDEXES:
        found = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone()
        if not found:
            conn.execute(ddl)
            report["added_indexes"].append(name)
    # “存量回填”只针对迁移之前就在库里的块：只在补上版本列的那一次执行。
    # 之后若写入了不带版本的块，那是代码的问题，留空暴露出来，不冒充 legacy-v0。
    chunk_column_added = "knowledge_chunk.chunking_version" in report["added_columns"]
    doc_column_added = "knowledge_doc.chunking_version" in report["added_columns"]
    if chunk_column_added:
        report["backfilled_chunks"] = _backfill_chunks(conn)
    if chunk_column_added or doc_column_added:
        # 两列先后就位（早一版迁移只加了块版本列）时也要补文档版本，否则
        # “块的版本”与“文档的版本”永远对不上，整库检索为空且没有告警。
        report["backfilled_docs"] = _backfill_doc_versions(
            conn, LEGACY_VERSION if chunk_column_added else "")
    # embed_text 列补上之后才谈得上“过期”，所以放在最后
    report["reembedded_chunks"] = reembed_chunks(conn)
    if any(report.values()):
        logger.info("数据库结构升级：%s", report)
    return report


def init_db(path: str | None = None) -> str:
    """建表（幂等）、升级到当前结构，并补齐账号与场景的默认数据。"""
    db_path = path or get_config().app.db_path
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        migrate(conn)
        # 延迟导入，避免模块循环（accounts / persona 只依赖配置与传入的连接）
        from app.services.accounts import ensure_admin
        from app.services.persona import ensure_area_defaults
        ensure_admin(conn)
        ensure_area_defaults(conn)
        conn.commit()
    finally:
        conn.close()
    return db_path


@contextmanager
def session(path: str | None = None):
    """一次业务操作一个连接：正常提交，异常回滚。"""
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def rows(conn: sqlite3.Connection, sql: str, params=()) -> list[dict]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params=()) -> dict | None:
    found = conn.execute(sql, params).fetchone()
    return dict(found) if found else None
