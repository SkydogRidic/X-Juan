# -*- coding: utf-8 -*-
"""评估工具的单元测试：指标计算（手算例子）、金标校验与自检、作用域过滤。

全部用合成的金标与候选，向量用 get_embedder() 现算，不依赖 data/xiaojuan.db。
"""
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

from app.services.embedding import get_embedder
from eval import harness

A1 = "大佛通高八十八米"
A2 = "登云道共二百一十六级"
X = "无关的内容甲"
Y = "无关的内容乙"


def _hit(text, chunk_id=0):
    return {"content": text, "chunk_id": chunk_id, "title": "", "score": 0.0}


# ---------------- 指标：手算例子 ----------------

def test_score_ranking_perfect_hit():
    assert harness.score_ranking([_hit(A1)], [A1]) == {
        "recall@1": 1.0, "recall@3": 1.0, "recall@5": 1.0,
        "mrr": 1.0, "ndcg@10": 1.0, "answer@1": 1.0}


def test_score_ranking_hit_at_rank_3():
    # 第 3 个才命中：R@1=0、R@3=1；MRR=1/3；DCG=1/log2(4)=0.5，IDCG=1
    assert harness.score_ranking([_hit(X), _hit(Y), _hit(A1)], [A1]) == {
        "recall@1": 0.0, "recall@3": 1.0, "recall@5": 1.0,
        "mrr": 0.3333, "ndcg@10": 0.5, "answer@1": 0.0}


def test_score_ranking_multihop_counts_covered_share():
    # 两个答案分别在第 2、第 4 位：R@3=1/2、R@5=1
    # DCG = 1/log2(3) + 1/log2(5) = 1.0616，IDCG = 1 + 1/log2(3) = 1.6309，nDCG = 0.6509
    assert harness.score_ranking([_hit(X), _hit(A1), _hit(Y), _hit(A2)], [A1, A2]) == {
        "recall@1": 0.0, "recall@3": 0.5, "recall@5": 1.0,
        "mrr": 0.5, "ndcg@10": 0.6509, "answer@1": 0.0}


def test_score_ranking_one_chunk_covering_two_answers():
    # 一个块覆盖两个答案：增益取 0/1，DCG=1 < IDCG=1.6309，nDCG 不会超过 1
    metrics = harness.score_ranking([_hit(A1 + "。此外" + A2)], [A1, A2])
    assert metrics["recall@1"] == 1.0 and metrics["answer@1"] == 1.0
    assert metrics["ndcg@10"] == 0.6131


def test_score_ranking_miss_and_empty():
    zero = {"recall@1": 0.0, "recall@3": 0.0, "recall@5": 0.0,
            "mrr": 0.0, "ndcg@10": 0.0, "answer@1": 0.0}
    assert harness.score_ranking([_hit(X)], [A1]) == zero
    assert harness.score_ranking([], [A1]) == zero


def test_coverage_ignores_whitespace():
    assert harness.covered_by("大佛 通高\n八十八米。", [A1]) == [0]
    assert harness.covered_by("另一段文字", [A1]) == []


def test_embed_text_modes():
    titled = {"title": "LS-006 九龙灌浴 · 演艺/开放信息", "content": "平日演出时间为十点"}
    assert harness.embed_text(titled, "content") == "平日演出时间为十点"
    assert harness.embed_text(titled, "title+content") == "LS-006 九龙灌浴 · 演艺/开放信息\n平日演出时间为十点"
    assert harness.embed_text({"title": "", "content": "正文"}, "title+content") == "正文"
    with pytest.raises(ValueError):
        harness.embed_text(titled, "summary")


def test_summarize_keeps_negatives_apart():
    records = [
        {"category": "field", "recall@1": 1.0, "recall@3": 1.0, "recall@5": 1.0, "mrr": 1.0,
         "ndcg@10": 1.0, "answer@1": 1.0},
        {"category": "route", "recall@1": 0.0, "recall@3": 0.0, "recall@5": 0.0, "mrr": 0.0,
         "ndcg@10": 0.0, "answer@1": 0.0},
        {"category": "negative", "top1_score": 0.30, "empty": True},
        {"category": "negative", "top1_score": 0.10, "empty": False},
    ]
    summary = harness.summarize(records)
    assert summary["n"] == 2 and summary["recall@5"] == 0.5
    assert "recall@5" not in records[-1]           # 否定样本不带平均指标
    assert summary["negative"] == {"n": 2, "top1_score": 0.2, "empty_rate": 0.5}


# ---------------- evaluate：合成候选上的端到端 ----------------

def _candidates():
    return [
        {"id": 1, "doc_id": 1, "area_id": "a", "attraction_id": None, "title": "甲 · 门票",
         "content": "甲景点成人票一百二十元"},
        {"id": 2, "doc_id": 1, "area_id": "a", "attraction_id": None, "title": "甲 · 开放时间",
         "content": "甲景点早上八点半开门"},
        {"id": 3, "doc_id": 2, "area_id": "a", "attraction_id": None, "title": "乙 · 门票",
         "content": "乙景点成人票九十元"},
        {"id": 4, "doc_id": 3, "area_id": "b", "attraction_id": None, "title": "丙 · 门票",
         "content": "丙景点免票"},
    ]


def _gold():
    return {"version": "t", "corpus": {"docs": {"1": {"split": "val"}, "2": {"split": "train"}}},
            "items": [
                {"id": "v1", "split": "val", "category": "field", "area_id": "a", "doc_ids": [1],
                 "query": "甲景点成人票一百二十元", "answers": ["成人票一百二十元"]},
                {"id": "t1", "split": "train", "category": "multihop", "area_id": "a", "doc_ids": [2],
                 "query": "乙景点成人票九十元", "answers": ["成人票九十元"]},
                {"id": "n1", "split": "train", "category": "negative", "area_id": "a", "doc_ids": [2],
                 "query": "乙景点有索道吗", "answers": []},
            ]}


def test_evaluate_scopes_candidates_by_doc_then_by_area():
    items = _gold()["items"]
    doc = harness.evaluate(items, _candidates(), scope="doc")
    area = harness.evaluate(items, _candidates(), scope="area")
    pools_doc = {r["id"]: r["pool"] for r in doc["per_item"]}
    pools_area = {r["id"]: r["pool"] for r in area["per_item"]}
    # 文档内：只看该条查询所属文档的块；景区内：同景区的全部块（文档 3 在另一个景区，始终不进候选）
    assert pools_doc == {"v1": 2, "t1": 1, "n1": 1}
    assert pools_area == {"v1": 3, "t1": 3, "n1": 3}
    top = {r["id"]: r["top1_chunk_id"] for r in doc["per_item"]}
    assert top["v1"] == 1 and top["t1"] == 3          # 问句与正文一致时命中正确的块
    assert doc["overall"]["n"] == 2 and doc["overall"]["recall@5"] == 1.0
    assert doc["by_split"]["val"]["n"] == 1 and doc["by_split"]["train"]["n"] == 1
    assert doc["by_split"]["test"]["n"] == 0
    assert doc["by_split_category"]["val"]["field"]["n"] == 1
    assert doc["overall"]["negative"] == {"n": 1, "top1_score": doc["per_item"][2]["top1_score"],
                                          "empty_rate": float(doc["per_item"][2]["empty"])}
    assert "recall@5" not in doc["per_item"][2]         # 否定样本不带平均指标
    with pytest.raises(ValueError):
        harness.evaluate(items, _candidates(), scope="corpus")


def test_title_joins_the_vector_only_in_title_content_mode():
    candidates = [{"id": 7, "doc_id": 1, "area_id": "a", "attraction_id": None,
                   "title": "拈花广场 · 开园仪式", "content": "上午九点半开始，历时一刻钟"}]
    items = [{"id": "q", "split": "val", "category": "field", "area_id": "a", "doc_ids": [1],
              "query": "拈花广场开园仪式", "answers": ["上午九点半开始"]}]
    score = {mode: harness.evaluate(items, candidates, repr_mode=mode)["per_item"][0]["top1_score"]
             for mode in ("content", "title+content")}
    assert score["title+content"] > score["content"]


# ---------------- 金标：结构校验与自检 ----------------

def test_load_gold_accepts_a_valid_file(tmp_path):
    path = tmp_path / "gold.json"
    path.write_text(json.dumps(_gold(), ensure_ascii=False), encoding="utf-8")
    gold = harness.load_gold(path)
    assert [i["id"] for i in harness.select_items(gold, splits=("train",))] == ["t1", "n1"]
    assert [i["id"] for i in harness.select_items(gold, categories=("negative",))] == ["n1"]
    assert harness.select_items(gold, splits=("test",)) == []


def test_load_gold_reports_every_problem_at_once(tmp_path):
    bad = {"version": "t", "corpus": {"docs": {"1": {"split": "train"}, "2": {"split": "test"}}},
           "items": [
               # train 的查询指向 test 文档：跨划分泄漏
               {"id": "a", "split": "train", "category": "field", "area_id": "x", "doc_ids": [2],
                "query": "问句甲", "answers": ["答案片段答案片段"]},
               {"id": "b", "split": "test", "category": "negative", "area_id": "x", "doc_ids": [2],
                "query": "问句乙", "answers": ["否定样本不该带答案"]},
               {"id": "b", "split": "test", "category": "nope", "area_id": "x", "doc_ids": [9],
                "query": "问句丙", "answers": []},
           ]}
    path = tmp_path / "gold.json"
    path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        harness.load_gold(path)
    text = str(exc.value)
    for expected in ("泄漏", "否定样本不应带答案", "id 重复", "category 取值不合法",
                     "不在 corpus.docs", "没有答案片段"):
        assert expected in text
    (tmp_path / "empty.json").write_text('{"items": []}', encoding="utf-8")
    with pytest.raises(ValueError):
        harness.load_gold(tmp_path / "empty.json")


def test_check_gold_flags_unfindable_outside_and_ambiguous_snippets():
    candidates = [
        {"id": 1, "doc_id": 1, "area_id": "a", "title": "t", "content": "灵山大佛通高八十八米，用铜七百吨"},
        {"id": 2, "doc_id": 1, "area_id": "a", "title": "t", "content": "大照壁全天开放，无时间限制"},
        {"id": 3, "doc_id": 1, "area_id": "a", "title": "t", "content": "五明桥全天开放，无时间限制"},
        {"id": 4, "doc_id": 1, "area_id": "a", "title": "t", "content": "佛足坛全天开放，无时间限制"},
        {"id": 5, "doc_id": 2, "area_id": "a", "title": "t", "content": "拈花广场每日举办开园仪式"},
    ]
    item = lambda pid, cat, answers, query="问句": {  # noqa: E731
        "id": pid, "category": cat, "area_id": "a", "doc_ids": [1], "query": query, "answers": answers}
    gold = {"items": [
        item("ok", "field", ["通高八十八米，用铜七百吨"]),
        item("missing", "field", ["资料里根本没有这句答案"]),
        item("outside", "field", ["拈花广场每日举办开园仪式"]),
        item("ambiguous", "field", ["全天开放，无时间限制"]),
        item("short", "field", ["通高八十八米"]),
        item("neg-clean", "negative", [], "景区里面有温泉吗"),
        item("neg-overlap", "negative", [], "请问佛足坛全天开放吗"),   # 与某块有 6 字连续重合
    ]}
    check = harness.check_gold(gold, candidates)
    assert check["ok"] is False
    assert sorted((e["code"], e["item"]) for e in check["errors"]) == [
        ("not_found", "missing"), ("outside_docs", "outside")]
    assert next(e for e in check["errors"] if e["item"] == "outside")["found_in"] == [5]
    warnings = {(w["code"], w["item"]): w for w in check["warnings"]}
    assert set(warnings) == {("ambiguous", "ambiguous"), ("too_short", "short"),
                             ("negative_overlap", "neg-overlap")}
    assert warnings[("ambiguous", "ambiguous")]["chunks"] == [2, 3, 4]
    assert check["stats"] == {"items": 7, "answer_snippets": 5, "negative": 2}
    assert harness.check_gold({"items": [item("ok", "field", ["通高八十八米，用铜七百吨"])]},
                              candidates)["ok"] is True


# ---------------- 读库：迁移前后两种表结构 ----------------

def _memory_db(with_version: bool):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    version = ", chunking_version TEXT DEFAULT ''" if with_version else ""
    conn.execute("CREATE TABLE knowledge_chunk (id INTEGER PRIMARY KEY, doc_id INTEGER, area_id TEXT, "
                 "attraction_id TEXT, seq INTEGER, title TEXT, content TEXT, status TEXT" + version + ")")
    conn.execute("CREATE TABLE knowledge_doc (id INTEGER PRIMARY KEY, area_id TEXT, name TEXT, "
                 "doc_type TEXT" + version + ")")
    conn.execute("INSERT INTO knowledge_doc (id, area_id, name, doc_type) VALUES (1, 'a', '文档甲', 'long_doc')")
    rows = [(1, 0, "旧版本的块", "approved"), (2, 1, "新版本的块甲", "pending"),
            (3, 2, "新版本的块乙", "approved")]
    for chunk_id, seq, content, status in rows:
        if with_version:
            conn.execute("INSERT INTO knowledge_chunk (id, doc_id, area_id, seq, title, content, status, "
                         "chunking_version) VALUES (?, 1, 'a', ?, 't', ?, ?, ?)",
                         (chunk_id, seq, content, status, "v1" if chunk_id == 1 else "v2"))
        else:
            conn.execute("INSERT INTO knowledge_chunk (id, doc_id, area_id, seq, title, content, status) "
                         "VALUES (?, 1, 'a', ?, 't', ?, ?)", (chunk_id, seq, content, status))
    return conn


def test_load_candidates_before_migration_reads_every_approved_chunk():
    conn = _memory_db(with_version=False)
    assert [c["id"] for c in harness.load_candidates(conn)] == [1, 3]
    assert harness.load_docs(conn) == {"1": {"name": "文档甲", "area_id": "a", "doc_type": "long_doc", "chunks": 2}}


def test_load_candidates_after_migration_reads_only_the_active_version():
    conn = _memory_db(with_version=True)
    conn.execute("UPDATE knowledge_doc SET chunking_version='v2' WHERE id=1")
    assert [c["id"] for c in harness.load_candidates(conn)] == [3]          # 待审核的新版本块不算
    conn.execute("UPDATE knowledge_doc SET chunking_version='v1' WHERE id=1")
    assert [c["id"] for c in harness.load_candidates(conn)] == [1]          # 回滚到旧版本
    assert harness.load_docs(conn)["1"]["chunks"] == 1


# ---------------- 脚本里的两个纯函数 ----------------

def _script():
    spec = importlib.util.spec_from_file_location(
        "eval_chunking", Path(__file__).resolve().parent.parent / "scripts" / "eval_chunking.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_script_lists_misses_sorted_worst_first():
    script = _script()
    result = {"per_item": [
        {"id": "a", "category": "field", "recall@5": 1.0, "top1_chunk_id": 1, "top1_title": "甲",
         "top1_score": 0.9},
        {"id": "b", "category": "field", "recall@5": 0.5, "top1_chunk_id": 2, "top1_title": "乙",
         "top1_score": 0.4},
        {"id": "c", "category": "field", "recall@5": 0.5, "top1_chunk_id": 3, "top1_title": "丙",
         "top1_score": 0.3},
        {"id": "d", "category": "negative", "empty": True, "top1_chunk_id": 4, "top1_title": "丁",
         "top1_score": 0.2},
        {"id": "e", "category": "negative", "empty": False, "top1_chunk_id": 5, "top1_title": "戊",
         "top1_score": 0.5},
    ]}
    found = script.misses(result, {"b": "问句乙", "e": "问句戊"})
    assert [m["id"] for m in found] == ["e", "c", "b"]          # 最差的在前：没判空的否定样本按召回 0 计，
    #                                                          # 其余按 recall@5 再按 top-1 分数升序
    # 否定样本没有 recall@5 可言（它不属于召回统计），问句原样带出；排在最前的是没判空的 e
    assert "recall@5" not in found[0] and found[0]["query"] == "问句戊"
    assert found[0]["top1_chunk_id"] == 5
    assert {"b", "c"} == {m["id"] for m in found if "recall@5" in m}
    assert script._cell("中文", 6) == "中文  " and script._cell("ab", 4, True) == "  ab"


# ---------------- 生成侧抽查脚本里的纯函数（不调用模型） ----------------

def _llm_script():
    spec = importlib.util.spec_from_file_location(
        "eval_llm", Path(__file__).resolve().parent.parent / "scripts" / "eval_llm.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _gold_item(index, category, split="test"):
    return {"id": f"{split}-{category}-{index:03d}", "split": split, "category": category,
            "area_id": "a", "doc_ids": [1], "query": f"问句{index}", "answers": []}


def test_eval_llm_samples_test_split_per_category_and_all_negatives():
    script = _llm_script()
    items = [_gold_item(i, "field") for i in range(10)]
    items += [_gold_item(i, "field", "train") for i in range(20)]        # train / val 不抽
    items += [_gold_item(i, "negative", split) for split in ("train", "val", "test") for i in range(4)]
    chosen = script.sample(items, 3)
    positives = [c for c in chosen if c["category"] != "negative"]
    assert [c["id"] for c in positives] == ["test-field-000", "test-field-003", "test-field-006"]   # 等间隔
    assert sum(1 for c in chosen if c["category"] == "negative") == 12   # 否定样本全要


def test_eval_llm_find_issues_ignores_ordinals_and_citations():
    script = _llm_script()
    hits = [{"content": "演出时间10:00、11:30，门票210元", "parent_text": "周末加演一场，共3场"},
            {"content": "灵山大佛1994年奠基", "parent_text": ""}]
    assert script.find_issues("演出时间10:00、11:30 [1]；周末加演共3场 [1]", hits) == []
    # 条目序号与引用角标不算数字
    assert script.find_issues("1. 开演10:00 [1]\n2. 门票210元 [1]", hits) == []
    # 数出来的数量资料里没有，标出来等人核对
    assert script.find_issues("平日共4场 [1]", hits) == ["number_not_in_material:4"]
    assert script.find_issues("高88米 [1]", hits) == ["number_not_in_material:88"]
    assert script.find_issues("门票210元 [3]", hits) == ["citation_out_of_range"]   # 只检索到 2 块
    assert script.find_issues("**门票**210元 [1]", hits) == ["markdown"]


def test_eval_llm_summarize_separates_fallback_from_no_hits():
    script = _llm_script()

    def record(category, outcome, model="m", hits=3, issues=()):
        return {"category": category, "outcome": outcome, "model": model, "hits": hits,
                "latency_ms": 1000, "issues": list(issues)}

    records = [
        record("field", "answered", issues=["markdown"]),
        record("route", "refused"),
        record("multihop", "caveated"),
        record("prose", "refused", model="extractive"),            # 有命中却退回抽取式：降级
        record("negative", "refused"),
        record("negative", "answered", model="extractive", hits=0),  # 没检索到块，没走到模型
    ]
    summary = script.summarize(records, {"model": "m"})
    assert (summary["items"], summary["positives"], summary["negatives"]) == (6, 4, 2)
    assert summary["positive"] == {"answered": 1, "caveated": 1, "refused": 2}
    assert summary["negative_refused"] == 1
    assert summary["generated"] == 4 and summary["fell_back"] == 1 and summary["no_hits"] == 1
    assert summary["latency_ms"] == {"median": 1000, "p90": 1000}
    assert summary["issues"] == {"markdown": 1}
