# -*- coding: utf-8 -*-
"""切块核心包的数据契约。

所有策略输出同一种 Chunk，策略之间只比较指标、不比较实现；
调度、校验、落库、评估都只认这里定义的结构。
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 切块代码的版本：切块行为变了才升。版本标签 = 版本号 / 块长上限 / 是否句对合并。
PIPELINE_VERSION = "v1"

STRATEGY_KEYS = ("s0_fixed", "s1_structure", "s2_table")
AUTO = "auto"

# 策略的简写与展示名
STRATEGY_ALIASES = {
    AUTO: AUTO,
    "s0": "s0_fixed",
    "s1": "s1_structure",
    "s2": "s2_table",
}
STRATEGY_NAMES = {
    "s0_fixed": "固定 / 递归切分",
    "s1_structure": "标题层级 + 句对装箱",
    "s2_table": "表格 / 字段级切块",
}


@dataclass
class Chunk:
    """知识块：检索、审核、引用的最小单元。"""

    title: str
    content: str
    parent_text: str = ""
    attraction_id: str | None = None      # ID 列的取值；库里有没有对应景点由落库层校验
    strategy: str = ""                    # s0_fixed / s1_structure / s2_table
    version: str = ""                     # chunking_version
    section_path: list[str] = field(default_factory=list)     # 所在标题栈
    char_span: tuple[int, int] = (0, 0)   # content 在 DocumentIR.full_text 里的 [start, end)
    meta: dict = field(default_factory=dict)   # 如 {"field": "具体位置", "entity": "LS-001 灵山大照壁"}


@dataclass
class RoutingDecision:
    """一个章节的切块决策。"""

    section: str                          # 章节标题路径（用 " · " 连接）；无标题文档为 "正文"
    strategy: str                         # 该章节文本块所用的策略
    table_strategy: str | None = None     # 该章节含表格时为 "s2_table"，否则 None
    reason: str = ""                      # 一句可读的中文，说明依据和数字


@dataclass
class ValidationReport:
    """切块不变量检查结果。passed 只看 error 级的 check；warn 级只提示。"""

    passed: bool
    summary: dict = field(default_factory=dict)
    checks: list[dict] = field(default_factory=list)      # {key, label, passed, detail, level}
    issues: list[dict] = field(default_factory=list)      # {level, code, seq, message, hint}

    def failed_labels(self) -> list[str]:
        """没通过的 error 级检查的名称。"""
        return [check["label"] for check in self.checks
                if check["level"] == "error" and not check["passed"]]


@dataclass
class ChunkPlan:
    """一次切块的完整结果：画像、路由、块、校验报告。"""

    format: str
    doc_type: str = "long_doc"            # long_doc | structured
    params: dict = field(default_factory=dict)            # {"max_chars": int, "pair_sentences": bool}
    requested_strategy: str = AUTO        # "auto" 或规范化的策略名
    strategy: str = ""                    # 块数最多的策略
    strategy_counts: dict = field(default_factory=dict)   # {策略名: 块数}
    version: str = ""
    ir: object = None                     # DocumentIR（避免循环导入，这里不标注类型）
    profile: dict = field(default_factory=dict)
    routing: list[RoutingDecision] = field(default_factory=list)
    chunks: list[Chunk] = field(default_factory=list)
    report: ValidationReport | None = None
    fallback: dict | None = None          # None 或 {"from": 策略, "to": 策略, "reason": 说明}
