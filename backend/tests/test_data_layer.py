# -*- coding: utf-8 -*-
"""数据层：结构迁移、块的来源与版本、向量编码的文本、父文本进答案。

都跑在 conftest 的临时库上；迁移测试另建一个“旧结构”的库，不碰 data/xiaojuan.db。
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.config import get_config
from app.db import SCHEMA_PATH, init_db, migrate, session
from app.main import app
from app.services import llm, skills
def _legacy(title, content, parent="", rid=None):
    """迁移前的切块结果：没有 strategy / version 属性，落库层要照常接受。"""
    return SimpleNamespace(title=title, content=content, parent_text=parent,
                           attraction_id=rid)
from app.services.docs import (
    activate_version, add_chunks, create_doc, doc_version, doc_versions,
    embed_text_for, refresh_doc_status, reembed_chunks, stale_chunk_ids,
)
from app.services.embedding import cosine, from_blob, get_embedder, to_blob
from app.services.retrieval import rank, search


# ---------------- 工具 ----------------

def _chunk(title, content, parent="", rid=None, strategy="", version=""):
    """带来源信息的块：切块核心包的 Chunk 就是这几个字段。"""
    return SimpleNamespace(title=title, content=content, parent_text=parent,
                           attraction_id=rid, strategy=strategy, version=version)


def _new_area(conn, name: str) -> str:
    area_id = "t_" + hashlib.md5(name.encode("utf-8")).hexdigest()[:8]
    conn.execute("INSERT INTO scenic_area (id, name) VALUES (?, ?)", (area_id, name))
    return area_id


def _fetch(conn, sql, params=()):
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def _doc(conn, doc_id):
    row = _fetch(conn, "SELECT status, chunk_count FROM knowledge_doc WHERE id=?", (doc_id,))
    return row[0] if row else None


def _ids(conn, doc_id, version=None):
    sql = "SELECT id FROM knowledge_chunk WHERE doc_id=?"
    params = [doc_id]
    if version is not None:
        sql += " AND chunking_version=?"
        params.append(version)
    return sorted(row["id"] for row in _fetch(conn, sql + " ORDER BY seq", params))


def _visible(conn, area_id, query="唐代"):
    """游客端此刻能检索到的块：生效版本里已审核通过的那些。"""
    hits = search(conn, area_id, query, top_k=50, min_score=0.0)
    return sorted(hit["chunk_id"] for hit in hits)


def _assert_vector_matches(row):
    """库里的向量确实是拿 embed_text 算出来的。"""
    vector = from_blob(row["vector"])
    expected = get_embedder().encode(row["embed_text"])
    assert cosine(vector, expected) == pytest.approx(1.0, abs=1e-5)


# ---------------- 迁移 ----------------

@pytest.fixture()
def legacy_db(tmp_path):
    """按 schema.sql 建出的“旧结构”库：没有增补列，块向量只编码了 content。"""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    yield conn
    conn.close()


def _seed_legacy(conn):
    embedder = get_embedder()
    conn.execute("INSERT INTO scenic_area (id, name) VALUES ('a1', '迁移测试景区')")
    for doc_id, (name, doc_type) in enumerate(
            [("结构化数据集", "structured"), ("游览指南", "long_doc"), ("明细表", "detail")], start=1):
        conn.execute(
            "INSERT INTO knowledge_doc (id, area_id, name, doc_type, status) VALUES (?, 'a1', ?, ?, 'approved')",
            (doc_id, name, doc_type))

    def insert(chunk_id, doc_id, title, content, model):
        vector = to_blob(embedder.encode(content)) if model else None   # 旧做法：只编码 content
        conn.execute(
            """INSERT INTO knowledge_chunk
               (id, doc_id, area_id, seq, title, content, vector, embed_model, char_count, status)
               VALUES (?, ?, 'a1', 0, ?, ?, ?, ?, ?, 'approved')""",
            (chunk_id, doc_id, title, content, vector, model, len(content)))

    insert(1, 1, "LS-011 灵山大佛 · 建筑/景观参数", "通高 88 米。", embedder.name)
    insert(2, 2, "景区概况与千年历史渊源", "始建于唐代。", embedder.name)
    insert(3, 2, "别的提供方切的", "旧向量。", "bge:other")       # embed_model 与当前不同
    insert(4, 2, "没有向量", "从未向量化。", "")                   # vector 为 NULL
    return {
        3: _fetch(conn, "SELECT vector, embed_model FROM knowledge_chunk WHERE id=3")[0],
        4: _fetch(conn, "SELECT vector, embed_model FROM knowledge_chunk WHERE id=4")[0],
    }


def test_migrate_upgrades_legacy_db_and_is_idempotent(legacy_db):
    conn = legacy_db
    before = _seed_legacy(conn)
    embedder = get_embedder()
    conn.execute("INSERT INTO qa_log (area_id, question, answer) VALUES ('a1', '迁移前的问题', '迁移前的回答')")
    old_qa = conn.execute("SELECT id FROM qa_log").fetchone()[0]

    report = migrate(conn)

    assert report["added_columns"] == [
        "knowledge_chunk.strategy", "knowledge_chunk.chunking_version",
        "knowledge_chunk.embed_text", "knowledge_doc.chunking_version",
        "qa_log.session_id"]
    assert report["added_indexes"] == ["idx_chunk_doc_version", "idx_qa_session"]
    assert report["backfilled_chunks"] == 4 and report["backfilled_docs"] == 2
    assert report["reembedded_chunks"] == 2          # 只有 1、2 两行是“当前模型 + 文本过期”
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_chunk)")}
    assert {"strategy", "chunking_version", "embed_text"} <= columns
    assert "chunking_version" in {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_doc)")}
    assert conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_chunk_doc_version'"
    ).fetchone()
    # 问答日志补上会话标识列：已有的记录是单轮问答，标识为空串，照常保留
    assert "session_id" in {row["name"] for row in conn.execute("PRAGMA table_info(qa_log)")}
    assert conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_qa_session'").fetchone()
    assert _fetch(conn, "SELECT question, answer, session_id FROM qa_log WHERE id=?", (old_qa,)) == [{
        "question": "迁移前的问题", "answer": "迁移前的回答", "session_id": ""}]

    # 来源：迁移前的块统一记 legacy-v0，策略按文档类型推断
    rows = {row["id"]: row for row in _fetch(conn, "SELECT * FROM knowledge_chunk")}
    assert rows[1]["chunking_version"] == "legacy-v0" and rows[1]["strategy"] == "s2_table"
    for chunk_id in (2, 3, 4):
        assert rows[chunk_id]["chunking_version"] == "legacy-v0"
        assert rows[chunk_id]["strategy"] == "s1_structure"
    docs = {row["id"]: row for row in _fetch(conn, "SELECT * FROM knowledge_doc")}
    assert docs[1]["chunking_version"] == "legacy-v0" and docs[2]["chunking_version"] == "legacy-v0"
    assert docs[3]["chunking_version"] == ""        # 没有块的文档不标版本

    # 向量：改用“标题 + 正文”重算，并把实际编码的文本记下来
    assert rows[1]["embed_text"] == "LS-011 灵山大佛 · 建筑/景观参数\n通高 88 米。"
    assert rows[2]["embed_text"] == "景区概况与千年历史渊源\n始建于唐代。"
    for chunk_id in (1, 2):
        assert rows[chunk_id]["embed_model"] == embedder.name
        _assert_vector_matches(rows[chunk_id])

    # embed_model 不同的旧向量、以及没有向量的块：一律不动
    after = {chunk_id: _fetch(conn, "SELECT vector, embed_model, embed_text FROM knowledge_chunk WHERE id=?",
                              (chunk_id,))[0] for chunk_id in (3, 4)}
    assert after[3]["vector"] == before[3]["vector"] and after[3]["embed_text"] is None
    assert after[4]["vector"] is None and after[4]["embed_text"] is None

    # 升级后的库照常检索；标题里的词现在进了向量，“大佛”能把参数块排到第一
    top = search(conn, "a1", "大佛有多高", top_k=5, min_score=0.0)[0]
    assert top["chunk_id"] == 1 and top["strategy"] == "s2_table"
    assert search(conn, "a1", "唐代", top_k=5, min_score=0.0)[0]["strategy"] == "s1_structure"

    # 再迁移一次：什么都不做
    conn.commit()
    assert migrate(conn) == {"added_columns": [], "added_indexes": [], "backfilled_chunks": 0,
                             "backfilled_docs": 0, "reembedded_chunks": 0}


def test_migrate_does_not_relabel_chunks_written_without_version():
    """回填只针对迁移之前就在库里的块：迁移之后写入的无版本块保持为空，不被冒充成 legacy-v0。"""
    with session() as conn:
        area_id = _new_area(conn, "迁移后写入景区")
        doc_id = create_doc(conn, area_id, "无版本", "long_doc", status="approved")
        add_chunks(conn, doc_id, area_id, [_chunk("标题", "没有版本号的内容。")], status="approved")
        report = migrate(conn)
    assert report == {"added_columns": [], "added_indexes": [], "backfilled_chunks": 0,
                      "backfilled_docs": 0, "reembedded_chunks": 0}
    with session() as conn:
        assert doc_version(conn, doc_id) == ""
        assert _fetch(conn, "SELECT DISTINCT chunking_version AS v FROM knowledge_chunk WHERE doc_id=?",
                      (doc_id,)) == [{"v": ""}]
        assert _visible(conn, area_id, "版本号") == _ids(conn, doc_id)   # 空版本 = 空版本，照常可检索


def test_init_db_on_current_schema_is_a_no_op():
    with session() as conn:
        report = migrate(conn)
    assert report == {"added_columns": [], "added_indexes": [], "backfilled_chunks": 0,
                      "backfilled_docs": 0, "reembedded_chunks": 0}
    assert init_db() == get_config().app.db_path


# ---------------- 落库：来源与向量文本 ----------------

def test_add_chunks_records_provenance_and_embed_text():
    with session() as conn:
        area_id = _new_area(conn, "来源标注景区")
        doc_id = create_doc(conn, area_id, "导览.txt", "long_doc", status="pending")
        chunks = [
            _chunk("大佛 · 高度", "通高八十八米。", parent="大佛通高八十八米，其中佛体七十九米。",
                   strategy="s2_table", version="v1/500/pair"),
            _chunk("历史沿革", "始建于唐代。", parent="始建于唐代，兴盛于宋。", version="v1/500/pair"),
        ]
        assert add_chunks(conn, doc_id, area_id, chunks) == 2

        rows = _fetch(conn, "SELECT * FROM knowledge_chunk WHERE doc_id=? ORDER BY seq", (doc_id,))
        assert [row["strategy"] for row in rows] == ["s2_table", ""]
        assert {row["chunking_version"] for row in rows} == {"v1/500/pair"}
        assert [row["seq"] for row in rows] == [0, 1]
        assert rows[0]["embed_text"] == "大佛 · 高度\n通高八十八米。"
        assert rows[0]["embed_model"] == get_embedder().name
        for row in rows:
            _assert_vector_matches(row)
            assert row["status"] == "pending"
        # 首次切块：文档自动以这个版本为生效版本
        assert doc_version(conn, doc_id) == "v1/500/pair"
        assert _doc(conn, doc_id) == {"status": "pending", "chunk_count": 2}


def test_add_chunks_accepts_legacy_chunks_and_unknown_attraction():
    with session() as conn:
        area_id = _new_area(conn, "旧切块器景区")
        conn.execute("INSERT INTO attraction (id, area_id, name) VALUES ('T-001', ?, '已知景点')",
                     (area_id,))
        doc_id = create_doc(conn, area_id, "旧路径.txt", "long_doc")
        chunks = [
            _legacy("已知景点 · 门票", "成人票 80 元。", "门票信息", "T-001"),
            _legacy("随便一张表 · 门票", "成人票 60 元。", "门票信息", "NOPE-9"),   # 不是已有景点
        ]
        # 表上开着外键：未知编号若直接写入会抛 IntegrityError，这里应当存成 NULL
        assert add_chunks(conn, doc_id, area_id, chunks, status="approved") == 2
        rows = _fetch(conn, "SELECT * FROM knowledge_chunk WHERE doc_id=? ORDER BY seq", (doc_id,))
        assert [row["attraction_id"] for row in rows] == ["T-001", None]
        assert [row["strategy"] for row in rows] == ["", ""]
        assert [row["chunking_version"] for row in rows] == ["", ""]     # 没有来源信息就留空
        assert rows[0]["embed_text"] == "已知景点 · 门票\n成人票 80 元。"
        assert doc_version(conn, doc_id) == ""
        assert _visible(conn, area_id, "门票") == _ids(conn, doc_id)     # 空版本 = 空版本，照常可检索

        # version 参数优先于块自带的版本
        add_chunks(conn, doc_id, area_id, [_chunk("a", "指定版本的内容。", version="v8")],
                   version="v8-指定", status="approved", activate=True)
        assert doc_version(conn, doc_id) == "v8-指定"
        assert _visible(conn, area_id, "内容") == _ids(conn, doc_id, "v8-指定")


def test_embed_text_for_follows_config(tmp_path):
    chunk = _chunk("  标题  ", "正文。")
    assert embed_text_for(chunk) == "标题\n正文。"
    assert embed_text_for(_chunk("", "正文。")) == "正文。"

    # 关掉开关后只编码正文（同一份配置换个开关值，库路径不变）
    other = tmp_path / "no_title.yaml"
    text = Path(os.environ["XJ_CONFIG"]).read_text(encoding="utf-8")
    assert "  embed_title: true" in text
    other.write_text(text.replace("  embed_title: true", "  embed_title: false"), encoding="utf-8")
    previous = os.environ["XJ_CONFIG"]
    os.environ["XJ_CONFIG"] = str(other)
    get_config.cache_clear()
    try:
        assert embed_text_for(chunk) == "正文。"
    finally:
        os.environ["XJ_CONFIG"] = previous
        get_config.cache_clear()
    assert embed_text_for(chunk) == "标题\n正文。"


# ---------------- 版本 ----------------

def test_versions_switch_and_rollback():
    with session() as conn:
        area_id = _new_area(conn, "版本景区")
        doc_id = create_doc(conn, area_id, "指南.txt", "long_doc", status="approved")
        add_chunks(conn, doc_id, area_id, [
            _chunk("历史沿革", "始建于唐代。", parent="始建于唐代，兴盛于宋。", strategy="s1_structure", version="v1"),
        ], status="approved")
        v1 = _ids(conn, doc_id, "v1")
        assert doc_version(conn, doc_id) == "v1" and _visible(conn, area_id) == v1

        # 重切：新版本先待审、不生效，线上仍是 v1
        add_chunks(conn, doc_id, area_id, [
            _chunk("正文", "始建于唐代，兴盛于宋。", strategy="s0_fixed", version="v2"),
        ], status="pending", activate=False)
        v2 = _ids(conn, doc_id, "v2")
        assert doc_version(conn, doc_id) == "v1" and _visible(conn, area_id) == v1
        assert _doc(conn, doc_id) == {"status": "approved", "chunk_count": 1}
        versions = doc_versions(conn, doc_id)
        assert [(v["version"], v["active"], v["chunks"], v["approved"], v["pending"], v["offline"])
                for v in versions] == [("v1", True, 1, 1, 0, 0), ("v2", False, 1, 0, 1, 0)]
        assert versions[0]["strategies"] == {"s1_structure": 1}
        assert versions[1]["strategies"] == {"s0_fixed": 1}

        # 新版本审核通过并启用：线上换成 v2
        conn.execute(
            "UPDATE knowledge_chunk SET status='approved' WHERE doc_id=? AND chunking_version='v2'",
            (doc_id,))
        result = activate_version(conn, doc_id, "v2")
        assert (result["version"], result["status"]) == ("v2", "approved")
        assert _visible(conn, area_id) == v2

        # 回滚：v1 的审核状态原样保留，立刻恢复可检索；v2 留在库里但不再生效
        activate_version(conn, doc_id, "v1")
        assert _visible(conn, area_id) == v1
        assert [v["version"] for v in doc_versions(conn, doc_id)] == ["v1", "v2"]
        assert conn.execute(
            "SELECT status FROM knowledge_chunk WHERE id=?", (v2[0],)).fetchone()[0] == "approved"

        with pytest.raises(ValueError):
            activate_version(conn, doc_id, "v9")          # 没有这个版本的块
        with pytest.raises(LookupError):
            activate_version(conn, 999999, "v1")          # 文档不存在


def test_add_chunks_activate_rules():
    with session() as conn:
        area_id = _new_area(conn, "生效规则景区")
        doc_id = create_doc(conn, area_id, "文档", "long_doc")
        add_chunks(conn, doc_id, area_id, [_chunk("a", "第一版内容。", version="v1")], status="approved")
        assert doc_version(conn, doc_id) == "v1"
        # 文档已有生效版本：再写一批不会抢走生效位
        add_chunks(conn, doc_id, area_id, [_chunk("b", "第二版内容。", version="v2")], status="approved")
        assert doc_version(conn, doc_id) == "v1"
        # activate=True 强制切到本次版本
        add_chunks(conn, doc_id, area_id, [_chunk("c", "第三版内容。", version="v3")],
                   status="approved", activate=True)
        assert doc_version(conn, doc_id) == "v3"

        doc2 = create_doc(conn, area_id, "文档二", "long_doc")
        # activate=False：文档还没有生效版本时也保持没有
        add_chunks(conn, doc2, area_id, [_chunk("d", "待审版本。", version="v7")],
                   status="pending", activate=False)
        assert doc_version(conn, doc2) == ""
        assert not set(_visible(conn, area_id, "待审版本")) & set(_ids(conn, doc2))   # 没有生效版本 = 不可检索


def test_refresh_doc_status_counts_active_version_only():
    with session() as conn:
        area_id = _new_area(conn, "状态汇总景区")
        doc_id = create_doc(conn, area_id, "文档", "long_doc", status="approved")
        add_chunks(conn, doc_id, area_id, [
            _chunk("a", "已通过的内容。", version="v1"),
            _chunk("b", "也通过的内容。", version="v1"),
        ], status="approved")
        assert _doc(conn, doc_id) == {"status": "approved", "chunk_count": 2}

        # 另一个版本里有 3 个待审块：文档状态与块数都不受影响
        add_chunks(conn, doc_id, area_id, [
            _chunk(str(i), f"待审内容{i}。", version="v2") for i in range(3)],
            status="pending", activate=False)
        assert _doc(conn, doc_id) == {"status": "approved", "chunk_count": 2}

        activate_version(conn, doc_id, "v2")
        assert _doc(conn, doc_id) == {"status": "pending", "chunk_count": 3}
        conn.execute(
            "UPDATE knowledge_chunk SET status='offline' WHERE doc_id=? AND chunking_version='v2'",
            (doc_id,))
        assert refresh_doc_status(conn, doc_id) == "offline"
        assert _doc(conn, doc_id) == {"status": "offline", "chunk_count": 3}


# ---------------- 重新向量化 ----------------

def test_reembed_chunks_stale_and_forced():
    with session() as conn:
        area_id = _new_area(conn, "重算向量景区")
        doc_id = create_doc(conn, area_id, "文档", "long_doc")
        add_chunks(conn, doc_id, area_id, [
            _chunk("大佛", "通高八十八米。", version="v1"),
            _chunk("梵宫", "廊道很壮观。", version="v1"),
        ], status="approved")
        first, second = _ids(conn, doc_id)

        assert not set(stale_chunk_ids(conn)) & {first, second}      # 刚写入的向量不过期

        # 绕过向量层直接改了正文 -> 向量过期
        conn.execute("UPDATE knowledge_chunk SET content='通高一百零一米。' WHERE id=?", (first,))
        assert set(stale_chunk_ids(conn)) & {first, second} == {first}
        assert reembed_chunks(conn, [first, second]) == 2            # 指定 ids：无条件重算
        row = _fetch(conn, "SELECT * FROM knowledge_chunk WHERE id=?", (first,))[0]
        assert row["embed_text"] == "大佛\n通高一百零一米。"
        _assert_vector_matches(row)
        assert not set(stale_chunk_ids(conn)) & {first, second}

        # 标题也在向量里：只改标题同样算过期
        conn.execute("UPDATE knowledge_chunk SET title='灵山大佛' WHERE id=?", (first,))
        assert set(stale_chunk_ids(conn)) & {first, second} == {first}
        assert reembed_chunks(conn) >= 1                             # ids=None：只处理过期块
        row = _fetch(conn, "SELECT * FROM knowledge_chunk WHERE id=?", (first,))[0]
        assert row["embed_text"] == "灵山大佛\n通高一百零一米。"
        assert not set(stale_chunk_ids(conn)) & {first, second}

        # embed_model 与当前 embedder 不同的块：既不算过期，也不会被重算
        conn.execute("UPDATE knowledge_chunk SET embed_model='bge:other', content='别的模型算的。' WHERE id=?",
                     (second,))
        before = _fetch(conn, "SELECT vector, embed_text FROM knowledge_chunk WHERE id=?", (second,))[0]
        assert not set(stale_chunk_ids(conn)) & {first, second}
        reembed_chunks(conn)
        assert _fetch(conn, "SELECT vector, embed_text FROM knowledge_chunk WHERE id=?", (second,))[0] == before


# ---------------- 检索与生成 ----------------

def test_rank_is_identical_for_db_blobs_and_in_memory_vectors():
    with session() as conn:
        area_id = _new_area(conn, "打分一致景区")
        doc_id = create_doc(conn, area_id, "资料", "long_doc", status="approved")
        add_chunks(conn, doc_id, area_id, [
            _chunk("九龙灌浴 · 演艺/开放信息", "演出时间为 10:00、11:30。", "场次说明。", strategy="s2_table", version="v1"),
            _chunk("灵山大佛 · 建筑/景观参数", "通高 88 米。", "参数说明。", strategy="s2_table", version="v1"),
            _chunk("游览路线", "从南门入园，经菩提大道到大佛。", strategy="s1_structure", version="v1"),
        ], status="approved")
        from_db = conn.execute("""
            SELECT c.id, c.doc_id, c.attraction_id, c.title, c.content, c.vector,
                   c.parent_text, c.strategy, c.chunking_version, d.name AS doc_name
            FROM knowledge_chunk c JOIN knowledge_doc d ON d.id = c.doc_id
            WHERE c.doc_id=?""", (doc_id,)).fetchall()
        in_memory = []
        for row in from_db:
            item = dict(row)
            item["vector"] = from_blob(item["vector"])
            in_memory.append(item)

        for query in ["九龙灌浴几点演出", "大佛有多高", "南门怎么走"]:
            db_hits = rank(query, from_db, top_k=10, min_score=0.0)
            assert db_hits == rank(query, in_memory, top_k=10, min_score=0.0)
            assert db_hits == search(conn, area_id, query, top_k=10, min_score=0.0)
        assert [hit["strategy"] for hit in search(conn, area_id, "九龙灌浴", top_k=5, min_score=0.0)][0] == "s2_table"


def test_build_messages_adds_parent_text_only_when_it_adds_context():
    hits = [
        {"title": "大佛 · 参数", "content": "通高 88 米。",
         "parent_text": "大佛：通高 88 米，佛体 79 米，莲花瓣 9 米。"},
        {"title": "历史", "content": "始建于唐代。", "parent_text": "始建于唐代。"},   # 父文本不比正文长
        {"title": "备注", "content": "没有父文本。"},
        {"title": "长文", "content": "正文。", "parent_text": "甲" * 1000},
    ]
    messages = llm.build_messages("大佛多高", hits)
    assert [message["role"] for message in messages] == ["system", "user"]
    assert messages[0]["content"] == skills.persona_text("ask")
    assert "只依据给定的资料片段回答" in messages[0]["content"]   # 人设来自 guide-persona/ask.md
    user = messages[1]["content"]
    assert user.startswith("资料片段：\n") and user.endswith("游客问题：大佛多高")
    assert ("[1]（大佛 · 参数）通高 88 米。\n（所属段落）"
            "大佛：通高 88 米，佛体 79 米，莲花瓣 9 米。") in user
    assert "[2]（历史）始建于唐代。\n\n[3]（备注）没有父文本。" in user
    assert "（所属段落）" + "甲" * llm.PARENT_LIMIT + "…" in user     # 过长的父文本截断
    assert user.count("（所属段落）") == 2

    # 未配置大模型时仍是抽取式答案，不受影响
    answer, model = llm.generate_answer("大佛多高", hits[:1])
    assert model == "extractive" and "通高 88 米。" in answer


def test_public_endpoints_hide_parent_text_and_inactive_versions():
    with TestClient(app) as client:
        with session() as conn:
            area_id = _new_area(conn, "公开接口版本景区")
            doc_id = create_doc(conn, area_id, "资料", "long_doc", status="approved")
            add_chunks(conn, doc_id, area_id, [
                _chunk("门票 · 价格", "成人票 80 元，儿童半价。",
                       "门票信息：成人票 80 元，儿童半价，学生凭证件享受优惠价格。", strategy="s2_table", version="v1"),
            ], status="approved")
            v1 = _ids(conn, doc_id, "v1")
            # 第二个版本虽然已审核通过，但没有生效
            add_chunks(conn, doc_id, area_id, [
                _chunk("门票 · 新版", "成人票 100 元。", "新版门票的说明文字。", strategy="s1_structure", version="v2"),
            ], status="approved", activate=False)
            v2 = _ids(conn, doc_id, "v2")

        def hit_ids(payload):
            return sorted(hit["chunk_id"] for hit in payload["hits"])

        found = client.post("/api/public/search", json={"area_id": area_id, "q": "门票多少钱"})
        assert found.status_code == 200
        assert hit_ids(found.json()) == v1
        assert all("parent_text" not in hit for hit in found.json()["hits"])

        asked = client.post("/api/public/ask", json={"area_id": area_id, "q": "门票多少钱"})
        assert asked.status_code == 200
        assert hit_ids(asked.json()) == v1
        assert all("parent_text" not in hit for hit in asked.json()["hits"])
        assert sorted(c["chunk_id"] for c in asked.json()["citations"]) == v1

        assert client.get(f"/api/public/chunks/{v1[0]}").status_code == 200
        assert client.get(f"/api/public/chunks/{v2[0]}").status_code == 404
        areas = {area["id"]: area for area in client.get("/api/public/areas").json()}
        assert areas[area_id]["chunks"] == 1

        # 切换生效版本后，两个版本的可见性对调
        with session() as conn:
            activate_version(conn, doc_id, "v2")
        assert hit_ids(client.post(
            "/api/public/search", json={"area_id": area_id, "q": "门票多少钱"}).json()) == v2
        assert client.get(f"/api/public/chunks/{v1[0]}").status_code == 404
        assert client.get(f"/api/public/chunks/{v2[0]}").status_code == 200
        areas = {area["id"]: area for area in client.get("/api/public/areas").json()}
        assert areas[area_id]["chunks"] == 1


def test_migrate_handles_partially_migrated_schema(legacy_db):
    """块版本列早已就位、文档版本列缺失时，也要把文档版本补上。

    否则“块的版本”与“文档的版本”永远对不上，整库检索为空且没有任何告警。
    """
    conn = legacy_db
    for column, definition in (
            ("strategy", "TEXT NOT NULL DEFAULT ''"),
            ("chunking_version", "TEXT NOT NULL DEFAULT ''"),
            ("embed_text", "TEXT")):
        conn.execute(f"ALTER TABLE knowledge_chunk ADD COLUMN {column} {definition}")
    conn.execute("INSERT INTO scenic_area (id, name) VALUES ('a1', '半迁移景区')")
    conn.execute("INSERT INTO knowledge_doc (id, area_id, name, doc_type, status) "
                 "VALUES (1, 'a1', '旧文档', 'long_doc', 'approved')")
    embedder = get_embedder()
    conn.execute(
        """INSERT INTO knowledge_chunk
           (id, doc_id, area_id, seq, title, content, vector, embed_model,
            status, chunking_version, strategy)
           VALUES (1, 1, 'a1', 0, '历史沿革', '始建于唐代。', ?, ?,
                   'approved', 'legacy-v0', 's1_structure')""",
        (to_blob(embedder.encode("始建于唐代。")), embedder.name))

    report = migrate(conn)

    assert report["added_columns"] == ["knowledge_doc.chunking_version", "qa_log.session_id"]
    assert report["backfilled_docs"] == 1
    assert doc_version(conn, 1) == "legacy-v0"
    hits = search(conn, "a1", "始建于唐代", top_k=5, min_score=0.0)
    assert [hit["chunk_id"] for hit in hits] == [1]
