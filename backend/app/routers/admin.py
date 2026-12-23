# -*- coding: utf-8 -*-
"""管理端 API：F5 景区与资料管理 / F6 知识审核 / F7 检索热词。

切块链路的入口都在这里：
    上传前预览（不落库） → 上传入库（待审核） → 重切新版本（默认不生效）
    → 审核 → 切换 / 回滚生效版本
"""
from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import time
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.config import get_config
from app.db import rows, session
from app.security import require_admin, require_role
from app.services.chunking import (
    AUTO, STRATEGY_KEYS, STRATEGY_NAMES, chunk_upload, resolve_strategy,
    table_entity_ids)
from app.services.docs import (
    activate_version, add_chunks, create_doc, doc_versions, reembed_chunks,
    refresh_doc_status, scope_chunks)
from app.services import attraction_extract
from app.services.embedding import embedding_info
from app.services.importers import import_behavior_xlsx
from app.services.llm import llm_info
from app.services.persona import ensure_area_defaults

# 旧的知识库管理接口整体要求 operator 及以上；viewer 的数据查看走 /dashboard 与 /reports。
router = APIRouter(prefix="/api/admin", tags=["管理端"],
                   dependencies=[Depends(require_role("operator"))])

logger = logging.getLogger(__name__)

DOC_STATUS = {"approved", "pending", "offline"}
CHUNK_STATUS = {"approved", "pending", "offline"}
DOC_TYPES = {"long_doc", "structured", "detail"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
PREVIEW_LIMIT_MAX = 2000
CHUNK_TEXT_MAX = 8000


class AreaIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    tag: str = ""


class ChunkPatch(BaseModel):
    status: str | None = None
    title: str | None = None
    content: str | None = None


class ChunkBatchIn(BaseModel):
    ids: list[int] = Field(min_length=1)
    status: str


class RechunkIn(BaseModel):
    strategy: str = AUTO
    max_chars: int | None = Field(default=None, ge=20, le=5000)
    pair_sentences: bool | None = None
    activate: bool = False


class FeedbackPatch(BaseModel):
    status: str
    note: str = ""


def _safe_filename(name: str) -> str:
    base = Path(name or "upload").name
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .")
    return (base or "upload")[:120]


def _area_id(name: str) -> str:
    return "area_" + hashlib.md5(name.encode("utf-8")).hexdigest()[:8]


def _doc_payload(conn: sqlite3.Connection, doc_id: int) -> dict:
    found = conn.execute(
        """SELECT d.*, a.name AS area_name FROM knowledge_doc d
           JOIN scenic_area a ON a.id = d.area_id WHERE d.id = ?""",
        (doc_id,),
    ).fetchone()
    if not found:
        raise HTTPException(status_code=404, detail="文档不存在")
    return dict(found)


# ---------------- 切块参数与结果 ----------------

def _parse_max_chars(value: str | None) -> int | None:
    if value is None or not str(value).strip():
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail=f"max_chars 必须是整数：{value}") from None
    if number < 20:
        raise HTTPException(status_code=400, detail="max_chars 不能小于 20")
    return number


def _parse_pair(value: str | None) -> bool | None:
    if value is None or not str(value).strip():
        return None
    lowered = str(value).strip().lower()
    if lowered in ("true", "1", "yes", "on"):
        return True
    if lowered in ("false", "0", "no", "off"):
        return False
    raise HTTPException(status_code=400, detail=f"pair_sentences 只能是 true / false：{value}")


def _strategy_summary(plan) -> str:
    return " + ".join(
        f"{STRATEGY_NAMES.get(key, key)} {count} 块"
        for key, count in plan.strategy_counts.items()) or "没有产出知识块"


def _plan_note(plan, version: str | None = None) -> str:
    """文档便签：策略组合、版本、校验结果、回退情况，一眼能看出是怎么切出来的。"""
    counts = _strategy_summary(plan)
    parts = [counts, f"版本 {version or plan.version}",
             "校验通过" if plan.report.passed else "校验未通过"]
    warnings = sum(1 for issue in plan.report.issues if issue["level"] == "warn")
    if warnings:
        parts.append(f"{warnings} 条提示")
    if plan.fallback:
        parts.append(f"已回退 {plan.fallback['from']} → {plan.fallback['to']}")
    return "，".join(parts) + "，等待审核"


def _report_payload(report) -> dict:
    return {
        "passed": report.passed,
        "summary": report.summary,
        "checks": report.checks,
        "issues": report.issues,
    }


def _plan_preview(plan) -> dict:
    """上传响应里的校验摘要（完整报告用 /chunk/preview 看）。"""
    return {
        "passed": plan.report.passed,
        "issues": len(plan.report.issues),
        "failed": [check["label"] for check in plan.report.checks
                   if check["level"] == "error" and not check["passed"]],
        "fallback": plan.fallback,
    }


def _chunk_payload(chunk, seq: int) -> dict:
    return {
        "seq": seq,
        "title": chunk.title,
        "content": chunk.content[:CHUNK_TEXT_MAX],
        "strategy": chunk.strategy,
        "attraction_id": chunk.attraction_id,
        "char_count": len(chunk.content),
        "section_path": list(chunk.section_path),
    }


def _plan_payload(plan, filename: str, size: int, limit: int) -> dict:
    total = len(plan.chunks)
    return {
        "file": {"name": filename, "size": size, "format": plan.format},
        "params": {
            "max_chars": plan.params.get("max_chars"),
            "pair_sentences": plan.params.get("pair_sentences"),
            "strategy": plan.requested_strategy,
            "version": plan.version,
        },
        "profile": plan.profile,
        "routing": [
            {"section": decision.section, "strategy": decision.strategy,
             "table_strategy": decision.table_strategy, "reason": decision.reason}
            for decision in plan.routing
        ],
        "strategy_counts": plan.strategy_counts,
        "strategy": plan.strategy,
        "version": plan.version,
        "fallback": plan.fallback,
        "report": _report_payload(plan.report),
        "chunks": [_chunk_payload(chunk, seq)
                   for seq, chunk in enumerate(plan.chunks[:limit], start=1)],
        "total_chunks": total,
        "truncated": total > limit,
    }


def _chunk_or_400(**kwargs):
    """跑一次切块；参数或格式有问题统一翻成 400。"""
    try:
        return chunk_upload(**kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


def _source_file_path(doc_id: int, source_file: str) -> Path | None:
    """重切用的源文件：优先上传目录里保存的那份，其次是示范资料包。

    seed 导入的文档不会把源文件复制进上传目录；只在包目录里能找到时也要能重切，
    否则全新 seed 出来的三份资料在管理端点“重切”永远是 409。
    """
    cfg = get_config()
    name = Path(source_file or "").name
    if not name:
        return None
    for path in (Path(cfg.app.upload_dir) / f"{doc_id}_{name}",
                 Path(getattr(cfg.seed, "package_dir", "") or "") / name):
        if path.is_file():
            return path
    return None


def _reject_bad_plan(plan) -> None:
    """切块结果不满足入库条件时直接拒绝，而不是存一份空文档或校验失败的文档。"""
    if not plan.chunks:
        raise HTTPException(status_code=400, detail="没有切出任何知识块，请检查文件内容")
    if not plan.report.passed:
        failed = "、".join(check["label"] for check in plan.report.checks
                           if check["level"] == "error" and not check["passed"])
        raise HTTPException(status_code=400, detail=f"切块校验未通过：{failed}；请先在预览里查看详情")


def _rechunk_version(plan) -> str:
    """重切版本的标签：在常规版本号后带上策略，便于同一组参数下做策略对比。

    version_label 只由“块长上限 + 是否句对合并”决定，同一参数下换策略会得到同一个
    版本号；重切时补上策略后缀，A/B 与回滚才有不同的版本可切。
    """
    return f"{plan.version}@{plan.requested_strategy}"


# ---------------- 概览 ----------------
# 登录 / 刷新 / me 已迁到 admin_ext.py（账号落库、带角色与审计）；路径保持 /api/admin/login 不变。

@router.get("/overview")
def overview(_: str = Depends(require_admin)):
    with session() as conn:
        def count(sql: str) -> int:
            return int(conn.execute(sql).fetchone()[0])
        return {
            "areas": count("SELECT COUNT(*) FROM scenic_area"),
            "docs": count("SELECT COUNT(*) FROM knowledge_doc"),
            # 块数只算各文档的生效版本，与检索、游客端口径一致；
            # 重切产生的新版本在审核、切换之前不计入
            "chunks": count("""SELECT COUNT(*) FROM knowledge_chunk c
                               JOIN knowledge_doc d ON d.id = c.doc_id
                               WHERE c.chunking_version = d.chunking_version"""),
            "pending_chunks": count("""SELECT COUNT(*) FROM knowledge_chunk c
                                       JOIN knowledge_doc d ON d.id = c.doc_id
                                       WHERE c.status='pending'
                                         AND c.chunking_version = d.chunking_version"""),
            "questions": count("SELECT COUNT(*) FROM qa_log"),
            "today_questions": count(
                "SELECT COUNT(*) FROM qa_log WHERE date(created_at)=date('now','localtime')"),
            "embedding": embedding_info(),
        }


# ---------------- 景区（F5） ----------------

@router.get("/areas")
def list_areas(_: str = Depends(require_admin)):
    with session() as conn:
        return rows(conn, """
            SELECT a.id, a.name, a.tag, a.level, a.intro, a.created_at,
                   (SELECT COUNT(*) FROM attraction t WHERE t.area_id = a.id) AS attractions,
                   (SELECT COUNT(*) FROM knowledge_doc d WHERE d.area_id = a.id) AS docs,
                   (SELECT COUNT(*) FROM knowledge_chunk c
                      JOIN knowledge_doc d ON d.id = c.doc_id
                     WHERE c.area_id = a.id
                       AND c.chunking_version = d.chunking_version) AS chunks,
                   (SELECT COUNT(*) FROM qa_log q WHERE q.area_id = a.id) AS hits,
                   (SELECT COUNT(DISTINCT TRIM(q.question)) FROM qa_log q
                     WHERE q.area_id = a.id) AS words
            FROM scenic_area a
            ORDER BY a.created_at, a.id
        """)


@router.post("/areas", status_code=201)
def create_area(body: AreaIn, _: str = Depends(require_admin)):
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="请填写景区名称")
    with session() as conn:
        exists = conn.execute(
            "SELECT id FROM scenic_area WHERE name = ?", (name,)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="已存在同名景区")
        area_id = _area_id(name)
        conn.execute(
            "INSERT INTO scenic_area (id, name, tag) VALUES (?, ?, ?)",
            (area_id, name, body.tag.strip()))
        ensure_area_defaults(conn, area_id)   # 新景区立即有默认形象与场景配置
        found = conn.execute(
            "SELECT * FROM scenic_area WHERE id = ?", (area_id,)).fetchone()
        data = dict(found)
        data.update({"docs": 0, "chunks": 0, "hits": 0, "words": 0})
        return data


@router.delete("/areas/{area_id}")
def delete_area(area_id: str, _: str = Depends(require_admin)):
    with session() as conn:
        found = conn.execute(
            "SELECT name FROM scenic_area WHERE id = ?", (area_id,)).fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="景区不存在")
        docs = rows(conn, "SELECT id, source_file FROM knowledge_doc WHERE area_id = ?",
                    (area_id,))
        # 问答日志随景区一并清理，避免“已删除景区”的问题仍出现在全部景区的热词里
        conn.execute("DELETE FROM qa_log WHERE area_id = ?", (area_id,))
        conn.execute("DELETE FROM scenic_area WHERE id = ?", (area_id,))

    upload_dir = Path(get_config().app.upload_dir)
    for doc in docs:
        name = Path(doc["source_file"] or "").name
        if name:
            (upload_dir / f"{doc['id']}_{name}").unlink(missing_ok=True)
    return {"deleted": area_id, "docs": len(docs)}


@router.post("/areas/{area_id}/extract-attractions")
def extract_attractions(area_id: str, _: str = Depends(require_admin)):
    """用大模型从该景区已审核的知识块里拆“景点”，填进景点导览。

    上传长文档时会自动尝试一次；这个接口供手动重跑（补了资料、上次失败、
    或想在老景区上补空缺字段）。同名景点只补空字段，不覆盖已有内容。
    模型没配置、没资料或调用失败时返回 ok=False 与原因，不报 500。
    """
    with session() as conn:
        if not conn.execute(
                "SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
            raise HTTPException(status_code=404, detail="景区不存在")
    return attraction_extract.run(area_id)


# ---------------- 切块预览（不落库） ----------------

@router.post("/chunk/preview")
async def preview_chunks(
    file: UploadFile = File(...),
    doc_type: str = Form("long_doc"),
    strategy: str = Form(AUTO),
    max_chars: str | None = Form(None),
    pair_sentences: str | None = Form(None),
    limit: int = Form(500, ge=1, le=PREVIEW_LIMIT_MAX),
    _: str = Depends(require_admin),
):
    """上传前预览：解析画像、推荐策略、预览块与校验报告，全部不落库。"""
    filename = _safe_filename(file.filename or "upload")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 50MB 限制")
    if doc_type not in DOC_TYPES:
        raise HTTPException(status_code=400, detail="文档类型不合法")
    if doc_type == "detail" or Path(filename).suffix.lower() == ".xlsx":
        raise HTTPException(
            status_code=400, detail="明细表直接入库，不参与知识切块，无需预览")

    plan = _chunk_or_400(
        filename=filename, data=data, doc_type=doc_type, strategy=strategy,
        max_chars=_parse_max_chars(max_chars), pair=_parse_pair(pair_sentences))
    return _plan_payload(plan, filename, len(data), int(limit))


# ---------------- 文档（F5）+ 知识块（F6） ----------------

@router.get("/docs")
def list_docs(area_id: str | None = None, status: str | None = None,
              q: str | None = None, _: str = Depends(require_admin)):
    clauses, params = [], []
    if area_id and area_id != "all":
        clauses.append("d.area_id = ?")
        params.append(area_id)
    if status and status != "all":
        if status not in DOC_STATUS:
            raise HTTPException(status_code=400, detail="状态取值不合法")
        clauses.append("d.status = ?")
        params.append(status)
    if q:
        clauses.append("d.name LIKE ?")
        params.append(f"%{q.strip()}%")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with session() as conn:
        return rows(conn, f"""
            SELECT d.id, d.area_id, d.name, d.doc_type, d.source_file, d.file_size,
                   d.status, d.chunk_count, d.note, d.uploaded_at,
                   d.chunking_version, a.name AS area_name
            FROM knowledge_doc d JOIN scenic_area a ON a.id = d.area_id
            {where}
            ORDER BY d.uploaded_at DESC, d.id DESC
        """, params)


@router.post("/docs", status_code=201)
async def upload_doc(
    area_id: str = Form(...),
    name: str = Form(""),
    doc_type: str = Form("long_doc"),
    strategy: str = Form(AUTO),
    max_chars: str | None = Form(None),
    pair_sentences: str | None = Form(None),
    file: UploadFile = File(...),
    _: str = Depends(require_admin),
):
    if doc_type not in DOC_TYPES:
        raise HTTPException(status_code=400, detail="文档类型不合法")
    filename = _safe_filename(file.filename or "upload")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="文件为空")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="文件超过 50MB 限制")

    cfg = get_config()
    doc_name = (name or "").strip() or filename
    upload_dir = Path(cfg.app.upload_dir)
    suffix = Path(filename).suffix.lower()

    # 文档类型与文件格式必须配对：明细表只认 xlsx，xlsx 只当明细表。
    # 否则 detail + .md 会被切成一堆知识块，却挂着“直接入库”的类型，之后也没法重切。
    if doc_type == "detail" and suffix != ".xlsx":
        raise HTTPException(status_code=400,
                            detail="明细表请上传 .xlsx 文件；docx / md / txt 请选择长文档或结构化数据")

    # 明细表：直接入库，不切块
    if suffix == ".xlsx":
        if doc_type != "detail":
            raise HTTPException(status_code=400,
                                detail="xlsx 仅支持“明细表（直接入库）”类型")
        with session() as conn:
            if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
                raise HTTPException(status_code=404, detail="景区不存在")
            if conn.execute("SELECT 1 FROM knowledge_doc WHERE area_id=? AND name=?",
                            (area_id, doc_name)).fetchone():
                raise HTTPException(status_code=409, detail="该景区下已存在同名文档")
            doc_id = create_doc(
                conn, area_id, doc_name, doc_type, source_file=filename,
                file_size=len(data), status="approved",
                note="明细表直接入库，不参与知识切块")
            upload_dir.mkdir(parents=True, exist_ok=True)
            stored_path = upload_dir / f"{doc_id}_{filename}"
            stored_path.write_bytes(data)
            try:
                count = import_behavior_xlsx(conn, stored_path, doc_id)
            except Exception as exc:
                stored_path.unlink(missing_ok=True)   # 解析失败：库会回滚，文件也别留下
                raise HTTPException(status_code=400, detail=f"明细表解析失败：{exc}")
            conn.execute(
                "UPDATE knowledge_doc SET status='approved', chunk_count=0, note=? WHERE id=?",
                (f"{count:,} 行明细直接入库，不参与知识切块", doc_id))
            return _doc_payload(conn, doc_id)

    # 先切块，再落库：解析失败时不留下半截文档行
    plan = _chunk_or_400(
        filename=filename, data=data, doc_type=doc_type, strategy=strategy,
        max_chars=_parse_max_chars(max_chars), pair=_parse_pair(pair_sentences))
    _reject_bad_plan(plan)

    with session() as conn:
        if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
            raise HTTPException(status_code=404, detail="景区不存在")
        if conn.execute("SELECT 1 FROM knowledge_doc WHERE area_id=? AND name=?",
                        (area_id, doc_name)).fetchone():
            raise HTTPException(status_code=409, detail="该景区下已存在同名文档")

        chunks, skipped = scope_chunks(conn, area_id, plan.chunks,
                                       document_ids=table_entity_ids(plan.ir))
        if not chunks:
            raise HTTPException(
                status_code=400,
                detail="切出的块无法归属到当前景区（文件里包含多个景区的数据）；"
                       "请改用表格 / 字段级或结构感知策略")
        doc_id = create_doc(
            conn, area_id, doc_name, doc_type, source_file=filename,
            file_size=len(data), status="pending", note="上传后自动切块，等待审核")
        upload_dir.mkdir(parents=True, exist_ok=True)
        stored_path = upload_dir / f"{doc_id}_{filename}"
        stored_path.write_bytes(data)

        try:
            count = add_chunks(conn, doc_id, area_id, chunks, status="pending",
                               version=plan.version, activate=True)
        except Exception:
            stored_path.unlink(missing_ok=True)   # 落库失败：库会回滚，文件也别留下
            raise
        note = _plan_note(plan) + (f"；已忽略 {skipped} 个属于其他景区的块" if skipped else "")
        conn.execute(
            "UPDATE knowledge_doc SET chunk_count=?, note=? WHERE id=?",
            (count, note, doc_id))

        payload = _doc_payload(conn, doc_id)
    payload.update({
        "strategy": plan.strategy,
        "chunking_version": plan.version,
        "preview": _plan_preview(plan),
        "skipped_chunks": skipped,
    })
    return payload


@router.delete("/docs/{doc_id}")
def delete_doc(doc_id: int, _: str = Depends(require_admin)):
    stored: Path | None = None
    with session() as conn:
        found = conn.execute(
            "SELECT source_file FROM knowledge_doc WHERE id=?", (doc_id,)).fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="文档不存在")
        name = Path(found["source_file"] or "").name
        if name:
            stored = Path(get_config().app.upload_dir) / f"{doc_id}_{name}"
        conn.execute("DELETE FROM knowledge_doc WHERE id=?", (doc_id,))
    if stored is not None:
        stored.unlink(missing_ok=True)      # 文档删掉，上传时保存的源文件也删掉
    return {"deleted": doc_id}


@router.get("/docs/{doc_id}/chunks")
def list_chunks(doc_id: int, version: str | None = Query(None),
                _: str = Depends(require_admin)):
    """文档的知识块。version 留空看生效版本，传 all 看全部版本。"""
    with session() as conn:
        doc = conn.execute(
            "SELECT name, chunking_version FROM knowledge_doc WHERE id=?", (doc_id,)).fetchone()
        if not doc:
            raise HTTPException(status_code=404, detail="文档不存在")
        active = doc["chunking_version"] or ""
        scope = (version or "").strip()
        sql = """SELECT id, doc_id, attraction_id, seq, title, content, char_count,
                        status, embed_model, strategy, chunking_version, updated_at
                 FROM knowledge_chunk WHERE doc_id=?"""
        params: list = [doc_id]
        if scope != "all":
            sql += " AND chunking_version=?"
            params.append(scope or active)
        sql += " ORDER BY seq, id"
        found = rows(conn, sql, params)
    for item in found:
        item["active"] = item["chunking_version"] == active
    return found


@router.post("/docs/{doc_id}/rechunk")
def rechunk_doc(doc_id: int, body: RechunkIn, _: str = Depends(require_admin)):
    """按新策略 / 新参数重切，产出新版本；默认不生效，审核后再切换。"""
    with session() as conn:
        doc = conn.execute(
            "SELECT * FROM knowledge_doc WHERE id=?", (doc_id,)).fetchone()
        if not doc:
            raise HTTPException(status_code=404, detail="文档不存在")
        if doc["doc_type"] == "detail":
            raise HTTPException(status_code=400,
                                detail="明细表直接入库，不参与知识切块，无法重切")
        source_file = doc["source_file"] or ""
        source = _source_file_path(doc_id, source_file)
        if source is None:
            raise HTTPException(status_code=409,
                                detail="找不到上传时保存的源文件，无法重切；请重新上传")
        data = source.read_bytes()

        plan = _chunk_or_400(
            filename=source_file, data=data, doc_type=doc["doc_type"],
            strategy=body.strategy, max_chars=body.max_chars,
            pair=body.pair_sentences)
        _reject_bad_plan(plan)
        version = _rechunk_version(plan)
        existing = {item["version"] for item in doc_versions(conn, doc_id)}
        if version in existing:
            raise HTTPException(
                status_code=409,
                detail=f"该参数下已有版本 {version}；可直接切换生效版本，或调整策略 / 块长")

        chunks, skipped = scope_chunks(conn, doc["area_id"], plan.chunks,
                                       document_ids=table_entity_ids(plan.ir))
        if not chunks:
            raise HTTPException(
                status_code=400,
                detail="切出的块无法归属到当前景区（文件里包含多个景区的数据）；"
                       "请改用表格 / 字段级或结构感知策略")
        count = add_chunks(conn, doc_id, doc["area_id"], chunks,
                           status="pending", version=version, activate=body.activate)
        skipped_note = f"；已忽略 {skipped} 个属于其他景区的块" if skipped else ""
        if body.activate:
            note = _plan_note(plan, version) + skipped_note
        else:
            current = doc["chunking_version"] or "无"
            note = (f"已生成新版本 {version}（{_strategy_summary(plan)}），审核后切换；"
                    f"当前生效版本 {current}{skipped_note}")
        conn.execute("UPDATE knowledge_doc SET note=? WHERE id=?", (note, doc_id))
        refresh_doc_status(conn, doc_id)
        return {
            "doc_id": doc_id,
            "version": version,
            "active": body.activate,
            "chunks": count,
            "skipped_chunks": skipped,
            "strategy": plan.strategy,
            "strategy_counts": plan.strategy_counts,
            "report": _report_payload(plan.report),
            "fallback": plan.fallback,
            "versions": doc_versions(conn, doc_id),
        }


@router.get("/docs/{doc_id}/versions")
def list_versions(doc_id: int, _: str = Depends(require_admin)):
    with session() as conn:
        doc = conn.execute(
            "SELECT name, chunking_version FROM knowledge_doc WHERE id=?", (doc_id,)).fetchone()
        if not doc:
            raise HTTPException(status_code=404, detail="文档不存在")
        return {"doc_id": doc_id, "name": doc["name"],
                "active": doc["chunking_version"] or "",
                "versions": doc_versions(conn, doc_id)}


@router.post("/docs/{doc_id}/versions/{version:path}/activate")
def activate_doc_version(doc_id: int, version: str, _: str = Depends(require_admin)):
    """切换生效版本；激活旧版本就是回滚。各版本块的审核状态原样保留。"""
    with session() as conn:
        try:
            result = activate_version(conn, doc_id, version)
        except LookupError:
            raise HTTPException(status_code=404, detail="文档不存在") from None
        except ValueError:
            raise HTTPException(status_code=409, detail="该文档没有这个版本的知识块") from None
        return result


@router.patch("/chunks/{chunk_id}")
def patch_chunk(chunk_id: int, body: ChunkPatch, _: str = Depends(require_admin)):
    with session() as conn:
        chunk = conn.execute(
            "SELECT * FROM knowledge_chunk WHERE id=?", (chunk_id,)).fetchone()
        if not chunk:
            raise HTTPException(status_code=404, detail="知识块不存在")
        if body.status is not None and body.status not in CHUNK_STATUS:
            raise HTTPException(status_code=400, detail="状态取值不合法")

        changed_text = False
        if body.title is not None:
            conn.execute("UPDATE knowledge_chunk SET title=? WHERE id=?",
                         (body.title.strip(), chunk_id))
            changed_text = True
        if body.content is not None and body.content.strip():
            content = body.content.strip()
            conn.execute(
                """UPDATE knowledge_chunk
                   SET content=?, char_count=?, updated_at=datetime('now','localtime')
                   WHERE id=?""",
                (content, len(content), chunk_id))
            changed_text = True
        if changed_text:
            # 标题也在向量里：标题或正文改了都要重算
            reembed_chunks(conn, [chunk_id])
        if body.status is not None:
            conn.execute(
                """UPDATE knowledge_chunk
                   SET status=?, updated_at=datetime('now','localtime') WHERE id=?""",
                (body.status, chunk_id))

        refresh_doc_status(conn, chunk["doc_id"])
        found = conn.execute(
            "SELECT * FROM knowledge_chunk WHERE id=?", (chunk_id,)).fetchone()
        data = dict(found)
        data.pop("vector", None)
        return data


@router.post("/chunks/batch")
def batch_chunk_status(body: ChunkBatchIn, _: str = Depends(require_admin)):
    """批量审核：一次把多个知识块设为同一状态（通过 / 下架 / 恢复待审）。

    只改状态不动正文，不需要重算向量；受影响文档的审核状态重新汇总。
    个别 id 已不存在时照常处理其余的，返回里说明差了多少。
    通过审核后还会为“一个景点都没有”的景区自动拆一次景点导览（大模型读已审核
    的知识块）；这一步是尽力而为，失败不掩盖审核结果，之后可在景区管理里手动重跑。
    """
    if body.status not in CHUNK_STATUS:
        raise HTTPException(status_code=400, detail="状态取值不合法")
    ids = sorted(set(body.ids))
    with session() as conn:
        found = rows(
            conn,
            f"SELECT id, doc_id FROM knowledge_chunk WHERE id IN ({','.join('?' * len(ids))})",
            ids)
        if not found:
            raise HTTPException(status_code=404, detail="勾选的知识块都不存在，可能已被删除")
        conn.executemany(
            "UPDATE knowledge_chunk SET status=?, updated_at=datetime('now','localtime') WHERE id=?",
            [(body.status, item["id"]) for item in found])
        doc_ids = sorted({item["doc_id"] for item in found})
        for doc_id in doc_ids:
            refresh_doc_status(conn, doc_id)
    result = {"updated": len(found), "missing": len(ids) - len(found),
              "status": body.status, "doc_ids": doc_ids}

    if body.status == "approved":
        # 拆分在事务外跑：模型调用可能要几十秒，不占着写事务。
        # 只有还没有任何景点的景区才触发，避免每次审核都调一次模型。
        with session() as conn:
            area_ids = [row["area_id"] for row in rows(
                conn,
                f"SELECT DISTINCT area_id FROM knowledge_doc WHERE id IN ({','.join('?' * len(doc_ids))})",
                doc_ids)]
        extracted = []
        for area_id in area_ids:
            with session() as conn:
                has_attractions = conn.execute(
                    "SELECT 1 FROM attraction WHERE area_id=? LIMIT 1", (area_id,)).fetchone()
            if has_attractions:
                continue
            try:
                extracted.append(attraction_extract.run(area_id))
            except Exception as exc:  # noqa: BLE001
                logger.warning("审核后的景点拆分失败 area_id=%s：%s", area_id, exc)
                extracted.append({"ok": False, "reason": f"大模型调用失败：{exc}"})
        if extracted:
            result["attractions"] = extracted
    return result


# ---------------- 检索热词（F7） ----------------

@router.get("/stats/hot")
def hot_stats(area_id: str | None = None, limit: int = Query(10, ge=1, le=50),
              _: str = Depends(require_admin)):
    clause, params = "", []
    if area_id and area_id != "all":
        clause, params = " WHERE area_id = ?", [area_id]
    with session() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM qa_log{clause}", params).fetchone()[0]
        distinct = conn.execute(
            f"SELECT COUNT(DISTINCT TRIM(question)) FROM qa_log{clause}",
            params).fetchone()[0]
        today_clause = "date(created_at)=date('now','localtime')"
        if clause:
            today_clause += " AND area_id = ?"
        today = conn.execute(
            f"SELECT COUNT(*) FROM qa_log WHERE {today_clause}", params).fetchone()[0]
        hot_rows = rows(conn, f"""
            SELECT TRIM(question) AS q, COUNT(*) AS count
            FROM qa_log{clause}
            GROUP BY TRIM(question)
            ORDER BY count DESC, q
            LIMIT ?
        """, params + [limit])
        return {"total": total, "distinct": distinct, "today": today,
                "rows": hot_rows}


@router.delete("/stats/hot")
def clear_hot(area_id: str | None = None, _: str = Depends(require_admin)):
    with session() as conn:
        if area_id and area_id != "all":
            cur = conn.execute("DELETE FROM qa_log WHERE area_id=?", (area_id,))
        else:
            cur = conn.execute("DELETE FROM qa_log")
        return {"deleted": cur.rowcount}


# ---------------- 纠错反馈（F4 的管理侧） ----------------

@router.get("/feedback")
def list_feedback(status: str | None = None, _: str = Depends(require_admin)):
    clause, params = "", []
    if status and status != "all":
        clause, params = " WHERE f.status = ?", [status]
    with session() as conn:
        return rows(conn, f"""
            SELECT f.*, q.question, q.answer, q.area_id
            FROM feedback f LEFT JOIN qa_log q ON q.id = f.qa_id
            {clause}
            ORDER BY f.created_at DESC, f.id DESC
        """, params)


@router.patch("/feedback/{feedback_id}")
def patch_feedback(feedback_id: int, body: FeedbackPatch,
                   _: str = Depends(require_admin)):
    if body.status not in {"pending", "resolved", "rejected"}:
        raise HTTPException(status_code=400, detail="状态取值不合法")
    with session() as conn:
        found = conn.execute(
            "SELECT id FROM feedback WHERE id=?", (feedback_id,)).fetchone()
        if not found:
            raise HTTPException(status_code=404, detail="反馈不存在")
        conn.execute(
            """UPDATE feedback SET status=?, note=?,
                   resolved_at=CASE WHEN ?='pending' THEN NULL
                                    ELSE datetime('now','localtime') END
               WHERE id=?""",
            (body.status, body.note, body.status, feedback_id))
        return dict(conn.execute(
            "SELECT * FROM feedback WHERE id=?", (feedback_id,)).fetchone())


# ---------------- 只读辅助 ----------------

@router.get("/meta")
def meta(_: str = Depends(require_admin)):
    chunking = get_config().chunking
    return {
        "embedding": embedding_info(),
        "llm": llm_info(),
        "doc_types": sorted(DOC_TYPES),
        "chunk_status": sorted(CHUNK_STATUS),
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "strategies": [{"key": key, "name": STRATEGY_NAMES.get(key, key)}
                       for key in STRATEGY_KEYS],
        "chunk_defaults": {
            "strategy": AUTO,
            "max_chars": int(getattr(chunking, "max_chars", 500)),
            "pair_sentences": bool(getattr(chunking, "pair_sentences", True)),
        },
    }
