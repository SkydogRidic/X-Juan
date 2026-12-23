# -*- coding: utf-8 -*-
"""切块用的文本工具。

pair_sentences 沿用 lmam 分支 build_vector_db 的思路：按句切分后相邻两句合并，
让一个知识块自成一个语义单元，同时保留父段落用于上下文补充。

句的边界是句末标点（。！？；）或换行：没有标点的短行（路线、贴士列表）
各自成句，在换行处断开，而不是按字数硬切。
"""
from __future__ import annotations

import re

# 最小单元 = 一段文字 + 紧跟其后的句末标点或换行。分隔符留在单元末尾，
# 相邻单元拼进同一个块时，段落边界不会丢。
_UNIT_RE = re.compile(r"[^。！？!?；;\n]*(?:[。！？!?；;\n]+|$)")


def clean_text(text: str) -> str:
    text = (text or "").replace("　", " ").replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split_units(text: str) -> list[str]:
    """切出最小单元（句或行），单元末尾保留其分隔符；丢弃空白单元。"""
    return [unit for unit in _UNIT_RE.findall(text or "") if unit.strip()]


def split_sentences(text: str) -> list[str]:
    return [unit.strip() for unit in _split_units(text)]


def _group_units(units: list[str], pair: bool) -> list[list[str]]:
    """相邻两个单元成一组；pair=False 时每个单元自成一组。"""
    step = 2 if pair else 1
    return [units[i:i + step] for i in range(0, len(units), step)]


def pair_sentences(text: str, pair: bool = True) -> list[str]:
    out: list[str] = []
    for group in _group_units(_split_units(text), pair):
        merged = "".join(group)
        if merged.strip():
            out.append(merged.strip())
    return out


# 子句 = 一段文字 + 紧跟其后的逗号 / 顿号 / 冒号。单句超过块长上限时，先按它切，
# 尽量不让边界落在词中间。
_CLAUSE_RE = re.compile(r"[^，、：:,]*(?:[，、：:,]+|$)")


def split_clauses(text: str) -> list[str]:
    """把一句话切成子句，子句末尾保留其分隔符。"""
    return [clause.strip() for clause in _CLAUSE_RE.findall(text or "") if clause.strip()]


def _split_overlong(piece: str, max_chars: int) -> list[str]:
    """单个句（行）超过 max_chars：按子句装箱；子句本身仍超长的才按字数硬切。"""
    out: list[str] = []
    buffer = ""
    for clause in split_clauses(piece):
        if len(clause) > max_chars:
            if buffer:
                out.append(buffer)
                buffer = ""
            for i in range(0, len(clause), max_chars):
                out.append(clause[i:i + max_chars])
            continue
        if buffer and len(buffer) + len(clause) > max_chars:
            out.append(buffer)
            buffer = ""
        buffer += clause
    if buffer:
        out.append(buffer)
    return out


def cut_long(text: str, max_chars: int = 500, pair: bool = True) -> list[str]:
    """把一段文字切成不超过 max_chars 的块；优先按句子 / 行的边界。

    只有单个句（行）本身超过 max_chars 时才会继续切：先在逗号 / 顿号 / 冒号处切，
    子句仍超长才按字数硬切。
    """
    text = clean_text(text)
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    pieces: list[str] = []
    for group in _group_units(_split_units(text), pair):
        piece = "".join(group)
        if len(piece) > max_chars and len(group) > 1:
            # 句对合起来超长：拆回单句，避免从句子中间断开
            pieces.extend(group)
        else:
            pieces.append(piece)

    out: list[str] = []
    buffer = ""
    for piece in pieces:
        if len(piece.strip()) > max_chars:
            # 单句过长：先冲掉缓冲，再在逗号 / 顿号 / 冒号处切，仍超长的片段才硬切
            if buffer:
                out.append(buffer)
                buffer = ""
            out.extend(_split_overlong(piece.strip(), max_chars))
            continue
        if buffer and len(buffer) + len(piece) > max_chars:
            out.append(buffer)
            buffer = ""
        buffer += piece
    if buffer:
        out.append(buffer)
    return [piece.strip() for piece in out if piece.strip()]
