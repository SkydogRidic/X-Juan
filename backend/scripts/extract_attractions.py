# -*- coding: utf-8 -*-
"""用大模型从已审核资料里拆“景点”，与接口 POST /api/admin/areas/{id}/extract-attractions 相同。

管理端上传长文档并审核通过后，后台会自动拆一次（只在该景区还没有景点时触发）；
这个脚本供命令行补跑：在真实库上跑之前，建议先加 --sandbox 在库副本上试一遍，
看看模型整理出的景点卡片质量。

    python scripts/extract_attractions.py --list                    # 各景区景点 / 已审核块数
    python scripts/extract_attractions.py --area <area_id>          # 拆一个景区（写库）
    python scripts/extract_attractions.py --area <area_id> --sandbox  # 在库副本上试，不写真实库
    python scripts/extract_attractions.py --missing                 # 给所有还没有景点的景区各拆一遍
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{Path(db_path).as_posix()}", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _list_areas(db_path: str) -> None:
    conn = _connect(db_path)
    areas = conn.execute(
        """SELECT a.id, a.name,
                  (SELECT COUNT(*) FROM attraction t WHERE t.area_id = a.id) AS attractions,
                  (SELECT COUNT(*) FROM knowledge_chunk c
                     JOIN knowledge_doc d ON d.id = c.doc_id
                    WHERE c.area_id = a.id AND c.status='approved'
                      AND c.chunking_version = d.chunking_version) AS chunks
           FROM scenic_area a ORDER BY a.created_at, a.id""").fetchall()
    conn.close()
    print(f"{'景区ID':<16} {'景点':>4} {'已审核块':>6}  名称")
    for area in areas:
        print(f"{area['id']:<16} {area['attractions']:>4} {area['chunks']:>6}  {area['name']}")
    print("\n还没有景点的景区，用 --missing 或 --area <ID> 拆分。")


def _show_result(area_name: str, result: dict, db_path: str) -> None:
    if not result.get("ok"):
        print(f"[{area_name}] 没有生成：{result.get('reason', '未知原因')}")
        return
    print(f"[{area_name}] 模型 {result.get('model')}，读了 {result.get('used_chunks')} 块"
          f"{'（资料过长有截断）' if result.get('truncated') else ''}："
          f"识别 {result['found']} 个，新增 {result['created']}，补全 {result['updated']}，"
          f"演出场次 {result['performances']}")
    conn = _connect(db_path)
    spots = conn.execute(
        "SELECT name, location, detail, highlights FROM attraction "
        "WHERE area_id=? ORDER BY sort_order", (area_name,)).fetchall()
    conn.close()
    for spot in spots:
        preview = spot["highlights"] or spot["detail"] or ""
        print(f"  - {spot['name']}（{spot['location'] or '位置待补'}）{preview[:40]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="用大模型从已审核资料拆景点导览")
    parser.add_argument("--list", action="store_true", help="列出各景区的景点 / 已审核块数")
    parser.add_argument("--area", help="拆指定景区（写库）")
    parser.add_argument("--missing", action="store_true",
                        help="给所有一个景点都没有的景区各拆一遍")
    parser.add_argument("--sandbox", action="store_true",
                        help="在真实库的副本上跑，不写真实库（试效果用）")
    args = parser.parse_args()

    db_path = None
    if args.sandbox:
        from scripts.sandbox import make_sandbox
        tmp, raw = make_sandbox(prefix="xj_extract_")
        db_path = raw["app"]["db_path"]
        print(f"沙箱库：{db_path}（真实库不会被修改）")

    from app.config import get_config
    from app.services import attraction_extract
    from app.services.llm import llm_info

    info = llm_info()
    print(f"大模型：{info['message']}\n")
    if not info["configured"] and (args.area or args.missing):
        print("大模型未配置，无法拆分。先设好 llm.api_base / model 与密钥。")
        return 2

    if not db_path:
        db_path = get_config().app.db_path

    if args.list:
        _list_areas(db_path)
        return 0

    if args.area:
        _show_result(args.area, attraction_extract.run(args.area), db_path)
        return 0

    if args.missing:
        conn = _connect(db_path)
        areas = [row["id"] for row in conn.execute(
            """SELECT a.id FROM scenic_area a
               WHERE NOT EXISTS (SELECT 1 FROM attraction t WHERE t.area_id = a.id)
                 AND EXISTS (SELECT 1 FROM knowledge_chunk c
                               JOIN knowledge_doc d ON d.id = c.doc_id
                              WHERE c.area_id = a.id AND c.status='approved'
                                AND c.chunking_version = d.chunking_version)""").fetchall()]
        conn.close()
        if not areas:
            print("没有需要拆分的景区（都有景点，或没有已审核的资料）。")
            return 0
        for area_id in areas:
            _show_result(area_id, attraction_extract.run(area_id), db_path)
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
