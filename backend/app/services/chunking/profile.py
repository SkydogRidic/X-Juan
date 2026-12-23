# -*- coding: utf-8 -*-
"""文档画像：结构与内容特征。只依赖 IR，不依赖原始格式，因此跨格式可比。"""
from __future__ import annotations

import re

from app.services.chunking.ir import DocumentIR
from app.services.chunking.structure import analyze
from app.services.textutil import split_sentences

# “键：值”形式的段落：冒号前是不超过 12 个字的短键
_FIELD_RE = re.compile(r"^\s*[^：:，。；,;\n]{1,12}[：:]")
_CJK_RE = re.compile(r"[一-鿿]")
# 叙事得分的两个信号：句子偏长、标点种类多
_NARRATIVE_SENTENCE_CHARS = 40
_NARRATIVE_PUNCT = "，。；：、！？"


def profile_document(ir: DocumentIR) -> dict:
    """章节级画像在调度里逐章使用；这里给出文档级特征，供调度与预览展示。"""
    analysis = analyze(ir)
    stats = ir.stats
    total = len(ir.blocks)
    headings = stats.get("headings", 0)
    tables = stats.get("tables", 0)
    list_items = stats.get("list_items", 0)
    paragraphs = [block.text for block in ir.blocks if block.type == "paragraph"]
    text_blocks = [block for block in ir.blocks if block.type in ("paragraph", "list")]

    sentences = [sentence for block in text_blocks for sentence in split_sentences(block.text)]
    mean_sentence = (sum(len(sentence) for sentence in sentences) / len(sentences)
                     if sentences else 0.0)
    punctuation = sum(1 for mark in _NARRATIVE_PUNCT if mark in ir.full_text) / len(_NARRATIVE_PUNCT)
    narrative = round(0.6 * min(1.0, mean_sentence / _NARRATIVE_SENTENCE_CHARS) + 0.4 * punctuation, 3)

    non_space = re.sub(r"\s+", "", ir.full_text)
    chars = stats.get("chars", 0)
    return {
        "format": ir.format,
        "chars": chars,
        "blocks": total,
        "headings": headings,
        "paragraphs": stats.get("paragraphs", 0),
        "tables": tables,
        "list_items": list_items,
        "heading_coverage": round(headings / total, 3) if total else 0.0,
        "table_ratio": round(tables / total, 3) if total else 0.0,
        "avg_para_chars": round(sum(len(p) for p in paragraphs) / len(paragraphs), 1) if paragraphs else 0.0,
        "field_ratio": (round(sum(1 for block in text_blocks if _FIELD_RE.match(block.text)) / len(text_blocks), 3)
                        if text_blocks else 0.0),
        "list_ratio": round(list_items / total, 3) if total else 0.0,
        "narrative_score": narrative,
        "cjk_ratio": round(len(_CJK_RE.findall(non_space)) / len(non_space), 3) if non_space else 0.0,
        "length_bucket": "short" if chars < 2000 else ("medium" if chars <= 20000 else "long"),
        "structure": analysis.structure,
    }
