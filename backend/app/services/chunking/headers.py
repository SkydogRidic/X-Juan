# -*- coding: utf-8 -*-
"""表头名识别：哪些列是实体（ID / 名称），哪些列是所属景区 / 区域。

表格切块（strategies）与覆盖率校验（structure / validate）必须用同一套判断，
否则“这一列没进块”到底是设计如此还是内容丢失，两边会给出不同答案。
"""
from __future__ import annotations

import re

# 表头名 → 实体列。按表头名识别，不依赖列位置：换一份列序不同的表不会错位。
ID_HEADER_ALIASES = {"景点id", "id", "编号", "编码", "代码", "标识", "主键"}
NAME_HEADER_ALIASES = {"景点名称", "名称", "姓名", "名字", "标题", "name", "title"}
# 所属景区 / 区域列：整列取值相同时进块只会制造重复噪声；逐行不同时必须照常成块。
SCOPE_HEADER_ALIASES = {"景区名称", "景区", "所属景区", "所在景区", "区域", "area", "scenic_area"}

_BRACKET_RE = re.compile(r"[（(【\[][^）)】\]]*[）)】\]]")


def normalize_header(header: str) -> str:
    """表头规范化：去掉括号及其内容、去空白、转小写。"""
    return re.sub(r"\s+", "", _BRACKET_RE.sub("", header or "")).lower()


def map_entity_columns(headers: list[str]) -> tuple[int | None, int | None]:
    """按表头名找出 ID 列与名称列的下标；找不到时为 None。"""
    id_column = name_column = None
    for index, header in enumerate(headers):
        key = normalize_header(header)
        if id_column is None and key in ID_HEADER_ALIASES:
            id_column = index
        elif name_column is None and key in NAME_HEADER_ALIASES:
            name_column = index
    return id_column, name_column


def is_entity_header(header: str) -> bool:
    """这一列的值是否已经体现在块标题里（ID / 名称）。"""
    key = normalize_header(header)
    return key in ID_HEADER_ALIASES or key in NAME_HEADER_ALIASES


def is_scope_header(header: str) -> bool:
    """所属景区 / 区域列。只有整列取值相同时才不进块——见 constant_column。"""
    return normalize_header(header) in SCOPE_HEADER_ALIASES


def constant_column(data: list[list[str]], index: int) -> bool:
    """这一列的非空值是否全都相同。

    “区域”这类表头默认是整张表同一个值，但换一份资料后也可能逐行不同
    （东部片区 / 西部片区）；逐行不同就必须照常成块，否则内容会从知识库里消失，
    而覆盖率校验还会误判为已覆盖。
    """
    values = {cells[index] for cells in data if index < len(cells) and cells[index]}
    return len(values) <= 1


def skipped_columns(headers: list[str], data: list[list[str]]) -> set[int]:
    """不单独成块的列：ID / 名称列，以及整列取值相同的所属景区列。"""
    return {index for index, header in enumerate(headers)
            if is_entity_header(header)
            or (is_scope_header(header) and constant_column(data, index))}
