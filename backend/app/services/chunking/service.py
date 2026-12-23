# -*- coding: utf-8 -*-
"""编排：解析 → 画像 → 调度 → 切块 → 校验（不通过就回退）。

管理端的预览、上传，以及评估脚本，都走 chunk_ir / chunk_upload 这两个入口，
保证“预览看到的块”和“落库的块”出自同一段代码、同一组参数。
"""
from __future__ import annotations

from app.config import get_config
from app.services.chunking.ir import DocumentIR, locate_chunks, parse
from app.services.chunking.profile import profile_document
from app.services.chunking.router import route
from app.services.chunking.strategies import run_strategy
from app.services.chunking.types import (
    AUTO, PIPELINE_VERSION, STRATEGY_ALIASES, STRATEGY_KEYS, STRATEGY_NAMES, ChunkPlan)
from app.services.chunking.validate import validate_chunks

MIN_MAX_CHARS = 20          # 再小就会把句子切得七零八落
_DEFAULT_MAX_CHARS = 500
# 回退链：字段级 → 结构 → 固定窗口。s0_fixed 是兜底，不再回退。
_FALLBACK = {AUTO: "s1_structure", "s2_table": "s1_structure", "s1_structure": "s0_fixed"}


def resolve_strategy(name: str) -> str:
    """auto / s0 / s1 / s2 / 完整键 → 规范名；非法抛 ValueError。"""
    key = str(name if name is not None else AUTO).strip().lower()
    key = STRATEGY_ALIASES.get(key, key)
    if key != AUTO and key not in STRATEGY_KEYS:
        raise ValueError(f"未知的切块策略：{name!r}，可选 auto / s0 / s1 / s2")
    return key


def version_label(max_chars: int, pair: bool) -> str:
    """chunking_version：切块代码版本 / 块长上限 / 是否句对合并，如 v1/500/pair。"""
    return f"{PIPELINE_VERSION}/{int(max_chars)}/{('pair' if pair else 'single')}"


def _check_max_chars(value) -> int:
    try:
        max_chars = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"max_chars 必须是整数：{value!r}") from None
    if max_chars < MIN_MAX_CHARS:
        raise ValueError(f"max_chars 不能小于 {MIN_MAX_CHARS}")
    return max_chars


def chunk_ir(ir: DocumentIR, doc_type: str = "long_doc", strategy: str = AUTO,
             max_chars: int = 500, pair: bool = True,
             skip_entity_columns: bool = True) -> ChunkPlan:
    """对已解析的 IR 切块。

    doc_type（long_doc / structured）只作记录：表格是否字段级由调度决定，两种类型走同一套规则。
    校验出现 error 时按回退链重切，routing 与 report 以最终结果为准。
    """
    if not isinstance(ir, DocumentIR):
        raise TypeError("chunk_ir 需要 DocumentIR，请先用 parse() 解析")
    requested = resolve_strategy(strategy)
    max_chars = _check_max_chars(max_chars)
    pair = bool(pair)
    version = version_label(max_chars, pair)
    profile = profile_document(ir)

    has_tables = any(block.type == "table" for block in ir.blocks)
    attempts: list[str] = []
    failures: list[tuple[str, list[str]]] = []
    mode = requested
    while True:
        attempts.append(mode)
        chunks = run_strategy(ir, mode, max_chars, pair, version, doc_type=doc_type,
                              skip_entity_columns=skip_entity_columns)
        locate_chunks(ir, chunks)
        # 结构化资料走 auto：只出表内块，覆盖率也只统计表内内容
        table_only = mode == AUTO and doc_type == "structured" and has_tables
        # 校验里的“可复现”检查会用同一种切法再切一遍做比对
        report = validate_chunks(
            ir, chunks, max_chars,
            repeat=lambda mode=mode: run_strategy(
                ir, mode, max_chars, pair, version, doc_type=doc_type,
                skip_entity_columns=skip_entity_columns),
            table_only=table_only)
        if report.passed or mode == "s0_fixed":
            break
        failures.append((mode, report.failed_labels()))
        mode = _FALLBACK[mode]

    fallback, note = None, ""
    if len(attempts) > 1:
        origin = "s2_table" if attempts[0] == AUTO else attempts[0]
        reason = "；".join(
            f"{STRATEGY_NAMES.get(mode, mode)}（{mode}）校验未通过：{'、'.join(labels) or '未知原因'}"
            for mode, labels in failures)
        fallback = {"from": origin, "to": mode, "chain": list(attempts), "reason": reason}
        note = f"校验未通过，按回退链改用 {STRATEGY_NAMES[mode]}；"

    counts = {key: sum(1 for chunk in chunks if chunk.strategy == key) for key in STRATEGY_KEYS}
    strategy_counts = {key: count for key, count in counts.items() if count}
    primary = next(key for key in STRATEGY_KEYS if counts[key] == max(counts.values())) if chunks else ""

    return ChunkPlan(
        format=ir.format, doc_type=doc_type,
        params={"max_chars": max_chars, "pair_sentences": pair},
        requested_strategy=requested, strategy=primary, strategy_counts=strategy_counts,
        version=version, ir=ir, profile=profile,
        routing=route(ir, profile, strategy=mode, note=note),
        chunks=chunks, report=report, fallback=fallback)


def chunk_upload(filename: str, data: bytes, doc_type: str = "long_doc", strategy: str = AUTO,
                 max_chars: int | None = None, pair: bool | None = None,
                 skip_entity_columns: bool = True) -> ChunkPlan:
    """解析上传的文件并切块。max_chars / pair 为 None 时取 config.yaml 的 chunking 配置。"""
    if max_chars is None or pair is None:
        section = getattr(get_config(), "chunking", None)
        max_chars = getattr(section, "max_chars", _DEFAULT_MAX_CHARS) if max_chars is None else max_chars
        pair = bool(getattr(section, "pair_sentences", True)) if pair is None else pair
    return chunk_ir(parse(filename, data), doc_type=doc_type, strategy=strategy,
                    max_chars=max_chars, pair=pair,
                    skip_entity_columns=skip_entity_columns)
