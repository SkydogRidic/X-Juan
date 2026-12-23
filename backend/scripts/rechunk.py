# -*- coding: utf-8 -*-
"""把库里的知识文档按当前切块管线重切，产出新版本（默认不生效，审核后再切换）。

用法（在 backend/ 目录下）：
    python scripts/rechunk.py --list                      # 看看每份文档现在是什么版本
    python scripts/rechunk.py --all                       # 全部重切，新版本待审核
    python scripts/rechunk.py --all --activate            # 全部重切并立即生效
    python scripts/rechunk.py --doc 3 --strategy s1 --max-chars 300
    python scripts/rechunk.py --all --dry-run             # 只报告会切出多少块，不落库

重切不删除旧版本：新版本以 pending 状态写入，`knowledge_doc.chunking_version`
仍指向旧版本；加 --activate 才切换。回滚就是把生效版本改回去（管理端可点）。

切块参数与上传路径共用 chunk_upload / chunk_ir，版本号也按管理端的约定带策略后缀，
所以同一个文档在脚本和管理端里重切会得到同一个版本号（重复重切会被跳过）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.config import get_config  # noqa: E402
from app.db import init_db, session  # noqa: E402
from app.services.chunking import (  # noqa: E402
    STRATEGY_NAMES, chunk_ir, parse, resolve_strategy, table_entity_ids)
from app.services.docs import (  # noqa: E402
    add_chunks, create_doc, doc_versions, refresh_doc_status, scope_chunks)


def _source_for(doc: dict, upload_dir: Path) -> Path | None:
    """源文件：优先上传目录，其次示范资料包。"""
    name = Path(doc["source_file"] or "").name
    if not name:
        return None
    for path in (upload_dir / f"{doc['id']}_{name}", Path(get_config().seed.package_dir) / name):
        if path.exists():
            return path
    return None


def _ensure_uploaded(doc: dict, source: Path, upload_dir: Path) -> None:
    """把资料包里的源文件复制到上传目录：之后管理端也能对它重切。

    只复制，不覆盖：上传目录里已有的那份可能比资料包新。
    """
    target = upload_dir / f"{doc['id']}_{source.name}"
    if target.exists():
        return
    upload_dir.mkdir(parents=True, exist_ok=True)
    target.write_bytes(source.read_bytes())


def rechunk_one(conn, doc: dict, strategy: str, max_chars: int, pair: bool,
                activate: bool, dry_run: bool, upload_dir: Path,
                approve: bool = False) -> dict:
    source = _source_for(doc, upload_dir)
    if source is None:
        return {"doc_id": doc["id"], "name": doc["name"], "error": "找不到源文件"}

    plan = chunk_ir(parse(source.name, source.read_bytes()), doc_type=doc["doc_type"],
                    strategy=strategy, max_chars=max_chars, pair=pair)
    chunks, skipped = scope_chunks(conn, doc["area_id"], plan.chunks,
                                   document_ids=table_entity_ids(plan.ir))
    if not chunks:
        return {"doc_id": doc["id"], "name": doc["name"],
                "error": "切出的块无法归属到本文档的景区；请改用表格 / 字段级或结构感知策略"}
    requested = resolve_strategy(strategy)
    version = f"{plan.version}@{requested}"
    existing = {item["version"] for item in doc_versions(conn, doc["id"])}
    if version in existing:
        return {"doc_id": doc["id"], "name": doc["name"], "version": version,
                "skipped": "该版本已存在", "chunks": len(chunks)}
    if dry_run:
        return {"doc_id": doc["id"], "name": doc["name"], "version": version,
                "chunks": len(chunks), "foreign_skipped": skipped, "dry_run": True}

    _ensure_uploaded(doc, source, upload_dir)
    status = "approved" if approve else "pending"
    count = add_chunks(conn, doc["id"], doc["area_id"], chunks, status=status,
                       version=version, activate=activate)
    note = (f"重切：{len(chunks)} 块，版本 {version}，"
            + ("已审核并生效" if approve and activate
               else ("已审核，等待切换" if approve else "等待审核后切换")))
    if skipped:
        note += f"；已忽略 {skipped} 个属于其他景区的块"
    conn.execute("UPDATE knowledge_doc SET note=? WHERE id=?", (note, doc["id"]))
    refresh_doc_status(conn, doc["id"])
    return {"doc_id": doc["id"], "name": doc["name"], "version": version,
            "chunks": count, "foreign_skipped": skipped, "active": activate,
            "passed": plan.report.passed}


def main() -> int:
    parser = argparse.ArgumentParser(description="按当前切块管线重切知识文档（不删除旧版本）")
    parser.add_argument("--doc", type=int, action="append", default=None,
                        help="只处理指定文档 ID，可重复")
    parser.add_argument("--all", action="store_true", help="处理全部知识文档")
    parser.add_argument("--list", action="store_true", help="只列出文档与当前版本")
    parser.add_argument("--strategy", default="auto", help="auto / s0 / s1 / s2")
    parser.add_argument("--max-chars", type=int, default=None, help="块长上限（默认取配置）")
    parser.add_argument("--no-pair", action="store_true", help="不做相邻句配对")
    parser.add_argument("--activate", action="store_true", help="新版本立即生效")
    parser.add_argument("--approve", action="store_true",
                        help="新版本直接标为已审核（只适用于确定可信的资料，如示范资料包）")
    parser.add_argument("--dry-run", action="store_true", help="只报告，不落库")
    args = parser.parse_args()

    try:
        strategy = resolve_strategy(args.strategy)
    except ValueError as exc:
        parser.error(str(exc))

    init_db()
    cfg = get_config()
    max_chars = int(args.max_chars or getattr(cfg.chunking, "max_chars", 500))
    pair = False if args.no_pair else bool(getattr(cfg.chunking, "pair_sentences", True))
    upload_dir = Path(cfg.app.upload_dir)

    with session() as conn:
        docs = [dict(row) for row in conn.execute(
            "SELECT id, area_id, name, doc_type, source_file, chunking_version "
            "FROM knowledge_doc WHERE doc_type != 'detail' ORDER BY id")]
        if args.list or not (args.all or args.doc):
            for doc in docs:
                versions = doc_versions(conn, doc["id"])
                print(f"{doc['id']:>3} [{doc['doc_type']:<10}] {doc['name'][:40]:<42} "
                      f"生效 {doc['chunking_version'] or '无':<12} 版本数 {len(versions)}")
            if not (args.all or args.doc):
                print("\n加 --all 或 --doc <id> 才会重切。")
                return 0

        wanted = set(args.doc or [])
        targets = [doc for doc in docs if args.all or doc["id"] in wanted]
        if wanted - {doc["id"] for doc in docs}:
            parser.error(f"文档不存在或不是知识文档：{sorted(wanted - {doc['id'] for doc in docs})}")

        results = []
        for doc in targets:
            results.append(rechunk_one(conn, doc, strategy, max_chars, pair,
                                       args.activate, args.dry_run, upload_dir,
                                       approve=args.approve))
        if args.dry_run:
            conn.rollback()

    print(json.dumps(results, ensure_ascii=False, indent=2))
    print(f"\n策略 {STRATEGY_NAMES.get(strategy, strategy)}，版本标签以 @{strategy} 结尾"
          + ("（已生效）" if args.activate else "（未生效，审核后用管理端或 --activate 切换）"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
