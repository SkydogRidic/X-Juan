# -*- coding: utf-8 -*-
"""统一中间表示（IR）：任意格式 → 块流 + 标题路径 + 表格 + 字符偏移。

策略只依赖 IR、不依赖原始格式，因此可以跨格式复用，也能在同一段代码上比较。
full_text 是“规范化全文”：各块文本按顺序用换行连接，表格展开成文本行
（表头一行，数据每行一条“表头：值；表头：值”）。块与知识块的 char_span 都以它为坐标系。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from app.services.textutil import clean_text, split_sentences

DOCX_FORMATS = (".docx",)
MARKDOWN_FORMATS = (".md", ".markdown")
TEXT_FORMATS = (".txt", ".text")

# Word 标题样式：Heading 1 / 标题 1 …
_HEADING_STYLE_RE = re.compile(r"^(?:Heading|标题)\s*(\d)", re.IGNORECASE)
# 目录、页眉页脚一类的噪声样式：目录页的条目只是重复的标题，不该进知识库
_NOISE_STYLE_PREFIXES = ("toc", "header", "footer", "目录", "页眉", "页脚")
_LIST_STYLE_PREFIXES = ("list paragraph", "list bullet", "list number", "列表")

_MD_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_MD_LIST_RE = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+(.*)$")
_MD_HR_RE = re.compile(r"^ {0,3}([-*_])(\s*\1){2,}\s*$")
_MD_SEP_CELL_RE = r":?-+:?"
_MD_SEPARATOR_RE = re.compile(
    r"^\s*\|?\s*" + _MD_SEP_CELL_RE + r"\s*(\|\s*" + _MD_SEP_CELL_RE + r"\s*)*\|?\s*$")


@dataclass
class Block:
    """文档流里的一个块。"""

    type: str            # heading | paragraph | list | table
    text: str            # 段落文本；表格为空串
    level: int = 0       # 标题层级；非标题为 0
    char_span: tuple[int, int] = (0, 0)   # 在 DocumentIR.full_text 中的 [start, end)
    section_path: list[str] = field(default_factory=list)
    table: list[list[str]] | None = None  # type=table 时的单元格（第一行为表头）
    meta: dict = field(default_factory=dict)


@dataclass
class DocumentIR:
    """一份文档的统一中间表示。空文档也是合法 IR（0 块）。"""

    format: str          # docx | md | txt
    blocks: list[Block] = field(default_factory=list)
    full_text: str = ""
    stats: dict = field(default_factory=dict)   # headings, paragraphs, tables, list_items, chars, title


# ---------------- 对外入口 ----------------

def parse(filename: str, data: bytes) -> DocumentIR:
    """按扩展名解析 .docx / .md / .txt；其他格式抛 ValueError。"""
    suffix = Path(filename or "").suffix.lower()
    if suffix in DOCX_FORMATS:
        return _parse_docx(data)
    if suffix in MARKDOWN_FORMATS:
        return _parse_markdown(_decode(data))
    if suffix in TEXT_FORMATS:
        return _parse_text(_decode(data))
    raise ValueError(f"暂不支持 {suffix or '无扩展名'} 文件，仅支持 .docx / .md / .txt")


def split_table(table: list[list[str]]) -> tuple[list[str] | None, list[list[str]]]:
    """拆出 (表头, 数据行)。只有一行的表格没有表头，整行当一条记录。"""
    if len(table) >= 2:
        return table[0], table[1:]
    return None, list(table)


def row_text(headers: list[str], cells: list[str]) -> str:
    """一行表格展开成文本：“表头：值；表头：值”，空单元格略过。"""
    return "；".join(f"{header}：{value}" for header, value in zip(headers, cells) if value)


def record_text(cells: list[str]) -> str:
    """没有表头的一行：“值；值”。"""
    return "；".join(value for value in cells if value)


def block_lines(block: Block) -> list[str]:
    """块在 full_text 里占的文本行。"""
    if block.type == "table" and block.table:
        headers, data = split_table(block.table)
        lines = ["；".join(headers)] if headers is not None else []
        lines.extend(row_text(headers, cells) if headers is not None else record_text(cells)
                     for cells in data)
        return lines
    return [block.text]


# ---------------- 文本解码 ----------------

def _decode(data: bytes) -> str:
    """UTF-8 优先；中文 Windows 上常见的 GBK / GB18030 文件也能读，不留乱码。"""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


# ---------------- docx ----------------

def _docx_table_rows(table) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.rows:
        values: list[str] = []
        previous_tc = None
        for cell in row.cells:
            # 横向合并的单元格会被 python-docx 按跨度重复读出：同一个单元格只保留第一格
            same_cell = getattr(cell, "_tc", None) is not None and cell._tc is previous_tc
            values.append("" if same_cell else clean_text(cell.text))
            previous_tc = getattr(cell, "_tc", None)
        if any(values):
            rows.append(values)
    return _normalize_table(rows)


def _parse_docx(data: bytes) -> DocumentIR:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    try:
        document = docx.Document(BytesIO(data))
    except Exception as exc:  # 不是合法的 docx（损坏、其实是别的格式…）
        raise ValueError(f"docx 无法解析：{exc}") from exc

    blocks: list[Block] = []
    title = ""
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = clean_text(paragraph.text)
            if not text:
                continue
            style = (paragraph.style.name if paragraph.style is not None else "") or ""
            style_lower = style.lower()
            if style_lower == "title":
                title = title or text       # 文档大标题只记入 stats，不作为正文块
                continue
            if style_lower.startswith(_NOISE_STYLE_PREFIXES):
                continue
            match = _HEADING_STYLE_RE.match(style)
            if match:
                blocks.append(Block("heading", text, level=int(match.group(1)),
                                    meta={"style": style}))
            elif style_lower.startswith(_LIST_STYLE_PREFIXES):
                blocks.append(Block("list", text, meta={"style": style}))
            else:
                blocks.append(Block("paragraph", text, meta={"style": style}))
        elif tag == "tbl":
            rows = _docx_table_rows(Table(child, document))
            if rows:
                blocks.append(Block("table", "", table=rows))
    return _finalize("docx", blocks, title)


# ---------------- markdown ----------------

def _split_md_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line)]


def _is_md_table_start(lines: list[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    if "|" not in lines[index] or "|" not in lines[index + 1]:
        return False
    return bool(_MD_SEPARATOR_RE.match(lines[index + 1]))


def _starts_md_block(line: str, next_line: str) -> bool:
    """这一行是否另起一个块（标题 / 围栏 / 分隔线 / 列表 / 引用 / 表格）。"""
    return bool(
        _MD_HEADING_RE.match(line) or _MD_FENCE_RE.match(line) or _MD_HR_RE.match(line)
        or _MD_LIST_RE.match(line) or line.strip().startswith(">")
        or _is_md_table_start([line, next_line], 0))


def _parse_markdown(text: str) -> DocumentIR:
    lines = text.splitlines()
    blocks: list[Block] = []
    index, total = 0, len(lines)
    while index < total:
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            index += 1
            continue

        fence = _MD_FENCE_RE.match(line)
        if fence:
            marker = fence.group(1)
            code: list[str] = []
            index += 1
            while index < total and not lines[index].strip().startswith(marker):
                code.append(lines[index])
                index += 1
            index += 1                  # 跳过结束围栏；没有结束围栏时就到文末
            body = clean_text("\n".join(code))
            if body:
                blocks.append(Block("paragraph", body, meta={"code": True}))
            continue

        heading = _MD_HEADING_RE.match(line)
        if heading:
            blocks.append(Block("heading", clean_text(heading.group(2)),
                                level=len(heading.group(1))))
            index += 1
            continue

        if _is_md_table_start(lines, index):
            rows = [_split_md_row(line)]
            index += 2                  # 跳过表头与分隔行
            while index < total and lines[index].strip() and "|" in lines[index]:
                rows.append(_split_md_row(lines[index]))
                index += 1
            blocks.append(Block("table", "", table=_normalize_table(rows)))
            continue

        if _MD_HR_RE.match(line):
            index += 1
            continue

        if stripped.startswith(">"):     # 引用块：去掉 “>”，按段落处理
            quoted: list[str] = []
            while index < total and lines[index].strip().startswith(">"):
                quoted.append(lines[index].strip()[1:].strip())
                index += 1
            body = clean_text("\n".join(part for part in quoted if part))
            if body:
                blocks.append(Block("paragraph", body, meta={"quote": True}))
            continue

        item = _MD_LIST_RE.match(line)
        if item:
            indent, marker, body = item.group(1), item.group(2), item.group(3)
            depth = indent.count("\t") * 2 + len(indent.replace("\t", "")) // 2
            index += 1
            # 缩进的续行属于当前列表项
            while (index < total and lines[index].strip()
                   and lines[index][:1] in (" ", "\t")
                   and not _MD_LIST_RE.match(lines[index])
                   and not _starts_md_block(lines[index], lines[index + 1] if index + 1 < total else "")):
                body += "\n" + lines[index].strip()
                index += 1
            blocks.append(Block("list", clean_text(body),
                                meta={"ordered": marker[0].isdigit(), "depth": depth}))
            continue

        paragraph = [stripped]           # 普通段落：到空行或下一个块为止
        index += 1
        while (index < total and lines[index].strip()
               and not _starts_md_block(lines[index], lines[index + 1] if index + 1 < total else "")):
            paragraph.append(lines[index].strip())
            index += 1
        blocks.append(Block("paragraph", clean_text("\n".join(paragraph))))

    return _finalize("md", blocks)


# ---------------- txt ----------------

def _parse_text(text: str) -> DocumentIR:
    parts = (clean_text(part) for part in re.split(r"\n\s*\n", text or ""))
    blocks = [Block("paragraph", part) for part in parts if part]
    return _finalize("txt", blocks)


# ---------------- 收尾 ----------------

def _normalize_table(rows: list[list[str]]) -> list[list[str]]:
    """补齐参差不齐的行；空表头按“列N”命名。

    只有一行的表格没有表头（整行都是数据），不能凭空补出“列2”写进正文。
    """
    if not rows:
        return rows
    width = max(len(row) for row in rows)
    normalized = [list(row) + [""] * (width - len(row)) for row in rows]
    if len(normalized) >= 2:
        normalized[0] = [value or f"列{i + 1}" for i, value in enumerate(normalized[0])]
    return normalized


def _finalize(fmt: str, blocks: list[Block], title: str = "") -> DocumentIR:
    texts = ["\n".join(block_lines(block)) for block in blocks]
    full_text = "\n".join(texts)
    position = 0
    stack: dict[int, str] = {}
    for block, text in zip(blocks, texts):
        block.char_span = (position, position + len(text))
        position += len(text) + 1
        if block.type == "heading":
            stack[block.level] = block.text
            for key in [k for k in stack if k > block.level]:
                del stack[key]
            block.section_path = []
            continue
        block.section_path = [stack[key] for key in sorted(stack)]

    stats = {
        "headings": sum(1 for b in blocks if b.type == "heading"),
        "paragraphs": sum(1 for b in blocks if b.type == "paragraph"),
        "tables": sum(1 for b in blocks if b.type == "table"),
        "list_items": sum(1 for b in blocks if b.type == "list"),
        "chars": len(re.sub(r"\s+", "", full_text)),
        "title": title,
    }
    return DocumentIR(format=fmt, blocks=blocks, full_text=full_text, stats=stats)


# ---------------- 字符定位 ----------------

def _locate(full_text: str, content: str, cursor: int) -> tuple[int, int]:
    position = full_text.find(content, cursor)
    if position >= 0:
        return position, position + len(content)
    # 块跨过了一张表格（章节正文把表格前后的段落拼在了一起）：按首尾两句定位
    units = split_sentences(content)
    if len(units) >= 2:
        first = full_text.find(units[0], cursor)
        last = full_text.find(units[-1], first if first >= 0 else cursor)
        if first >= 0 and last >= 0:
            return first, last + len(units[-1])
    return 0, 0                     # 定位不到：内容被规范化过，或不在全文坐标系里


def table_entity_ids(ir: DocumentIR) -> set[str]:
    """文档所有表格里、ID 列出现过的实体编号。

    用来判断一份文件是不是“多景区文件”：S0 切出的块不带景点 ID，只看块无法归属，
    但表格本身带着 ID 列。调用方（落库层、重切脚本）据此决定要不要丢弃无归属的块。
    """
    from app.services.chunking.headers import map_entity_columns

    found: set[str] = set()
    for block in ir.blocks:
        if block.type != "table" or not block.table:
            continue
        headers, data = split_table(block.table)
        if not headers:
            continue
        id_column, _ = map_entity_columns(headers)
        if id_column is None:
            continue
        found.update(cells[id_column] for cells in data
                     if id_column < len(cells) and cells[id_column])
    return found


def locate_chunks(ir: DocumentIR, chunks: list) -> None:
    """给每个块填 char_span（content 在 full_text 里的区间）；定位不到的记 (0, 0)。

    正文块与表格块各自在文档里是顺序出现的，所以分两条流各自用一个只前进的游标，
    重复出现的短句（“全天开放”）也会落到正确的行上。
    """
    cursors = {"text": 0, "table": 0}
    table_starts = [block.char_span[0] for block in ir.blocks if block.type == "table"]
    if table_starts:
        # 表格流从第一张表格的位置起步：否则首个单元格的短文本（“灵山胜境”）
        # 会先命中表格上方的说明段落
        cursors["table"] = table_starts[0]
    for chunk in chunks:
        stream = "text" if chunk.meta.get("kind", "text") == "text" else "table"
        span = _locate(ir.full_text, chunk.content, cursors[stream])
        chunk.char_span = span
        if span != (0, 0):
            cursors[stream] = span[1]
