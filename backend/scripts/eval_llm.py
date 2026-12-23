# -*- coding: utf-8 -*-
"""在金标查询集上抽查答案生成的表现，用来判断提示词或模型的改动是好是坏。

用法（在 backend/ 目录下）：
    python scripts/eval_llm.py                            # test 划分每类 6 题 + 全部 12 条否定样本
    python scripts/eval_llm.py --per-category 10 --show    # 多抽一些，并逐条打印回答
    python scripts/eval_llm.py --no-report                 # 只打印，不写报告文件

会真实调用大模型（几十次请求）；未配置时直接退出，不发请求。
只读打开数据库，不写 qa_log；检索与作答走的是线上同一段代码。
逐条结果写到 eval/llm_report.json。

“有没有拒答”靠关键词判断，只是粗筛，结论以 --show 打印的回答为准。
模型输出带随机性（temperature > 0），两次运行的数字会有小幅出入。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from eval import harness  # noqa: E402
from app.config import get_config  # noqa: E402
from app.services.llm import generate_answer, is_configured, llm_info  # noqa: E402
from app.services.retrieval import retrieve_for_answer  # noqa: E402

# 回答里出现这些词，视为“模型说明资料里没有”。粗筛用，--show 可以逐条核对
REFUSAL = ("没有找到", "没找到", "找不到", "查不到", "没有查到", "没有专门", "没有针对", "没有收录",
           "未收录", "没有提到", "未提及", "没有说明", "没有介绍", "没有相关", "没有明确", "未明确",
           "没有提供", "不详")
MARKDOWN = re.compile(r"\*\*|^[\t ]*#{1,6}[\t ]|^[\t ]*[-*•][\t ]", re.MULTILINE)
CITATION = re.compile(r"\[(\d{1,2})\]")
LIST_ORDINAL = re.compile(r"^[\t ]*\d+[.、．)][\t ]*", re.MULTILINE)   # “1. ”这样的条目序号
NUMBER = re.compile(r"\d+(?::\d+)?")
# 带保留的回答至少这么长；比这短的“没找到”算整题拒答
CAVEATED_MIN_CHARS = 40


def sample(items: list[dict], per_category: int) -> list[dict]:
    """正例只取 test 划分、每类等间隔抽 per_category 条；否定样本一共 12 条，全要。

    train / val 留给调提示词时看，这样这里量到的是没见过的题。
    """
    chosen = []
    for category in harness.CATEGORIES:
        pool = [item for item in items if item["category"] == category]
        if category == "negative":
            chosen += pool
            continue
        pool = [item for item in pool if item["split"] == "test"]
        chosen += pool[::max(1, len(pool) // per_category)][:per_category]
    return chosen


def find_issues(answer: str, hits: list[dict]) -> list[str]:
    """回答的格式与依据有没有问题：每项都是机器能查的硬指标。"""
    issues = []
    if MARKDOWN.search(answer):
        issues.append("markdown")
    if any(int(number) > len(hits) for number in CITATION.findall(answer)):
        issues.append("citation_out_of_range")
    # 回答里的时间、价格等数字应当能在送给模型的资料里找到。按完整数字比对：
    # 用子串匹配的话，回答里的“4 场”会因为资料里有“1994”被当成有依据。
    # 数出来的数量（“共 4 场”）会被标出来，属于要人工看一眼、不一定是错的那种
    material = " ".join((hit.get("content") or "") + " " + (hit.get("parent_text") or "")
                        for hit in hits)
    material_numbers = set(NUMBER.findall(material))
    body = LIST_ORDINAL.sub("", CITATION.sub("", answer))
    missing = sorted({number for number in NUMBER.findall(body)
                      if number not in material_numbers})
    if missing:
        issues.append("number_not_in_material:" + ",".join(missing))
    return issues


def assess(db_uri: str, item: dict) -> dict:
    """一条查询走完“检索 → 生成”，记录回答与各项检查。每个线程各开一个只读连接。"""
    conn = sqlite3.connect(db_uri, uri=True)
    conn.row_factory = sqlite3.Row        # rank() 按列名取向量，需要 Row 而不是元组
    try:
        hits = retrieve_for_answer(conn, item["area_id"], item["query"])
    finally:
        conn.close()
    started = time.perf_counter()
    answer, model = generate_answer(item["query"], hits)
    refused = any(word in answer for word in REFUSAL)
    if item["category"] == "negative":
        outcome = "refused" if refused else "answered"
    elif not refused:
        outcome = "answered"
    else:
        outcome = "caveated" if len(answer) >= CAVEATED_MIN_CHARS else "refused"
    return {
        "id": item["id"], "category": item["category"], "area_id": item["area_id"],
        "query": item["query"], "answers": item["answers"],
        "answer": answer, "model": model, "outcome": outcome,
        "hits": len(hits), "hit_titles": [hit["title"] for hit in hits],
        "issues": find_issues(answer, hits),
        "latency_ms": round((time.perf_counter() - started) * 1000),
    }


def summarize(records: list[dict], info: dict) -> dict:
    negatives = [r for r in records if r["category"] == "negative"]
    positives = [r for r in records if r["category"] != "negative"]
    generated = [r for r in records if r["model"] != "extractive"]
    latencies = sorted(r["latency_ms"] for r in generated)
    kinds = sorted({issue.split(":")[0] for r in records for issue in r["issues"]})
    return {
        "model": info["model"],
        "items": len(records), "positives": len(positives), "negatives": len(negatives),
        # 没检索到块时根本不会调用模型，不算降级
        "no_hits": sum(1 for r in records if not r["hits"]),
        "fell_back": sum(1 for r in records if r["hits"] and r["model"] == "extractive"),
        "generated": len(generated),
        "latency_ms": {"median": statistics.median(latencies) if latencies else None,
                       "p90": latencies[int((len(latencies) - 1) * 0.9)] if latencies else None},
        "positive": {kind: sum(1 for r in positives if r["outcome"] == kind)
                     for kind in ("answered", "caveated", "refused")},
        "negative_refused": sum(1 for r in negatives if r["outcome"] == "refused"),
        "issues": {kind: sum(1 for r in records if any(issue.startswith(kind) for issue in r["issues"]))
                   for kind in kinds},
    }


def print_summary(summary: dict, info: dict) -> None:
    latency = summary["latency_ms"]
    print(f"模型 {summary['model']}（{info['api_base']}）  共 {summary['items']} 题："
          f"正例 {summary['positives']}，否定样本 {summary['negatives']}")
    print(f"模型作答 {summary['generated']} / {summary['items']}，"
          f"调用失败降级 {summary['fell_back']}，没检索到知识块 {summary['no_hits']}")
    if latency["median"] is not None:
        print(f"作答耗时：中位 {latency['median'] / 1000:.1f}s，P90 {latency['p90'] / 1000:.1f}s")
    positive = summary["positive"]
    print(f"正例：直接答出 {positive['answered']}，答出一部分并说明其余没找到 {positive['caveated']}，"
          f"整题说明没找到 {positive['refused']}")
    print(f"否定样本如实说明没找到：{summary['negative_refused']} / {summary['negatives']}")
    issues = summary["issues"]
    labels = {"markdown": "Markdown 残留", "citation_out_of_range": "引用角标越界",
              "number_not_in_material": "资料里找不到的数字（含数出来的数量，需人工核对）"}
    print("格式与依据：" + ("，".join(f"{labels.get(kind, kind)} {issues[kind]}"
                                 for kind in issues) or "未发现问题"))


def print_records(records: list[dict]) -> None:
    for r in records:
        print(f"\n[{r['id']}] {r['query']}  （{r['outcome']}，{r['latency_ms'] / 1000:.1f}s，"
              f"{r['hits']} 块{'，' + '；'.join(r['issues']) if r['issues'] else ''}）")
        print("  引用:", " | ".join(r["hit_titles"]))
        print("  回答:", r["answer"].replace("\n", "\n        "))


def main() -> int:
    parser = argparse.ArgumentParser(description="在金标查询集上抽查答案生成（只读库，会调用大模型）")
    parser.add_argument("--gold", default=str(harness.GOLD_PATH), help="金标文件路径")
    parser.add_argument("--db", default=None, help="数据库路径（默认取 config.yaml 的 app.db_path）")
    parser.add_argument("--per-category", type=int, default=6, metavar="N",
                        help="正例每个类别抽几条（只取 test 划分），默认 6")
    parser.add_argument("--workers", type=int, default=4, help="并发请求数，默认 4")
    parser.add_argument("--show", action="store_true", help="逐条打印回答与引用")
    parser.add_argument("--out", default=str(Path(ROOT) / "eval" / "llm_report.json"),
                        help="逐条结果写到这个 JSON 文件")
    parser.add_argument("--no-report", action="store_true", help="只打印，不写报告文件")
    args = parser.parse_args()

    info = llm_info()
    if not is_configured():
        print(f"[eval] {info['message']}；先运行 python scripts/check_llm.py 检查配置。")
        return 2
    items = sample(harness.select_items(harness.load_gold(args.gold)), args.per_category)
    db_uri = Path(args.db or get_config().app.db_path).resolve().as_uri() + "?mode=ro"
    print(f"抽到 {len(items)} 题，每类正例 {args.per_category} 条（test 划分），正在作答 ...", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        records = list(pool.map(lambda item: assess(db_uri, item), items))
    summary = summarize(records, info)
    print_summary(summary, info)
    if args.show:
        print_records(records)
    if args.out and not args.no_report:
        Path(args.out).write_text(json.dumps(
            {"summary": summary, "records": records}, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n逐条结果已写到 {args.out}")
    # 模型调用失败才返回 1；如实拒答、格式问题都不算失败，它们要人看 --show 的输出
    return 1 if summary["fell_back"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
