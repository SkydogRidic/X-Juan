# -*- coding: utf-8 -*-
"""结构分析：文档有没有可用的标题结构、哪些段落是伪标题、章节怎么划分。

设计文档的调度规则写的是“标题覆盖率 ≥ 0.5”（标题块数 / 总块数）。但真实文档里
标题块占比不高——游览指南 30 个标题、59 个段落、6 张表，按块数算覆盖率 0.32——
按块数算，标题层级完整的文档也会被判成“没有结构”。所以这里改成看“标题下的正文
占全文多少”：标题覆盖率只作为画像特征输出，不参与调度。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.services.chunking.headers import skipped_columns
from app.services.chunking.ir import Block, DocumentIR
from app.services.textutil import split_sentences

# 真实标题“够用”的判定：至少 1 个标题，且标题下的正文占全部正文的 ≥ 50%。
# 达到这个比例就不再找伪标题，避免把有标题文档里的列表项误判成标题。
HEADING_TEXT_SHARE_MIN = 0.5

PSEUDO_HEADING_MAX_CHARS = 30     # 编号式伪标题的最大长度
TABLE_CAPTION_MAX_CHARS = 40      # 表格上方一行说明文字的最大长度
PSEUDO_LEVEL = 1                  # 伪标题在标题栈里的层级

# 没有标题样式的文档里，“一、”“（一）”“第一章”“1.”“1.2” 这类编号开头的短行当作标题
_PSEUDO_HEADING_RE = re.compile(
    r"(?:"
    r"[一二三四五六七八九十]+[、.．]"                  # 一、 二．
    r"|[（(][一二三四五六七八九十]+[）)]"               # （一）
    r"|第[一二三四五六七八九十百]+[章节部分篇讲条]"      # 第一章
    r"|\d+(?:\.\d+)*[、.．)）]"                        # 1. 1.2 3、 1)
    r")\s*\S")
# 以这些标点结尾的短行是句子，不是标题
_NOT_HEADING_END = "。！？!?；;，,、：:"


@dataclass
class Analysis:
    """一份文档的结构分析结果。"""

    real_headings: int = 0
    heading_share: float = 0.0      # 标题下正文占全文正文的比例
    pseudo: list[int] = field(default_factory=list)   # 伪标题块的下标（ir.blocks 下标）
    structure: str = "none"         # headings | pseudo_headings | paragraphs | none


@dataclass
class Section:
    """一个章节：标题路径 + 章节内的正文块与表格块。"""

    path: list[str] = field(default_factory=list)     # 标题栈；开头无标题的部分为空
    level: int = 0                  # 本章标题的层级；开头的“正文”为 0
    blocks: list[Block] = field(default_factory=list)
    tables: list[Block] = field(default_factory=list)
    terminal: bool = False          # 没有正文、也没有下级章节的“光杆标题”

    @property
    def title(self) -> str:
        return " · ".join(self.path) or "正文"


def analyze(ir: DocumentIR) -> Analysis:
    """判断文档结构，缓存于 IR 对象（解析、调度、切块会反复用到）。"""
    cached = getattr(ir, "_analysis", None)
    if cached is not None:
        return cached

    real_headings = ir.stats.get("headings", 0)
    total_chars = under_chars = 0
    for block in ir.blocks:
        if block.type == "heading":
            continue
        size = (sum(len(cell) for row in block.table for cell in row)
                if block.type == "table" and block.table else len(block.text))
        total_chars += size
        if block.section_path:
            under_chars += size
    heading_share = under_chars / total_chars if total_chars else 0.0
    has_real_structure = real_headings >= 1 and heading_share >= HEADING_TEXT_SHARE_MIN

    pseudo: list[int] = []
    if not has_real_structure:
        # 真实标题不足才找伪标题：编号式短行，或紧挨着表格上方的一行说明（表题）
        for index, block in enumerate(ir.blocks):
            if block.type != "paragraph" or "\n" in block.text:
                continue
            text = block.text.strip()
            numbered = (len(text) <= PSEUDO_HEADING_MAX_CHARS
                        and _PSEUDO_HEADING_RE.match(text) is not None
                        and not text.endswith(_NOT_HEADING_END))
            caption = (index + 1 < len(ir.blocks)
                       and ir.blocks[index + 1].type == "table"
                       and len(text) <= TABLE_CAPTION_MAX_CHARS
                       and not text.endswith(_NOT_HEADING_END))
            if numbered or caption:
                pseudo.append(index)

    text_blocks = ir.stats.get("paragraphs", 0) + ir.stats.get("list_items", 0)
    if has_real_structure:
        structure = "headings"
    elif pseudo:
        structure = "pseudo_headings"
    elif text_blocks >= 2:
        structure = "paragraphs"
    else:
        structure = "none"

    analysis = Analysis(real_headings, round(heading_share, 4), pseudo, structure)
    ir._analysis = analysis
    return analysis


def iter_sections(ir: DocumentIR, analysis: Analysis | None = None) -> list[Section]:
    """按标题栈切章节（真实标题与伪标题都算）。只返回会产出内容的章节。"""
    analysis = analysis or analyze(ir)
    pseudo = set(analysis.pseudo)
    stack: dict[int, str] = {}
    sections: list[Section] = []
    current = Section(path=[], level=0)

    for index, block in enumerate(ir.blocks):
        is_heading = block.type == "heading"
        if is_heading or index in pseudo:
            level = block.level if is_heading else PSEUDO_LEVEL
            sections.append(current)
            stack[level] = block.text.strip()
            for key in [k for k in stack if k > level]:
                del stack[key]
            current = Section(path=[stack[key] for key in sorted(stack)], level=level)
        elif block.type == "table":
            current.tables.append(block)
        else:
            current.blocks.append(block)
    sections.append(current)

    result: list[Section] = []
    for position, section in enumerate(sections):
        if section.blocks or section.tables:
            result.append(section)
            continue
        if not section.path:
            continue                    # 开头那段空的“正文”
        following = sections[position + 1] if position + 1 < len(sections) else None
        if following is None or following.level <= section.level:
            section.terminal = True     # 后面没有更深一级的章节：这是个光杆标题
            result.append(section)
    return result


def ir_atoms(ir: DocumentIR) -> list[tuple[str, str, str | None, bool]]:
    """原文原子，供覆盖率校验：标题（真实标题与伪标题）整行算一个；
    段落 / 列表项按句切；表格单元格按句切，并带上它所在列的表头。

    返回 (kind, text, header, skipped)：kind 为 "heading" / "text" / "cell"；
    skipped 表示这一列按设计就不单独成块（ID / 名称 / 整列一致的景区列），
    口径与表格切块共用 headers.skipped_columns。
    """
    pseudo = set(analyze(ir).pseudo)
    atoms: list[tuple[str, str, str | None, bool]] = []
    for index, block in enumerate(ir.blocks):
        if block.type == "heading" or index in pseudo:
            atoms.append(("heading", block.text.strip(), None, False))
        elif block.type == "table" and block.table:
            # 只有一行的表没有表头，整行都算数据（与 split_table 的口径一致）
            headers = block.table[0] if len(block.table) >= 2 else None
            data = block.table[1:] if headers is not None else block.table
            skipped = skipped_columns(headers, data) if headers is not None else set()
            for row in data:
                for column, cell in enumerate(row):
                    if not cell.strip():
                        continue
                    header = headers[column] if headers and column < len(headers) else None
                    atoms.extend(("cell", s, header, column in skipped)
                                 for s in split_sentences(cell))
        else:
            atoms.extend(("text", s, None, False) for s in split_sentences(block.text))
    return [atom for atom in atoms if atom[1]]
