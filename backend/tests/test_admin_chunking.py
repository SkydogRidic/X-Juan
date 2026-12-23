# -*- coding: utf-8 -*-
"""管理端切块链路：预览 → 上传 → 审核 → 重切 → 版本切换 / 回滚。

全部跑在 conftest 的临时库与临时上传目录上，不碰 data/xiaojuan.db。
"""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_config
from app.db import session
from app.main import app

GUIDE_MD = """# 景区概况

灵山胜境坐落于太湖之滨，是国家 5A 级旅游景区。

# 门票信息

成人票 210 元，儿童半价。

# 演出场次

九龙灌浴每天演出四场，时间为 10:00、11:30、14:00、16:00。
"""


def _headers(client: TestClient) -> dict:
    response = client.post(
        "/api/admin/login", json={"username": "admin", "password": "admin"})
    assert response.status_code == 200
    return {"Authorization": "Bearer " + response.json()["token"]}


def _area(client: TestClient, headers: dict, name: str) -> str:
    response = client.post("/api/admin/areas", headers=headers, json={"name": name})
    assert response.status_code == 201
    return response.json()["id"]


def _upload(client: TestClient, headers: dict, area_id: str, content: str,
            name: str = "指南.md", **form) -> dict:
    response = client.post(
        "/api/admin/docs", headers=headers,
        data={"area_id": area_id, "name": name, "doc_type": "long_doc", **form},
        files={"file": (name, content.encode("utf-8"), "text/markdown")})
    assert response.status_code == 201, response.text
    return response.json()


def _chunks(client: TestClient, headers: dict, doc_id: int, version: str | None = None) -> list:
    params = {"version": version} if version else None
    response = client.get(f"/api/admin/docs/{doc_id}/chunks", headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _approve(client: TestClient, headers: dict, chunks: list) -> None:
    for chunk in chunks:
        response = client.patch(f"/api/admin/chunks/{chunk['id']}", headers=headers,
                                json={"status": "approved"})
        assert response.status_code == 200, response.text


def _hit_ids(client: TestClient, area_id: str, question: str) -> list[int]:
    response = client.post("/api/public/search", json={"area_id": area_id, "q": question})
    assert response.status_code == 200, response.text
    return sorted(hit["chunk_id"] for hit in response.json()["hits"])


def _count(sql: str) -> int:
    with session() as conn:
        return int(conn.execute(sql).fetchone()[0])


# ---------------- 预览 ----------------

def test_preview_returns_plan_without_writing():
    with TestClient(app) as client:
        headers = _headers(client)
        docs_before = _count("SELECT COUNT(*) FROM knowledge_doc")
        upload_dir = Path(get_config().app.upload_dir)
        files_before = sorted(p.name for p in upload_dir.iterdir()) if upload_dir.exists() else []

        response = client.post(
            "/api/admin/chunk/preview", headers=headers,
            data={"doc_type": "long_doc", "strategy": "auto"},
            files={"file": ("预览.md", GUIDE_MD.encode("utf-8"), "text/markdown")})
        assert response.status_code == 200, response.text
        plan = response.json()

        assert plan["file"]["name"] == "预览.md"
        assert plan["file"]["format"] == "md"
        assert plan["params"]["strategy"] == "auto"
        assert plan["params"]["version"]
        assert plan["profile"]["headings"] == 3
        assert plan["profile"]["structure"] == "headings"
        assert plan["routing"] and all(item["reason"] for item in plan["routing"])
        assert plan["strategy"] in ("s1_structure", "s2_table")
        assert plan["report"]["passed"] is True
        assert plan["total_chunks"] == len(plan["chunks"]) >= 3
        assert plan["truncated"] is False
        first = plan["chunks"][0]
        assert {"seq", "title", "content", "strategy", "attraction_id",
                "char_count", "section_path"} <= set(first)

        # 不落库、不写上传目录
        assert _count("SELECT COUNT(*) FROM knowledge_doc") == docs_before
        files_after = sorted(p.name for p in upload_dir.iterdir()) if upload_dir.exists() else []
        assert files_after == files_before


def test_preview_truncates_and_honours_strategy():
    with TestClient(app) as client:
        headers = _headers(client)
        response = client.post(
            "/api/admin/chunk/preview", headers=headers,
            data={"strategy": "s0", "max_chars": "60", "limit": "1"},
            files={"file": ("全文.md", GUIDE_MD.encode("utf-8"), "text/markdown")})
        assert response.status_code == 200, response.text
        plan = response.json()
        assert plan["params"]["strategy"] == "s0_fixed"
        assert len(plan["chunks"]) == 1 and plan["truncated"] is True
        assert all(chunk["strategy"] == "s0_fixed" for chunk in plan["chunks"])


def test_preview_rejects_bad_input():
    with TestClient(app) as client:
        headers = _headers(client)

        response = client.post(
            "/api/admin/chunk/preview", headers=headers,
            data={"strategy": "s9"},
            files={"file": ("a.md", "内容。".encode("utf-8"), "text/markdown")})
        assert response.status_code == 400 and "策略" in response.json()["detail"]

        response = client.post(
            "/api/admin/chunk/preview", headers=headers,
            data={"strategy": "auto"},
            files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")})
        assert response.status_code == 400 and ".pdf" in response.json()["detail"]

        response = client.post(
            "/api/admin/chunk/preview", headers=headers,
            data={"strategy": "auto"},
            files={"file": ("空.md", b"", "text/markdown")})
        assert response.status_code == 400 and "空" in response.json()["detail"]

        response = client.post(
            "/api/admin/chunk/preview", headers=headers,
            data={"strategy": "auto", "max_chars": "abc"},
            files={"file": ("a.md", "内容。".encode("utf-8"), "text/markdown")})
        assert response.status_code == 400 and "max_chars" in response.json()["detail"]


# ---------------- 上传 → 审核 ----------------

def test_upload_uses_chunking_pipeline_and_records_provenance():
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "上传切块景区")

        doc = _upload(client, headers, area_id, GUIDE_MD, name="指南.md")
        assert doc["status"] == "pending"
        assert doc["chunk_count"] >= 3
        assert doc["strategy"] in ("s1_structure", "s2_table")
        assert doc["chunking_version"]
        assert doc["preview"]["passed"] is True
        assert "版本" in doc["note"] and "等待审核" in doc["note"]

        chunks = _chunks(client, headers, doc["id"])
        assert chunks and all(chunk["status"] == "pending" for chunk in chunks)
        assert all(chunk["strategy"] and chunk["chunking_version"] for chunk in chunks)
        assert all(chunk["active"] is True for chunk in chunks)

        # 首次上传即生效版本，但块待审：游客端检索不到
        assert _hit_ids(client, area_id, "门票多少钱") == []
        _approve(client, headers, chunks)
        assert _hit_ids(client, area_id, "门票多少钱") == sorted(c["id"] for c in chunks)


def test_patch_title_or_content_reembeds_with_title_and_content():
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "编辑重算景区")
        doc = _upload(client, headers, area_id, GUIDE_MD)
        chunk = _chunks(client, headers, doc["id"])[0]

        response = client.patch(
            f"/api/admin/chunks/{chunk['id']}", headers=headers,
            json={"content": "成人票 260 元，儿童半价。"})
        assert response.status_code == 200
        assert "vector" not in response.json()

        with session() as conn:
            row = dict(conn.execute(
                "SELECT title, content, embed_text FROM knowledge_chunk WHERE id=?",
                (chunk["id"],)).fetchone())
        assert row["embed_text"] == f"{row['title']}\n{row['content']}"

        # 只改标题同样要重算
        client.patch(f"/api/admin/chunks/{chunk['id']}", headers=headers,
                     json={"title": "门票 · 新版"})
        with session() as conn:
            row = dict(conn.execute(
                "SELECT title, content, embed_text FROM knowledge_chunk WHERE id=?",
                (chunk["id"],)).fetchone())
        assert row["embed_text"] == "门票 · 新版\n成人票 260 元，儿童半价。"


# ---------------- 重切 → 版本切换 / 回滚 ----------------

def test_rechunk_creates_inactive_version_then_activate_and_rollback():
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "版本切换景区")
        doc = _upload(client, headers, area_id, GUIDE_MD)
        v1 = doc["chunking_version"]
        old_ids = sorted(c["id"] for c in _chunks(client, headers, doc["id"]))
        _approve(client, headers, _chunks(client, headers, doc["id"]))
        assert _hit_ids(client, area_id, "门票多少钱") == old_ids

        # 重切：新版本待审、不生效，线上仍是旧版本
        response = client.post(
            f"/api/admin/docs/{doc['id']}/rechunk", headers=headers,
            json={"strategy": "auto", "max_chars": 60})
        assert response.status_code == 200, response.text
        result = response.json()
        v2 = result["version"]
        assert v2 != v1 and result["active"] is False and result["chunks"] >= 1
        assert result["report"]["passed"] is True

        versions = client.get(
            f"/api/admin/docs/{doc['id']}/versions", headers=headers).json()
        assert versions["active"] == v1
        by_version = {item["version"]: item for item in versions["versions"]}
        assert by_version[v1]["active"] is True and by_version[v1]["approved"] == len(old_ids)
        assert by_version[v2]["active"] is False and by_version[v2]["pending"] >= 1
        assert v1 in by_version and "s1_structure" in " ".join(by_version[v1]["strategies"]) + "s2_table"

        assert _hit_ids(client, area_id, "门票多少钱") == old_ids

        # 新版本审核通过后激活：线上换成新版本
        new_chunks = _chunks(client, headers, doc["id"], version=v2)
        assert all(chunk["active"] is False for chunk in new_chunks)
        _approve(client, headers, new_chunks)
        response = client.post(
            f"/api/admin/docs/{doc['id']}/versions/{v2}/activate", headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["version"] == v2
        new_ids = sorted(c["id"] for c in new_chunks)
        assert _hit_ids(client, area_id, "门票多少钱") == new_ids

        # 回滚：旧版本块的状态原样保留，立刻恢复可检索
        response = client.post(
            f"/api/admin/docs/{doc['id']}/versions/{v1}/activate", headers=headers)
        assert response.status_code == 200
        assert _hit_ids(client, area_id, "门票多少钱") == old_ids


def test_rechunk_and_activate_conflicts():
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "冲突景区")
        doc = _upload(client, headers, area_id, GUIDE_MD)

        first = client.post(f"/api/admin/docs/{doc['id']}/rechunk", headers=headers,
                            json={"max_chars": 80})
        assert first.status_code == 200
        # 同一组参数再切一次：版本标签相同，拒绝
        again = client.post(f"/api/admin/docs/{doc['id']}/rechunk", headers=headers,
                            json={"max_chars": 80})
        assert again.status_code == 409 and "已有版本" in again.json()["detail"]

        response = client.post(
            f"/api/admin/docs/{doc['id']}/versions/v9/500/pair/activate", headers=headers)
        assert response.status_code == 409

        assert client.post("/api/admin/docs/999999/rechunk", headers=headers,
                           json={}).status_code == 404
        assert client.post("/api/admin/docs/999999/versions/v1/activate",
                           headers=headers).status_code == 404
        assert client.get("/api/admin/docs/999999/versions",
                          headers=headers).status_code == 404


def test_detail_documents_are_not_chunked():
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "明细表景区")
        with session() as conn:
            cur = conn.execute(
                """INSERT INTO knowledge_doc (area_id, name, doc_type, source_file, status)
                   VALUES (?, '行为数据.xlsx', 'detail', '行为数据.xlsx', 'approved')""",
                (area_id,))
            doc_id = int(cur.lastrowid)

        response = client.post(
            "/api/admin/chunk/preview", headers=headers,
            data={"doc_type": "detail"},
            files={"file": ("行为数据.xlsx", b"PK\x03\x04", "application/octet-stream")})
        assert response.status_code == 400 and "明细表" in response.json()["detail"]

        response = client.post(f"/api/admin/docs/{doc_id}/rechunk", headers=headers, json={})
        assert response.status_code == 400 and "明细表" in response.json()["detail"]


# ---------------- 元数据 ----------------

def test_meta_exposes_strategies_and_defaults():
    with TestClient(app) as client:
        headers = _headers(client)
        meta = client.get("/api/admin/meta", headers=headers).json()
        keys = [item["key"] for item in meta["strategies"]]
        assert keys == ["s0_fixed", "s1_structure", "s2_table"]
        assert all(item["name"] for item in meta["strategies"])
        assert meta["chunk_defaults"]["strategy"] == "auto"
        assert meta["chunk_defaults"]["max_chars"] >= 20
        assert "embedding" in meta and "doc_types" in meta


# ---------------- 跨景区隔离 ----------------

def _docx_table(path: Path, headers: list[str], rows: list[list[str]]) -> bytes:
    import docx

    document = docx.Document()
    table = document.add_table(rows=1 + len(rows), cols=len(headers))
    for column, header in enumerate(headers):
        table.rows[0].cells[column].text = header
    for index, row in enumerate(rows, start=1):
        for column, value in enumerate(row):
            table.rows[index].cells[column].text = value
    document.save(path)
    return path.read_bytes()


def test_upload_drops_chunks_of_other_areas(tmp_path):
    """一份文件里有多张表、分属不同景区：只保存属于本景区的块，其余忽略并记录。"""
    with TestClient(app) as client:
        headers = _headers(client)
        area_a = _area(client, headers, "跨区测试甲景区")
        area_b = _area(client, headers, "跨区测试乙景区")
        with session() as conn:
            conn.execute(
                "INSERT INTO attraction (id, area_id, name) VALUES ('XA-001', ?, '甲景区景点')",
                (area_a,))
            conn.execute(
                "INSERT INTO attraction (id, area_id, name) VALUES ('XB-001', ?, '乙景区景点')",
                (area_b,))

        data = _docx_table(
            tmp_path / "两个景区.docx",
            ["景点ID", "景点名称", "具体位置", "核心功能", "备注"],
            [["XA-001", "甲景区景点", "甲景区南门东侧", "观光祈福", "免费开放"],
             ["XB-001", "乙景区景点", "乙景区北门外", "禅意体验", "需预约"]])

        response = client.post(
            "/api/admin/docs", headers=headers,
            data={"area_id": area_a, "name": "两个景区.docx", "doc_type": "structured"},
            files={"file": ("两个景区.docx", data,
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
        assert response.status_code == 201, response.text
        doc = response.json()
        assert doc["skipped_chunks"] >= 1
        assert "其他景区" in doc["note"]

        stored = _chunks(client, headers, doc["id"], version="all")
        assert stored and {chunk["attraction_id"] for chunk in stored} == {"XA-001"}
        assert not any("乙景区" in chunk["content"] for chunk in stored)


# ---------------- 审查发现的问题：回归 ----------------

def _multi_area_setup(client, headers, tmp_path):
    tag = tmp_path.name[-6:]            # 每个测试的临时目录不同，景区名 / 景点 ID 才不会撞
    area_a = _area(client, headers, f"多景区甲{tag}")
    area_b = _area(client, headers, f"多景区乙{tag}")
    id_a, id_b = f"XA{tag}", f"XB{tag}"
    with session() as conn:
        conn.execute("INSERT INTO attraction (id, area_id, name) VALUES (?, ?, '甲景点')",
                     (id_a, area_a))
        conn.execute("INSERT INTO attraction (id, area_id, name) VALUES (?, ?, '乙景点')",
                     (id_b, area_b))
    data = _docx_table(
        tmp_path / "多景区.docx",
        ["景点ID", "景点名称", "具体位置", "核心功能", "备注"],
        [[id_a, "甲景点", "甲景区南门", "观光", "免费"],
         [id_b, "乙景点", "乙景区北门", "禅意", "预约"]])
    return area_a, id_a, data


def _upload_bytes(client, headers, area_id, data, name="多景区.docx", doc_type="structured", **form):
    return client.post(
        "/api/admin/docs", headers=headers,
        data={"area_id": area_id, "name": name, "doc_type": doc_type, **form},
        files={"file": (name, data,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})


def test_s1_on_multi_area_file_keeps_only_own_area(tmp_path):
    """显式选 s1 时行块也带景点 ID：乙景区的行不会挂到甲景区文档下。"""
    with TestClient(app) as client:
        headers = _headers(client)
        area_a, id_a, data = _multi_area_setup(client, headers, tmp_path)
        response = _upload_bytes(client, headers, area_a, data, strategy="s1")
        assert response.status_code == 201, response.text
        doc = response.json()
        assert doc["skipped_chunks"] >= 1

        stored = _chunks(client, headers, doc["id"], version="all")
        assert stored and {chunk["attraction_id"] for chunk in stored} == {id_a}
        assert not any("乙景区" in chunk["content"] for chunk in stored)


def test_s0_on_multi_area_file_is_rejected(tmp_path):
    """S0 的块没有任何景点 ID，无法判断归属：多景区文件必须明确拒绝，而不是张冠李戴。"""
    with TestClient(app) as client:
        headers = _headers(client)
        area_a, id_a, data = _multi_area_setup(client, headers, tmp_path)
        response = _upload_bytes(client, headers, area_a, data, strategy="s0")
        assert response.status_code == 400
        assert "无法归属" in response.json()["detail"]
        assert client.get("/api/admin/docs", headers=headers,
                          params={"area_id": area_a}).json() == []


def test_detail_type_requires_xlsx():
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "类型配对景区")
        response = client.post(
            "/api/admin/docs", headers=headers,
            data={"area_id": area_id, "name": "说明.md", "doc_type": "detail"},
            files={"file": ("说明.md", "内容。".encode("utf-8"), "text/markdown")})
        assert response.status_code == 400 and ".xlsx" in response.json()["detail"]


def test_blank_document_is_rejected():
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "空文档景区")
        response = _upload_bytes(client, headers, area_id, " \n\n ".encode("utf-8"),
                                 name="空白.md", doc_type="long_doc")
        assert response.status_code == 400
        assert "没有切出任何知识块" in response.json()["detail"]


def test_delete_doc_removes_source_file():
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "删除文件景区")
        doc = _upload(client, headers, area_id, "灵山简介。\n\n门票 210 元。", name="待删.md")
        stored = Path(get_config().app.upload_dir) / f"{doc['id']}_待删.md"
        assert stored.exists()

        assert client.delete(f"/api/admin/docs/{doc['id']}", headers=headers).status_code == 200
        assert not stored.exists()


def test_auto_fallback_on_multi_area_file_does_not_leak(tmp_path):
    """auto 因表外标题回退到 s1 时，乙景区的行仍不能挂到甲景区文档下。"""
    with TestClient(app) as client:
        headers = _headers(client)
        area_a, id_a, data = _multi_area_setup(client, headers, tmp_path)
        # 表外再加一个真实标题：结构化切块只统计表内正文，覆盖率会掉，触发回退
        from io import BytesIO

        import docx

        document = docx.Document(BytesIO(data))
        document.add_heading("附：数据来源说明", level=1)
        buffer = BytesIO()
        document.save(buffer)

        response = _upload_bytes(client, headers, area_a, buffer.getvalue())
        assert response.status_code == 201, response.text
        doc = response.json()
        assert doc["preview"]["fallback"], "这份文件应当触发回退"
        assert doc["skipped_chunks"] >= 1

        stored = _chunks(client, headers, doc["id"], version="all")
        assert stored and {chunk["attraction_id"] for chunk in stored} == {id_a}
        assert not any("乙景区" in chunk["content"] for chunk in stored)


def test_rechunk_falls_back_to_seed_package_dir(tmp_path, monkeypatch):
    """seed 导入的文档源文件只在资料包目录里，管理端重切也要能找到。"""
    with TestClient(app) as client:
        headers = _headers(client)
        area_id = _area(client, headers, "资料包重切景区")
        source = tmp_path / "演示指南.docx"
        _docx_table(source, ["项目", "详细信息"], [["开放时间", "8:30-17:30"]])
        monkeypatch.setattr(get_config().seed, "package_dir", str(tmp_path))

        with session() as conn:
            doc_id = conn.execute(
                "INSERT INTO knowledge_doc (area_id, name, doc_type, source_file, status) "
                "VALUES (?, '演示指南.docx', 'long_doc', '演示指南.docx', 'approved')",
                (area_id,)).lastrowid

        response = client.post(f"/api/admin/docs/{doc_id}/rechunk", headers=headers, json={})
        assert response.status_code == 200, response.text
        assert response.json()["chunks"] >= 1
