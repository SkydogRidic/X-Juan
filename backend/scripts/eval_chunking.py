# -*- coding: utf-8 -*-
"""在金标查询集上评估知识块的检索效果，用来判断切块改动是好是坏。

用法（在 backend/ 目录下）：
    python scripts/eval_chunking.py                            # 全部划分 × 两种表示 × 两种作用域
    python scripts/eval_chunking.py --split test --repr title+content --scope area --by-category
    python scripts/eval_chunking.py --failures 15              # 列出没召回的查询，便于定位问题

只读打开数据库，不写库；完整结果写到 eval/report.json。
金标在 eval/gold.json：按文档划分 train / val / test，答案是原文片段而不是块 ID，
所以换一种切法之后同一套题仍然可用。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.config import get_config  # noqa: E402
from app.services.chunking import STRATEGY_KEYS, chunk_ir, parse, resolve_strategy  # noqa: E402
from app.services.embedding import get_embedder  # noqa: E402
from app.services.retrieval import rank  # noqa: E402
from eval import harness  # noqa: E402

REPR_LABEL = {"content": "仅正文", "title+content": "标题+正文"}
SCOPE_LABEL = {"doc": "文档内", "area": "景区内"}
SPLIT_LABEL = {"overall": "全部", "train": "train", "val": "val", "test": "test"}


def _cell(text: str, width: int, right: bool = False) -> str:
    """按终端显示宽度补齐（中文占两格）。"""
    shown = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)
    pad = " " * max(0, width - shown)
    return pad + text if right else text + pad


def _pct(value: float) -> str:
    return f"{value * 100:.1f}"


def _list(value: str | None, default) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()] if value else list(default)


def _negative_text(summary: dict) -> str:
    neg = summary.get("negative")
    if not neg:
        return "-"
    return f"判空 {_pct(neg['empty_rate'])}% / top1 {neg['top1_score']:.3f} (n={neg['n']})"


def print_main_table(runs: list[tuple]) -> None:
    """一行 = 作用域 × 表示 × 划分。R@k、ans@1 是百分数。"""
    heads = [("作用域", 9), ("表示", 10), ("划分", 7), ("n", 4), ("R@1", 6), ("R@3", 6),
             ("R@5", 6), ("MRR", 6), ("nDCG@10", 8), ("ans@1", 6), ("否定样本", 34)]
    numeric = {"n", "R@1", "R@3", "R@5", "MRR", "nDCG@10", "ans@1"}
    lines = ["".join(_cell(name, width, right=name in numeric) for name, width in heads)]
    lines.append("-" * sum(width for _, width in heads))
    for scope, repr_mode, result in runs:
        rows = [("overall", result["overall"])]
        rows += [(split, result["by_split"][split]) for split in harness.SPLITS]
        for split, summary in rows:
            cells = [
                _cell(SCOPE_LABEL[scope], 9), _cell(REPR_LABEL[repr_mode], 10),
                _cell(SPLIT_LABEL[split], 7), _cell(str(summary["n"]), 4, True),
                _cell(_pct(summary["recall@1"]), 6, True), _cell(_pct(summary["recall@3"]), 6, True),
                _cell(_pct(summary["recall@5"]), 6, True), _cell(f"{summary['mrr']:.3f}", 6, True),
                _cell(f"{summary['ndcg@10']:.3f}", 8, True),
                _cell(_pct(summary["answer@1"]), 6, True), _negative_text(summary),
            ]
            lines.append("".join(cells))
    print("\n".join(lines))
    print("  （R@k = recall@k，ans@1 = answer@1，均为百分数；否定样本不计入平均，"
          "单独看判空率与 top-1 分数）")


def print_category_tables(runs: list[tuple]) -> None:
    """每个类别一行：看薄弱环节落在哪类问题上。"""
    for scope, repr_mode, result in runs:
        print(f"\n== 按类别：{SCOPE_LABEL[scope]} × {REPR_LABEL[repr_mode]} ==")
        print("".join([_cell("类别", 10), _cell("n", 4, True), _cell("R@1", 6, True),
                       _cell("R@5", 6, True), _cell("MRR", 6, True), _cell("ans@1", 6, True)]))
        for category in harness.CATEGORIES:
            summary = result["by_category"][category]
            if not summary["n"] and "negative" not in summary:
                continue
            extra = (f"判空 {_pct(summary['negative']['empty_rate'])}%" if "negative" in summary
                     else "")
            print("".join([_cell(category, 10), _cell(str(summary["n"]), 4, True),
                           _cell(_pct(summary["recall@1"]), 6, True),
                           _cell(_pct(summary["recall@5"]), 6, True),
                           _cell(f"{summary['mrr']:.3f}", 6, True),
                           _cell(_pct(summary["answer@1"]), 6, True), "  " + extra]))


# ---------------- 策略对比：同一份原文，换切法，再比检索 ----------------

STRATEGY_LABEL = {"auto": "自动调度", "s0_fixed": "S0 固定递归",
                  "s1_structure": "S1 结构感知", "s2_table": "S2 表格字段"}


def _source_docs(conn: sqlite3.Connection) -> list[dict]:
    """参与检索的文档（生效版本里有已审核块），以及上传时保存的源文件路径。

    待审核的文档线上检索不到，重切它们也不会出现在候选里；`rechunk.py` 另行处理。
    """
    docs = []
    for row in conn.execute(
            "SELECT d.id, d.area_id, d.doc_type, d.source_file FROM knowledge_doc d "
            "WHERE d.doc_type != 'detail' AND EXISTS ("
            "  SELECT 1 FROM knowledge_chunk c WHERE c.doc_id = d.id "
            "    AND c.chunking_version = d.chunking_version AND c.status = 'approved'"
            ") ORDER BY d.id"):
        docs.append({"id": row["id"], "area_id": row["area_id"],
                     "doc_type": row["doc_type"], "source_file": row["source_file"]})
    return docs


def _read_source(doc: dict) -> tuple[str, bytes] | None:
    """找到源文件：优先上传目录里保存的那份，其次是示范资料包。"""
    name = Path(doc["source_file"] or "").name
    if not name:
        return None
    upload_dir = Path(get_config().app.upload_dir)
    for path in (upload_dir / f"{doc['id']}_{name}", Path(get_config().seed.package_dir) / name):
        if path.exists():
            return name, path.read_bytes()
    return None


def _attraction_doc_map(conn: sqlite3.Connection) -> dict[str, int]:
    """景点 ID → 文档 ID：一份源文件里分属不同景区的块，靠它挂回各自的文档。"""
    mapping: dict[str, int] = {}
    for row in conn.execute(
            "SELECT DISTINCT attraction_id, doc_id FROM knowledge_chunk "
            "WHERE attraction_id IS NOT NULL"):
        mapping[row["attraction_id"]] = row["doc_id"]
    return mapping


def _row_texts(row) -> list[str]:
    """一行的单元格文本；横向合并的单元格只保留第一格（与生产解析口径一致）。"""
    values: list[str] = []
    previous = None
    for cell in row.cells:
        token = getattr(cell, "_tc", None)
        values.append("" if token is not None and token is previous else cell.text)
        previous = token
    return values


def _subset_docx(data: bytes, doc_id: int, owners: dict[str, int]) -> bytes | None:
    """把一份多景区数据集的表格按景点所属文档拆开，产出只含本文档景点的 docx。

    S0 / S1 不看结构，切出来的块没有景点 ID，无法反推属于哪个景区；拆成单景区的
    文档之后，三种切法都能在同一批块上比较。源文件不是 docx、或里面没有带
    “景点ID”的表格时返回 None，由调用方按原文件处理。
    """
    import docx
    from io import BytesIO

    try:
        source = docx.Document(BytesIO(data))
    except Exception:                      # 不是 docx（共享源文件可能是 .md / .txt）
        return None
    result = docx.Document()
    tables = 0
    for table in source.tables:
        rows = table.rows
        if not rows:
            continue
        headers = [text.strip() for text in _row_texts(rows[0])]
        if "景点ID" not in headers:
            continue
        id_column = headers.index("景点ID")
        kept = []
        for row in rows[1:]:
            cells = _row_texts(row)
            if cells[id_column].strip() and owners.get(cells[id_column].strip()) == doc_id:
                kept.append(cells)
        if not kept:
            continue
        target = result.add_table(rows=1 + len(kept), cols=len(headers))
        for column, header in enumerate(headers):
            target.rows[0].cells[column].text = header
        for index, cells in enumerate(kept, start=1):
            for column, value in enumerate(cells):
                target.rows[index].cells[column].text = value
        tables += 1
    if not tables:
        return None
    buffer = BytesIO()
    result.save(buffer)
    return buffer.getvalue()


def chunk_candidates(conn: sqlite3.Connection, strategy: str = "auto",
                     max_chars: int | None = None, pair: bool | None = None,
                     skip_entity_columns: bool = True) -> tuple[list[dict], list[dict]]:
    """按给定切块参数重新切所有源文档，返回 (候选块, 每份文档的切块摘要)。

    候选块只在内存里，不落库；字段与 harness.evaluate 要求的 doc_id / area_id /
    title / content 一致，因此可以和库里的块用同一套金标比较。消融实验就靠这里
    换参数：换策略、关句对、关实体列排除、改块长。
    """
    cfg = get_config().chunking
    max_chars = int(max_chars if max_chars is not None
                    else getattr(cfg, "max_chars", 500))
    pair = bool(getattr(cfg, "pair_sentences", True) if pair is None else pair)
    owners = _attraction_doc_map(conn)
    docs = _source_docs(conn)
    doc_by_id = {doc["id"]: doc for doc in docs}
    shared: dict[str, int] = {}
    for doc in docs:
        shared[doc["source_file"]] = shared.get(doc["source_file"], 0) + 1

    candidates: list[dict] = []
    rows: list[dict] = []
    for doc in docs:
        source = _read_source(doc)
        if source is None:
            rows.append({"doc_id": doc["id"], "name": doc["source_file"], "error": "找不到源文件"})
            continue
        name, data = source
        if (shared.get(doc["source_file"], 0) > 1
                and doc["doc_type"] == "structured" and name.lower().endswith(".docx")):
            subset = _subset_docx(data, doc["id"], owners)
            if subset is not None:
                data = subset
            # 拆不出来（没有带景点ID的表）就按原文件切：两个景区文档各有一份同样的内容，
            # 与“同一份资料分别上传到两个景区”的实际情形一致
        plan = chunk_ir(parse(name, data), doc_type=doc["doc_type"],
                        strategy=strategy, max_chars=max_chars, pair=pair,
                        skip_entity_columns=skip_entity_columns)
        for index, chunk in enumerate(plan.chunks):
            candidates.append({"id": f"{strategy}:{doc['id']}:{index}",
                               "doc_id": doc["id"], "area_id": doc_by_id[doc["id"]]["area_id"],
                               "title": chunk.title, "content": chunk.content})
        rows.append({"doc_id": doc["id"], "name": doc["source_file"],
                     "chunks": len(plan.chunks), "strategy_counts": dict(plan.strategy_counts),
                     "version": plan.version, "passed": plan.report.passed,
                     "avg_chars": plan.report.summary.get("avg_chars")})
    return candidates, rows


def budget_scores(items: list[dict], candidates: list[dict], budget: int,
                  embedder, top_k: int = 20,
                  repr_mode: str = "title+content") -> tuple[dict[str, float], float]:
    """在固定上下文字数预算内，每条查询能覆盖多少答案：返回 ({查询 id: 覆盖率}, 平均用字)。

    直接比 recall@k 对“块越大”的切法有利：一块 456 字的块天然更容易包含答案片段，
    同样取前 5 块，它塞进去的文本是细粒度切法的四倍。这里改成按名次累计块，直到
    用满 budget 字（最后一块可以超出），再算答案片段覆盖率——同样的上下文成本下
    谁更准。逐条返回是为了做配对检验（同一个问题在不同变体下的差值）。
    """
    vectors = [embedder.encode(harness.embed_text(c, repr_mode)) for c in candidates]
    cache: dict[tuple, list[dict]] = {}
    scores: dict[str, float] = {}
    used_chars: list[int] = []
    for item in items:
        if item["category"] == "negative":
            continue
        key = tuple(sorted(harness._key(doc_id) for doc_id in item["doc_ids"]))
        pool = cache.get(key)
        if pool is None:
            wanted = set(key)
            pool = [dict(c, vector=vector) for c, vector in zip(candidates, vectors)
                    if harness._key(c["doc_id"]) in wanted]
            cache[key] = pool
        hits = rank(item["query"], pool, embedder=embedder, top_k=top_k, min_score=0.0)
        kept: list[dict] = []
        used = 0
        for hit in hits:
            kept.append(hit)
            used += len(hit["content"])
            if used >= budget:
                break
        answers = [harness.squash(answer) for answer in item["answers"]]
        text = "".join(harness.squash(hit["content"]) for hit in kept)
        scores[item["id"]] = sum(1 for answer in answers if answer in text) / len(answers)
        used_chars.append(used)
    average_used = sum(used_chars) / len(used_chars) if used_chars else 0.0
    return scores, average_used


def budget_recall(items: list[dict], candidates: list[dict], budget: int,
                  embedder, top_k: int = 20) -> tuple[float, float]:
    """budget_scores 的汇总版：返回 (平均覆盖率, 平均用字)。"""
    scores, used = budget_scores(items, candidates, budget, embedder, top_k)
    if not scores:
        return 0.0, 0.0
    return sum(scores.values()) / len(scores), used


def strategy_candidates(conn: sqlite3.Connection, strategy: str) -> tuple[list[dict], list[dict]]:
    """按指定策略重新切所有源文档（沿用配置里的块长与句对设置）。"""
    return chunk_candidates(conn, strategy=strategy)


def print_strategy_table(strategy_runs: list[tuple]) -> None:
    """一行 = 一种切法：块数、块长、R@k 与“同样字数额度下的召回”。"""
    heads = [("切法", 14), ("块数", 5), ("均长", 5),
             ("R@1", 6), ("R@5", 6), ("ans@1", 6),
             ("预算内R", 9), ("平均用字", 9)]
    print("".join(_cell(name, width) for name, width in heads))
    print("-" * sum(width for _, width in heads))
    for label, candidates, result, budget in strategy_runs:
        overall = result["overall"]
        avg = sum(len(c["content"]) for c in candidates) / len(candidates) if candidates else 0
        print("".join([
            _cell(label, 14), _cell(str(len(candidates)), 5, True),
            _cell(f"{avg:.0f}", 5, True),
            _cell(_pct(overall["recall@1"]), 6, True),
            _cell(_pct(overall["recall@5"]), 6, True),
            _cell(_pct(overall["answer@1"]), 6, True),
            _cell(_pct(budget[0]), 9, True),
            _cell(f"{budget[1]:.0f}", 9, True),
        ]))
    print("  （切法在同一份原文上重新切开，金标答案片段不变；只看 title+content 表示、文档内作用域。")
    print("   预算内 R = 按名次累计到约 500 字时的答案覆盖率：块越大，直接比 recall@k 越占便宜。）")


# ---------------- 消融实验 ----------------

# 每个变体只去掉一个因素（块长两项是参数敏感性）。完整系统是基准。
ABLATIONS = (
    ("完整系统", {}),
    ("− 结构调度（全 S0）", {"strategy": "s0_fixed"}),
    ("− 表格字段级（全 S1）", {"strategy": "s1_structure"}),
    ("− 句对合并", {"pair": False}),
    ("− 实体列排除", {"skip_entity_columns": False}),
    ("− 标题进向量", {"repr_mode": "content"}),
    ("块长 300", {"max_chars": 300}),
    ("块长 800", {"max_chars": 800}),
)
BUDGETS = (250, 500)      # 两档上下文字数预算：250 字更敏感，500 字约等于一块
BUDGET = 500              # 切法对比表沿用它
BOOTSTRAP_ROUNDS = 2000
BOOTSTRAP_SEED = 20261126


def paired_bootstrap(base: dict[str, float], variant: dict[str, float],
                     ids: list[str], rounds: int = BOOTSTRAP_ROUNDS,
                     seed: int = BOOTSTRAP_SEED) -> tuple[float, float, float, float]:
    """配对 bootstrap：同一个问题在两个变体下的差值，重采样问题得到 95% 置信区间与单侧 p。

    返回 (平均差值, 下界, 上界, p)；p = 重采样中差值 ≤ 0 的比例，越小说明“变体比基准
    更差”越不可信，即提升越显著。样本少、差值小时区间会跨 0，这时只能说不显著。
    """
    import random

    diffs = [variant[i] - base[i] for i in ids]
    if not diffs:
        return 0.0, 0.0, 0.0, 1.0
    mean = sum(diffs) / len(diffs)
    rng = random.Random(seed)
    means = []
    for _ in range(rounds):
        means.append(sum(diffs[rng.randrange(len(diffs))] for _ in diffs) / len(diffs))
    means.sort()
    lower = means[int(0.025 * rounds)]
    upper = means[min(rounds - 1, int(0.975 * rounds))]
    p_value = sum(1 for value in means if value <= 0) / rounds
    return mean, lower, upper, p_value


def ablation_runs(conn: sqlite3.Connection, items: list[dict], embedder,
                  base_candidates: list[dict], top_k: int = 20) -> list[dict]:
    """逐个因素做消融：其余不变，只去掉一个设计；返回每个变体的指标与逐条分数。"""
    positives = [item for item in items if item["category"] != "negative"]
    ids_all = [item["id"] for item in positives]

    variants: list[dict] = []
    for label, options in ABLATIONS:
        repr_mode = options.get("repr_mode", "title+content")
        if set(options) == {"repr_mode"}:
            candidates = base_candidates          # 只换编码方式，块本身不变
        else:
            candidates, _ = chunk_candidates(
                conn,
                strategy=options.get("strategy", "auto"),
                max_chars=options.get("max_chars"),
                pair=options.get("pair"),
                skip_entity_columns=options.get("skip_entity_columns", True))

        result = harness.evaluate(items, candidates, repr_mode=repr_mode,
                                  top_k=top_k, scope="doc", embedder=embedder)
        per_item = {record["id"]: record for record in result["per_item"]}
        scores = {
            "recall@5": {i: per_item[i].get("recall@5", 0.0) for i in ids_all},
            "answer@1": {i: per_item[i].get("answer@1", 0.0) for i in ids_all},
        }
        budgets = {}
        used = {}
        for budget in BUDGETS:
            budget_map, used_chars = budget_scores(
                items, candidates, budget, embedder, top_k=top_k, repr_mode=repr_mode)
            budgets[budget] = {i: budget_map.get(i, 0.0) for i in ids_all}
            used[budget] = round(used_chars, 1)
        scores.update({f"budget{budget}": budgets[budget] for budget in BUDGETS})

        variants.append({
            "label": label, "options": options, "repr_mode": repr_mode,
            "chunks": len(candidates),
            "avg_chars": round(sum(len(c["content"]) for c in candidates)
                               / len(candidates), 1) if candidates else 0.0,
            "overall": result["overall"],
            "test": result["by_split"]["test"],
            "budgets": {budget: round(sum(budgets[budget].values()) / len(ids_all), 4)
                        for budget in BUDGETS},
            "used_chars": used,
            "per_item": scores,
        })
    return variants


def print_ablation_table(variants: list[dict], ids_all: list[str],
                         ids_test: list[str]) -> None:
    """表一：绝对指标。表二/三：相对完整系统的配对差值（全部 / 留出集），带 95% 置信区间。"""
    heads = [("变体", 24), ("块数", 5), ("均长", 5), ("R@1", 6), ("R@5", 6),
             ("ans@1", 6), ("预算R250", 10), ("预算R500", 10)]
    print("".join(_cell(name, width) for name, width in heads))
    print("-" * sum(width for _, width in heads))
    for variant in variants:
        overall = variant["overall"]
        print("".join([
            _cell(variant["label"], 24), _cell(str(variant["chunks"]), 5, True),
            _cell(f"{variant['avg_chars']:.0f}", 5, True),
            _cell(_pct(overall["recall@1"]), 6, True),
            _cell(_pct(overall["recall@5"]), 6, True),
            _cell(_pct(overall["answer@1"]), 6, True),
            _cell(_pct(variant["budgets"][250]), 10, True),
            _cell(_pct(variant["budgets"][500]), 10, True),
        ]))
    print("  （预算R = 按名次累计到约该字数时的答案覆盖率；块越大直接比 R@k 越占便宜，"
          "所以预算内 R 比 R@k 更公平。250 字更敏感，500 字约等于一块）")

    base = variants[0]
    for title, ids in (("全部查询", ids_all), ("留出集 test", ids_test)):
        print(f"\n相对完整系统的配对差值 · {title}"
              f"（bootstrap {BOOTSTRAP_ROUNDS} 次，95% 置信区间，n={len(ids)}）：")
        heads = [("变体", 24), ("ΔR@5", 23), ("Δans@1", 23), ("Δ预算R250", 23), ("p(Δ≤0)", 9)]
        print("".join(_cell(name, width) for name, width in heads))
        print("-" * sum(width for _, width in heads))
        for variant in variants[1:]:
            parts = [_cell(variant["label"], 24)]
            for metric in ("recall@5", "answer@1", "budget250"):
                mean, lower, upper, _ = paired_bootstrap(
                    base["per_item"][metric], variant["per_item"][metric], ids)
                parts.append(_cell(f"{mean * 100:+.1f}pp [{lower * 100:+.1f},{upper * 100:+.1f}]", 23))
            _, _, _, p_value = paired_bootstrap(
                base["per_item"]["budget250"], variant["per_item"]["budget250"], ids)
            parts.append(_cell(f"{p_value:.3f}", 9, True))
            print("".join(parts))
    print("  （负值 = 去掉该因素后变差，即该因素有正贡献；区间跨 0 说明差异不显著。"
          "p 是预算R250 的单侧 p 值）")


def misses(result: dict, queries: dict) -> list[dict]:
    """没召回的查询（recall@5 < 1）与没判空的否定样本。

    最差的在前：没判空的否定样本按召回率 0 计，与其余样本一起先按 recall@5、再按 top-1 分数升序。
    """
    out = []
    for record in result["per_item"]:
        if record["category"] == "negative":
            if not record["empty"]:
                out.append({"id": record["id"], "category": "negative",
                            "query": queries.get(record["id"], ""),
                            "top1_chunk_id": record["top1_chunk_id"],
                            "top1_title": record["top1_title"],
                            "top1_score": record["top1_score"]})
        elif record.get("recall@5", 0.0) < 1.0:
            out.append({"id": record["id"], "category": record["category"],
                        "query": queries.get(record["id"], ""),
                        "recall@5": record.get("recall@5"),
                        "top1_chunk_id": record["top1_chunk_id"],
                        "top1_title": record["top1_title"],
                        "top1_score": record["top1_score"]})
    out.sort(key=lambda m: (m.get("recall@5", 0.0), m["top1_score"]))
    return out


def print_failures(runs: list[tuple], queries: dict, limit: int) -> None:
    for scope, repr_mode, result in runs:
        found = misses(result, queries)
        print(f"\n== 未召回样本（至多 {limit} 条 / 共 {len(found)} 条）："
              f"{SCOPE_LABEL[scope]} × {REPR_LABEL[repr_mode]} ==")
        for item in found[:limit]:
            score = f"R@5={item['recall@5']:.2f}" if "recall@5" in item else "未判空"
            print(f"  {item['id']:<22} {score}  top1={item['top1_score']:.3f} "
                  f"#{item['top1_chunk_id']} {item['top1_title'] or ''}\n"
                  f"{'':<24}问：{item['query']}")


def main() -> int:
    parser = argparse.ArgumentParser(description="在金标查询集上评估知识块检索效果（只读，不写库）")
    parser.add_argument("--gold", default=str(harness.GOLD_PATH), help="金标文件路径")
    parser.add_argument("--db", default=None, help="数据库路径（默认取 config.yaml 的 app.db_path）")
    parser.add_argument("--split", default=None, help="逗号分隔：train,val,test；默认全部")
    parser.add_argument("--repr", dest="repr_modes", default=None,
                        help="逗号分隔：content,title+content；默认两种都跑")
    parser.add_argument("--scope", dest="scopes", default=None,
                        help="逗号分隔：doc（文档内）,area（景区内）；默认两种都跑")
    parser.add_argument("--topk", type=int, default=20, help="每条查询取前多少个命中来算指标")
    parser.add_argument("--by-category", action="store_true", help="再打印按类别的拆分")
    parser.add_argument("--failures", type=int, default=0, metavar="N",
                        help="每组实验列出至多 N 条未召回的查询")
    parser.add_argument("--strategies", default=None,
                        help="在同一份原文上比较切法：逗号分隔 auto,s0,s1,s2（不落库）")
    parser.add_argument("--ablate", action="store_true",
                        help="消融实验：逐个去掉一个设计（策略/句对/实体列/标题向量/块长），"
                             "并报告相对完整系统的配对置信区间")
    parser.add_argument("--out", default=str(Path(ROOT) / "eval" / "report.json"))
    parser.add_argument("--no-report", action="store_true", help="只打印，不写 report.json")
    args = parser.parse_args()

    splits = _list(args.split, harness.SPLITS)
    repr_modes = _list(args.repr_modes, harness.REPR_MODES)
    scopes = _list(args.scopes, harness.SCOPES)
    for name, values, allowed in (("split", splits, harness.SPLITS),
                                  ("repr", repr_modes, harness.REPR_MODES),
                                  ("scope", scopes, harness.SCOPES)):
        if set(values) - set(allowed):
            parser.error(f"--{name} 取值不合法：{sorted(set(values) - set(allowed))}")

    gold = harness.load_gold(args.gold)
    items = harness.select_items(gold, splits)
    db_path = args.db or get_config().app.db_path
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        candidates = harness.load_candidates(conn)
        docs = harness.load_docs(conn)
        strategy_sets = {}
        if args.strategies:
            for name in _list(args.strategies, ("auto",)):
                try:
                    strategy = resolve_strategy(name)       # s0 / s1 / s2 / auto / 全名
                except ValueError:
                    parser.error(f"--strategies 取值不合法：{name}")
                strategy_sets[strategy] = strategy_candidates(conn, strategy)
    finally:
        conn.close()

    check = harness.check_gold(gold, candidates)
    embedder = get_embedder()
    print(f"金标 {gold.get('version', '?')}：本次评估 {len(items)} 条（划分 {','.join(splits)}）；"
          f"候选块 {len(candidates)} 个；embedder {embedder.name}")
    for doc_id, meta in docs.items():
        print(f"  文档 {doc_id} [{meta['doc_type']}] {meta['name']} · {meta['chunks']} 块")
    print(f"金标自检：{check['stats']['items']} 条 / {check['stats']['answer_snippets']} 个答案片段，"
          f"错误 {len(check['errors'])} 处，提醒 {len(check['warnings'])} 处")
    for error in check["errors"]:
        print(f"  [错误] {error}")
    for warning in check["warnings"]:
        print(f"  [提醒] {warning}")

    if args.ablate:
        conn2 = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
        conn2.row_factory = sqlite3.Row
        try:
            base_candidates, _ = chunk_candidates(conn2, strategy="auto")
            variants = ablation_runs(conn2, items, embedder, base_candidates, top_k=args.topk)
        finally:
            conn2.close()
        print("\n== 消融实验（同一份原文重新切开，候选不落库）==")
        positives = [item for item in items if item["category"] != "negative"]
        print_ablation_table(variants,
                             ids_all=[item["id"] for item in positives],
                             ids_test=[item["id"] for item in positives
                                       if item["split"] == "test"])
        if not args.no_report:
            report = {
                "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "kind": "ablation",
                "gold": {"path": args.gold, "version": gold.get("version"),
                         "items": len(gold["items"]), "selected_splits": splits},
                "database": {"path": db_path, "candidates": len(candidates)},
                "embedder": embedder.name,
                "budget": BUDGET,
                "bootstrap": {"rounds": BOOTSTRAP_ROUNDS, "seed": BOOTSTRAP_SEED},
                "gold_check": check,
                "ablation": variants,
            }
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(
                json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"\n完整结果已写入：{args.out}")
        return 0 if check["ok"] else 1

    queries = {item["id"]: item["query"] for item in gold["items"]}
    runs = []
    for scope in scopes:
        for repr_mode in repr_modes:
            runs.append((scope, repr_mode, harness.evaluate(
                items, candidates, repr_mode=repr_mode, top_k=args.topk, scope=scope,
                embedder=embedder)))

    print()
    print_main_table(runs)
    if args.by_category:
        print_category_tables(runs)
    if args.failures:
        print_failures(runs, queries, args.failures)

    strategy_runs = []
    if strategy_sets:
        print("\n== 切法对比（同一份原文重新切开，候选不落库）==")
        for strategy, (extra, rows) in strategy_sets.items():
            for row in rows:
                if row.get("error"):
                    print(f"  [跳过] 文档 {row['doc_id']}：{row['error']}")
            result = harness.evaluate(
                items, extra, repr_mode="title+content", top_k=args.topk,
                scope="doc", embedder=embedder)
            budget = budget_recall(items, extra, 500, embedder, top_k=args.topk)
            strategy_runs.append((STRATEGY_LABEL.get(strategy, strategy), extra, result, budget))
        print_strategy_table(strategy_runs)

    if not args.no_report:
        report = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "gold": {"path": args.gold, "version": gold.get("version"),
                     "items": len(gold["items"]), "selected_splits": splits,
                     "by_split": {split: sum(1 for i in gold["items"] if i["split"] == split)
                                  for split in harness.SPLITS}},
            "database": {"path": db_path, "candidates": len(candidates), "docs": docs},
            "embedder": embedder.name,
            "top_k": args.topk,
            "gold_check": check,
            "runs": [{"scope": scope, "repr_mode": repr_mode,
                      **{key: value for key, value in result.items() if key != "per_item"},
                      "misses": misses(result, queries)}
                     for scope, repr_mode, result in runs],
            "strategy_runs": [
                {"strategy": strategy, "chunks": len(extra),
                 "budget_500": {"recall": round(budget[0], 4), "chars": round(budget[1], 1)},
                 **{key: value for key, value in result.items() if key != "per_item"},
                 "misses": misses(result, queries)}
                for strategy, extra, result, budget in strategy_runs],
        }
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n完整结果已写入：{args.out}")
    return 0 if check["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
