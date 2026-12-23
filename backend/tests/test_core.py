# -*- coding: utf-8 -*-
"""文本工具、场次解析与检索的单元测试。

切块本身（S0/S1/S2、调度、校验）在 tests/test_chunking.py，这里只留切块依赖的
文本工具与其它单点。
"""
from app.services.chunking import chunk_upload
from app.services.importers import parse_performances
from app.services.retrieval import expand_query, normalize_query
from app.services.textutil import cut_long, pair_sentences, split_sentences


def test_pair_sentences_merges_neighbours():
    text = "第一句话。第二句话。第三句话。"
    assert pair_sentences(text) == ["第一句话。第二句话。", "第三句话。"]


def test_cut_long_respects_limit():
    text = "。".join(["这是一个用于测试切块长度限制的句子"] * 20) + "。"
    pieces = cut_long(text, max_chars=60)
    assert pieces
    assert all(len(piece) <= 60 for piece in pieces)
    assert "".join(pieces) == text


def test_split_sentences_treats_line_break_as_boundary():
    text = "路线规划：南门入园→佛足坛\n讲解重点：佛教文化。特色体验：禅修"
    assert split_sentences(text) == [
        "路线规划：南门入园→佛足坛", "讲解重点：佛教文化。", "特色体验：禅修"]


def test_cut_long_cuts_at_line_boundaries_not_midline():
    lines = [
        "路线规划：南门入园→佛足坛→九龙灌浴",
        "讲解重点：佛教文化与自然景观融合",
        "特色体验：菩提大道漫步与太湖风光",
        "最佳时间：清晨入园避开客流高峰",
        "注意事项：穿舒适的鞋并带好饮用水",
        "拍照点位：梵宫廊道与大佛脚下",
    ]
    # 都没有句末标点：旧逻辑会当成一整句，再按 40 字硬切
    pieces = cut_long("\n".join(lines), max_chars=40)
    assert pieces == ["\n".join(lines[0:2]), "\n".join(lines[2:4]), "\n".join(lines[4:6])]
    assert all(len(piece) <= 40 for piece in pieces)


def test_cut_long_splits_overlong_pair_into_whole_sentences():
    first, second = "甲" * 30 + "。", "乙" * 30 + "。"
    # 两句合起来 62 字超过上限，但各自都没超：不硬切，各自成块
    assert cut_long(first + second, max_chars=40) == [first, second]


def test_cut_long_hard_cuts_single_overlong_sentence():
    text = "甲" * 100 + "。"
    assert [len(piece) for piece in cut_long(text, max_chars=40)] == [40, 40, 21]


def test_parse_performances_extracts_show_times():
    info = ("9:00-17:00开放，冬季闭馆时间提前至16:30；"
            "《灵山吉祥颂》演出时间为10:35、11:30、14:00、16:00，每场时长约20分钟。")
    shows = parse_performances(info)
    assert [s["show_time"] for s in shows] == ["10:35", "11:30", "14:00", "16:00"]
    assert shows[0]["duration_min"] == 20


def test_parse_performances_ignores_opening_hours():
    assert parse_performances("全天开放，无时间限制，适合各类时段入园游客观赏。") == []


def test_query_normalization_and_expansion():
    assert normalize_query("请问今天门票多少钱？") == "门票多少钱？"
    expanded = expand_query("带老人半天怎么逛灵山？")
    assert "休息" in expanded and "路线" in expanded


def test_txt_upload_keeps_blocks():
    text = "灵山胜境简介\n灵山胜境是国家 5A 级景区。\n\n门票信息\n成人票 210 元。"
    plan = chunk_upload("简介.txt", text.encode("utf-8"))
    assert len(plan.chunks) >= 2
    assert any("210 元" in chunk.content for chunk in plan.chunks)
