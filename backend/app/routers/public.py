# -*- coding: utf-8 -*-
"""游客端 / AI 接入侧的公开 API。

检索（/search）与单轮问答（/ask）是给 AI 接入、评估和“知识检索”页用的，保持原样；
游客端的“AI 导游”页走多轮对话 /ask/stream（services/chat.py）。
MCP / 密钥配额等接口后续在此扩展。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.config import get_config
from app.db import connect, rows, session
from app.services import asr, chat, emotion as emotion_service, ratelimit, safety
from app.services.llm import cited_nothing, generate_answer
from app.services.retrieval import retrieve_for_answer, search

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/public", tags=["游客端 / AI 接入"])

VALID_SOURCES = {"web", "doubao", "api"}
_CLIENT_LOG_LOCK = threading.Lock()


class SearchIn(BaseModel):
    area_id: str
    q: str = Field(min_length=1, max_length=500)
    top_k: int | None = Field(default=None, ge=1, le=20)
    source: str = "web"


class AskIn(SearchIn):
    pass


class ChatIn(SearchIn):
    session_id: str | None = Field(
        default=None, max_length=64, pattern=chat.SESSION_ID.pattern,
        description="多轮对话的标识：第一次不传，由响应给出；之后带上同一个值，导游就记得前面的对话")


class FeedbackIn(BaseModel):
    qa_id: int
    content: str = Field(min_length=1, max_length=2000)


class SatisfiedIn(BaseModel):
    satisfied: bool | None = None


def _resolve_source(conn: sqlite3.Connection, request: Request, declared: str) -> str:
    key = request.headers.get("x-api-key", "").strip()
    if key:
        found = conn.execute(
            "SELECT id, client_name, daily_limit FROM api_key WHERE key=? AND status='active'",
            (key,)).fetchone()
        if not found:
            raise HTTPException(status_code=401, detail="API 密钥无效")
        if not ratelimit.consume_api_quota(conn, found["id"], int(found["daily_limit"] or 1000)):
            raise HTTPException(status_code=429, detail="该 API 密钥今日配额已用完")
        conn.execute(
            "UPDATE api_key SET last_used_at=datetime('now','localtime') WHERE id=?",
            (found["id"],))
        return "api"
    return declared if declared in VALID_SOURCES else "web"


def _log_qa(conn: sqlite3.Connection, *, area_id: str, source: str, ip: str,
            question: str, answer: str | None, model: str, latency_ms: int,
            hits: list[dict], session_id: str = "") -> int:
    cur = conn.execute(
        """INSERT INTO qa_log
           (area_id, source, ip, session_id, question, answer, model, latency_ms)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (area_id, source, ip, session_id, question, answer, model, latency_ms))
    qa_id = int(cur.lastrowid)
    if hits:
        conn.executemany(
            """INSERT OR IGNORE INTO qa_log_chunk (qa_id, chunk_id, rank, score)
               VALUES (?, ?, ?, ?)""",
            [(qa_id, hit["chunk_id"], rank, hit["score"])
             for rank, hit in enumerate(hits, start=1)])
    return qa_id


def _check_area(conn: sqlite3.Connection, area_id: str) -> dict:
    area = conn.execute(
        "SELECT id, name, tag, intro FROM scenic_area WHERE id=?", (area_id,)).fetchone()
    if not area:
        raise HTTPException(status_code=404, detail="景区不存在")
    return dict(area)


def _public_hits(hits: list[dict]) -> list[dict]:
    """下发给浏览器前去掉 parent_text：它是给模型补充上下文用的，不必占响应体积。"""
    return [{key: value for key, value in hit.items() if key != "parent_text"} for hit in hits]


def _resolve_session(value: str | None) -> str:
    return value or uuid.uuid4().hex


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _finish_turn(qa_id: int, answer: str, model: str, latency_ms: int, hits: list[dict]) -> None:
    """一轮对话结束后回写日志。一个字都没生成则删除占位日志，免得污染热词统计。"""
    with session() as conn:
        if not answer:
            conn.execute("DELETE FROM qa_log WHERE id=?", (qa_id,))
            return
        conn.execute(
            "UPDATE qa_log SET answer=?, model=?, latency_ms=? WHERE id=?",
            (answer, model, latency_ms, qa_id))
        # rank 就是模型看到的资料编号 n：回答里的 [n] 对应这一轮命中的第 n 块
        conn.executemany(
            """INSERT OR IGNORE INTO qa_log_chunk (qa_id, chunk_id, rank, score)
               VALUES (?, ?, ?, ?)""",
            [(qa_id, hit["chunk_id"], rank, hit["score"])
             for rank, hit in enumerate(hits, start=1)])


@router.get("/areas")
def public_areas():
    with session() as conn:
        # 只数生效版本里已审核通过的块，与检索认的范围一致
        return rows(conn, """
            SELECT a.id, a.name, a.tag, a.intro,
                   (SELECT COUNT(*) FROM attraction t WHERE t.area_id = a.id) AS attractions,
                   (SELECT COUNT(*) FROM knowledge_chunk c
                     JOIN knowledge_doc d ON d.id = c.doc_id
                     WHERE c.area_id = a.id AND c.status='approved'
                       AND c.chunking_version = d.chunking_version) AS chunks
            FROM scenic_area a ORDER BY a.created_at, a.id
        """)


@router.get("/areas/{area_id}/attractions")
def area_attractions(area_id: str):
    with session() as conn:
        _check_area(conn, area_id)
        return rows(conn, """
            SELECT id, name, location, params, core_function, culture,
                   highlights, performance_info, remark
            FROM attraction WHERE area_id=? ORDER BY sort_order
        """, (area_id,))


@router.get("/attractions/{attraction_id}")
def attraction_detail(attraction_id: str):
    with session() as conn:
        found = conn.execute(
            "SELECT * FROM attraction WHERE id=?", (attraction_id,)).fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="景点不存在")
        data = dict(found)
        data["performances"] = rows(conn, """
            SELECT show_time, duration_min, note FROM performance
            WHERE attraction_id=? ORDER BY show_time
        """, (attraction_id,))
        return data


@router.get("/chunks/{chunk_id}")
def public_chunk(chunk_id: int):
    with session() as conn:
        found = conn.execute("""
            SELECT c.id, c.title, c.content, c.attraction_id, c.area_id,
                   d.name AS doc_name
            FROM knowledge_chunk c JOIN knowledge_doc d ON d.id = c.doc_id
            WHERE c.id=? AND c.status='approved'
              AND c.chunking_version = d.chunking_version
        """, (chunk_id,)).fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="知识块不存在或已下架")
        return dict(found)


@router.post("/search")
def public_search(body: SearchIn, request: Request):
    with session() as conn:
        _check_area(conn, body.area_id)
        started = time.perf_counter()
        hits = search(conn, body.area_id, body.q, top_k=body.top_k, min_score=0.0)
        latency = int((time.perf_counter() - started) * 1000)
        source = _resolve_source(conn, request, body.source)
        qa_id = _log_qa(
            conn, area_id=body.area_id, source=source,
            ip=request.client.host if request.client else "",
            question=body.q, answer=None, model="search",
            latency_ms=latency, hits=hits)
        return {"qa_id": qa_id, "hits": _public_hits(hits), "took_ms": latency}


@router.post("/ask")
def public_ask(body: AskIn, request: Request):
    with session() as conn:
        area = _check_area(conn, body.area_id)
        started = time.perf_counter()
        guard = safety.check_question(body.q)
        if guard["safe"]:
            hits = retrieve_for_answer(conn, body.area_id, body.q, top_k=body.top_k)
            answer, model = generate_answer(body.q, hits)
            answer = safety.filter_answer(answer)
        else:
            hits, answer, model = [], guard["answer"], "guard"
        latency = int((time.perf_counter() - started) * 1000)
        source = _resolve_source(conn, request, body.source)
        qa_id = _log_qa(
            conn, area_id=body.area_id, source=source,
            ip=request.client.host if request.client else "",
            question=body.q, answer=answer, model=model,
            latency_ms=latency, hits=hits)
        emotion = emotion_service.analyze(body.q)
        emotion_service.log_emotion(
            conn, area_id=body.area_id, qa_id=qa_id, session_id="",
            emotion=emotion, text=body.q)
        return {
            "qa_id": qa_id,
            "area": area,
            "answer": answer,
            "model": model,
            "hits": _public_hits(hits),
            # 回答只是说“资料里没有找到”时，检索到的块与它无关，不挂来源；
            # qa_log_chunk 里照旧记着这次检索到了什么
            "citations": [] if not hits or cited_nothing(answer) else [
                {"chunk_id": hit["chunk_id"], "title": hit["title"],
                 "doc_name": hit["doc_name"], "score": hit["score"]}
                for hit in hits
            ],
            "took_ms": latency,
            # FR-05：给数字人一个表情与回话；3.3.2（4）：AI 生成内容标识
            "emotion": emotion,
            "ai_generated": True,
            "disclaimer": safety.AI_LABEL,
        }


@router.post("/ask/stream")
def public_ask_stream(body: ChatIn, request: Request):
    """多轮对话（SSE）。事件依次是：meta → search* → delta* → done，出错时以 error 收尾。

    与 /ask 的区别：查不查、查什么由模型看了上下文再定（services/chat.py），
    所以“来源”要到 done 才知道，不像 /ask 那样一开始就定下来。
    """
    with session() as conn:
        area = _check_area(conn, body.area_id)
        started = time.perf_counter()
        session_id = _resolve_session(body.session_id)
        guard = safety.check_question(body.q)
        question_emotion = emotion_service.analyze(body.q)
        source = _resolve_source(conn, request, body.source)
        if guard["safe"]:
            history = chat.history_for(conn, session_id, body.area_id)
            # 先占一行拿到 qa_id，生成结束后回写；客户端提前断开时 finally 里也会补写
            qa_id = _log_qa(
                conn, area_id=body.area_id, source=source,
                ip=request.client.host if request.client else "",
                question=body.q, answer=None, model="stream",
                latency_ms=0, hits=[], session_id=session_id)
        else:
            history = []
            qa_id = _log_qa(
                conn, area_id=body.area_id, source=source,
                ip=request.client.host if request.client else "",
                question=body.q, answer=guard["answer"], model="guard",
                latency_ms=0, hits=[], session_id=session_id)
        emotion_service.log_emotion(
            conn, area_id=body.area_id, qa_id=qa_id, session_id=session_id,
            emotion=question_emotion, text=body.q)

    if not guard["safe"]:
        def guarded_stream():
            yield _sse("meta", {"qa_id": qa_id, "session_id": session_id})
            yield _sse("delta", {"text": guard["answer"]})
            yield _sse("done", {
                "qa_id": qa_id, "session_id": session_id, "answer": guard["answer"],
                "model": "guard", "citations": [], "sources": [], "searches": [],
                "took_ms": int((time.perf_counter() - started) * 1000),
                "emotion": question_emotion, "ai_generated": True,
                "disclaimer": safety.AI_LABEL,
            })
        return StreamingResponse(
            guarded_stream(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def event_stream():
        search = chat.SearchTool(connect, body.area_id, body.top_k)
        parts: list[str] = []           # reset 之后剩下的正文，就是最终答案
        model, finished = "extractive", False
        try:
            yield _sse("meta", {"qa_id": qa_id, "session_id": session_id})
            for kind, payload in chat.stream_chat(body.q, history, search, area["name"]):
                if kind == "delta":
                    parts.append(payload)
                    payload = {"text": payload}     # 线上格式：{"text": 增量}
                elif kind == "reset":
                    parts.clear()
                elif kind == "search":
                    payload = {"queries": payload}
                elif kind == "done":
                    model = payload       # 模型这一轮说完了；对外的 done 事件在日志写好后才发
                    continue
                yield _sse(kind, payload)
            raw_answer = chat.final_text(parts, len(search.hits))
            answer = safety.filter_answer(raw_answer)
            safe = answer == raw_answer
            latency = int((time.perf_counter() - started) * 1000)
            _finish_turn(qa_id, answer, model, latency, search.hits)
            finished = True
            yield _sse("done", {
                "qa_id": qa_id,
                "session_id": session_id,
                "answer": answer,
                "model": model,
                # 只列回答真正引用到的块；查过但没用上的不挂来源。
                # sources 是这一轮检索到的全部块：模型偶尔漏标角标（或写成全角括号）时，
                # 页面退而显示“这一轮查过什么”，游客总有个核对的地方
                "citations": chat.cited_sources(answer, search.citations) if safe else [],
                "sources": [dict(cite, n=index + 1)
                            for index, cite in enumerate(search.citations)] if safe else [],
                "searches": search.queries,
                "took_ms": latency,
                "emotion": question_emotion,
                "ai_generated": True,
                "disclaimer": safety.AI_LABEL,
            })
        except Exception:  # noqa: BLE001 生成异常不能留下半截日志或裸连接
            logger.exception("流式对话异常 qa_id=%s", qa_id)
            latency = int((time.perf_counter() - started) * 1000)
            _settle(qa_id, chat.final_text(parts, len(search.hits)), model, latency, search.hits)
            finished = True
            yield _sse("error", {"detail": "生成失败，请重试"})
        finally:
            search.close()
            # 客户端提前断开时 Starlette 会关闭生成器，这里补写已经生成的内容。
            # 关闭生成器时不允许再 yield，所以只写日志、不发事件。
            if not finished:
                latency = int((time.perf_counter() - started) * 1000)
                _settle(qa_id, chat.final_text(parts, len(search.hits)), model, latency, search.hits)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _settle(qa_id: int, answer: str, model: str, latency_ms: int, hits: list[dict]) -> None:
    """异常路径上回写日志。写不进去只记一条日志：不盖掉真正的错误，也不让流卡在半截。"""
    try:
        _finish_turn(qa_id, answer, model, latency_ms, hits)
    except Exception:  # noqa: BLE001
        logger.exception("回写对话日志失败 qa_id=%s", qa_id)


@router.get("/sessions/{session_id}")
def public_session(session_id: str, area_id: str):
    """一段会话里已经完成的问答。游客刷新页面后带着 session_id 回来，用它接上刚才的对话。"""
    if not chat.SESSION_ID.fullmatch(session_id):
        raise HTTPException(
            status_code=422, detail="session_id 只能由字母、数字、下划线和短横线组成，最长 64 位")
    with session() as conn:
        _check_area(conn, area_id)
        return {"session_id": session_id, "area_id": area_id,
                "turns": chat.session_turns(conn, session_id, area_id)}


@router.post("/feedback", status_code=201)
def submit_feedback(body: FeedbackIn):
    with session() as conn:
        qa = conn.execute("SELECT id FROM qa_log WHERE id=?", (body.qa_id,)).fetchone()
        if not qa:
            raise HTTPException(status_code=404, detail="关联问答不存在")
        cur = conn.execute(
            "INSERT INTO feedback (qa_id, content) VALUES (?, ?)",
            (body.qa_id, body.content.strip()))
        return {"id": int(cur.lastrowid), "status": "pending"}


@router.patch("/qa/{qa_id}")
def update_satisfied(qa_id: int, body: SatisfiedIn):
    """游客点“有帮助/没帮助”时回写 qa_log.satisfied。"""
    with session() as conn:
        found = conn.execute("SELECT id FROM qa_log WHERE id=?", (qa_id,)).fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="问答记录不存在")
        value = None if body.satisfied is None else (1 if body.satisfied else 0)
        conn.execute("UPDATE qa_log SET satisfied=? WHERE id=?", (value, qa_id))
        return {"id": qa_id, "satisfied": body.satisfied}


@router.post("/asr/transcribe")
async def transcribe_audio(file: UploadFile = File(...)):
    """按钮录音 → 本机 faster-whisper → 中文文本。音频不上传云端。"""
    if not asr.status()["enabled"]:
        raise HTTPException(status_code=503, detail="本机语音识别未启用")
    data = await file.read(20 * 1024 * 1024 + 1)
    try:
        return asr.transcribe(data, file.filename or "speech.webm")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None


class ClientLogEntry(BaseModel):
    level: str = Field(default="info", max_length=16)
    message: str = Field(max_length=2000)
    at: str | None = Field(default=None, max_length=64)
    path: str | None = Field(default=None, max_length=300)


class ClientLogIn(BaseModel):
    source: str = Field(default="xmov", max_length=40)
    entries: list[ClientLogEntry] = Field(default_factory=list, max_length=100)


@router.post("/client-log")
def client_log(body: ClientLogIn, request: Request):
    """保存浏览器端 XMOV/SDK 日志，便于排查时回看（不返回给游客页面）。"""
    if not body.entries:
        return {"ok": True, "count": 0}
    received_at = datetime.now().astimezone().isoformat(timespec="seconds")
    remote = request.client.host if request.client else ""
    records = [{
        "received_at": received_at,
        "source": body.source[:40],
        "remote": remote,
        "path": item.path,
        "at": item.at,
        "level": item.level[:16],
        "message": item.message[:2000],
    } for item in body.entries]
    data_dir = Path(get_config().app.db_path).parent
    log_path = data_dir / "logs" / "xmov-client.log"
    # 多个日志批次可能并发到达；不加锁逐行写会出现两条 JSON 相互穿插。
    with _CLIENT_LOG_LOCK:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
                log_path.replace(log_path.with_name("xmov-client.prev.log"))
        except OSError:
            pass
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records))
    return {"ok": True, "count": len(records)}
