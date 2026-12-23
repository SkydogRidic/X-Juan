# -*- coding: utf-8 -*-
"""切块核心包：解析、画像、调度、S0/S1/S2、校验与回退。

夹具都在 tmp 目录现造；真实资料包的用例在资料不在时跳过。
"""
from __future__ import annotations

import time
from pathlib import Path

import docx
import pytest

from app.services.chunking import (
    AUTO, PIPELINE_VERSION, STRATEGY_KEYS, chunk_upload, parse, resolve_strategy,
    version_label,
)
from app.services.chunking import service
from app.services.chunking.types import Chunk
from app.services.textutil import split_sentences

# 资料包在 backend/ 的上两级（与 config.yaml 的 seed.package_dir 一致），不在仓库里
PACKAGE_DIR = Path(__file__).resolve().parents[1] / "seed"
DATASET_DOCX = PACKAGE_DIR / "灵山胜境 景点结构化数据集.docx"
GUIDE_DOCX = PACKAGE_DIR / "灵山胜境：历史、文化、景点特色与个性化游览指南.docx"

HEADERS = ["景区名称", "景点ID", "景点名称", "具体位置", "建筑/景观参数", "核心功能"]
ROWS = [
    ["灵山胜境", "LS-001", "灵山大照壁", "景区入口处，面朝太湖。", "长39.8m，高7m。", "景区标志性门户。"],
    ["灵山胜境", "LS-002", "五明桥", "由五座桥组成。", "桥宽十余米。", "连接景区前区。"],
    ["灵山胜境", "LS-003", "佛足坛", "位于大照壁之后。", "坛面刻有佛足印。", "供游客瞻仰祈福。"],
]


# ---------------- 夹具 ----------------

def _build_docx(path: Path, parts) -> Path:
    """按 (类型, 内容) 生成 docx：("h", (文本, 级别)) / ("p", 文本) / ("t", 二维表)。"""
    document = docx.Document()
    for kind, payload in parts:
        if kind == "h":
            document.add_heading(payload[0], level=payload[1])
        elif kind == "p":
            document.add_paragraph(payload)
        else:
            rows = payload
            table = document.add_table(rows=len(rows), cols=len(rows[0]))
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    table.cell(r, c).text = value
    document.save(str(path))
    return path


def _table_doc(tmp_path: Path, headers: list[str], rows: list[list[str]],
               name: str = "table.docx") -> Path:
    return _build_docx(tmp_path / name, [("p", "数据集说明"), ("t", [headers] + rows)])


def _contents(plan) -> list[tuple]:
    return [(chunk.title, chunk.content, chunk.attraction_id) for chunk in plan.chunks]


def _load(path: Path) -> bytes:
    return path.read_bytes()


# ---------------- 表头名映射：与列位置无关 ----------------

def test_column_order_does_not_matter(tmp_path):
    """同一张表打乱列顺序，块标题与正文必须完全一致——“换一份表不错位”。"""
    order = [3, 0, 5, 2, 1, 4]              # 具体位置、景区名称、核心功能、景点名称、景点ID、建筑/景观参数
    shuffled_headers = [HEADERS[i] for i in order]
    shuffled_rows = [[row[i] for i in order] for row in ROWS]

    original = chunk_upload(str(_table_doc(tmp_path, HEADERS, ROWS, "a.docx")),
                            _load(tmp_path / "a.docx"), doc_type="structured")
    shuffled = chunk_upload(str(_table_doc(tmp_path, shuffled_headers, shuffled_rows, "b.docx")),
                            _load(tmp_path / "b.docx"), doc_type="structured")

    # 块在行内的先后随列序走，比较的是同一组标题与正文
    assert sorted(_contents(original)) == sorted(_contents(shuffled))
    assert original.strategy == shuffled.strategy == "s2_table"
    assert [chunk.attraction_id for chunk in original.chunks[:3]] == ["LS-001"] * 3
    assert [chunk.attraction_id for chunk in shuffled.chunks[:3]] == ["LS-001"] * 3
    assert all(chunk.title in {t for t, _, _ in _contents(shuffled)} for chunk in original.chunks)


def test_entity_columns_do_not_become_chunks(tmp_path):
    """ID / 名称 / 景区名称列不单独成块：值应在标题或 attraction_id 里。"""
    path = _table_doc(tmp_path, HEADERS, ROWS)
    plan = chunk_upload(str(path), _load(path), doc_type="structured")

    contents = [chunk.content for chunk in plan.chunks]
    assert "灵山胜境" not in contents              # 景区名称：每行都一样，进块只会制造重复
    assert "LS-001" not in contents and "灵山大照壁" not in contents
    titles = [chunk.title for chunk in plan.chunks]
    assert "LS-001 灵山大照壁 · 具体位置" in titles
    assert not any("景区名称" in title for title in titles)
    assert all(chunk.attraction_id == "LS-001" for chunk in plan.chunks[:3])
    assert [chunk.attraction_id for chunk in plan.chunks[3:6]] == ["LS-002"] * 3
    # 每个景点 3 个字段（具体位置 / 建筑参数 / 核心功能）
    assert len(plan.chunks) == 9


def test_structured_doc_drops_text_outside_tables(tmp_path):
    """结构化资料主体是表格：表外的说明文字不进知识库，但章节标题仍随表格进 section_path。"""
    path = _table_doc(tmp_path, HEADERS, ROWS)
    plan = chunk_upload(str(path), _load(path), doc_type="structured")

    assert all(chunk.strategy == "s2_table" for chunk in plan.chunks)
    assert not any("数据集说明" in chunk.content for chunk in plan.chunks)
    assert plan.report.passed and plan.report.summary["coverage"] == 1.0

    # 同一份文件按长文档上传：表外文字照常进库（紧挨表格的一行短说明会当成表题进章节路径）
    as_doc = chunk_upload(str(path), _load(path), doc_type="long_doc")
    assert any("数据集说明" in (chunk.title + " " + " · ".join(chunk.section_path))
               for chunk in as_doc.chunks)


def test_merged_cells_are_not_repeated(tmp_path):
    """横向合并的单元格会被 python-docx 重复读出：同一单元格只保留第一格。"""
    path = tmp_path / "merged.docx"
    document = docx.Document()
    table = document.add_table(rows=2, cols=3)
    for c, value in enumerate(["景点ID", "景点名称", "具体位置"]):
        table.cell(0, c).text = value
    table.cell(1, 0).text = "X-1"
    table.cell(1, 1).merge(table.cell(1, 2))
    table.cell(1, 1).text = "合并内容"
    document.save(str(path))

    ir = parse("merged.docx", path.read_bytes())
    rows = [block.table for block in ir.blocks if block.type == "table"][0]
    assert rows[1] == ["X-1", "合并内容", ""]

    plan = chunk_upload("merged.docx", path.read_bytes(), doc_type="structured")
    assert [chunk.content for chunk in plan.chunks].count("合并内容") <= 1


# ---------------- 真实资料 ----------------

@pytest.mark.skipif(not DATASET_DOCX.exists(), reason="资料包不在")
def test_real_dataset_uses_field_level_chunks():
    plan = chunk_upload(str(DATASET_DOCX), _load(DATASET_DOCX), doc_type="structured")

    assert plan.report.passed
    assert set(plan.strategy_counts) == {"s2_table"}
    # 22 个景点 × 8 个有内容的字段（ID / 名称 / 景区名称不进块），与旧导入器一致
    assert len(plan.chunks) == 164
    assert plan.report.summary["coverage"] == 1.0
    assert plan.report.summary["max_chars"] <= plan.params["max_chars"]
    assert not plan.report.issues
    titles = {chunk.title for chunk in plan.chunks}
    assert "LS-006 九龙灌浴 · 演艺/开放信息" in titles
    assert "NH-001 拈花广场 · 游玩亮点" in titles
    assert not any("· 景区名称" in title for title in titles)
    assert {chunk.attraction_id for chunk in plan.chunks} >= {"LS-001", "NH-006"}
    assert all(chunk.version == plan.version for chunk in plan.chunks)


@pytest.mark.skipif(not GUIDE_DOCX.exists(), reason="资料包不在")
def test_real_guide_keeps_structure_and_tables():
    plan = chunk_upload(str(GUIDE_DOCX), _load(GUIDE_DOCX), doc_type="long_doc")

    assert plan.report.passed and not plan.report.issues
    assert len(plan.chunks) == 44
    assert plan.strategy_counts["s1_structure"] > 0 and plan.strategy_counts["s2_table"] > 0
    assert plan.report.summary["coverage"] >= 0.99
    assert any(chunk.strategy == "s1_structure" and " · " in chunk.title
               for chunk in plan.chunks)
    # 两列的键值表按行切块，正文是“表头：值；表头：值”
    assert any(chunk.content.startswith("项目：") and "详细信息：" in chunk.content
               for chunk in plan.chunks)


# ---------------- 纯文本基线与格式 ----------------

def _structured_doc(tmp_path: Path) -> Path:
    return _build_docx(tmp_path / "headed.docx", [
        ("h", ("景区概况", 1)),
        ("p", "灵山胜境位于太湖之滨。" * 12),
        ("h", ("核心景点", 1)),
        ("p", "灵山大佛通高八十八米。" * 12),
        ("p", "九龙灌浴每日定时演出。" * 12),
    ])


def test_s0_is_a_full_text_baseline(tmp_path):
    path = _structured_doc(tmp_path)
    auto = chunk_upload(str(path), _load(path), doc_type="long_doc", max_chars=120)
    plain = chunk_upload(str(path), _load(path), doc_type="long_doc", strategy="s0",
                         max_chars=120)

    assert plain.requested_strategy == "s0_fixed"
    assert all(chunk.strategy == "s0_fixed" for chunk in plain.chunks)
    assert all(chunk.title == "正文" for chunk in plain.chunks)
    # 不看结构：块标题不携带任何章节信息，正文按固定窗口装箱
    assert all(not chunk.section_path for chunk in plain.chunks)
    assert len(plain.chunks) >= 2 and plain.report.summary["coverage"] == 1.0
    assert plain.report.passed
    assert plain.version == version_label(120, True)
    assert all(len(chunk.content) <= 120 for chunk in plain.chunks)


def test_markdown_headings_lists_and_tables(tmp_path):
    text = (
        "# 灵山胜境\n\n"
        "景区位于太湖之滨，是国家 5A 级景区。\n\n"
        "## 门票\n\n"
        "- 成人票：210 元\n"
        "- 儿童票：半价\n\n"
        "| 票种 | 价格 | 适用人群 |\n"
        "| --- | --- | --- |\n"
        "| 成人票 | 210元 | 18 周岁以上 |\n"
        "| 学生票 | 105元 | 全日制学生 |\n"
    )
    ir = parse("guide.md", text.encode("utf-8"))
    assert [block.type for block in ir.blocks].count("heading") == 2
    assert [block.type for block in ir.blocks].count("list") == 2
    assert len([block for block in ir.blocks if block.type == "table"][0].table) == 3

    plan = chunk_upload("guide.md", text.encode("utf-8"), doc_type="long_doc")
    assert plan.report.passed
    assert any("210" in chunk.content for chunk in plan.chunks)
    assert any(chunk.title.startswith("灵山胜境") for chunk in plan.chunks)


def test_text_paragraphs_match_legacy_behaviour(tmp_path):
    text = "灵山胜境简介\n灵山胜境是国家 5A 级景区。\n\n门票信息\n成人票 210 元。"
    ir = parse("a.txt", text.encode("utf-8"))
    assert len(ir.blocks) == 2                      # 空行分段

    plan = chunk_upload("a.txt", text.encode("utf-8"), doc_type="long_doc")
    assert len(plan.chunks) >= 2
    assert any("210 元" in chunk.content for chunk in plan.chunks)
    # 首行短于 40 字且后面还有内容：首行当这一段的小标题
    assert any(chunk.title == "门票信息" for chunk in plan.chunks)


def test_unsupported_format_is_rejected():
    with pytest.raises(ValueError):
        parse("a.pdf", b"%PDF-1.4")


# ---------------- 可复现 / 回退 ----------------

def test_same_input_gives_identical_chunks(tmp_path):
    path = _structured_doc(tmp_path)
    first = chunk_upload(str(path), _load(path), doc_type="long_doc")
    second = chunk_upload(str(path), _load(path), doc_type="long_doc")
    assert _contents(first) == _contents(second)
    assert [chunk.parent_text for chunk in first.chunks] == [
        chunk.parent_text for chunk in second.chunks]


def test_failed_validation_falls_back(tmp_path, monkeypatch):
    """自动策略产出超长块时，校验拦下并按回退链改用 S1，最终结果通过。"""
    path = _structured_doc(tmp_path)
    original = service.run_strategy

    def broken(ir, strategy, max_chars, pair, version, doc_type="long_doc", **kwargs):
        chunks = original(ir, strategy, max_chars, pair, version,
                          doc_type=doc_type, **kwargs)
        if strategy == AUTO:
            oversize = "长" * (max_chars + 20)
            chunks = chunks + [Chunk("超长块", oversize, oversize, strategy="s2_table",
                                     version=version)]
        return chunks

    monkeypatch.setattr(service, "run_strategy", broken)
    plan = chunk_upload(str(path), _load(path), doc_type="long_doc", max_chars=60)

    assert plan.fallback is not None
    assert plan.fallback["chain"] == [AUTO, "s1_structure"]
    assert plan.fallback["to"] == "s1_structure"
    assert "超长" in plan.fallback["reason"] or "单块" in plan.fallback["reason"]
    assert plan.report.passed
    assert all(len(chunk.content) <= 60 for chunk in plan.chunks)


# ---------------- 策略名与版本 ----------------

def test_resolve_strategy_aliases_and_errors():
    assert resolve_strategy("s0") == "s0_fixed"
    assert resolve_strategy("S1") == "s1_structure"
    assert resolve_strategy(" s2 ") == "s2_table"
    assert resolve_strategy("auto") == AUTO
    for bad in ("s3", "s9", "", "fixed"):
        with pytest.raises(ValueError):
            resolve_strategy(bad)


def test_version_label_expresses_the_parameters():
    assert PIPELINE_VERSION == "v1"
    assert set(STRATEGY_KEYS) == {"s0_fixed", "s1_structure", "s2_table"}
    assert version_label(500, True) == "v1/500/pair"
    assert version_label(300, False) == "v1/300/single"


# ---------------- 性能 ----------------

def test_large_document_is_fast(tmp_path):
    parts = []
    for index in range(60):
        parts.append(("h", (f"第{index + 1}节 游览提示", 2)))
        body = "".join(f"第{index + 1}节的第{sentence}句用于测试切块速度。" for sentence in range(20))
        parts.append(("p", body))
    path = _build_docx(tmp_path / "big.docx", parts)
    assert len(path.read_bytes()) > 0

    started = time.perf_counter()
    plan = chunk_upload(str(path), _load(path), doc_type="long_doc")
    elapsed = time.perf_counter() - started

    assert plan.report.passed
    assert elapsed < 1.0, f"切块耗时 {elapsed:.2f}s"


def test_split_sentences_keeps_sentence_boundaries():
    assert split_sentences("第一句。第二句！第三句？") == ["第一句。", "第二句！", "第三句？"]


# ---------------- 表头识别的边界 ----------------

def test_scope_column_with_distinct_values_is_chunked(tmp_path):
    """“区域”列逐行不同时必须照常成块：不能因为表头像景区列就被整列跳过。"""
    headers = ["编号", "名称", "区域", "说明"]
    rows = [["S-1", "茶室甲", "东部片区", "提供素斋"],
            ["S-2", "茶室乙", "西部片区", "提供禅茶"]]
    path = _table_doc(tmp_path, headers, rows, "scope.docx")
    plan = chunk_upload(str(path), _load(path), doc_type="structured")

    texts = "\n".join(chunk.content for chunk in plan.chunks)
    assert "东部片区" in texts and "西部片区" in texts
    assert plan.report.passed and plan.report.summary["coverage"] >= 0.99


def test_single_row_table_does_not_invent_headers(tmp_path):
    """只有一行的表格没有表头，不能凭空补出“列2”写进正文。"""
    path = _build_docx(tmp_path / "one.docx", [("t", [["开放时间", "", "全天"]])])
    plan = chunk_upload(str(path), _load(path))

    joined = "".join(chunk.content for chunk in plan.chunks)
    assert "列2" not in joined
    assert "全天" in joined


def test_s1_row_chunks_carry_attraction_id(tmp_path):
    """S1 的行块也要带景点 ID：多景区文件靠它把块分回各景区。"""
    path = _table_doc(tmp_path, HEADERS, ROWS)
    plan = chunk_upload(str(path), _load(path), doc_type="structured", strategy="s1")

    row_chunks = [chunk for chunk in plan.chunks if chunk.meta.get("kind") == "row"]
    assert row_chunks
    assert {chunk.attraction_id for chunk in row_chunks} == {"LS-001", "LS-002", "LS-003"}


def test_entity_column_ablation_toggle(tmp_path):
    """skip_entity_columns=False 是消融用的开关：实体列也逐格成块，块数明显变多。"""
    path = _table_doc(tmp_path, HEADERS, ROWS)
    kept = chunk_upload(str(path), _load(path), doc_type="structured")
    all_cells = chunk_upload(str(path), _load(path), doc_type="structured",
                             skip_entity_columns=False)

    assert len(all_cells.chunks) > len(kept.chunks)
    assert any("景区名称" in chunk.title for chunk in all_cells.chunks)
    assert not any("景区名称" in chunk.title for chunk in kept.chunks)
