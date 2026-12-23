# -*- coding: utf-8 -*-
"""策略库（课程范围）：S0 固定 / 递归、S1 结构感知、S2 表格 / 字段级。

每个策略都是“IR + 参数 → list[Chunk]”，输出同一种契约；
调度器只决定每个章节用哪种策略，不关心策略内部怎么切。
"""
from __future__ import annotations

import re

from app.services.chunking.headers import (
    map_entity_columns, skipped_columns)
from app.services.chunking.ir import (
    DocumentIR, Block, record_text, row_text, split_table)
from app.services.chunking.structure import Section, analyze, iter_sections
from app.services.chunking.types import AUTO, Chunk
from app.services.textutil import cut_long

FIXED_TITLE = "正文"              # S0 不看结构，标题统一叫“正文”
PARENT_LIMIT = 2000               # 父文本的最大长度；超出只取包含本块的那一段
PSEUDO_TITLE_MAX_CHARS = 40       # txt / md 首行不超过这个长度、后面还有内容时，首行当伪标题
WIDE_TABLE_MIN_COLS = 4           # ≥ 4 列算宽表，S2 按字段切
ROW_KEY_MAX_CHARS = 40            # 行块标题里键的最大长度
ENTITY_FALLBACK_MAX_CHARS = 20    # 没有 ID / 名称列时，首列不超过这个长度的值当实体名

# 有段落结构、或标题（真实 / 伪标题）可依时，正文走 S1；否则走 S0
_STRUCTURED = ("headings", "pseudo_headings", "paragraphs")


def _chunk(title: str, content: str, parent: str, strategy: str, version: str,
           path: list[str], *, attraction_id: str | None = None, kind: str = "text",
           **meta) -> Chunk:
    return Chunk(title=title, content=content, parent_text=parent,
                 attraction_id=attraction_id, strategy=strategy, version=version,
                 section_path=list(path or []), meta={"kind": kind, **meta})


def _window(text: str, piece: str, limit: int) -> str:
    """text 不超过 limit 就原样返回；太长只取包含 piece 的那一段，保证父文本包含正文。"""
    if len(text) <= limit:
        return text
    if len(piece) > limit:
        return piece
    start = text.find(piece)
    start = 0 if start < 0 else min(start - (limit - len(piece)) // 2, len(text) - limit)
    return text[max(0, start):max(0, start) + limit]


def _section_parent(title: str, body: str, piece: str) -> str:
    """父文本 = 节标题 + 全节正文；正文太长时取窗口。"""
    budget = PARENT_LIMIT - len(title) - 1
    return title + "\n" + _window(body, piece, budget) if budget > 0 else piece


def _row_key(headers, cells, id_column, name_column, number: int) -> str:
    """行块的键：优先“ID 名称”，其次首列的短值，再不行用“第N行”。"""
    key = " ".join(cells[i] for i in (id_column, name_column)
                   if i is not None and i < len(cells) and cells[i])
    if not key:
        first = next((value for value in cells if value), "")
        key = first if 0 < len(first) <= ENTITY_FALLBACK_MAX_CHARS else f"第{number}行"
    return key if len(key) <= ROW_KEY_MAX_CHARS else key[:ROW_KEY_MAX_CHARS] + "…"


# ---------------- S0 固定 / 递归 ----------------

def fixed_chunks(text: str, max_chars: int, version: str) -> list[Chunk]:
    """整段文字当纯文本：按“段落 / 行 → 句 → 子句 → 字符”递归切分，装箱到 max_chars。

    不做句对合并、不重叠、不看结构；是所有策略的兜底，也是评估用的对照基线。
    """
    return [_chunk(FIXED_TITLE, piece, _window(text, piece, PARENT_LIMIT),
                   "s0_fixed", version, [])
            for piece in cut_long(text, max_chars, pair=False)]


# ---------------- 表格 ----------------

def _cell_chunks(block: Block, section: Section, headers: list[str], data: list[list[str]],
                 id_column, name_column, max_chars: int, pair: bool, version: str,
                 table_index: int, skip_entity_columns: bool = True) -> list[Chunk]:
    """S2 宽表：每个非空单元格一块；ID / 名称 / 取值全表一致的所属景区列不单独成块。

    ID 与名称的值已进标题；所属景区列整列相同时单独成块只会制造重复的噪声块，
    逐行不同时照常成块。
    """
    # skip_entity_columns=False 是消融开关：把 ID / 名称 / 景区列也逐格切成块，
    # 用来量化“实体列不进块”这条设计的收益
    entity_columns = skipped_columns(headers, data) if skip_entity_columns else set()
    out: list[Chunk] = []
    for number, cells in enumerate(data, start=1):
        entity_id = cells[id_column] if id_column is not None else ""
        name = cells[name_column] if name_column is not None else ""
        if not name and cells and len(cells[0]) <= ENTITY_FALLBACK_MAX_CHARS:
            name = cells[0]                      # 没有 ID / 名称列：首列的短值当实体名
        label = " ".join(part for part in (entity_id, name) if part) or f"第{number}行"
        parent = row_text(headers, cells)        # 整行“表头：值；…”，给出这一条记录的全貌
        for column, (header, value) in enumerate(zip(headers, cells)):
            if not value or column in entity_columns:
                continue
            for piece in cut_long(value, max_chars, pair):
                out.append(_chunk(
                    f"{label} · {header}", piece, parent, "s2_table", version, section.path,
                    attraction_id=entity_id or None, kind="cell",
                    field=header, entity=label, row=number, table=table_index))
    return out


def _row_chunks(section: Section, headers, data: list[list[str]], id_column, name_column,
                strategy: str, max_chars: int, pair: bool, version: str,
                table_index: int) -> list[Chunk]:
    """按行切块：一行展开成“表头：值；表头：值”，整块标题 = 章节标题 · 键。

    窄表、没有表头的单行表都这样切；S1 之下的宽表也只切到行。
    """
    prefix = section.title + "\n" if section.path else ""    # 章节标题作为表格的上下文
    out: list[Chunk] = []
    for number, cells in enumerate(data, start=1):
        if headers is None:                      # 只有一行的表格：没有表头，整行当一条记录
            text = record_text(cells)
        else:
            text = row_text(headers, cells)
        if not text:
            continue
        key = _row_key(headers or [], cells, id_column, name_column, number)
        # 行块也带上景点 ID：一份文件里有多个景区的表时，落库层靠它把块分回各景区
        entity_id = (cells[id_column]
                     if id_column is not None and id_column < len(cells) else "")
        title = f"{section.title} · {key}" if section.title and key != section.title else section.title
        for piece in cut_long(text, max_chars, pair):   # 超长行在“表头：”处再切，不按字符硬切
            out.append(_chunk(title, piece, prefix + text, strategy, version, section.path,
                              attraction_id=entity_id or None,
                              kind="row", row=number, table=table_index))
    return out


def table_chunks(block: Block, section: Section, *, mode: str, max_chars: int, pair: bool,
                 version: str, table_index: int = 0,
                 skip_entity_columns: bool = True) -> list[Chunk]:
    """一张表格的切块。mode="s2_table" 时宽表按字段切；其余情况（含 S1）按行切。"""
    headers, data = split_table(block.table or [])
    if not data:
        return []
    id_column, name_column = (map_entity_columns(headers) if headers is not None
                              else (None, None))
    wide = headers is not None and len(headers) >= WIDE_TABLE_MIN_COLS
    if mode == "s2_table" and wide:
        return _cell_chunks(block, section, headers, data, id_column, name_column,
                            max_chars, pair, version, table_index, skip_entity_columns)
    return _row_chunks(section, headers, data, id_column, name_column,
                       mode, max_chars, pair, version, table_index)


# ---------------- S1 结构感知 ----------------

def _heading_chunk(section: Section, strategy: str, version: str) -> Chunk:
    """光杆标题（下面没有正文、也没有子章节）：标题文字自己成一块，不丢内容。"""
    content = "\n".join(section.path)
    return _chunk(section.title, content, section.title + "\n" + content,
                  strategy, version, section.path)


def _section_text_chunks(section: Section, max_chars: int, pair: bool, version: str) -> list[Chunk]:
    """按标题分节：节内正文按句配对装箱；块标题 = 标题路径，父文本 = 节标题 + 全节正文。"""
    body = "\n".join(block.text for block in section.blocks)
    if not body:
        return [_heading_chunk(section, "s1_structure", version)] if section.terminal else []
    return [_chunk(section.title, piece, _section_parent(section.title, body, piece),
                   "s1_structure", version, section.path)
            for piece in cut_long(body, max_chars, pair)]


def _paragraph_text_chunks(section: Section, max_chars: int, pair: bool, version: str) -> list[Chunk]:
    """没有标题的 txt / md：逐段切块（沿用旧逻辑）。每段独立成块，不跨空行合并。

    首行不超过 40 字且后面还有内容时，首行当这一段的伪标题。
    """
    out: list[Chunk] = []
    for block in section.blocks:
        lines = [line.strip() for line in block.text.splitlines() if line.strip()]
        if len(lines) > 1 and len(lines[0]) <= PSEUDO_TITLE_MAX_CHARS:
            path, body = [lines[0]], "\n".join(lines[1:])
        else:
            path, body = [], block.text
        for piece in cut_long(body, max_chars, pair):
            out.append(_chunk(path[0] if path else FIXED_TITLE, piece,
                              _window(block.text, piece, PARENT_LIMIT),
                              "s1_structure", version, path))
    return out


# ---------------- 入口 ----------------

def run_strategy(ir: DocumentIR, strategy: str, max_chars: int, pair: bool,
                 version: str, doc_type: str = "long_doc",
                 skip_entity_columns: bool = True) -> list[Chunk]:
    """按策略切整份文档。

    s0_fixed：整篇当纯文本（表格已展开成文本行），完全不看结构；
    s1_structure：按结构切，表格只到“行”一级；
    auto / s2_table：表格字段级，正文有结构走 s1_structure、没有结构走 s0_fixed。

    doc_type="structured"（资料的主体是表格）且文档里确实有表格时，auto 只出表内的块：
    表外的文字是数据集说明一类的抬头，不是知识。显式指定的策略是对照基线，仍覆盖全文。
    """
    if strategy == "s0_fixed":
        return fixed_chunks(ir.full_text, max_chars, version)

    analysis = analyze(ir)
    sections = iter_sections(ir, analysis)
    if strategy == "s1_structure":
        text_mode = table_mode = "s1_structure"
    else:
        text_mode = "s1_structure" if analysis.structure in _STRUCTURED else "s0_fixed"
        table_mode = "s2_table"
    # txt / md 且没有任何标题：逐段切块；docx 即使没有标题也把整节正文装箱
    paragraph_mode = (text_mode == "s1_structure" and ir.format in ("txt", "md")
                      and analysis.structure in ("paragraphs", "none"))
    # 结构化资料（主体是表格）走 auto 时，表外文字不进知识库
    table_only = (strategy == AUTO and doc_type == "structured"
                  and any(block.type == "table" for block in ir.blocks))

    out: list[Chunk] = []
    table_index = 0
    for section in sections:
        if table_only:
            pass                        # 只出表内的块；章节标题仍随表格进 section_path
        elif text_mode == "s0_fixed":
            text = "\n".join(block.text for block in section.blocks)
            if text:
                out.extend(fixed_chunks(text, max_chars, version))
            elif section.terminal:
                out.append(_heading_chunk(section, "s0_fixed", version))
        elif paragraph_mode:
            out.extend(_paragraph_text_chunks(section, max_chars, pair, version))
        else:
            out.extend(_section_text_chunks(section, max_chars, pair, version))
        for block in section.tables:
            table_index += 1
            if table_mode is not None:
                out.extend(table_chunks(block, section, mode=table_mode, max_chars=max_chars,
                                        pair=pair, version=version, table_index=table_index,
                                        skip_entity_columns=skip_entity_columns))
    return out
