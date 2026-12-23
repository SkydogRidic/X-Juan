# -*- coding: utf-8 -*-
"""大模型作答、降级与状态展示的测试（临时库；不访问网络）。"""
from __future__ import annotations

import json
import types
import uuid

import pytest
from fastapi.testclient import TestClient

import app.routers.public as public
import app.services.llm as llm
from app.db import row, session
from app.main import app

DOC_TEXT = "灵山胜境开放时间为 8:30 到 17:30。\n\n门票价格为 80 元，儿童半价。"
NO_HITS_REPLY = "抱歉，知识库中暂时没有找到与这个问题相关的资料。"

# 假的模型配置：域名不存在，测试里所有会发请求的函数都被替换掉，它永远不会被真的调用
FAKE = {"api_base": "https://example.invalid/v1", "api_key": "sk-test-secret-0000",
        "model": "fake-model", "timeout": 1, "temperature": 0.0, "max_tokens": 16}


@pytest.fixture
def configure(monkeypatch):
    """替换配置读取（只有 llm 一段：想测哪项就给哪项，缺的走代码里的默认值）。

    开发机上可能存着真实的模型密钥，先把它从环境里拿掉，保证它不参与判断。
    """
    monkeypatch.delenv(llm.API_KEY_ENV, raising=False)

    def apply(**values):
        monkeypatch.setattr(llm, "get_config",
                            lambda: types.SimpleNamespace(llm=types.SimpleNamespace(**values)))
    return apply


def _headers(client: TestClient) -> dict:
    response = client.post(
        "/api/admin/login", json={"username": "admin", "password": "admin"})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["token"]}


def _approved_area(client: TestClient) -> str:
    """建一个景区，上传一份资料并把知识块全部审核通过，返回景区 id。"""
    headers = _headers(client)
    area = client.post("/api/admin/areas", headers=headers,
                       json={"name": f"模型测试景区-{uuid.uuid4().hex[:8]}", "tag": "pytest"}).json()
    response = client.post(
        "/api/admin/docs", headers=headers,
        data={"area_id": area["id"], "name": "模型测试.txt", "doc_type": "long_doc"},
        files={"file": ("模型测试.txt", DOC_TEXT.encode("utf-8"), "text/plain")})
    assert response.status_code == 201
    chunks = client.get(
        f"/api/admin/docs/{response.json()['id']}/chunks", headers=headers).json()
    for chunk in chunks:
        approved = client.patch(
            f"/api/admin/chunks/{chunk['id']}", headers=headers, json={"status": "approved"})
        assert approved.status_code == 200
    return area["id"]


# ---------------- 配置与状态 ----------------

def test_key_falls_back_to_environment_variable(configure, monkeypatch):
    configure(api_base="https://api.example.com/v1", model="m", api_key="")
    monkeypatch.setenv(llm.API_KEY_ENV, "  sk-from-env  ")
    assert llm.llm_settings()["api_key"] == "sk-from-env"
    configure(api_base="https://api.example.com/v1", model="m", api_key="sk-from-config")
    assert llm.llm_settings()["api_key"] == "sk-from-config"    # 配置里填了就以配置为准


def test_is_configured_needs_endpoint_model_and_credential(configure, monkeypatch):
    cloud = {"api_base": "https://api.deepseek.com/v1", "model": "deepseek-chat"}
    configure(**cloud, api_key="")
    assert not llm.is_configured()        # 云服务没给密钥：不去发一次注定 401 的请求
    monkeypatch.setenv(llm.API_KEY_ENV, "sk-x")
    assert llm.is_configured()
    monkeypatch.delenv(llm.API_KEY_ENV)
    configure(api_base=cloud["api_base"], api_key="sk-x", model="")
    assert not llm.is_configured()
    configure(api_base="http://127.0.0.1:11434/v1", model="qwen2.5:7b", api_key="")
    assert llm.is_configured()            # 本机服务不需要密钥


def test_llm_info_reports_state_without_leaking_key(configure, monkeypatch):
    configure(api_base="", model="", api_key="")
    info = llm.llm_info()
    assert info["configured"] is False and info["model"] == "" and "未配置" in info["message"]

    configure(api_base="https://api.deepseek.com/v1", model="deepseek-chat", api_key="")
    info = llm.llm_info()
    assert info["configured"] is False and info["has_key"] is False and "缺少密钥" in info["message"]

    monkeypatch.setenv(llm.API_KEY_ENV, "sk-test-secret-0000")
    assert llm.llm_info() == {
        "configured": True, "model": "deepseek-chat",
        "api_base": "https://api.deepseek.com/v1", "has_key": True,
        "message": "已配置，问答由大模型生成"}
    assert "sk-test-secret-0000" not in json.dumps(llm.llm_info())


# ---------------- 作答与降级 ----------------

def test_generate_answer_sends_parent_text_and_returns_model(monkeypatch):
    sent = []

    def fake_chat(settings, messages):
        sent.append(messages)
        return "通高 88 米。"

    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "_settings", lambda: FAKE)
    monkeypatch.setattr(llm, "_chat", fake_chat)
    hits = [{"title": "大佛 · 参数", "content": "通高 88 米。",
             "parent_text": "大佛：通高 88 米，佛体 79 米，莲花瓣 9 米。"}]
    assert llm.generate_answer("大佛多高", hits) == ("通高 88 米。", "fake-model")
    # 交给模型的就是带父文本的那份消息：小块召回，父文本作答
    assert sent == [llm.build_messages("大佛多高", hits)]
    assert "（所属段落）大佛：通高 88 米" in sent[0][1]["content"]


def test_generate_answer_falls_back_when_llm_fails_or_stays_silent(monkeypatch):
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "_settings", lambda: FAKE)
    hits = [{"title": "票务", "content": "门票 210 元", "parent_text": ""}]

    def boom(settings, messages):
        raise RuntimeError("network down")

    monkeypatch.setattr(llm, "_chat", boom)
    answer, model = llm.generate_answer("门票多少钱", hits)
    assert model == "extractive" and "门票 210 元" in answer
    # 配置了模型却没答上来：落款要说“暂时没有应答”，不能让游客以为是没配置
    assert llm.LLM_FAILED_NOTE in answer and llm.NOT_CONFIGURED_NOTE not in answer

    monkeypatch.setattr(llm, "_chat", lambda settings, messages: "   ")
    answer, model = llm.generate_answer("门票多少钱", hits)
    assert model == "extractive" and llm.LLM_FAILED_NOTE in answer


def test_generate_answer_stays_extractive_without_usable_configuration(configure, monkeypatch):
    def never(settings, messages):
        raise AssertionError("未配置大模型时不应该发起请求")

    monkeypatch.setattr(llm, "_chat", never)
    hits = [{"title": "票务", "content": "门票 210 元"}]
    configure(api_base="", model="", api_key="")
    answer, model = llm.generate_answer("门票多少钱", hits)
    assert model == "extractive" and llm.NOT_CONFIGURED_NOTE in answer
    # 云服务缺密钥同样不发请求
    configure(api_base="https://api.deepseek.com/v1", model="deepseek-chat", api_key="")
    assert llm.generate_answer("门票多少钱", hits) == (answer, "extractive")


def test_to_plain_text_strips_markdown():
    raw = ("## 开放时间\n\n- **九龙灌浴**：10:00 [1]\n  - 周末加场\n* 备注：\n\n\n\n结尾**")
    assert llm.to_plain_text(raw) == (
        "开放时间\n\n· 九龙灌浴：10:00 [1]\n  · 周末加场\n· 备注：\n\n结尾")
    assert llm.to_plain_text("") == "" and llm.to_plain_text(None) == ""
    # 负号开头的数字、引用角标、普通的“·”不受影响
    assert llm.to_plain_text("优惠 10-15 元 [2] · 含餐") == "优惠 10-15 元 [2] · 含餐"


# ---------------- 没有检索到资料时：导游要会回话，但不能凭知识答题 ----------------

def test_build_messages_says_so_when_nothing_was_retrieved():
    messages = llm.build_messages("在吗？", [])
    assert [message["role"] for message in messages] == ["system", "user"]
    assert messages[1]["content"] == (
        "资料片段：\n（这次没有检索到任何资料片段）\n\n游客问题：在吗？")


def test_small_talk_table_covers_common_greetings_but_not_real_questions():
    is_small = llm._SMALL_TALK.match
    for question in ("你好", "你好，在吗", "在吗？", "谢谢啦", "太感谢了", "早上好", "晚上好", "好的",
                     "明白了，谢谢", "收到", "OK", "下次见", "哈哈哈", "辛苦啦", "你好😊"):
        assert is_small(question), question
    for question in ("你好，门票多少钱", "好的，那九龙灌浴几点", "在吗？我想问开放时间", "明白了门票多少钱",
                     "晚上几点关门", "早上去要预约吗", "好不好玩", "行不行", "可以带狗吗", ""):
        assert not is_small(question), question          # 带着真问题的，不算纯寒暄


def test_about_guide_table_matches_questions_about_the_guide_itself():
    is_about = llm._ABOUT_GUIDE.match
    for question in ("你是谁", "你是谁呀", "你是AI吗", "你是AI导游吗", "你是机器人吗", "你是真人吗", "你是不是真人",
                     "是真人吗", "是真人还是AI", "你会说话吗", "你能做什么", "你会什么", "你可以做什么",
                     "你叫什么名字", "你有名字吗", "你是干嘛的"):
        assert is_about(question), question
    for question in ("有导游讲解吗", "景区有导游吗", "请导游多少钱", "你是说大佛是真人吗", "太子佛是真人吗",
                     "导游几点上班", "AI导览机怎么租", "你能告诉我大佛多高吗", "你能做什么菜", ""):
        assert not is_about(question), question          # 问的是真人导游或景点，不是在问“你”


def test_without_material_only_small_talk_or_not_found_is_accepted():
    ok = llm.is_acceptable_without_material
    assert ok("在吗？", "在的呀，有什么想问的尽管说。")
    assert ok("你是AI吗", "是呀，我是景区的 AI 导游，不是真人哦。")
    assert ok("你能做什么", "我可以给你讲开放时间、演出、门票和路线。")
    assert ok("灵山有索道吗", "不好意思呀，资料中没有找到关于索道的内容。")
    assert not ok("灵山有索道吗", "灵山有索道的，就在大佛后面哦。")     # 没资料，却说出了事实
    assert not ok("灵山有索道吗", "不好意思呀，这个我真不清楚呢。")     # 没说明是资料里没有
    assert not ok("门票多少钱", "不好意思呀，资料中没有找到门票价格 [1]。")   # 带了数字（角标也算）
    assert not ok("在吗？", "欢迎来到灵山胜境，开放时间是8:00-17:30哦。")
    assert not ok("你是谁", "我是景区的 AI 导游呀。门票是210元。")
    assert not ok("有导游讲解吗", "有的，景区提供导游讲解服务哦。")      # 问的是真人导游，没资料不能答
    assert not ok("在吗？", "在的呀。" * 30)                              # 太长了
    assert not ok("在吗？", "")


def test_cited_nothing_detects_a_pure_not_found_answer():
    assert llm.cited_nothing("不好意思呀，资料中没有找到关于索道的内容。")
    assert llm.cited_nothing("资料中没有找到相关内容")
    assert not llm.cited_nothing("大佛的高度资料中没有找到哦。登云道一共216级 [2]。")   # 回答了一部分，带着角标
    assert not llm.cited_nothing("成人票210元 [1]。")
    assert not llm.cited_nothing("在的呀，有什么想问的尽管说。")


def test_generate_answer_without_hits_lets_the_guide_answer_small_talk(monkeypatch):
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "_settings", lambda: FAKE)
    replies = iter(["在的呀，有什么想问的尽管说。",
                    "不好意思呀，资料中没有找到关于索道的内容。",
                    "灵山有索道的，就在大佛后面哦。"])
    monkeypatch.setattr(llm, "_chat", lambda settings, messages: next(replies))

    # 游客打招呼：导游回话，而不是“没找到资料”
    assert llm.generate_answer("在吗？", []) == ("在的呀，有什么想问的尽管说。", "fake-model")
    # 真的问事情：模型温柔地说明没找到，照样发出去
    assert llm.generate_answer("灵山有索道吗", []) == (
        "不好意思呀，资料中没有找到关于索道的内容。", "fake-model")
    # 没资料却说出了事实：不采用，退回固定回复
    assert llm.generate_answer("灵山有索道吗", []) == (NO_HITS_REPLY, "extractive")


def test_generate_answer_without_hits_stays_offline_when_not_configured(configure, monkeypatch):
    def never(settings, messages):
        raise AssertionError("未配置大模型时不应该发起请求")

    monkeypatch.setattr(llm, "_chat", never)
    configure(api_base="", model="", api_key="")
    assert llm.generate_answer("在吗？", []) == (NO_HITS_REPLY, "extractive")


# ---------------- 接口层 ----------------

def test_ask_logs_model_and_falls_back_to_extractive(monkeypatch):
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "_settings", lambda: FAKE)
    monkeypatch.setattr(
        llm, "_chat", lambda settings, messages: "成人票 80 元，儿童半价 [1]。")
    with TestClient(app) as client:
        area_id = _approved_area(client)
        response = client.post(
            "/api/public/ask", json={"area_id": area_id, "q": "门票多少钱"})
        asked = response.json()
        assert asked["model"] == "fake-model"
        assert asked["answer"] == "成人票 80 元，儿童半价 [1]。"
        assert [cite["title"] for cite in asked["citations"]]       # 引用照常返回，可点开核对
        assert "sk-test-secret-0000" not in response.text          # 密钥不出现在响应里
        with session() as conn:
            assert row(conn, "SELECT question, answer, model FROM qa_log WHERE id=?",
                       (asked["qa_id"],)) == {
                "question": "门票多少钱", "answer": "成人票 80 元，儿童半价 [1]。",
                "model": "fake-model"}

        # 模型挂了：游客照样拿到抽取式回答，日志如实记成 extractive
        def boom(settings, messages):
            raise RuntimeError("network down")

        monkeypatch.setattr(llm, "_chat", boom)
        asked = client.post(
            "/api/public/ask", json={"area_id": area_id, "q": "门票多少钱"}).json()
        assert asked["model"] == "extractive"
        assert "80" in asked["answer"] and llm.LLM_FAILED_NOTE in asked["answer"]
        with session() as conn:
            assert row(conn, "SELECT model FROM qa_log WHERE id=?",
                       (asked["qa_id"],))["model"] == "extractive"


def test_health_and_meta_expose_llm_state_but_not_key(monkeypatch):
    monkeypatch.setattr(llm, "is_configured", lambda: False)
    monkeypatch.setattr(llm, "_settings", lambda: FAKE)
    expected = {
        "configured": False, "model": "fake-model", "api_base": "https://example.invalid/v1",
        "has_key": True,
        "message": "缺少密钥（填 llm.api_key 或设置环境变量 XJ_LLM_API_KEY），问答为抽取式回答"}
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.json()["llm"] == expected
        assert client.get("/api/admin/meta").status_code == 401   # 管理端状态仍要登录
        meta = client.get("/api/admin/meta", headers=_headers(client))
        assert meta.json()["llm"] == expected
        # /health 无需登录就能访问：两处响应都只说“有没有密钥”，不带密钥本身
        assert "sk-test-secret-0000" not in health.text + meta.text


def test_ask_answers_a_greeting_even_when_nothing_is_retrieved(monkeypatch):
    monkeypatch.setattr(public, "retrieve_for_answer", lambda *args, **kwargs: [])
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "_settings", lambda: FAKE)
    monkeypatch.setattr(
        llm, "_chat", lambda settings, messages: "在的呀，有什么想问的尽管说。")
    with TestClient(app) as client:
        area_id = _approved_area(client)
        response = client.post("/api/public/ask", json={"area_id": area_id, "q": "在吗？"})
        asked = response.json()
        # 一块资料都没检索到，游客照样得到导游的回话，日志记的是模型名
        assert asked["answer"] == "在的呀，有什么想问的尽管说。" and asked["model"] == "fake-model"
        assert asked["citations"] == [] and asked["hits"] == []
        with session() as conn:
            assert row(conn, "SELECT model FROM qa_log WHERE id=?",
                       (asked["qa_id"],))["model"] == "fake-model"


def test_ask_attaches_no_sources_to_a_pure_not_found_answer(monkeypatch):
    monkeypatch.setattr(llm, "is_configured", lambda: True)
    monkeypatch.setattr(llm, "_settings", lambda: FAKE)
    with TestClient(app) as client:
        area_id = _approved_area(client)
        body = {"area_id": area_id, "q": "门票多少钱"}

        # 回答只是在说“资料里没有找到”：检索到的块和它无关，不挂来源；检索日志照记
        monkeypatch.setattr(
            llm, "_chat", lambda settings, messages: "不好意思呀，资料中没有找到相关内容。")
        asked = client.post("/api/public/ask", json=body).json()
        assert asked["hits"] and asked["citations"] == []
        with session() as conn:
            logged = row(conn, "SELECT COUNT(*) AS n FROM qa_log_chunk WHERE qa_id=?",
                         (asked["qa_id"],))["n"]
        assert logged == len(asked["hits"])

        # 回答带着角标就照常挂来源，哪怕里面也有一句“没找到”
        monkeypatch.setattr(
            llm, "_chat", lambda settings, messages: "停车场的位置资料中没有找到。门票80元 [1]。")
        asked = client.post("/api/public/ask", json=body).json()
        assert [cite["chunk_id"] for cite in asked["citations"]] == [
            hit["chunk_id"] for hit in asked["hits"]]
