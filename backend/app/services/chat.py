# -*- coding: utf-8 -*-
"""多轮对话：由模型主导的 AI 导游（游客端“AI 导游”页，POST /api/public/ask/stream）。

问答有并行的两条链路，共用同一套检索（retrieve_for_answer）：

  /ask         单轮的严格问答。先按原话检索一次，再把资料塞给模型作答（llm.py）。
               给 API 接入和金标评估用，原样保留。
  /ask/stream  多轮对话。模型先看对话，自己决定这一轮要不要查知识库、查什么词，查完再开口；
               回答边生成边推送（SSE）。RAG 只是模型手里的一个查询工具。

多轮的做法仿照软件工程侧 rag_backend 的 /ask + /ask/stream：客户端带 session_id，
历史取自 qa_log 里同一会话最近几轮的问答，不另建表。

改 backend/skills/guide-persona/SKILL.md 之前、之后各跑一次 scripts/eval_chat.py --show（几段写好的多轮对话，
会真实调用模型）。它量不出“像不像导游”，但能把指代接不接得住、有没有乱标来源、
常识补充有没有写明，逐条摆出来给人看。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Iterator

from app.config import get_config
from app.services import llm, skills
from app.services.retrieval import retrieve_for_answer

logger = logging.getLogger(__name__)

# 会话标识：客户端第一次不带，由服务端生成；之后带同一个值
SESSION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 历史带给模型多少（config.yaml 的 chat 段可以改）：一问一答算一轮；总字数超了从最早的一轮开始丢
DEFAULT_HISTORY_TURNS = 10
DEFAULT_HISTORY_CHARS = 6000
MAX_SEARCH_ROUNDS = 3          # 一轮对话里最多让模型查几次资料；超过就收走工具，必须作答
MAX_QUERIES = 3                # 一次工具调用里的检索词上限
CHAT_TOP_K = 5                 # 每个检索词最多带回几块
CHAT_PARENT_LIMIT = 300        # 工具结果里每块最多附多少字的所属段落
PREAMBLE_HOLD = 16             # 开头这么多字先攒着，见 _model_turn

# 模型调用工具前常先说一句“我查一下”。这句话不发给游客：开头一小段先攒着，
# 这一趟以工具调用结束就丢掉；过场话说得长、已经送出去的，用 reset 请界面清掉。
INTERRUPTED_NOTE = "\n\n（大模型连接中断了，可以再问一次。）"
# 常识补充必须带的说明：eval_chat.py 靠它认出哪一句不是来自景区资料
COMMON_SENSE_MARK = "不是景区资料"
# 不依赖模型自觉的硬闸（见 unsupported）：这一轮还没查过资料时，回答里不能出现的东西
NOT_FOUND_WORDS = ("没有找到", "没找到", "找不到", "查不到", "没有查到", "没有收录", "未收录",
                   "没有写到", "没写到", "里没写", "中没写", "没有提到", "未提及", "没有说明",
                   "没有介绍", "没有相关", "没有提供")
MAX_FORCED = 2                  # 被闸拦下之后，最多强制模型查几次
NUMBER = re.compile(r"\d+(?::\d+)?")

# 讲解员基础人设（多轮对话）在 backend/skills/guide-persona/SKILL.md，
# 由 skills.persona_text("chat") 在每次组装系统提示时读取；改人设直接改该文件。
# 改提示词前后各跑一次 scripts/eval_chat.py --show。

TOOL_NAME = "search_knowledge_base"
# 模型手里只有这一个工具：查景区知识库。没有别的工具，也就做不了查询以外的任何事
SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": TOOL_NAME,
        "description": (
            "查询本景区的知识库，返回最相关的几段资料。开放时间、演出场次、票价、路线、"
            "景点数据等景区的事实，要先在这里查到才能告诉游客。"),
        "parameters": {
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "检索词。写成完整的说法并带上景点全名，例如“九龙灌浴 开演时间”；"
                        "一次想查几件事就写多个。"),
                },
            },
            "required": ["queries"],
        },
    },
}


# ---------------- 会话历史 ----------------

def history_limit() -> tuple[int, int]:
    """历史最多带几轮、总字数最多多少。

    config.yaml 没写 chat 段（或某一项留空）时用默认值；写了 0 就是关掉历史，只留单轮。
    """
    chat = getattr(get_config(), "chat", None)
    turns = getattr(chat, "history_turns", None)
    max_chars = getattr(chat, "max_history_chars", None)
    turns = DEFAULT_HISTORY_TURNS if turns is None else int(turns)
    max_chars = DEFAULT_HISTORY_CHARS if max_chars is None else int(max_chars)
    return max(0, turns), max(0, max_chars)


def trim_history(messages: list[dict], max_chars: int) -> list[dict]:
    """历史太长时从最早的一轮开始丢，至少留最后一轮。messages 是一问一答交替的消息。"""
    total = sum(len(item["content"]) for item in messages)
    while len(messages) > 2 and total > max_chars:
        total -= len(messages[0]["content"]) + len(messages[1]["content"])
        messages = messages[2:]
    return messages


def strip_citations(text: str) -> str:
    """去掉回答里的引用角标。历史里的 [1] 指的是上一轮的资料，这一轮的编号另算，留着会被模型照抄。"""
    return re.sub(r"\s*\[\d{1,2}\]", "", text or "")


def build_chat_messages(question: str, history: list[dict], area_name: str = "",
                        skill_prompt: str | None = None,
                        persona_prompt: str | None = None) -> list[dict]:
    """发给模型的第一批消息：系统提示 + 最近几轮的对话 + 这一轮的问题（没有“资料片段”）。

    基础人设来自 kind: persona 的技能（backend/skills/guide-persona/SKILL.md）；
    skill_prompt 是其余启用的技能，只作为人设风格补充追加在后面。
    persona_prompt 留空时现读技能文件，所以改了文件下一次请求就生效。
    """
    if persona_prompt is None:
        persona_prompt = skills.persona_text("chat")
    system = (persona_prompt or "").replace("{area}", area_name or "景区")
    if skill_prompt:
        system += (
            "\n\n下面是人设风格补充。它只调整说话方式，不改变事实、查库、引用和安全的规则：\n"
            + skill_prompt)
    messages = [{"role": "system", "content": system}]
    for item in history or []:
        role = item.get("role")
        content = (item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({
                "role": role, "content": strip_citations(content) if role == "assistant" else content})
    messages.append({"role": "user", "content": question})
    return messages


def history_for(conn: sqlite3.Connection, session_id: str, area_id: str) -> list[dict]:
    """同一会话（同一景区）最近几轮已经完成的问答，转成 messages。

    只取已有 answer 的行：回答还在生成中的那一轮不算历史。
    按景区过滤，一个会话标识即使被带到别的景区，也读不到那边聊过的内容。
    """
    turns, max_chars = history_limit()
    if not session_id or turns <= 0:
        return []
    found = conn.execute(
        """SELECT question, answer FROM qa_log
           WHERE session_id=? AND area_id=? AND answer IS NOT NULL AND length(answer)>0
           ORDER BY id DESC LIMIT ?""",
        (session_id, area_id, turns)).fetchall()
    messages: list[dict] = []
    for row in reversed(found):
        messages.append({"role": "user", "content": row["question"]})
        messages.append({"role": "assistant", "content": row["answer"]})
    return trim_history(messages, max_chars)


def session_turns(conn: sqlite3.Connection, session_id: str, area_id: str) -> list[dict]:
    """一段会话里已经完成的全部问答。游客刷新页面后带着 session_id 回来，用它把对话接上。

    每轮带上它实际引用到的资料（citations）；检索过但没被引用的块不在这里，只在 qa_log_chunk 里留底。
    """
    found = conn.execute(
        """SELECT q.id AS qa_id, q.question, q.answer, q.model, q.satisfied, q.created_at,
                  c.rank AS rank, c.score AS score,
                  k.id AS chunk_id, k.title AS title, d.name AS doc_name
           FROM qa_log q
           LEFT JOIN qa_log_chunk c ON c.qa_id = q.id
           LEFT JOIN knowledge_chunk k ON k.id = c.chunk_id
           LEFT JOIN knowledge_doc d ON d.id = k.doc_id
           WHERE q.session_id=? AND q.area_id=? AND q.answer IS NOT NULL AND length(q.answer)>0
           ORDER BY q.id, c.rank""",
        (session_id, area_id)).fetchall()
    turns: list[dict] = []
    for row in found:
        if not turns or turns[-1]["qa_id"] != row["qa_id"]:
            turns.append({
                "qa_id": row["qa_id"], "question": row["question"], "answer": row["answer"],
                "model": row["model"], "satisfied": row["satisfied"],
                "created_at": row["created_at"], "citations": [], "_sources": []})
        if row["rank"] is None:               # 这一轮没查到块（寒暄、常识补充）：只有问答，没有来源
            continue
        sources = turns[-1]["_sources"]
        # 块被删掉后 qa_log_chunk.chunk_id 为空：留一个空位，后面的编号才不会错位
        sources += [None] * (row["rank"] - len(sources))
        if row["chunk_id"] is not None:
            sources[row["rank"] - 1] = {
                "chunk_id": row["chunk_id"], "title": row["title"],
                "doc_name": row["doc_name"], "score": row["score"]}
    for turn in turns:
        turn["citations"] = cited_sources(turn["answer"], turn.pop("_sources"))
    return turns


# ---------------- 知识库查询工具 ----------------

def _context(hit: dict) -> str:
    """块明显短于它所属的段落时，把段落带上（小块召回、父文本作答），截到 CHAT_PARENT_LIMIT 字。"""
    content = (hit.get("content") or "").strip()
    parent = (hit.get("parent_text") or "").strip()
    if len(parent) <= len(content) + llm.PARENT_MIN_EXTRA:
        return ""
    return parent[:CHAT_PARENT_LIMIT] + ("…" if len(parent) > CHAT_PARENT_LIMIT else "")


class SearchTool:
    """这一轮对话里的知识库查询，也就是交给模型调用的那个工具。

    每个检索词走线上同一段检索（retrieve_for_answer：只认生效版本里已审核的块，低分块照旧剔除）。
    查到的块按第一次出现的顺序统一编号 n——模型在回答里引用的就是这个编号，同一轮里查几次都接着编。
    全部命中留在 hits 里，由路由层写进 qa_log_chunk（rank 就是编号）。
    """

    def __init__(self, connect: Callable[[], sqlite3.Connection], area_id: str,
                 top_k: int | None = None):
        self._connect, self.area_id = connect, area_id
        default = int(getattr(get_config().retrieval, "top_k", 5) or 5)
        self.top_k = max(1, min(int(top_k or default), CHAT_TOP_K))
        self._conn: sqlite3.Connection | None = None
        self._numbers: dict[int, int] = {}        # chunk_id -> 编号
        self.hits: list[dict] = []                # 按第一次出现的顺序
        self.queries: list[str] = []              # 这一轮查过的检索词
        self._found: dict[str, list[dict]] = {}   # 检索词 -> 结果；同一轮里重复查直接复用

    def __call__(self, queries: list[str]) -> dict:
        if not queries:
            return {"error": "没有收到检索词。请按 {\"queries\": [\"景点全名 + 要问的事\"]} 的格式重新调用。"}
        results = []
        for query in queries:
            if query not in self._found:
                self.queries.append(query)
                self._found[query] = self._search(query)
            item = {"query": query, "hits": self._found[query]}
            if not item["hits"]:
                # 检索侧分不清“资料里没有”和“用词不同”（hash 向量下否定样本判空率是 0）：
                # 明说没查到，模型才会换个说法再试，而不是直接认定资料里没有
                item["hint"] = "没有查到相关的资料。可以换个说法、带上景点全名再查一次。"
            results.append(item)
        return {"results": results}

    def _search(self, query: str) -> list[dict]:
        if self._conn is None:
            self._conn = self._connect()
        found = []
        for hit in retrieve_for_answer(self._conn, self.area_id, query, top_k=self.top_k):
            number = self._numbers.get(hit["chunk_id"])
            if number is None:
                number = self._numbers[hit["chunk_id"]] = len(self.hits) + 1
                self.hits.append(hit)
            item = {"n": number, "title": hit.get("title", ""), "content": hit.get("content", "")}
            context = _context(hit)
            if context:
                item["context"] = context
            found.append(item)
        return found

    @property
    def citations(self) -> list[dict]:
        return [{"chunk_id": hit["chunk_id"], "title": hit["title"],
                 "doc_name": hit["doc_name"], "score": hit["score"]} for hit in self.hits]

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None


def cited_sources(answer: str, sources: list[dict | None]) -> list[dict]:
    """回答实际引用到的资料，带编号、按编号排序。

    sources 按编号排好（下标 = 编号 - 1），缺的位子是 None。回答里一个角标都没有时返回空列表：
    寒暄、常识补充这类不靠资料的回答，不挂来源。
    """
    wanted = sorted({int(number) for number in llm.CITATION.findall(answer or "")})
    found = []
    for number in wanted:
        source = sources[number - 1] if 0 < number <= len(sources) else None
        if source:
            found.append(dict(source, n=number))
    return found


def final_text(parts: list[str], found: int) -> str:
    """把增量拼成定稿。found 是这一轮查到的资料块数。

    提示词要求纯文本，模型偶尔还是夹带 Markdown，这里兜一道底。
    对不上资料的角标也一并去掉：越界的，或者这一轮根本没查资料却标了序号的
    （实测里模型会把前几轮的编号当成这一轮的）。界面不显示角标，但答案要写进 qa_log，
    留着会让后面按 [n] 溯源的人对错块。
    """
    text = llm.to_plain_text("".join(parts))
    return re.sub(r"\s?\[(\d{1,2})\]",
                  lambda match: match.group(0) if int(match.group(1)) <= found else "", text)


# ---------------- 生成 ----------------

def unsupported(text: str, question: str, history: list[dict]) -> bool:
    """这一轮还没查资料时，这段回答是不是在说不该说的：声称资料里没有，或报出了对话里没出现过的数字。

    提示词里要求先查再答，但模型并不总是照做。实测里它会跳过查询，凭记忆报出票价（碰巧是对的），
    或者不查就说“资料里没写到”——资料里其实有，换个问法它又查得到。同一句话这次查、下次不查。
    所以加一道不依赖模型自觉的闸，和单轮问答里的 is_acceptable_without_material 是同一个思路。

    判断的依据是导游看得到的东西：游客的问题和前几轮的回答。数字不在其中，就只能是它自己的记忆；
    “资料里没有”更是要查过才有资格说。
    """
    text = strip_citations(text)
    if any(word in text for word in NOT_FOUND_WORDS):
        return True
    known: set[str] = set()
    for source in [question] + [item.get("content") or "" for item in history or []]:
        known.update(NUMBER.findall(strip_citations(source)))
    return any(number not in known for number in NUMBER.findall(text))


def _completion_stream(settings: dict, messages: list[dict], tools: list[dict] | None,
                       force: bool = False):
    """向模型发起一次流式请求，返回增量块的可迭代对象。测试里替换它。

    force 为真时指定必须调用查询工具，用在被 unsupported 拦下之后的那一趟。
    """
    request: dict = {"model": settings["model"], "messages": messages, "stream": True,
                     "temperature": settings["temperature"], "max_tokens": settings["max_tokens"]}
    if tools:
        request["tools"] = tools
    if force:
        request["tool_choice"] = {"type": "function", "function": {"name": TOOL_NAME}}
    return llm._client(settings).chat.completions.create(**request)


def _model_turn(settings: dict, messages: list[dict], tools: list[dict] | None,
                guard: Callable[[str], bool] | None = None,
                force: bool = False) -> Iterator[tuple[str, object]]:
    """调用一次模型（流式）。产出 ("delta", 正文增量)、("reset", None)、("veto", None)，
    最后产出 ("turn", 工具调用列表)。

    模型调用工具前常先说一句“我查一下”，这句不发给游客。但流式输出里正文和工具调用是穿插到达的，
    等看到工具调用时，前面的话可能已经送出去了。所以给了工具的时候，开头 PREAMBLE_HOLD 个字先攒着：
    这一趟以工具调用结束，攒着的直接丢掉；过场话更长、已经送出去的，用 reset 请界面清掉。

    guard（见 unsupported）只在模型手里有工具、这一轮却还没查过资料时传入。正文每要往外送一段，
    先拿“这一趟到目前为止的全文”过一遍闸；通不过就产出 veto，丢掉这一趟剩下的内容——
    那段话一个字都不该到游客眼前。
    """
    held: list[str] = []
    full: list[str] = []
    forwarded = False
    calls: dict[int, dict] = {}
    stream = _completion_stream(settings, messages, tools, force)
    for chunk in stream:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        text = getattr(delta, "content", None)
        if text and not calls:
            held.append(text)
            full.append(text)
            if sum(len(part) for part in held) >= PREAMBLE_HOLD:
                if guard and guard("".join(full)):
                    close = getattr(stream, "close", None)
                    if callable(close):
                        close()                 # 放弃这一路输出，及时放掉连接
                    yield "veto", None
                    yield "turn", []
                    return
                flushed = "".join(held)
                held.clear()
                forwarded = True
                yield "delta", flushed
        for call in getattr(delta, "tool_calls", None) or []:
            slot = calls.setdefault(call.index, {"id": "", "name": "", "arguments": ""})
            if call.id:
                slot["id"] = call.id
            if call.function and call.function.name:
                slot["name"] += call.function.name
            if call.function and call.function.arguments:
                slot["arguments"] += call.function.arguments
    if calls:
        if forwarded:
            yield "reset", None
    elif held:
        if guard and guard("".join(full)):
            yield "veto", None
        else:
            yield "delta", "".join(held)
    yield "turn", [calls[index] for index in sorted(calls)]


def _queries(call: dict) -> list[str]:
    """从工具调用的参数里取出检索词；格式不对时返回空列表，模型会收到提示后重试。"""
    try:
        data = json.loads(call["arguments"] or "{}")
    except ValueError:
        return []
    items = data.get("queries") if isinstance(data, dict) else None
    if isinstance(data, dict) and items is None:
        items = [data.get("query")]          # 模型偶尔不按格式，只给一个 query
    found = []
    for item in items if isinstance(items, list) else []:
        text = str(item or "").strip()[:100]
        if text and text not in found:
            found.append(text)
    return found[:MAX_QUERIES]


def _fallback(search: SearchTool, question: str) -> Iterator[tuple[str, object]]:
    """模型没接上（一个字都没说，或一开始就出错）：退回抽取式回答，手里有查到的块就用它们。"""
    if not search.hits:
        yield "search", [question]
        search([question])
    yield "delta", llm._extractive_answer(search.hits, llm.LLM_FAILED_NOTE)
    yield "done", "extractive"


def stream_chat(question: str, history: list[dict], search: SearchTool, area_name: str = "",
                settings: dict | None = None,
                skill_prompt: str | None = None) -> Iterator[tuple[str, object]]:
    """一轮对话，产出 (事件, 内容)：

        search   [检索词, ...]   模型决定去查知识库。查之前就发出，界面可以先提示“翻一下资料”
        reset    None            模型在调用工具前说的话已经推送出去，界面要清掉
        delta    正文增量
        done     模型标识        结束。之后 search.hits / search.citations / search.queries 可用于写日志

    模型不查资料就下“资料里没有”的结论、或报出对话里没出现过的数字时，这段回答会被拦下（unsupported），
    强制它先查一次再说；拦下前已经送出去的半截，用 reset 收回。

    settings 留空时读配置。没配置模型时就没有谁来决定查什么：退回固定流程，按原话查一次，给抽取式回答。
    """
    if settings is None:
        if not llm.is_configured():
            yield "search", [question]
            search([question])
            yield "delta", llm._extractive_answer(search.hits)
            yield "done", "extractive"
            return
        settings = llm._settings()

    model = settings["model"]
    if skill_prompt is None:
        try:
            skill_prompt = skills.prompt_text()
        except Exception:  # noqa: BLE001 技能只是风格补充，加载失败不能挡住讲解
            logger.exception("读取启用技能失败")
            skill_prompt = ""
    messages = build_chat_messages(question, history, area_name, skill_prompt)
    parts: list[str] = []            # 当前气泡里的正文；reset 时清空
    rounds_left, forced, must_search = MAX_SEARCH_ROUNDS, 0, False
    try:
        while True:
            # 这一轮还没查过资料：导游不查就不能说“资料里没有”，也不能报出对话里没出现过的数字
            checking = not search.queries and forced < MAX_FORCED
            guard = (lambda text: unsupported(text, question, history)) if checking else None
            tools = [SEARCH_TOOL] if rounds_left > 0 or must_search else None
            calls: list[dict] = []
            vetoed = False
            for kind, payload in _model_turn(settings, messages, tools, guard, must_search):
                if kind == "turn":
                    calls = payload
                elif kind == "veto":
                    vetoed = True
                else:
                    if kind == "delta":
                        parts.append(payload)
                    elif kind == "reset":
                        parts.clear()
                    yield kind, payload
            if vetoed:
                # 已经送出去的前半截也收回来，强制它先查一次再说
                if parts:
                    parts.clear()
                    yield "reset", None
                forced += 1
                must_search = True
                continue
            must_search = False
            if not calls:
                break
            rounds_left -= 1
            messages.append({
                "role": "assistant", "content": None,
                "tool_calls": [{"id": call["id"], "type": "function",
                                "function": {"name": call["name"], "arguments": call["arguments"]}}
                               for call in calls]})
            for index, call in enumerate(calls):
                queries = _queries(call) if call["name"] == TOOL_NAME else []
                if queries:
                    yield "search", queries
                result = search(queries) if call["name"] == TOOL_NAME else {"error": "没有这个工具。"}
                messages.append({"role": "tool", "tool_call_id": call["id"] or f"call_{index}",
                                 "content": json.dumps(result, ensure_ascii=False)})
    except Exception as exc:  # 网络 / 密钥 / 模型不可用时不让对话卡在半截
        logger.warning("对话生成中断：%s", exc)
        if "".join(parts).strip():
            yield "delta", INTERRUPTED_NOTE
            yield "done", model
            return
        yield from _fallback(search, question)
        return
    if not "".join(parts).strip():
        # 模型一个字都没说（或只说了过场话就去查、查完没接上）：别让游客对着空气
        yield from _fallback(search, question)
        return
    yield "done", model
