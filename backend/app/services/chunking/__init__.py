# -*- coding: utf-8 -*-
"""自动切块策略系统（课程范围：S0 / S1 / S2 + 规则调度 + 校验）。

    from app.services.chunking import chunk_upload
    plan = chunk_upload("指南.docx", data, doc_type="long_doc")   # 不落库
    plan.profile / plan.routing / plan.chunks / plan.report

对外接口（其他模块只从这里导入）：
    常量   PIPELINE_VERSION, STRATEGY_KEYS, AUTO, STRATEGY_NAMES
    类型   Block, DocumentIR, Chunk, RoutingDecision, ValidationReport, ChunkPlan
    函数   parse, table_entity_ids, profile_document, route, validate_chunks,
           chunk_ir, chunk_upload, resolve_strategy, version_label
"""
from app.services.chunking.ir import Block, DocumentIR, parse, table_entity_ids
from app.services.chunking.profile import profile_document
from app.services.chunking.router import route
from app.services.chunking.service import (
    chunk_ir, chunk_upload, resolve_strategy, version_label)
from app.services.chunking.types import (
    AUTO, PIPELINE_VERSION, STRATEGY_ALIASES, STRATEGY_KEYS, STRATEGY_NAMES,
    Chunk, ChunkPlan, RoutingDecision, ValidationReport)

__all__ = [
    "AUTO", "PIPELINE_VERSION", "STRATEGY_ALIASES", "STRATEGY_KEYS", "STRATEGY_NAMES",
    "Block", "DocumentIR", "Chunk", "RoutingDecision", "ValidationReport", "ChunkPlan",
    "parse", "table_entity_ids", "profile_document", "route", "validate_chunks",
    "chunk_ir", "chunk_upload", "resolve_strategy", "version_label",
]
