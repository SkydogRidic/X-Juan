# -*- coding: utf-8 -*-
"""多轮对话（/ask/stream）的测试：临时库；模型调用换成按剧本走的假流式输出，不访问网络。"""
from __future__ import annotations

import json
import types
import uuid

import pytest
from fastapi.testclient import TestClient

import app.services.chat as chat
import app.services.llm as llm
from app.services import skills
from app.db import connect, row, rows, session
from app.main import app

DOC_TEXT = "灵山大佛通高 88 米，佛体 79 米，莲花瓣 9 米。\n\n门票价格为 80 元，儿童半价。"
# 假的模型配置：域名不存在，测试里所有会发请求的函数都被替换掉，它永远不会被真的调用
FAKE = {"api_base": "https://example.invalid/v1", "api_key": "sk-test-secret-0000",
        "model": "fake-model", "timeout": 1, "temperature": 0.0, "max_tokens": 64}


# ---------------- 假的流式输出 ----------------

def _chunk(content=None, calls=()):
    tool_calls = [types.SimpleNamespace(
        index=index, id=identifier, function=types.SimpleNamespace(name=name, arguments=argument))
        for index, identifier, name, argument in calls]
    delta = types.SimpleNamespace(content=content, tool_calls=tool_calls or None)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(delta=delta)])


def _say(text, size=5):
    """一段正文，按 size 个字一块地流出来。"""
    return [_chunk(content=text[i:i + size]) for i in range(0, len(text), size)]


def _call(queries, identifier="call_1", preamble=""):
    """一次工具调用：先说过场话（可选），再分两块送出调用参数——名称加前半参数、后半参数。"""
    arguments = json.dumps({"queries": queries}, ensure_ascii=False)
    middle = len(arguments) // 2
    return _say(preamble) + [
        _chunk(calls=[(0, identifier, chat.TOOL_NAME, arguments[:middle])]),
        _chunk(calls=[(0, "", "", arguments[middle:])]),
    ]


def _boom():
    raise RuntimeError("network down")
    yield  # noqa: unreachable - 让它成为一个一调用就抛错的迭代器


def _cut_off():
    """已经送出去十几个字，然后断线。"""
    yield _chunk(content="成人票是 80 元一人，儿童可以买半价票，")
    raise RuntimeError("connection reset")


class _Model:
    """按剧本依次回应每次模型调用，并记下每次收到的消息、工具、是否被强制调用工具。"""

    def __init__(self, *turns):
        self.turns = list(turns)
        self.seen: list[tuple[list[dict], object, bool]] = []

    def __call__(self, settings, messages, tools, force=False):
        # 存副本：对话进行中还会往同一个列表里追加工具调用和结果
        self.seen.append(([dict(item) for item in messages], tools, force))
        return iter(self.turns.pop(0))


def _sse(response) -> list[tuple[str, object]]:
    assert response.status_code == 200, response.text
    events = []
    for frame in response.text.strip().split("\n\n"):
        lines = frame.split("\n")
        name = next(line[len("event: "):] for line in lines if line.startswith("event: "))
        raw = next(line[len("data: "):] for line in lines if line.startswith("data: "))
        events.append((name, json.loads(raw)))
    return events


def _seed(client: TestClient, text: str = DOC_TEXT) -> tuple[str, str]:
    """建一个景区、上传一份资料并全部审核通过，返回 (景区 id, 景区名)。"""
    token = client.post(
        "/api/admin/login", json={"username": "admin", "password": "admin"}).json()["token"]
    headers = {"Authorization": "Bearer " + token}
    name = f"对话测试景区-{uuid.uuid4().hex[:6]}"
    area_id = client.post("/api/admin/areas", headers=headers, json={"name": name}).json()["id"]
    response = client.post(
        "/api/admin/docs", headers=headers,
        data={"area_id": area_id, "name": "对话测试.txt", "doc_type": "long_doc"},
        files={"file": ("对话测试.txt", text.encode("utf-8"), "text/plain")})
    assert response.status_code == 201
    for chunk in client.get(
            f"/api/admin/docs/{response.json()['id']}/chunks", headers=headers).json():
        assert client.patch(
            f"/api/admin/chunks/{chunk['id']}", headers=headers,
            json={"status": "approved"}).status_code == 200
    return area_id, name


@pytest.fixture
def area():
    """一个已经有资料可以查的景区，返回 (景区 id, 景区名)。"""
    with TestClient(app) as client:
        yield _seed(client)


def _text(events) -> str:
    return "".join(payload for kind, payload in events if kind == "delta")


# ---------------- 历史与消息 ----------------

def test_history_limit_falls_back_to_defaults_and_trims_oldest_first(monkeypatch):
    assert chat.history_limit() == (chat.DEFAULT_HISTORY_TURNS, chat.DEFAULT_HISTORY_CHARS)
    monkeypatch.setattr(chat, "get_config", lambda: types.SimpleNamespace(
        chat=types.SimpleNamespace(history_turns=0, max_history_chars=None)))
    assert chat.history_limit() == (0, chat.DEFAULT_HISTORY_CHARS)      # 写 0 就是关掉多轮

    turns = [{"role": "user", "content": "问" * 10}, {"role": "assistant", "content": "答" * 30}] * 3
    kept = chat.trim_history(turns, 70)             # 一轮 40 字：只留得下最后一轮
    assert len(kept) == 2 and kept[0]["content"] == "问" * 10
    assert chat.trim_history(turns, 10_000) == turns
    assert chat.trim_history(turns[:2], 0) == turns[:2]                # 至少留一轮


def test_build_chat_messages_carries_history_without_stale_citations():
    history = [{"role": "user", "content": "大佛多高"},
               {"role": "assistant", "content": "通高 88 米 [1]。"},      # [1] 是上一轮的资料
               {"role": "assistant", "content": "   "},                  # 空消息不带
               {"role": "tool", "content": "不该出现"}]
    messages = chat.build_chat_messages("那门票呢", history, "灵山胜境")
    assert [item["role"] for item in messages] == ["system", "user", "assistant", "user"]
    assert messages[0]["content"] == skills.persona_text("chat").replace("{area}", "灵山胜境")
    assert "你是灵山胜境的 AI 导游" in messages[0]["content"]     # 人设来自 guide-persona/SKILL.md
    assert messages[2]["content"] == "通高 88 米。"
    assert messages[3] == {"role": "user", "content": "那门票呢"}        # 没有“资料片段”前缀
    assert "资料片段" not in json.dumps(messages, ensure_ascii=False)
    assert chat.build_chat_messages("你好", [], "")[0]["content"].startswith("你是景区的 AI 导游")


def test_history_for_reads_finished_turns_of_the_same_session_and_area(area):
    area_id, _ = area
    with session() as conn:
        conn.execute("INSERT INTO scenic_area (id, name) VALUES ('chat_other', '别的景区')")
        for values in [
            ("s1", area_id, "大佛多高", "通高 88 米 [1]。"),
            ("s1", area_id, "还在生成的这一轮", None),              # 没有回答：不算历史
            ("s1", area_id, "门票呢", "成人票 80 元 [2]。"),
            ("s1", "chat_other", "别的景区聊过的", "不能带过来"),    # 同一个会话标识、别的景区
            ("s2", area_id, "另一段对话", "不能带过来"),
            ("", area_id, "单轮问答", "不能带过来"),
        ]:
            conn.execute(
                "INSERT INTO qa_log (session_id, area_id, question, answer) VALUES (?, ?, ?, ?)",
                values)
        assert chat.history_for(conn, "s1", area_id) == [
            {"role": "user", "content": "大佛多高"},
            {"role": "assistant", "content": "通高 88 米 [1]。"},      # 原样取出，角标在组消息时才去掉
            {"role": "user", "content": "门票呢"},
            {"role": "assistant", "content": "成人票 80 元 [2]。"},
        ]
        assert chat.history_for(conn, "s1", "chat_other") == [
            {"role": "user", "content": "别的景区聊过的"},
            {"role": "assistant", "content": "不能带过来"}]
        assert chat.history_for(conn, "", area_id) == []


# ---------------- 查询工具 ----------------

def _hit(chunk_id, title, content, parent=""):
    return {"chunk_id": chunk_id, "doc_id": 1, "attraction_id": None, "title": title,
            "content": content, "parent_text": parent, "doc_name": "测试资料", "score": 0.5}


def test_search_tool_numbers_each_chunk_once_and_reuses_repeated_queries(monkeypatch):
    paragraph = "灵山大佛通高 88 米，佛体 79 米，莲花瓣 9 米。" * 20
    shelf = {
        "灵山大佛 高度": [_hit(11, "大佛 · 参数", "通高 88 米", paragraph),
                         _hit(12, "大佛 · 备注", "记着记着")],
        "门票价格": [_hit(13, "票务", "成人票 80 元"), _hit(11, "大佛 · 参数", "通高 88 米")],
        "停车场": [],
    }
    monkeypatch.setattr(chat, "retrieve_for_answer",
                        lambda conn, area_id, query, top_k=None: shelf[query])
    tool = chat.SearchTool(lambda: None, "a1")

    result = tool(["灵山大佛 高度", "门票价格"])
    assert [[item["n"] for item in found["hits"]] for found in result["results"]] == [[1, 2], [3, 1]]
    assert [hit["chunk_id"] for hit in tool.hits] == [11, 12, 13]        # 第二次查到 11 号不重复记
    assert [source["chunk_id"] for source in tool.citations] == [11, 12, 13]
    # 所属段落明显更长时附上，截到上限；票务块没有更长的段落，就不带
    first = result["results"][0]["hits"][0]
    assert len(first["context"]) == chat.CHAT_PARENT_LIMIT + 1 and first["context"].endswith("…")
    assert "context" not in result["results"][1]["hits"][0]

    again = tool(["门票价格", "停车场"])                                   # 同一轮里重复查：直接复用
    assert [item["n"] for item in again["results"][0]["hits"]] == [3, 1]
    assert again["results"][1]["hits"] == [] and "换个说法" in again["results"][1]["hint"]
    assert tool.queries == ["灵山大佛 高度", "门票价格", "停车场"]
    assert "error" in tool([])                                           # 参数没解析出来：提示模型重来


def test_cited_sources_lists_only_what_the_answer_actually_cites():
    sources = [{"chunk_id": 11}, {"chunk_id": 12}, None, {"chunk_id": 14}]
    cited = chat.cited_sources("通高 88 米 [2]。停车要另付 [4] [9] [0]。", sources)
    assert [(source["n"], source["chunk_id"]) for source in cited] == [(2, 12), (4, 14)]
    assert chat.cited_sources("成人票 80 元。", sources) == []             # 没打角标：不挂来源
    assert chat.cited_sources("在的呀 [3]。", sources) == []              # 引到已经被删掉的块


def test_final_text_strips_markdown_and_markers_that_match_no_source():
    parts = ["成人票 **80** 元 [1]。\n\n\n", "免票看 [2] [7]。", "台阶 [3]。\n谢谢。"]
    assert chat.final_text(parts, 2) == "成人票 80 元 [1]。\n\n免票看 [2]。台阶。\n谢谢。"
    # 这一轮没查资料：模型照着前几轮标的序号全部去掉，不留悬空的角标
    assert chat.final_text(["台阶有216级 [1]。", "慢慢走 [2]。"], 0) == "台阶有216级。慢慢走。"
    assert chat.final_text([], 0) == ""


# ---------------- 生成 ----------------

def _run(question, area_id, history=None, settings=FAKE):
    """在给定景区上跑一轮对话。settings 给了假配置，所以不走“未配置模型”的固定流程。"""
    search = chat.SearchTool(connect, area_id)
    events = list(chat.stream_chat(question, history or [], search, "测试景区", settings=settings))
    return search, events


def test_model_decides_what_to_search_and_cites_by_number(monkeypatch, area):
    area_id, _ = area
    model = _Model(
        _call(["灵山大佛 高度", "门票价格"], preamble="我先查一下资料。"),
        _say("通高 88 米哦 [1]。成人票 80 元 [2]。你们几个人呀？"))
    monkeypatch.setattr(chat, "_completion_stream", model)

    search, events = _run("大佛多高，门票多少钱", area_id)
    assert events[0] == ("search", ["灵山大佛 高度", "门票价格"])      # 查之前就告诉界面
    answer = _text(events)
    assert "我先查一下" not in answer                                  # 过场话不发给游客
    assert answer == "通高 88 米哦 [1]。成人票 80 元 [2]。你们几个人呀？"
    assert events[-1] == ("done", "fake-model")
    # 查到的块统一编号，回答里的 [n] 能对回具体的块
    assert [source["n"] for source in chat.cited_sources(answer, search.citations)] == [1, 2]
    assert ["88" in hit["content"] for hit in search.hits] == [True, False]   # 先查的排在 1 号
    # 第一次调用：模型只看到问题和工具，没有预先塞好的资料
    first, tools, force = model.seen[0]
    assert tools == [chat.SEARCH_TOOL] and not force
    assert [item["role"] for item in first] == ["system", "user"]
    # 第二次调用：它看到的是自己的工具调用和查询结果
    second, tools, force = model.seen[1]
    assert tools == [chat.SEARCH_TOOL]
    assert second[-2]["role"] == "assistant" and second[-2]["tool_calls"][0]["function"]["name"] == chat.TOOL_NAME
    assert second[-1]["role"] == "tool"
    found = json.loads(second[-1]["content"])
    assert [item["query"] for item in found["results"]] == ["灵山大佛 高度", "门票价格"]
    assert all(item["hits"] for item in found["results"])              # 两个检索词都查到了资料


def test_a_long_preamble_is_pushed_back_then_cleared(monkeypatch, area):
    area_id, _ = area
    preamble = "好的呀，你想了解灵山大佛的高度，我这就去帮你查一下景区的官方资料哈。"
    model = _Model(_call(["灵山大佛 高度"], preamble=preamble), _say("通高 88 米哦 [1]。"))
    monkeypatch.setattr(chat, "_completion_stream", model)

    _, events = _run("大佛多高", area_id)
    assert [kind for kind, _ in events] == ["delta", "reset", "search", "delta", "done"]
    assert events[0][1] and preamble.startswith(events[0][1])          # 过场话太长，前面一截已经送出去了
    assert events[3][1] == "通高 88 米哦 [1]。"


def test_search_rounds_are_capped_so_the_guide_must_answer_in_the_end(monkeypatch, area):
    area_id, _ = area
    model = _Model(
        *[_call(["灵山大佛 高度"], identifier=f"call_{index}")
          for index in range(chat.MAX_SEARCH_ROUNDS)],
        _say("通高 88 米哦 [1]。"))
    monkeypatch.setattr(chat, "_completion_stream", model)

    _, events = _run("大佛多高", area_id)
    assert [tools is not None for _, tools, _ in model.seen] == (
        [True] * chat.MAX_SEARCH_ROUNDS + [False])                     # 最后一次收走工具
    assert [kind for kind, _ in events].count("search") == chat.MAX_SEARCH_ROUNDS
    assert events[-2:] == [("delta", "通高 88 米哦 [1]。"), ("done", "fake-model")]


def test_a_turn_without_a_search_carries_history_and_needs_no_sources(monkeypatch, area):
    area_id, _ = area
    model = _Model(_say("在的呀，有什么想问的尽管说。"))
    monkeypatch.setattr(chat, "_completion_stream", model)

    search, events = _run("在吗？", area_id, history=[
        {"role": "user", "content": "门票多少钱"},
        {"role": "assistant", "content": "成人票 80 元 [1]。"}])
    assert events == [("delta", "在的呀，有什么想问的尽管说。"), ("done", "fake-model")]
    assert search.hits == [] and search.queries == []                   # 寒暄不用查资料
    # 历史带给了模型：上一轮的角标去掉，这一轮的问题排在最后
    messages = model.seen[0][0]
    assert [item["role"] for item in messages] == ["system", "user", "assistant", "user"]
    assert messages[2]["content"] == "成人票 80 元。"
    assert messages[3]["content"] == "在吗？"


def test_model_failures_never_leave_the_tourist_hanging(monkeypatch, area):
    area_id, _ = area
    monkeypatch.setattr(chat, "_completion_stream", _Model(_boom()))
    _, events = _run("门票多少钱", area_id)                             # 一上来就出错：按原话查一次
    assert events[0][0] == "search"
    assert "80 元" in _text(events) and llm.LLM_FAILED_NOTE in _text(events)
    assert events[-1] == ("done", "extractive")

    monkeypatch.setattr(chat, "_completion_stream", _Model(_call(["门票价格"]), _cut_off()))
    _, events = _run("门票多少钱", area_id)                             # 查完了，已经说了一半，断线
    assert _text(events).startswith("成人票是 80 元一人")
    assert events[-2:] == [("delta", chat.INTERRUPTED_NOTE), ("done", "fake-model")]

    model = _Model(_call(["灵山大佛 高度"]), iter([]))                 # 查完了却一个字没说
    monkeypatch.setattr(chat, "_completion_stream", model)
    _, events = _run("大佛多高", area_id)
    assert "88" in _text(events) and llm.LLM_FAILED_NOTE in _text(events)   # 用已经查到的块兜底，不再查
    assert [kind for kind, _ in events].count("search") == 1
    assert events[-1] == ("done", "extractive")


def test_unsupported_spots_claims_the_guide_has_not_earned():
    history = [{"role": "user", "content": "我带我妈去，她 68 了"},
               {"role": "assistant", "content": "可以买半价票，105元 [2]。"}]
    plain = chat.unsupported
    assert not plain("在的呀，有什么想问的尽管说。", "在吗？", [])          # 寒暄
    assert not plain("半价票是 105 元哦。", "那多少钱", history)          # 前面对话里说过的数字
    assert not plain("你妈妈 68 岁，可以买半价票。", "门票多少钱", history)   # 游客自己说过的数字
    assert plain("成人票210元一张。", "门票多少钱", history)              # 210 哪儿都没出现过：只能是它的记忆
    assert plain("这个资料里没写到具体要走多久哦。", "要走多久", history)  # 没查就说资料里没有
    assert plain("台阶有216级 [1]。", "大佛脚下", [])                    # 角标里的数字不算依据


def test_skipping_the_search_gets_sent_back_to_check_first(monkeypatch, area):
    area_id, _ = area
    model = _Model(
        _say("成人票210元一张，老人有优惠。"),             # 没查资料，就想凭记忆报票价
        _call(["灵山胜境 门票价格"]),                      # 被拦下后，强制它先查
        _say("成人票 80 元 [1]。"))
    monkeypatch.setattr(chat, "_completion_stream", model)

    search, events = _run("门票多少钱", area_id)
    assert [kind for kind, _ in events] == ["search", "delta", "done"]
    assert "210" not in _text(events) and "80 元" in _text(events)     # 凭记忆说的那一版一个字都没露出来
    assert [item[2] for item in model.seen] == [False, True, False]    # 只有被拦下后的那一趟是强制的
    assert search.queries == ["灵山胜境 门票价格"]


def test_text_pushed_out_before_the_check_is_taken_back(monkeypatch, area):
    area_id, _ = area
    model = _Model(
        _say("灵山胜境的门票情况是这样的呀，我给你说一下：成人票210元一张。"),
        _call(["灵山胜境 门票价格"]),
        _say("成人票 80 元 [1]。"))
    monkeypatch.setattr(chat, "_completion_stream", model)

    _, events = _run("门票多少钱", area_id)
    assert [kind for kind, _ in events] == ["delta", "reset", "search", "delta", "done"]
    assert "210" not in events[0][1]                                   # 送出去的前半截里没有不该说的
    assert events[-2][1] == "成人票 80 元 [1]。"


def test_saying_not_found_requires_a_search_first(monkeypatch, area):
    area_id, _ = area
    model = _Model(
        _say("这个资料里没写到哦。"),                   # 没查就说资料里没有
        _call(["灵山胜境 索道"]),
        _say("景区资料里没有写到索道哦。"))              # 查过了，就可以这么说
    monkeypatch.setattr(chat, "_completion_stream", model)

    search, events = _run("有索道吗", area_id)
    assert [kind for kind, _ in events] == ["search", "delta", "done"]
    assert _text(events) == "景区资料里没有写到索道哦。" and search.hits == []


def test_the_check_gives_up_after_too_many_forced_searches(monkeypatch, area):
    """强制查了几次，模型还是没给出能用的检索词：不能再拦下去，否则对话永远结束不了。"""
    area_id, _ = area
    model = _Model(
        *[_say("这个资料里没写到哦。"), _call_parsing_to_nothing()] * chat.MAX_FORCED,
        _say("这个资料里没写到哦。"))
    monkeypatch.setattr(chat, "_completion_stream", model)

    _, events = _run("有索道吗", area_id)
    assert events[-1] == ("done", "fake-model") and _text(events) == "这个资料里没写到哦。"


def _call_parsing_to_nothing():
    return [_chunk(calls=[(0, "", chat.TOOL_NAME, "不是 JSON")])]


def test_without_a_model_nobody_decides_what_to_search(monkeypatch, area):
    area_id, _ = area
    monkeypatch.setattr(llm, "is_configured", lambda: False)

    def never(settings, messages, tools):
        raise AssertionError("未配置大模型时不应该发起请求")

    monkeypatch.setattr(chat, "_completion_stream", never)
    search, events = _run("门票多少钱", area_id, settings=None)
    assert events[0] == ("search", ["门票多少钱"])                      # 退回固定流程：按原话查一次
    assert "80 元" in _text(events) and llm.NOT_CONFIGURED_NOTE in _text(events)
    assert events[-1] == ("done", "extractive")
    # 抽取式回答只贴得分最高的两块；这里门票只召回一块，角标 [1] 对的就是它
    cited = chat.cited_sources(_text(events), search.citations)
    assert [source["n"] for source in cited] == [1]
    assert len(search.hits) == 1 and "80 元" in search.hits[0]["content"]


# ---------------- 接口层 ----------------

@pytest.fixture
def online(monkeypatch):
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "_settings", lambda: FAKE)
    return monkeypatch


def test_ask_stream_logs_the_turn_and_the_guide_remembers_the_session(online, monkeypatch):
    model = _Model(
        _call(["灵山大佛 高度"]),
        _say("通高 88 米哦 [1]。你大概几点到景区呀？"),
        _say("上午 10 点到的话人还不算多，可以先去看大佛。"))
    monkeypatch.setattr(chat, "_completion_stream", model)
    with TestClient(app) as client:
        area_id, area_name = _seed(client)
        first = _sse(client.post("/api/public/ask/stream", json={"area_id": area_id, "q": "大佛有多高"}))
        kinds = [kind for kind, _ in first]
        assert kinds[0] == "meta" and kinds[-1] == "done" and "search" in kinds
        # 线上格式：delta 带一段正文，search 带检索词列表（页面靠这两个键渲染）
        assert all(set(payload) == {"text"} and isinstance(payload["text"], str)
                   for kind, payload in first if kind == "delta")
        assert all(set(payload) == {"queries"} for kind, payload in first if kind == "search")
        meta, done = first[0][1], first[-1][1]
        session_id = done["session_id"]
        assert chat.SESSION_ID.fullmatch(session_id)
        assert meta == {"qa_id": done["qa_id"], "session_id": session_id}
        assert done["answer"] == "通高 88 米哦 [1]。你大概几点到景区呀？"
        assert done["model"] == "fake-model"
        # 来源只列回答真正引用到的块；查过但没用上的（同一个检索词的其余几块）不挂。
        # sources 是这一轮检索到的全部块：模型漏标角标时，页面退而显示它们
        assert [source["n"] for source in done["citations"]] == [1]
        assert done["citations"][0]["title"] and done["citations"][0]["doc_name"]
        assert done["searches"] == ["灵山大佛 高度"]
        assert len(done["sources"]) >= len(done["citations"])
        assert all(source["chunk_id"] in [item["chunk_id"] for item in done["sources"]]
                   for source in done["citations"])
        assert [source["n"] for source in done["sources"]] == list(range(1, len(done["sources"]) + 1))
        assert "sk-test-secret-0000" not in json.dumps(done)            # 密钥不出现在响应里
        with session() as conn:
            assert row(conn, "SELECT question, answer, model, session_id FROM qa_log WHERE id=?",
                       (done["qa_id"],)) == {
                "question": "大佛有多高", "answer": done["answer"],
                "model": "fake-model", "session_id": session_id}
            logged = rows(conn, "SELECT chunk_id, rank FROM qa_log_chunk WHERE qa_id=? ORDER BY rank",
                          (done["qa_id"],))
        # 查到的块全部留底，rank 就是模型看到的资料编号
        assert [item["rank"] for item in logged] == list(range(1, len(logged) + 1))
        assert [source["chunk_id"] for source in done["citations"]] == [logged[0]["chunk_id"]]

        # 第二轮带着同一个会话标识：导游记得上一轮
        second = _sse(client.post("/api/public/ask/stream", json={
            "area_id": area_id, "q": "我上午 10 点到", "session_id": session_id}))
        kinds = [kind for kind, _ in second]
        assert kinds[0] == "meta" and kinds[-1] == "done" and set(kinds) == {"meta", "delta", "done"}
        assert "".join(payload["text"] for kind, payload in second if kind == "delta") == (
            "上午 10 点到的话人还不算多，可以先去看大佛。")
        assert second[-1][1]["session_id"] == session_id
        messages = model.seen[-1][0]
        assert [item["role"] for item in messages] == ["system", "user", "assistant", "user"]
        assert messages[1]["content"] == "大佛有多高"
        assert messages[2]["content"] == "通高 88 米哦。你大概几点到景区呀？"   # 历史里的角标去掉了
        assert messages[3]["content"] == "我上午 10 点到"
        assert area_name in messages[0]["content"]                   # 导游知道自己在哪个景区

        # 刷新页面后用同一个标识取回整段对话
        history = client.get(f"/api/public/sessions/{session_id}", params={"area_id": area_id})
        assert history.status_code == 200
        turns = history.json()["turns"]
        assert [turn["question"] for turn in turns] == ["大佛有多高", "我上午 10 点到"]
        assert [source["n"] for source in turns[0]["citations"]] == [1]
        assert turns[0]["citations"][0]["chunk_id"] == logged[0]["chunk_id"]
        assert turns[0]["model"] == "fake-model" and turns[0]["satisfied"] is None
        assert turns[1]["citations"] == []                             # 没查资料的一轮不挂来源
        assert "sk-test-secret-0000" not in history.text


def test_markers_that_match_no_source_are_dropped_from_the_answer_and_the_log(online, monkeypatch):
    model = _Model(
        _call(["灵山大佛 高度"]),
        _say("通高 88 米哦 [1]。台阶有216级 [3]。"),          # 只查到两块，[3] 是越界的
        _say("台阶有216级 [1]，慢慢走。"))                   # 这一轮没查资料，[1] 是上一轮的编号
    monkeypatch.setattr(chat, "_completion_stream", model)
    with TestClient(app) as client:
        area_id, _ = _seed(client)
        first = _sse(client.post("/api/public/ask/stream", json={"area_id": area_id, "q": "大佛多高"}))
        session_id = first[-1][1]["session_id"]
        second = _sse(client.post("/api/public/ask/stream", json={
            "area_id": area_id, "q": "那台阶呢", "session_id": session_id}))
        assert second[0][1]["session_id"] == session_id and "search" not in [kind for kind, _ in second]
        # 这个景区只查得到一块资料：越界的 [3] 和没查资料那一轮的 [1] 都不留在定稿里
        assert first[-1][1]["answer"] == "通高 88 米哦 [1]。台阶有216级。"
        assert second[-1][1]["answer"] == "台阶有216级，慢慢走。"
        assert second[-1][1]["citations"] == []
        with session() as conn:
            assert row(conn, "SELECT answer FROM qa_log WHERE id=?",
                       (second[-1][1]["qa_id"],))["answer"] == "台阶有216级，慢慢走。"


def test_a_session_is_bound_to_the_area_it_started_in(online, monkeypatch):
    model = _Model(_say("在的呀。"), _say("你好呀。"))
    monkeypatch.setattr(chat, "_completion_stream", model)
    with TestClient(app) as client:
        area_id, _ = _seed(client)
        other_id, _ = _seed(client)
        session_id = _sse(client.post("/api/public/ask/stream", json={
            "area_id": area_id, "q": "在吗"}))[-1][1]["session_id"]
        assert client.get(f"/api/public/sessions/{session_id}",
                          params={"area_id": other_id}).json()["turns"] == []
        # 会话标识被带到别的景区提问：读不到原来那个景区聊过的内容
        client.post("/api/public/ask/stream", json={
            "area_id": other_id, "q": "在吗", "session_id": session_id})
        assert [item["role"] for item in model.seen[-1][0]] == ["system", "user"]


def test_preamble_pushed_out_before_a_search_is_not_in_the_final_answer(online, monkeypatch):
    preamble = "好的呀，你想了解灵山大佛的高度，我这就去帮你查一下景区的官方资料哈。"
    model = _Model(_call(["灵山大佛 高度"], preamble=preamble), _say("通高 88 米哦 [1]。"))
    monkeypatch.setattr(chat, "_completion_stream", model)
    with TestClient(app) as client:
        area_id, _ = _seed(client)
        events = _sse(client.post("/api/public/ask/stream", json={"area_id": area_id, "q": "大佛多高"}))
        assert [kind for kind, _ in events][:4] == ["meta", "delta", "reset", "search"]
        done = events[-1][1]
        assert done["answer"] == "通高 88 米哦 [1]。"
        with session() as conn:
            assert row(conn, "SELECT answer FROM qa_log WHERE id=?",
                       (done["qa_id"],))["answer"] == done["answer"]


def test_a_turn_that_produced_nothing_leaves_no_log_row(online, monkeypatch):
    def broken(question, history, search, area_name=""):
        raise RuntimeError("boom")
        yield  # noqa: unreachable

    monkeypatch.setattr(chat, "stream_chat", broken)
    with TestClient(app) as client:
        area_id, _ = _seed(client)
        events = _sse(client.post("/api/public/ask/stream", json={"area_id": area_id, "q": "大佛多高"}))
        assert [kind for kind, _ in events] == ["meta", "error"]
        assert events[1][1] == {"detail": "生成失败，请重试"}
        with session() as conn:
            assert row(conn, "SELECT COUNT(*) AS n FROM qa_log WHERE area_id=?",
                       (area_id,))["n"] == 0                       # 占位的那一行删掉了，不污染热词


def test_ask_stream_validates_its_input_and_leaves_ask_untouched(online, monkeypatch):
    with TestClient(app) as client:
        area_id, _ = _seed(client)
        body = {"area_id": area_id, "q": "门票多少钱"}
        stream = "/api/public/ask/stream"
        assert client.post(stream, json=dict(body, session_id="有空格的 id")).status_code == 422
        assert client.post(stream, json=dict(body, session_id="x" * 65)).status_code == 422
        assert client.post(stream, json=dict(body, area_id="nope")).status_code == 404
        assert client.get("/api/public/sessions/bad id!", params={"area_id": area_id}).status_code == 422
        assert client.get(f"/api/public/sessions/whatever", params={"area_id": "nope"}).status_code == 404

        # /ask 还是单轮的严格问答：不带会话，日志里的会话标识是空串
        monkeypatch.setattr(llm, "_chat", lambda settings, messages: "成人票 80 元 [1]。")
        asked = client.post("/api/public/ask", json=body).json()
        assert "session_id" not in asked and asked["model"] == "fake-model"
        with session() as conn:
            assert row(conn, "SELECT session_id, model FROM qa_log WHERE id=?",
                       (asked["qa_id"],)) == {"session_id": "", "model": "fake-model"}
