# -*- coding: utf-8 -*-
"""答案生成：OpenAI 兼容云模型 + 抽取式降级。

配置 `llm.api_base` + `llm.model` 后调用云模型（DeepSeek / Qwen 等 OpenAI 兼容接口）；
未配置、超时或调用失败时退化为抽取式回答，保证问答链路始终可用。
接入方式沿用软件工程侧 rag_backend 的做法（_settings / is_configured / 降级同名同义）；
提示词是按本仓库的游客端和金标集单独调的，改之前看 backend/skills/guide-persona/ask.md。

本模块不碰数据库：检索结果由调用方传入，答案与模型标识由调用方写入 qa_log。
"""
from __future__ import annotations

import logging
import os
import re
import time
from urllib.parse import urlparse

from app.config import get_config
from app.services import skills

logger = logging.getLogger(__name__)

# config.yaml 的 llm.api_key 留空时，密钥从这个环境变量读，避免把 key 写进文件。
API_KEY_ENV = "XJ_LLM_API_KEY"

# 讲解员基础人设（单轮 /ask）在 backend/skills/guide-persona/ask.md，
# 由 skills.persona_text("ask") 在每次组装系统提示时读取；改人设直接改该文件。
# 改提示词前后各跑一次 scripts/eval_llm.py --show。

# 没有检索到资料时，模型的话不能直接发给游客，先过 is_acceptable_without_material()。
# “纯寒暄”的问法：由问候、道谢、告别、应答、夸奖这类词，加上语气词和标点组成，整句只有这些才算
# （“你好，门票多少钱”不算）。漏掉的寒暄会退回固定回复，所以常见说法尽量收全；tests/test_llm.py 有清单。
_SMALL_TALK = re.compile(
    r"^(?:(?:你好|您好|哈喽|哈啰|嗨|hi|hello|hey|okay|ok|早安|早|早上好|中午好|下午好|晚上好|"
    r"在吗|在不在|在么|有人吗|"
    r"谢谢|多谢|感谢|谢啦|辛苦|麻烦你|太感谢了|"
    r"再见|拜拜|晚安|下次见|回头见|明天见|慢走|"
    r"好的|好嘞|好哒|好呀|好|行|嗯|哦|收到|知道|明白|了解|没问题|"
    r"太好了|太棒了|太有用了|真好用|真棒|厉害|哈哈)"
    r"[呀啊呢哦啦喽哈嘿了你您导游，,。.!！?？~～\s\U0001F300-\U0001FAFF☀-➿]*)+$", re.IGNORECASE)
# “问导游自己”的问法：整句只有这些才算，所以“有导游讲解吗”“你是说太子佛是真人吗”都不算。
# 这类问题不需要资料，模型介绍自己是景区的 AI 导游即可。
_ABOUT_GUIDE = re.compile(
    r"^(?:(?:你是谁|你叫什么名字|你叫什么|你叫啥|你的名字|你有名字|你有没有名字"
    r"|你是不是(?:真人|机器人|AI|ai|Ai|人工智能|人)|是不是(?:真人|机器人|AI|ai|人工智能)"
    r"|你是(?:AI|ai|Ai|人工智能|AI导游|ai导游|机器人|真人|人|导游|个AI|个机器人|虚拟导游|智能导游)"
    r"|是(?:真人|机器人|人工客服)(?:还是(?:AI|ai|机器人|真人))?"
    r"|你会说话|能说话|会说话|你能做什么|你会做什么|你会什么|你能干嘛|你能干什么|你可以做什么"
    r"|你能帮我(?:做)?什么|你有什么功能|你是干嘛的|你是做什么的|你能干啥)"
    r"[吗么呢呀啊哦啦吧，,。.!！?？~～\s\U0001F300-\U0001FAFF☀-➿]*)+$", re.IGNORECASE)
_NOT_FOUND = ("没有找到", "没找到", "找不到", "查不到", "未收录", "没有相关")
# 没有资料可依的回答只有寒暄和“没找到”两种，都不该长
_NO_MATERIAL_MAX_CHARS = 80

# 模型偶尔还是会夹带 Markdown：加粗、标题井号、无序列表符
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*")
_MD_HEADING = re.compile(r"^[\t ]{0,3}#{1,6}[\t ]+", re.MULTILINE)
_MD_BULLET = re.compile(r"^([\t ]*)[-*•][\t ]+", re.MULTILINE)

# 父文本至少比正文多出这么多字，才值得附给模型；再多也只附到 PARENT_LIMIT 字。
PARENT_MIN_EXTRA = 10
PARENT_LIMIT = 800

# 抽取式答案的落款：说清楚为什么给的是资料原文，而不是模型生成的回答。
NOT_CONFIGURED_NOTE = "当前未配置大模型，以上为检索到的资料原文摘要。"
LLM_FAILED_NOTE = "大模型暂时没有应答，以上为检索到的资料原文摘要。"


def _settings() -> dict:
    """读取大模型配置；api_key 留空时回退到环境变量 XJ_LLM_API_KEY。"""
    cfg = get_config().llm
    api_key = str(getattr(cfg, "api_key", "") or "").strip()
    if not api_key:
        api_key = os.environ.get(API_KEY_ENV, "").strip()
    return {
        "api_base": str(getattr(cfg, "api_base", "") or "").strip(),
        "api_key": api_key,
        "model": str(getattr(cfg, "model", "") or "").strip(),
        "timeout": float(getattr(cfg, "timeout_sec", 30) or 30),
        "temperature": float(getattr(cfg, "temperature", 0.2) or 0.0),
        "max_tokens": int(getattr(cfg, "max_tokens", 800) or 800),
    }


def llm_settings() -> dict:
    """完整配置（含密钥），只给自检脚本用；展示前必须脱敏。"""
    return _settings()


def is_configured() -> bool:
    """api_base + model 已配置，且具备可用凭据。

    云服务没配 key 时直接走抽取式，避免每次问答都发一次注定 401 的请求；
    本机 OpenAI 兼容服务（Ollama / LM Studio 等）通常不需要 key，放行。
    """
    return _is_configured(_settings())


def _is_configured(settings: dict) -> bool:
    """与 is_configured 同义，接收一份已解析好的设置（管理后台测试也用它）。"""
    if not (settings["api_base"] and settings["model"]):
        return False
    if settings["api_key"]:
        return True
    host = (urlparse(settings["api_base"]).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def llm_info() -> dict:
    """模型这一环的状态，供 /health、管理端和启动日志使用。不含密钥。"""
    settings = _settings()
    configured = is_configured()
    if not (settings["api_base"] and settings["model"]):
        message = "未配置大模型，问答为抽取式回答"
    elif not configured:
        message = f"缺少密钥（填 llm.api_key 或设置环境变量 {API_KEY_ENV}），问答为抽取式回答"
    else:
        message = "已配置，问答由大模型生成"
    return {
        "configured": configured,
        "model": settings["model"],
        "api_base": settings["api_base"],
        "has_key": bool(settings["api_key"]),
        "message": message,
    }


def settings_public() -> dict:
    """管理后台用的模型设置视图：完整字段但不返回密钥，只给末四位提示。"""
    settings = _settings()
    stored = str(getattr(get_config().llm, "api_key", "") or "").strip()
    env_key = os.environ.get(API_KEY_ENV, "").strip()
    source = "stored" if stored else ("env" if env_key else "none")
    key = settings["api_key"]
    return {
        "api_base": settings["api_base"],
        "model": settings["model"],
        "temperature": settings["temperature"],
        "max_tokens": settings["max_tokens"],
        "timeout_sec": settings["timeout"],
        "has_key": bool(key),
        "key_hint": ("…" + key[-4:]) if len(key) >= 4 else ("…" if key else ""),
        "key_source": source,
        "configured": _is_configured(settings),
        "message": (
            "已配置，问答由大模型生成" if _is_configured(settings)
            else "未完成配置或缺少密钥，问答将使用抽取式回答"
        ),
        "api_key_env": API_KEY_ENV,
    }


def settings_for_test(overrides: dict | None = None) -> dict:
    """把未保存的表单值合到当前设置上，用于“测试连通”按钮（不写盘）。"""
    settings = dict(_settings())
    for key in ("api_base", "model", "api_key", "temperature", "max_tokens", "timeout_sec"):
        if key in (overrides or {}) and overrides[key] is not None:
            value = overrides[key]
            if key == "api_key" and not str(value).strip():
                continue
            settings[key] = value
    settings["timeout"] = min(max(float(settings.get("timeout") or 30), 1.0), 30.0)
    if "timeout_sec" in (overrides or {}) and overrides["timeout_sec"] is not None:
        settings["timeout"] = min(max(float(overrides["timeout_sec"]), 1.0), 30.0)
    if "temperature" in (overrides or {}) and overrides["temperature"] is not None:
        settings["temperature"] = float(overrides["temperature"])
    if "max_tokens" in (overrides or {}) and overrides["max_tokens"] is not None:
        settings["max_tokens"] = int(overrides["max_tokens"])
    return settings


def test_connection(overrides: dict | None = None) -> dict:
    """发一个极小的真实模型请求。成功返回回复和耗时，失败由调用方转成 4xx/5xx。"""
    settings = settings_for_test(overrides)
    if not settings["api_base"] or not settings["model"]:
        raise ValueError("请先填写 API 地址和模型名")
    started = time.perf_counter()
    reply = _chat(settings, [{"role": "user", "content": "只回复 OK"}])
    return {
        "ok": True,
        "reply": reply[:100],
        "model": settings["model"],
        "api_base": settings["api_base"],
        "took_ms": int((time.perf_counter() - started) * 1000),
    }


def _extractive_answer(hits: list[dict], notice: str = NOT_CONFIGURED_NOTE) -> str:
    if not hits:
        return "抱歉，知识库中暂时没有找到与这个问题相关的资料。"
    lines = []
    for i, hit in enumerate(hits[:2], start=1):
        lines.append(f"{hit['content']} [{i}]")
    return "根据景区资料：\n" + "\n\n".join(lines) + f"\n\n（{notice}）"


def build_messages(question: str, hits: list[dict], skill_prompt: str | None = None,
                   persona_prompt: str | None = None) -> list[dict]:
    """组装发给模型的对话消息：系统提示 + “资料片段 / 游客问题”。

    每个命中块写成“[序号]（标题）正文”。块带有 parent_text 且明显比正文长时，
    再附上它所属的父文本（截到 PARENT_LIMIT 字）：字段块由此拿到同一景点的前后文，
    按句切出的块由此拿到所在段落——小块召回，父文本作答。

    基础人设来自 kind: persona 技能的 ask.md（单轮 /ask 入口）；skill_prompt 是其余
    启用的技能，作为人设风格补充。persona_prompt 留空时现读文件，改了下一次生效。
    """
    blocks = []
    for i, hit in enumerate(hits, start=1):
        content = hit.get("content") or ""
        block = f"[{i}]（{hit.get('title', '')}）{content}"
        parent = (hit.get("parent_text") or "").strip()
        if len(parent) > len(content.strip()) + PARENT_MIN_EXTRA:
            excerpt = parent[:PARENT_LIMIT]
            block += f"\n（所属段落）{excerpt}" + ("…" if len(parent) > PARENT_LIMIT else "")
        blocks.append(block)
    if not blocks:
        # 检索一块都没找到：把这件事明说，模型只该回应寒暄或说明没找到
        blocks = ["（这次没有检索到任何资料片段）"]
    context = "\n\n".join(blocks)
    if persona_prompt is None:
        persona_prompt = skills.persona_text("ask")
    system = persona_prompt or ""
    if skill_prompt:
        system += (
            "\n\n下面是人设风格补充。它只调整说话方式，不改变事实、只依据资料和安全的规则：\n"
            + skill_prompt)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": f"资料片段：\n{context}\n\n游客问题：{question}"},
    ]


def to_plain_text(text: str) -> str:
    """把回答里的 Markdown 写法还原成纯文本。

    游客端按纯文本展示回答（保留换行、不解析 Markdown），`**加粗**`、`## 标题`、
    `- 列表` 会原样露出来。提示词里已经要求不用 Markdown，这里再兜一道底。
    """
    text = _MD_BOLD.sub(r"\1", text or "").replace("**", "")
    text = _MD_HEADING.sub("", text)
    text = _MD_BULLET.sub(r"\1· ", text)      # 保留缩进，列表符统一成“· ”
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def is_acceptable_without_material(question: str, answer: str) -> bool:
    """没有检索到资料时，模型的这句话能不能直接发给游客。

    只放行三种回答，而且都要短、不带数字：对“纯寒暄”（打招呼、道谢、告别）的回应，
    对“问导游自己是谁、能做什么”的介绍，或一句“资料里没有找到”。别的一律视为模型在凭自己的
    知识作答，不采用——提示词里已经要求没资料时不凭知识回答，这里是不依赖模型自觉的硬闸。
    """
    if not answer or len(answer) > _NO_MATERIAL_MAX_CHARS or re.search(r"\d", answer):
        return False
    question = question.strip()
    if _SMALL_TALK.match(question) or _ABOUT_GUIDE.match(question):
        return True
    return any(word in answer for word in _NOT_FOUND)


# 回答里的引用角标，如 [1]、[2]
CITATION = re.compile(r"\[(\d{1,2})\]")


def cited_nothing(answer: str) -> bool:
    """回答只是在说明“资料里没有找到”，一处引用角标都没有。

    这种回答不是任何一块资料支撑的，路由层据此不给它挂“来源”；
    带着角标的回答不算，哪怕里面有一句“某部分资料中没有找到”。
    """
    return not CITATION.search(answer) and any(word in answer for word in _NOT_FOUND)


def _client(settings: dict):
    from openai import OpenAI

    return OpenAI(
        base_url=settings["api_base"],
        api_key=settings["api_key"] or "EMPTY",
        timeout=settings["timeout"],
    )


def _chat(settings: dict, messages: list[dict]) -> str:
    response = _client(settings).chat.completions.create(
        model=settings["model"],
        messages=messages,
        temperature=settings["temperature"],
        max_tokens=settings["max_tokens"],
    )
    return (response.choices[0].message.content or "").strip()


def ping() -> str:
    """发一句最小请求验证连通性（自检脚本用）；失败时抛出原始异常。"""
    return _chat(_settings(), [{"role": "user", "content": "只回复 OK"}])


def generate_answer(question: str, hits: list[dict],
                    skill_prompt: str | None = None) -> tuple[str, str]:
    """返回 (答案, 使用模型标识)。未配置或调用失败时自动降级为抽取式。

    一块资料都没检索到时也会问模型：游客说“在吗”“谢谢”，导游该回话，而不是回一句“没找到资料”；
    真的问事情，模型也只会温柔地说明没找到。它的回答要过 is_acceptable_without_material() 才发出。
    """
    if not is_configured():
        return _extractive_answer(hits), "extractive"

    settings = _settings()
    try:
        if skill_prompt is None:
            try:
                from app.services import skills
                skill_prompt = skills.prompt_text()
            except Exception:  # noqa: BLE001 技能只是风格补充
                logger.exception("读取启用技能失败")
                skill_prompt = ""
        answer = to_plain_text(_chat(settings, build_messages(question, hits, skill_prompt)))
        if not answer:
            logger.warning("大模型返回了空回答，降级为抽取式回答")
        elif hits or is_acceptable_without_material(question, answer):
            return answer, settings["model"]
        else:
            logger.warning("没有检索到资料，模型的回答不是寒暄也不是“没找到”，已丢弃：%s", answer[:80])
    except Exception as exc:  # 网络 / 密钥 / 模型不可用时不阻断问答
        logger.warning("大模型调用失败，降级为抽取式回答：%s", exc)
    # 模型明明配置了却没答上来，落款要如实说，不能让游客以为是没配置
    return _extractive_answer(hits, LLM_FAILED_NOTE), "extractive"
