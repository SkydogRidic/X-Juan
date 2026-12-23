# -*- coding: utf-8 -*-
"""校验层：切块不变量检查（设计文档 10.6）。任何策略产出块之后都要过这一遍。

passed 只看 error 级检查；warn 级（句中截断、过短的块、重复内容）只提示、不触发回退。
"""
from __future__ import annotations

import re

from app.services.chunking.ir import DocumentIR
from app.services.chunking.strategies import run_strategy
from app.services.chunking.structure import ir_atoms
from app.services.chunking.types import AUTO, ValidationReport
from app.services.textutil import split_clauses

COVERAGE_MIN = 0.99           # 原文覆盖率下限
TOO_SHORT_CHARS = 8           # 去掉标点后不足这么多字，算过短的块
COVERAGE_SAMPLE = 3           # 覆盖率详情里最多列几个未覆盖的原子
_SAMPLE_CHARS = 24
_SENTENCE_END = "。！？!?；;\n"


def validate_chunks(ir: DocumentIR, chunks, max_chars: int, pair: bool | None = None,
                    repeat=None, table_only: bool = False) -> ValidationReport:
    """检查一批块是否满足不变量。

    repeat：重新切一遍的函数，用来验证“同输入结果一致”；不传时按块的策略推断后重切。
    table_only：结构化资料只出表内块（表外文字按设计不进库），覆盖率不算表外文字。
    """
    max_chars = int(max_chars)
    chunks = list(chunks)
    lengths = [len(chunk.content) for chunk in chunks]
    summary = {
        "chunks": len(chunks),
        "max_chars": max(lengths, default=0),       # 实际最长的一块
        "avg_chars": round(sum(lengths) / len(lengths), 1) if lengths else 0.0,
        "min_chars": min(lengths, default=0),
        "limit": max_chars,                         # 块长上限
        "oversize": 0, "empty": 0, "duplicates": 0, "too_short": 0,
        "coverage": 0.0, "mid_sentence_cuts": 0, "without_title": 0,
    }
    checks: list[dict] = []
    issues: list[dict] = []

    def add(key: str, label: str, level: str, passed: bool, detail: str) -> None:
        checks.append({"key": key, "label": label, "passed": bool(passed),
                       "detail": detail, "level": level})

    # ---- 1 块长 ----
    oversize = [i for i, size in enumerate(lengths) if size > max_chars]
    summary["oversize"] = len(oversize)
    add("max_chars", f"单块不超过 {max_chars} 字", "error", not oversize,
        f"最长 {summary['max_chars']} 字" + (f"，第 {_seqs(oversize)} 块超长" if oversize else ""))

    # ---- 2 空块 / 重复 ----
    empty = [i for i, chunk in enumerate(chunks) if not chunk.content.strip()]
    seen: dict[str, list[int]] = {}
    for index, chunk in enumerate(chunks):
        if chunk.content.strip():
            seen.setdefault(chunk.content, []).append(index)
    groups = [indexes for indexes in seen.values() if len(indexes) > 1]
    summary["empty"] = len(empty)
    summary["duplicates"] = sum(len(indexes) - 1 for indexes in groups)
    if not chunks:
        add("nonempty", "至少产出一个知识块", "error", False, "没有产出任何知识块")
    else:
        add("nonempty", "无空块", "error", not empty,
            "" if not empty else f"第 {_seqs(empty)} 块正文为空")
    add("duplicates", "无重复内容的块", "warn", not groups,
        "" if not groups else "；".join(
            f"第 {_seqs(indexes)} 块内容相同：“{chunks[indexes[0]].content[:_SAMPLE_CHARS]}”"
            for indexes in groups[:COVERAGE_SAMPLE]))
    for indexes in groups:
        issues.append({"level": "warn", "code": "DUPLICATE", "seq": indexes[1],
                       "message": f"第 {_seqs(indexes)} 块内容相同：“{chunks[indexes[0]].content[:_SAMPLE_CHARS]}”",
                       "hint": "同一内容被切成了多块，或原文本身有重复；审核时保留一块即可"})

    # ---- 3 标题 ----
    untitled = [i for i, chunk in enumerate(chunks) if not (chunk.title or "").strip()]
    summary["without_title"] = len(untitled)
    add("title", "每块都有标题", "error", not untitled,
        "" if not untitled else f"第 {_seqs(untitled)} 块没有标题")

    # ---- 4 父文本 ----
    orphan = [i for i, chunk in enumerate(chunks)
              if chunk.parent_text and chunk.content not in chunk.parent_text]
    add("parent", "父文本包含正文", "error", not orphan,
        "" if not orphan else f"第 {_seqs(orphan)} 块的父文本里找不到正文")

    # ---- 5 过短的块（只提示）----
    for index, chunk in enumerate(chunks):
        substance = "".join(re.findall(r"\w", chunk.content))
        if not substance:
            message = f"第 {index + 1} 块只有点号、星号或空白，没有实际内容：“{chunk.content[:_SAMPLE_CHARS]}”"
        elif len(substance) < TOO_SHORT_CHARS:
            message = f"第 {index + 1} 块只有 {len(substance)} 个有效字符：“{chunk.content[:_SAMPLE_CHARS]}”"
        else:
            continue
        summary["too_short"] += 1
        issues.append({"level": "warn", "code": "TOO_SHORT", "seq": index,
                       "message": message, "hint": "内容过短或只是占位符，审核时建议下架"})

    # ---- 6 原文覆盖率 ----
    coverage, covered, total, missing = _coverage(ir, chunks, table_only=table_only)
    summary["coverage"] = round(coverage, 4)
    detail = f"覆盖率 {coverage:.1%}（{covered}/{total} 字）"
    if table_only:
        detail += "；结构化资料只统计表内内容"
    if missing:
        detail += "；未覆盖：" + "、".join(f"“{atom[:_SAMPLE_CHARS]}”" for atom in missing)
    add("coverage", f"原文句子覆盖率 ≥ {COVERAGE_MIN:.0%}", "error", coverage >= COVERAGE_MIN, detail)

    # ---- 7 边界 ----
    cuts = _mid_sentence_cuts(ir, chunks)
    summary["mid_sentence_cuts"] = len(cuts)
    add("boundary", "边界落在句末或换行", "warn", not cuts,
        "" if not cuts else f"第 {_seqs(cuts)} 块在句子中间断开")

    # ---- 8 可复现 ----
    again = repeat() if repeat is not None else _rechunk(
        ir, chunks, max_chars, pair, table_only=table_only)
    same = [_signature(c) for c in chunks] == [_signature(c) for c in again]
    add("deterministic", "同输入切块结果一致", "error", same,
        "" if same else "同样的输入切了两次，结果不一样")

    passed = all(check["passed"] for check in checks if check["level"] == "error")
    return ValidationReport(passed=passed, summary=summary, checks=checks, issues=issues)


# ---------------- 内部 ----------------

def _seqs(indexes: list[int], limit: int = 8) -> str:
    shown = "、".join(str(index + 1) for index in indexes[:limit])
    return shown + ("…" if len(indexes) > limit else "")


def _signature(chunk) -> tuple:
    return (chunk.title, chunk.content, chunk.parent_text, chunk.attraction_id,
            chunk.strategy, tuple(chunk.section_path), tuple(sorted(chunk.meta.items())))


def _covered_chars(atom: str, corpus: str) -> int:
    """原子整体找不到时，退一步按子句算：长句被子句边界拆开的，各子句分别算覆盖。"""
    if atom in corpus:
        return len(atom)
    return sum(len(clause) for clause in split_clauses(atom) if clause in corpus)


def _coverage(ir: DocumentIR, chunks, table_only: bool = False) -> tuple[float, int, int, list[str]]:
    """原文覆盖率 = 被覆盖原子的字数 / 全部原子的字数。

    正文原子（段落句子、单元格）要出现在某块的正文或标题里；标题原子（真实标题与
    伪标题）出现在标题、父文本或章节路径里即可。S2 把 ID 列、名称列、所属景区列的
    值写进了标题（或全表一致）而没有单独成块，这几列按设计算已覆盖。

    table_only：表外文字按设计不进库，不计入分母，否则覆盖率永远到不了 100%。
    """
    body_corpus = "\n".join([chunk.content for chunk in chunks] + [chunk.title for chunk in chunks])
    heading_corpus = "\n".join(
        "\n".join([chunk.title, chunk.parent_text, " · ".join(chunk.section_path)])
        for chunk in chunks)
    covered = total = 0
    missing: list[str] = []
    for kind, atom, header, skipped in ir_atoms(ir):
        size = len(atom)
        if table_only and kind == "text":
            continue                      # 表外文字不参与统计
        total += size
        if kind == "cell" and skipped:
            covered += size               # ID / 名称 / 整列一致的景区列：值在标题里，不进块
            continue
        got = _covered_chars(atom, body_corpus)
        if got < size and kind == "heading" and atom in heading_corpus:
            got = size
        covered += got
        if got < size and len(missing) < COVERAGE_SAMPLE:
            missing.append(atom)
    return (covered / total if total else 1.0), covered, total, missing


def _mid_sentence_cuts(ir: DocumentIR, chunks) -> list[int]:
    """文本块结尾既不是句末标点 / 换行，原文里后面又紧跟着内容 → 句中截断。"""
    full_text = ir.full_text
    cuts: list[int] = []
    for index, chunk in enumerate(chunks):
        if chunk.meta.get("kind", "text") != "text" or not chunk.content:
            continue
        if chunk.content[-1] in _SENTENCE_END:
            continue
        _, end = chunk.char_span
        if end > 0 and end < len(full_text) and full_text[end] != "\n":
            cuts.append(index)
    return cuts


def _rechunk(ir: DocumentIR, chunks, max_chars: int, pair: bool | None,
             table_only: bool = False):
    """没给 repeat 时，按这批块的策略推断当初用的是哪种切法，再切一遍。

    table_only 说明当初是按“结构化资料只出表内块”切的，重切时要用同一口径（doc_type）。
    """
    doc_type = "structured" if table_only else "long_doc"
    used = {chunk.strategy for chunk in chunks}
    if used == {"s0_fixed"}:
        strategy = "s0_fixed"
    elif used == {"s1_structure"}:
        strategy = "s1_structure"
    else:
        strategy = AUTO
    if pair is None:
        pair = not chunks or not str(chunks[0].version).endswith("/single")
    version = chunks[0].version if chunks else f"v1/{max_chars}/{'pair' if pair else 'single'}"
    return run_strategy(ir, strategy, max_chars, pair, version, doc_type=doc_type)
