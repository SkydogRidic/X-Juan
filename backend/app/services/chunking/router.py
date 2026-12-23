# -*- coding: utf-8 -*-
"""调度器 v1：规则。按章节决定文本块和表格各用哪种策略。

规则（auto）：
  * 章节里的表格一律走 s2_table——表格不能按字符流切；
  * 正文有标题层级、或识别出伪标题、或有段落结构 → s1_structure；否则 → s0_fixed。
管理员显式指定的策略是纯基线，供评估做对照，不受以上规则影响。
"""
from __future__ import annotations

from app.services.chunking.ir import DocumentIR
from app.services.chunking.profile import profile_document
from app.services.chunking.structure import analyze, iter_sections
from app.services.chunking.types import AUTO, STRATEGY_ALIASES, RoutingDecision


def route(ir: DocumentIR, profile: dict | None = None, strategy: str = AUTO,
          note: str = "") -> list[RoutingDecision]:
    """给出每个会产出内容的章节的切块决策。

    strategy 为 auto 或某个策略的规范名 / 简写；note 会加在每条理由的最前面
    （例如“校验未通过，按回退链改用 …”）。
    """
    profile = profile or profile_document(ir)
    key = str(strategy or AUTO).strip().lower()
    strategy = STRATEGY_ALIASES.get(key, key)
    analysis = analyze(ir)

    headings = profile.get("headings", 0)
    share = round(analysis.heading_share * 100)
    structure_reason = {
        "headings": f"真实标题 {headings} 个、标题下正文占全文 {share}%",
        "pseudo_headings": f"没有标题样式，识别出伪标题 {len(analysis.pseudo)} 个",
        "paragraphs": f"没有标题，全文 {profile.get('paragraphs', 0) + profile.get('list_items', 0)} 个段落",
        "none": "整篇没有可依的分段结构",
    }[analysis.structure]
    text_strategy = "s1_structure" if analysis.structure in ("headings", "pseudo_headings", "paragraphs") else "s0_fixed"

    decisions: list[RoutingDecision] = []
    for section in iter_sections(ir, analysis):
        paragraphs, tables = len(section.blocks), len(section.tables)

        if strategy == "s0_fixed":
            decision = RoutingDecision(
                section.title, "s0_fixed", None,
                "管理员指定 s0_fixed：整篇当纯文本按固定窗口切分，不看结构")
        elif strategy == "s1_structure":
            decision = RoutingDecision(
                section.title, "s1_structure", None,
                "管理员指定 s1_structure：按结构切分" + ("；表格只按行切，不做字段级" if tables else ""))
        else:
            table_strategy = "s2_table" if tables else None
            if strategy == "s2_table":
                head = "管理员指定 s2_table：表格按字段级切分；"
            else:
                head = ""
            if paragraphs:
                decision = RoutingDecision(
                    section.title, text_strategy, table_strategy,
                    f"{head}{structure_reason} → 正文 {text_strategy}"
                    + (f"；表格 {tables} 张 → s2_table" if tables else ""))
            else:
                decision = RoutingDecision(
                    section.title, "s2_table", table_strategy,
                    f"{head}本章只有表格（{tables} 张）→ s2_table")
        if note:
            decision.reason = note + decision.reason
        decisions.append(decision)
    return decisions
