# -*- coding: utf-8 -*-
"""切块评估工具：金标查询集 × 候选知识块 → 检索指标。

与存储无关：候选由调用方提供（数据库里的行，或内存里刚切出来的块），这里只做
“编码 → 用线上同一套打分排序（retrieval.rank）→ 对照金标 → 汇总”。

指标定义
--------
每条查询先得到按分数降序的命中列表 hits。答案片段算被某个命中“覆盖”，当且仅当
该命中的正文（去掉空白后）包含这个片段。

- recall@k：前 k 个命中覆盖的答案片段数 / 这条查询的答案片段总数。
  单答案查询就是“前 k 里有没有正确答案”；多跳查询按覆盖比例算，不强行归到单块。
- answer@1：top-1 命中至少覆盖一个答案片段记 1，否则记 0。
- MRR：第一个带来覆盖的命中的名次 r 的倒数 1/r；前 top_k 个都没覆盖记 0。对查询取平均。
- nDCG@10：增益取 0/1——某个命中带来至少一个此前未被覆盖的答案片段记 1。
  DCG = Σ gain_j / log2(j+1)（j ≤ 10）；IDCG 是前 min(答案数, 10) 位全为 1 时的 DCG。
  增益不取“新覆盖的片段数”，是为了保证 DCG 不会超过 IDCG。
- 否定样本（资料里没有答案）不计入以上指标，单独报告 top1_score（最高命中分数的
  平均值）和判空率（线上 /ask 的筛选规则 retrieval.filter_for_answer 返回空的比例）。
"""
from __future__ import annotations

import json
import math
import re
from collections import OrderedDict
from pathlib import Path

from app.services.embedding import get_embedder
from app.services.retrieval import filter_for_answer, rank

GOLD_PATH = Path(__file__).with_name("gold.json")
SPLITS = ("train", "val", "test")
CATEGORIES = ("field", "showtime", "route", "prose", "multihop", "negative")
REPR_MODES = ("content", "title+content")
SCOPES = ("doc", "area")
KS = (1, 3, 5)
NDCG_K = 10
METRICS = ("recall@1", "recall@3", "recall@5", "mrr", "ndcg@10", "answer@1")

_WS_RE = re.compile(r"\s+")
_ITEM_KEYS = ("id", "split", "category", "area_id", "doc_ids", "query", "answers")


def squash(text: str | None) -> str:
    """去掉全部空白：金标片段与块正文的比对口径。"""
    return _WS_RE.sub("", text or "")


def _key(value) -> str:
    """文档 / 景区标识的统一比较口径（库里是整数，金标文件里也是整数，按字符串比）。"""
    return str(value)


def embed_text(candidate: dict, repr_mode: str = "title+content") -> str:
    """送去做向量的文本。

    content        只编码正文（旧做法）
    title+content  标题 + 换行 + 正文（标题里的实体名与字段名是指代消解的上下文）
    """
    if repr_mode == "title+content":
        title = (candidate.get("title") or "").strip()
        content = candidate.get("content") or ""
        return f"{title}\n{content}" if title else content
    if repr_mode == "content":
        return candidate.get("content") or ""
    raise ValueError(f"未知的表示方式: {repr_mode}")


def covered_by(text: str, answers: list[str]) -> list[int]:
    """正文 text 覆盖了 answers 里的哪几个（返回下标；answers 需已去空白）。"""
    squashed = squash(text)
    return [i for i, answer in enumerate(answers) if answer and answer in squashed]


def score_ranking(hits: list[dict], answers: list[str], ks=KS, ndcg_k: int = NDCG_K) -> dict:
    """对一条查询的命中列表（已按分数降序）算各项指标。answers 需已去空白。"""
    answers = [a for a in answers if a]
    total = len(answers)
    if not total:
        return {**{f"recall@{k}": 0.0 for k in ks}, "mrr": 0.0, "ndcg@10": 0.0, "answer@1": 0.0}

    depth = max(max(ks), ndcg_k)
    covered: set[int] = set()
    prefix: list[int] = []      # 第 j 个命中之后累计覆盖的片段数
    gains: list[int] = []       # 第 j 个命中的 0/1 增益
    first_rank = 0
    for position, hit in enumerate(hits[:depth], start=1):
        new = [i for i in covered_by(hit.get("content", ""), answers) if i not in covered]
        covered.update(new)
        prefix.append(len(covered))
        gains.append(1 if new else 0)
        if new and not first_rank:
            first_rank = position
        if len(covered) == total:
            break

    def covered_at(k: int) -> int:
        if not prefix:
            return 0
        return prefix[k - 1] if k <= len(prefix) else prefix[-1]

    dcg = sum(gain / math.log2(j + 1) for j, gain in enumerate(gains, start=1))
    idcg = sum(1.0 / math.log2(j + 1) for j in range(1, min(total, ndcg_k) + 1))
    out = {f"recall@{k}": round(covered_at(k) / total, 4) for k in ks}
    out["mrr"] = round(1.0 / first_rank, 4) if first_rank else 0.0
    out["ndcg@10"] = round(dcg / idcg, 4) if idcg else 0.0
    out["answer@1"] = float(gains[0]) if gains else 0.0
    return out


def aggregate(results: list[dict]) -> "OrderedDict[str, float | int]":
    """一组查询的指标平均值；n 为查询条数（调用方应先剔除否定样本）。"""
    out: OrderedDict[str, float | int] = OrderedDict()
    out["n"] = len(results)
    for metric in METRICS:
        values = [r[metric] for r in results if metric in r]
        out[metric] = round(sum(values) / len(values), 4) if values else 0.0
    return out


def load_gold(path=GOLD_PATH) -> dict:
    """读取并校验金标文件。结构不合法直接抛 ValueError，问题一次列全。"""
    path = Path(path)
    with open(path, "r", encoding="utf-8") as f:
        gold = json.load(f)
    if not isinstance(gold, dict) or not isinstance(gold.get("items"), list) or not gold["items"]:
        raise ValueError(f"金标文件结构不对（需要非空的 items 列表）: {path}")

    docs = (gold.get("corpus") or {}).get("docs") or {}
    doc_split = {_key(doc_id): meta.get("split") for doc_id, meta in docs.items()}
    problems: list[str] = []
    seen: set[str] = set()
    for item in gold["items"]:
        missing = [key for key in _ITEM_KEYS if key not in item]
        if missing:
            problems.append(f"条目缺少字段 {missing}: {item}")
            continue
        tag = f"[{item['id']}]"
        if item["id"] in seen:
            problems.append(f"{tag} id 重复")
        seen.add(item["id"])
        if item["split"] not in SPLITS:
            problems.append(f"{tag} split 取值不合法: {item['split']}")
        if item["category"] not in CATEGORIES:
            problems.append(f"{tag} category 取值不合法: {item['category']}")
        if not item["doc_ids"]:
            problems.append(f"{tag} doc_ids 为空")
        for doc_id in item["doc_ids"]:
            if _key(doc_id) not in doc_split:
                problems.append(f"{tag} 文档 {doc_id} 不在 corpus.docs 里")
            elif item["category"] != "negative" and doc_split[_key(doc_id)] != item["split"]:
                # 按文档划分：一条查询只能在自己的划分内的文档上找答案，否则就是泄漏
                problems.append(f"{tag} 文档 {doc_id} 属于 {doc_split[_key(doc_id)]}，与条目的 "
                                f"{item['split']} 不一致（跨划分泄漏）")
        if item["category"] == "negative":
            if item["answers"]:
                problems.append(f"{tag} 否定样本不应带答案")
        elif not item["answers"]:
            problems.append(f"{tag} 没有答案片段")
    if problems:
        raise ValueError("金标文件有问题：\n" + "\n".join(problems))
    return gold


def select_items(gold: dict, splits=None, categories=None) -> list[dict]:
    """按划分 / 类别挑出金标条目。参数为 None 表示不限。"""
    splits = set(splits) if splits else None
    categories = set(categories) if categories else None
    return [item for item in gold["items"]
            if (splits is None or item["split"] in splits)
            and (categories is None or item["category"] in categories)]


def in_scope(item: dict, candidate: dict, scope: str) -> bool:
    """候选块是否在这条查询的检索范围内。

    doc   该条查询所属文档的块（配合按文档划分：train 的查询不会在 val/test 文档上打分）
    area  与查询同一景区的全部块（和线上检索一致，候选更多、更接近真实难度）
    """
    if scope == "doc":
        return _key(candidate.get("doc_id")) in {_key(d) for d in item["doc_ids"]}
    if scope == "area":
        return _key(candidate.get("area_id")) == _key(item["area_id"])
    raise ValueError(f"未知的候选作用域: {scope}")


def summarize(records: list[dict]) -> dict:
    """一组查询的汇总：肯定样本取平均，否定样本另计。"""
    positive = [r for r in records if r["category"] != "negative"]
    negative = [r for r in records if r["category"] == "negative"]
    out = dict(aggregate(positive))
    if negative:
        out["negative"] = {
            "n": len(negative),
            "top1_score": round(sum(r["top1_score"] for r in negative) / len(negative), 4),
            "empty_rate": round(sum(1 for r in negative if r["empty"]) / len(negative), 4),
        }
    return out


def evaluate(items: list[dict], candidates: list[dict], repr_mode: str = "title+content",
             top_k: int = 20, scope: str = "doc", embedder=None) -> dict:
    """在给定候选块上评估一组金标查询。

    candidates 是 dict 列表，需含 doc_id / area_id / title / content（其余字段如
    attraction_id 会原样进入排序结果）。向量不读库，按 repr_mode 在内存里现算。
    返回 overall / by_split / by_category / by_split_category 四组汇总和 per_item 明细。
    """
    if scope not in SCOPES:
        raise ValueError(f"未知的候选作用域: {scope}")
    embedder = embedder or get_embedder()
    vectors = [embedder.encode(embed_text(c, repr_mode)) for c in candidates]

    pool_cache: dict[tuple, list[dict]] = {}
    per_item: list[dict] = []
    for item in items:
        cache_key = (scope, tuple(_key(d) for d in item["doc_ids"]), _key(item["area_id"]))
        pool = pool_cache.get(cache_key)
        if pool is None:
            pool = [dict(candidates[i], vector=vectors[i])
                    for i in range(len(candidates)) if in_scope(item, candidates[i], scope)]
            pool_cache[cache_key] = pool
        hits = rank(item["query"], pool, embedder=embedder, top_k=top_k, min_score=0.0)

        top1 = hits[0] if hits else None
        record = {"id": item["id"], "split": item["split"], "category": item["category"],
                  "n_answers": len(item["answers"]),
                  "top1_score": top1["score"] if top1 else 0.0,
                  "top1_chunk_id": top1["chunk_id"] if top1 else None,
                  "top1_title": top1["title"] if top1 else None,
                  "pool": len(pool)}
        if item["category"] == "negative":
            record["empty"] = not filter_for_answer(hits)
        else:
            record.update(score_ranking(hits, [squash(a) for a in item["answers"]]))
        per_item.append(record)

    def pick(split=None, category=None):
        return [r for r in per_item
                if (split is None or r["split"] == split)
                and (category is None or r["category"] == category)]

    return {
        "config": {"repr_mode": repr_mode, "top_k": top_k, "scope": scope,
                   "embedder": embedder.name},
        "overall": summarize(per_item),
        "by_split": {s: summarize(pick(split=s)) for s in SPLITS},
        "by_category": {c: summarize(pick(category=c)) for c in CATEGORIES},
        "by_split_category": {
            s: {c: summarize(pick(split=s, category=c)) for c in CATEGORIES} for s in SPLITS},
        "per_item": per_item,
    }


def check_gold(gold: dict, candidates: list[dict], max_chunks: int = 2,
               overlap: int = 6) -> dict:
    """用候选块自检金标。返回 ok / errors / warnings / stats。

    - error：答案片段在候选里根本找不到（永远无法召回）；
      或者只在该条查询所属文档之外的地方出现（doc_ids 写错，或内容跨文档重复）。
    - warning：一个片段出现在超过 max_chunks 个块里（辨识度低，按块数列出，人工复核）；
      否定样本的问句与某个候选有 overlap 字以上的连续重合（可能其实有答案）；
      片段不足 10 字。
    候选应给出全库的块，而不是只给某个划分的。
    """
    errors: list[dict] = []
    warnings: list[dict] = []
    texts = [(c, squash(c.get("content"))) for c in candidates]
    snippet_count = 0

    for item in gold["items"]:
        tag = item["id"]
        scoped = [(c, t) for c, t in texts if in_scope(item, c, "doc")]
        if item["category"] == "negative":
            query = squash(item["query"])
            grams = {query[i:i + overlap] for i in range(len(query) - overlap + 1)}
            for c, text in scoped:
                if any(gram in text for gram in grams):
                    warnings.append({"item": tag, "code": "negative_overlap",
                                     "chunk_id": c.get("id"), "chunk_title": c.get("title")})
                    break
            continue
        for answer in item["answers"]:
            snippet_count += 1
            squashed = squash(answer)
            if len(squashed) < 10:
                warnings.append({"item": tag, "code": "too_short", "answer": answer})
            in_doc = [c for c, t in scoped if squashed in t]
            anywhere = [c for c, t in texts if squashed in t]
            if not anywhere:
                errors.append({"item": tag, "code": "not_found", "answer": answer})
            elif not in_doc:
                errors.append({"item": tag, "code": "outside_docs", "answer": answer,
                               "found_in": [c.get("id") for c in anywhere]})
            elif len(in_doc) > max_chunks:
                warnings.append({"item": tag, "code": "ambiguous", "answer": answer,
                                 "chunks": [c.get("id") for c in in_doc]})

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "stats": {"items": len(gold["items"]), "answer_snippets": snippet_count,
                  "negative": sum(1 for i in gold["items"] if i["category"] == "negative")},
    }


def load_candidates(conn, doc_ids=None, status: str = "approved") -> list[dict]:
    """从库里读候选块（连接由调用方给，脚本里用只读连接）。

    只读基础列。数据层迁移后 knowledge_chunk 多出 chunking_version 列，此时只取
    文档当前版本（knowledge_doc.chunking_version）的块，与线上检索口径一致。
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(knowledge_chunk)")}
    sql = ("SELECT c.id, c.doc_id, c.area_id, c.attraction_id, c.title, c.content, c.seq "
           "FROM knowledge_chunk c")
    if "chunking_version" in columns:
        sql += (" JOIN knowledge_doc d ON d.id = c.doc_id "
                "AND d.chunking_version = c.chunking_version")
    clauses, params = ["c.status = ?"], [status]
    if doc_ids:
        clauses.append(f"c.doc_id IN ({','.join('?' * len(doc_ids))})")
        params.extend(doc_ids)
    sql += " WHERE " + " AND ".join(clauses) + " ORDER BY c.doc_id, c.seq, c.id"
    return [dict(row) for row in conn.execute(sql, params)]


def load_docs(conn) -> "OrderedDict[str, dict]":
    """库里的知识文档清单：文档 id（字符串）-> 名称、景区、类型、已审核块数。"""
    docs: OrderedDict[str, dict] = OrderedDict()
    for row in conn.execute(
            "SELECT id, area_id, name, doc_type FROM knowledge_doc ORDER BY id"):
        docs[_key(row[0])] = {"name": row[2], "area_id": row[1], "doc_type": row[3],
                              "chunks": 0}
    for chunk in load_candidates(conn):
        if _key(chunk["doc_id"]) in docs:
            docs[_key(chunk["doc_id"])]["chunks"] += 1
    return docs
