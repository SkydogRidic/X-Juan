# -*- coding: utf-8 -*-
"""景点拆分（attraction_extract）的测试：解析、落库规则、上传自动触发与手动接口。

模型一律用假的（monkeypatch generate），不访问网络；未配置模型时的路径靠
conftest 摘掉密钥保证，也是离线的。
"""
from fastapi.testclient import TestClient

from app.main import app
from app.services import attraction_extract


def _admin_headers(client: TestClient) -> dict:
    response = client.post(
        "/api/admin/login", json={"username": "admin", "password": "admin"})
    return {"Authorization": "Bearer " + response.json()["token"]}


def _upload_area(client: TestClient, name: str, content: str) -> str:
    headers = _admin_headers(client)
    area = client.post(
        "/api/admin/areas", headers=headers,
        json={"name": name, "tag": "pytest"}).json()
    response = client.post(
        "/api/admin/docs", headers=headers,
        data={"area_id": area["id"], "name": f"{name}.txt", "doc_type": "long_doc"},
        files={"file": (f"{name}.txt", content.encode("utf-8"), "text/plain")})
    assert response.status_code == 201
    return area["id"]


def _approve_all_chunks(client: TestClient, area_id: str) -> None:
    headers = _admin_headers(client)
    for doc in client.get(
            "/api/admin/docs", headers=headers, params={"area_id": area_id}).json():
        for chunk in client.get(
                f"/api/admin/docs/{doc['id']}/chunks", headers=headers).json():
            response = client.patch(
                f"/api/admin/chunks/{chunk['id']}", headers=headers,
                json={"status": "approved"})
            assert response.status_code == 200


def _area_attractions(client: TestClient, area_id: str) -> int:
    """临时库整个测试会话共用，景区列表是累积的；按 id 找本测试的景区。"""
    headers = _admin_headers(client)
    found = [area for area in client.get(
        "/api/admin/areas", headers=headers).json() if area["id"] == area_id]
    assert found, f"景区 {area_id} 不在列表里"
    return found[0]["attractions"]


# ---------------- JSON 解析与字段规范化 ----------------

def test_json_array_tolerates_fences_and_prose():
    fenced = "```json\n[{\"name\": \"大佛\"}]\n```"
    assert attraction_extract._json_array(fenced) == [{"name": "大佛"}]
    chatty = "好的，以下是整理结果：\n[{\"name\": \"长廊\"}] 希望对你有帮助"
    assert attraction_extract._json_array(chatty) == [{"name": "长廊"}]
    assert attraction_extract._json_array("") == []
    assert attraction_extract._json_array("资料里没有景点") == []
    assert attraction_extract._json_array("不是数组 [{\"name\":\"a\"}] 而是句子") \
        == [{"name": "a"}]      # 取第一个 [ 到最后一个 ]


def test_normalize_drops_empty_or_nameless_items():
    assert attraction_extract._normalize("not a dict") is None
    assert attraction_extract._normalize({}) is None                      # 没有 name
    assert attraction_extract._normalize({"name": "只有名字"}) is None     # 其余字段全空
    record = attraction_extract._normalize({
        "name": "  佛香阁\n ", "location": "万寿山  ", "detail": "很" * 2000})
    assert record["name"] == "佛香阁"
    assert record["location"] == "万寿山"
    assert len(record["detail"]) == attraction_extract.FIELD_LIMITS["detail"]


# ---------------- 落库规则 ----------------

_FAKE_RECORDS = [
    {"name": "佛香阁", "location": "万寿山", "core_function": "参拜", "culture": "皇家园林",
     "detail": "八面三层四重檐", "highlights": "登高远眺", "performance_info": "", "remark": ""},
    {"name": "昆明湖", "location": "景区南部", "core_function": "", "culture": "",
     "detail": "水域", "highlights": "泛舟", "performance_info": "每天 10:00 与 14:00 各有一场演出",
     "remark": ""},
]


def _fake_generate(records):
    """造一个 generate 替身：忽略入参，返回指定景点与 meta。"""
    def fake(area_name, chunks):
        return ([dict(r) for r in records],
                {"ok": True, "model": "fake", "used_chunks": len(chunks),
                 "truncated": False})
    return fake


def test_save_inserts_fills_empty_and_never_overwrites(monkeypatch):
    from app.db import session

    with TestClient(app) as client:
        area_id = _upload_area(client, "落库测试景区", "开放时间 8:30 到 17:30。\n\n门票 80 元。")
        _approve_all_chunks(client, area_id)

    monkeypatch.setattr(attraction_extract, "generate", _fake_generate(_FAKE_RECORDS))
    result = attraction_extract.run(area_id)
    assert result["ok"] is True
    assert result["created"] == 2 and result["updated"] == 0

    with session() as conn:
        spots = {row["name"]: dict(row) for row in conn.execute(
            "SELECT * FROM attraction WHERE area_id=?", (area_id,))}
        assert set(spots) == {"佛香阁", "昆明湖"}
        assert spots["佛香阁"]["id"].startswith("att-")
        # 演出正则与 seed 共用：昆明湖的 performance_info 抽出两场
        shows = conn.execute(
            "SELECT show_time FROM performance p JOIN attraction a ON a.id=p.attraction_id "
            "WHERE a.area_id=? ORDER BY show_time", (area_id,)).fetchall()
        assert [row["show_time"] for row in shows] == ["10:00", "14:00"]

    # 再跑同一份输出：同名不重建；模型这次也没有给昆明湖 core_function，仍不触发更新
    again = attraction_extract.run(area_id)
    assert again["created"] == 0 and again["updated"] == 0
    with session() as conn:
        kunming = dict(conn.execute(
            "SELECT * FROM attraction WHERE area_id=? AND name='昆明湖'",
            (area_id,)).fetchone())
    assert kunming["core_function"] == ""

    # 换一份模型输出：带新景点 + 只补旧景点的空字段
    monkeypatch.setattr(attraction_extract, "generate", _fake_generate([
        {"name": "昆明湖", "location": "", "core_function": "游览与泛舟", "culture": "",
         "detail": "", "highlights": "", "performance_info": "", "remark": ""},
        {"name": "十七孔桥", "location": "东堤", "core_function": "", "culture": "",
         "detail": "联拱石桥", "highlights": "", "performance_info": "", "remark": ""},
    ]))
    third = attraction_extract.run(area_id)
    assert third["created"] == 1 and third["updated"] == 1
    with session() as conn:
        kunming = dict(conn.execute(
            "SELECT * FROM attraction WHERE area_id=? AND name='昆明湖'",
            (area_id,)).fetchone())
        bridge = dict(conn.execute(
            "SELECT * FROM attraction WHERE area_id=? AND name='十七孔桥'",
            (area_id,)).fetchone())
    assert kunming["core_function"] == "游览与泛舟"      # 空字段被补上
    assert kunming["detail"] == "水域"                   # 已有内容不被覆盖
    assert bridge["detail"] == "联拱石桥"


def test_run_reports_without_area_or_chunks():
    assert attraction_extract.run("no-such-area")["reason"] == "景区不存在"
    with TestClient(app) as client:
        headers = _admin_headers(client)
        area = client.post(
            "/api/admin/areas", headers=headers,
            json={"name": "空景区", "tag": ""}).json()
        result = attraction_extract.run(area["id"])
        assert result["ok"] is False
        assert result["reason"] == "还没有审核通过的知识块"


def test_run_without_llm_configured_stays_offline():
    """conftest 摘掉了密钥：资料审核通过后 run() 应直接返回“未配置”，不发任何网络请求。"""
    with TestClient(app) as client:
        area_id = _upload_area(client, "未配置景区", "开放时间 8:30 到 17:30。\n\n门票 80 元。")
        _approve_all_chunks(client, area_id)
        result = attraction_extract.run(area_id)
        assert result["ok"] is False
        assert result["reason"] == "未配置大模型"


# ---------------- 接口行为：审核通过自动拆分 + 手动重跑 + 景区列表带景点数 ----------------

def _fake_generate_recording(records, recorded):
    def fake(area_name, chunks):
        recorded["area_name"] = area_name
        recorded["chunks"] = len(chunks)
        return ([dict(r) for r in records],
                {"ok": True, "model": "fake", "used_chunks": len(chunks),
                 "truncated": False})
    return fake


def test_approval_triggers_extraction_and_manual_endpoint(monkeypatch):
    recorded = {}
    monkeypatch.setattr(
        attraction_extract, "generate",
        _fake_generate_recording(_FAKE_RECORDS[:1], recorded))
    with TestClient(app) as client:
        headers = _admin_headers(client)
        area_id = _upload_area(client, "拆分接口景区", "开放时间 8:30 到 17:30。\n\n门票 80 元。")
        assert _area_attractions(client, area_id) == 0

        # 批量审核通过：景区还没有景点，自动拆分随之触发，模型拿到的是已审核的块
        chunks = []
        for doc in client.get(
                "/api/admin/docs", headers=headers, params={"area_id": area_id}).json():
            chunks += [item["id"] for item in client.get(
                f"/api/admin/docs/{doc['id']}/chunks", headers=headers).json()]
        batch = client.post(
            "/api/admin/chunks/batch", headers=headers,
            json={"ids": chunks, "status": "approved"})
        assert batch.status_code == 200
        summary = batch.json()["attractions"]
        assert len(summary) == 1 and summary[0]["ok"] is True
        assert summary[0]["created"] == 1
        assert recorded["area_name"] == "拆分接口景区"
        assert recorded["chunks"] >= 2
        assert _area_attractions(client, area_id) == 1

        # 手动重跑返回汇总；未知景区 404
        manual = client.post(
            f"/api/admin/areas/{area_id}/extract-attractions", headers=headers)
        assert manual.status_code == 200 and manual.json()["ok"] is True
        assert client.post(
            "/api/admin/areas/unknown/extract-attractions",
            headers=headers).status_code == 404

        # 游客端能看到拆出来的景点
        spots = client.get(f"/api/public/areas/{area_id}/attractions").json()
        assert [spot["name"] for spot in spots] == ["佛香阁"]

        # 景区已经有景点：再次审核不再自动调模型（recorded 不再更新）
        response = client.post(
            "/api/admin/docs", headers=headers,
            data={"area_id": area_id, "name": "第二份.txt", "doc_type": "long_doc"},
            files={"file": ("第二份.txt", "纪念品商店 9:00 开门。".encode("utf-8"),
                            "text/plain")})
        assert response.status_code == 201
        chunks2 = [item["id"] for item in client.get(
            f"/api/admin/docs/{response.json()['id']}/chunks", headers=headers).json()]
        recorded.clear()
        assert client.post(
            "/api/admin/chunks/batch", headers=headers,
            json={"ids": chunks2, "status": "approved"}).status_code == 200
        assert "attractions" not in client.post(
            "/api/admin/chunks/batch", headers=headers,
            json={"ids": chunks2, "status": "pending"}).json()
        assert "area_name" not in recorded


def test_upload_does_not_extract_when_llm_unconfigured():
    """conftest 摘掉了密钥：上传本身不调模型；审核通过时批量接口带回“未配置大模型”。

    未配置的判断在 generate() 里，返回空列表与原因，全程不联网。
    """
    with TestClient(app) as client:
        headers = _admin_headers(client)
        area = client.post(
            "/api/admin/areas", headers=headers,
            json={"name": "上传降级景区", "tag": ""}).json()
        response = client.post(
            "/api/admin/docs", headers=headers,
            data={"area_id": area["id"], "name": "指南.txt", "doc_type": "long_doc"},
            files={"file": ("指南.txt", "开放时间 8:30 到 17:30。\n\n门票 80 元。".encode("utf-8"),
                            "text/plain")})
        assert response.status_code == 201
        assert "attractions" not in response.json()

        chunks = [item["id"] for item in client.get(
            f"/api/admin/docs/{response.json()['id']}/chunks", headers=headers).json()]
        batch = client.post(
            "/api/admin/chunks/batch", headers=headers,
            json={"ids": chunks, "status": "approved"})
        assert batch.status_code == 200
        attractions = batch.json()["attractions"]
        assert attractions[0]["ok"] is False
        assert attractions[0]["reason"] == "未配置大模型"
