# -*- coding: utf-8 -*-
"""SRS 新增能力的端到端测试：路线 / 讲解 / 情绪 / 主动导览 / 报告 / 账号权限 / 克隆。"""
from __future__ import annotations

import uuid
from datetime import date

from fastapi.testclient import TestClient

from app.db import session
from app.main import app

AREA_ATTRS = [
    ("测试大佛", 0, "千年佛教历史与石刻文化，适合摄影打卡。", "10:00 有讲解演出。"),
    ("测试梵宫", 1, "非遗木雕与琉璃艺术，文化底蕴深厚。", "全天开放。"),
    ("测试花海", 2, "自然花海与绿植步道，适合亲子休闲。", "全天开放。"),
    ("测试茶室", 3, "安静休息区，可品禅茶。", "全天开放。"),
]


def _attr_ids(area_id: str) -> list[str]:
    return [f"{area_id}-{index + 1}" for index in range(len(AREA_ATTRS))]


def _login(client: TestClient, username: str = "admin", password: str = "admin") -> str:
    response = client.post("/api/admin/login",
                           json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _headers(client: TestClient) -> dict:
    return {"Authorization": "Bearer " + _login(client)}


def _seed_area(area_id: str = "pytest_route") -> str:
    with session() as conn:
        conn.execute("DELETE FROM scenic_area WHERE id=?", (area_id,))
        conn.execute(
            "INSERT INTO scenic_area (id, name, tag, intro) VALUES (?, ?, ?, ?)",
            (area_id, f"测试景区-{area_id}", "pytest", "用于自动化测试"))
        for index, (name, order, culture, performance) in enumerate(AREA_ATTRS):
            conn.execute(
                """INSERT INTO attraction
                   (id, area_id, name, sort_order, location, core_function, culture,
                    detail, highlights, performance_info)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (f"{area_id}-{index + 1}", area_id, name, order, f"位置 {order}",
                 "核心功能", culture, "详细介绍" * 20, "拍照打卡。", performance))
        conn.execute(
            """INSERT INTO performance (attraction_id, show_time, duration_min, note)
               VALUES (?, '10:00', 15, '测试场次')""", (f"{area_id}-1",))
    return area_id


# ---------------- FR-03 / FR-04 ----------------

def test_route_recommend_select_and_narration_progress():
    area_id = _seed_area()
    with TestClient(app) as client:
        response = client.post("/api/public/routes/recommend", json={
            "area_id": area_id, "session_id": "route-session",
            "interests": ["历史", "拍照"], "duration_min": 180})
        assert response.status_code == 201, response.text
        data = response.json()
        assert 1 <= len(data["routes"]) <= 3
        route = data["routes"][0]
        assert len(route["stops"]) >= 3
        assert route["total_minutes"] > 0
        assert all(stop["attraction_id"] in _attr_ids(area_id) for stop in route["stops"])
        route_id = route["id"]

        selected = client.post(f"/api/public/routes/{route_id}/select").json()
        assert selected["status"] == "selected"
        assert selected["narration_state"] == "active"

        narration = client.get(f"/api/public/routes/{route_id}/narration").json()
        assert narration["name"] and narration["text"]
        assert narration["index"] == 0 and narration["total"] == len(route["stops"])

        paused = client.post(f"/api/public/routes/{route_id}/progress",
                             json={"action": "pause"}).json()
        assert paused["state"] == "paused" and paused["play"] is False
        resumed = client.post(f"/api/public/routes/{route_id}/progress",
                              json={"action": "resume"}).json()
        assert resumed["state"] == "active"
        nxt = client.post(f"/api/public/routes/{route_id}/progress",
                          json={"action": "next"}).json()
        assert nxt["current_index"] == 1
        back = client.post(f"/api/public/routes/{route_id}/progress",
                           json={"action": "prev"}).json()
        assert back["current_index"] == 0
        skipped = client.post(f"/api/public/routes/{route_id}/progress",
                              json={"action": "skip"}).json()
        assert skipped["skipped"] is True and skipped["current_index"] == 1
        state = client.get(f"/api/public/routes/{route_id}/state").json()
        assert state["route"]["current_index"] >= 1
        finished = client.post(f"/api/public/routes/{route_id}/progress",
                               json={"action": "finish"}).json()
        assert finished["state"] == "finished"

        bad = client.post(f"/api/public/routes/{route_id}/progress",
                          json={"action": "jump"}).json()
        assert bad["detail"]

        # 弱定位：扫码 / 路线 / 盲导
        scanned = client.post("/api/public/locate", json={
            "area_id": area_id, "code": f"XJ:{area_id}-2"}).json()
        assert scanned["mode"] == "qr" and scanned["confidence"] == 1.0
        by_route = client.post("/api/public/locate", json={
            "area_id": area_id, "mode": "route", "route_id": route_id}).json()
        assert by_route["mode"] == "route" and by_route["attraction"]["id"]
        blind = client.post("/api/public/locate", json={"area_id": area_id}).json()
        assert blind["mode"] == "blind" and blind["fallback"] is True


def test_route_requires_attraction_data():
    with TestClient(app) as client:
        with session() as conn:
            conn.execute("INSERT OR IGNORE INTO scenic_area (id, name) VALUES ('empty_area', '空景区')")
        response = client.post("/api/public/routes/recommend",
                               json={"area_id": "empty_area"})
        assert response.status_code == 404


# ---------------- FR-08：数字人配置 ----------------

def test_avatar_config_crud_and_public_active():
    area_id = _seed_area("pytest_avatar")
    with TestClient(app) as client:
        default = client.get(f"/api/public/areas/{area_id}/avatar").json()
        assert default["name"] == "小娟" and default["voice_id"]

        headers = _headers(client)
        created = client.post("/api/admin/avatars", headers=headers, json={
            "area_id": area_id, "name": "测试音色", "voice_id": "voice_test",
            "speed": 1.2, "welcome_text": "欢迎来到测试景区"}).json()
        assert created["status"] == "draft"

        activated = client.post(f"/api/admin/avatars/{created['id']}/activate",
                                headers=headers).json()
        assert activated["status"] == "active"
        public = client.get(f"/api/public/areas/{area_id}/avatar").json()
        assert public["name"] == "测试音色" and public["voice_id"] == "voice_test"

        preview = client.post("/api/public/voice/preview", json={
            "area_id": area_id, "text": "试听一句"}).json()
        assert preview["voice_id"] == "voice_test" and preview["speed"] == 1.2


# ---------------- FR-05：情绪与快捷反馈 ----------------

def test_emotion_analyze_and_reaction():
    area_id = _seed_area("pytest_emotion")
    with TestClient(app) as client:
        grateful = client.post("/api/public/emotion/analyze", json={
            "text": "谢谢，讲解得真好", "area_id": area_id}).json()
        assert grateful["emotion"] == "grateful"
        assert grateful["confidence"] >= 0.5 and grateful["expression"]

        unhappy = client.post("/api/public/emotion/analyze", json={
            "text": "排队太久了，好累"}).json()
        assert unhappy["emotion"] in {"unhappy", "tired"}
        assert unhappy["should_comfort"] is True

        neutral = client.post("/api/public/emotion/analyze",
                              json={"text": "灵山大佛在哪里"}).json()
        assert neutral["emotion"] == "confused"

        with session() as conn:
            cur = conn.execute(
                "INSERT INTO qa_log (area_id, question, answer) VALUES (?, '测试', '回答')",
                (area_id,))
            qa_id = int(cur.lastrowid)

        reaction = client.post("/api/public/reactions", json={
            "reaction": "like", "qa_id": qa_id, "area_id": area_id})
        assert reaction.status_code == 201
        with session() as conn:
            satisfied = conn.execute(
                "SELECT satisfied FROM qa_log WHERE id=?", (qa_id,)).fetchone()[0]
        assert satisfied == 1

        bad = client.post("/api/public/reactions", json={"reaction": "thumbs"})
        assert bad.status_code == 400


# ---------------- FR-12：主动导览 ----------------

def test_proactive_trigger_rate_limit_and_preference():
    area_id = _seed_area("pytest_proactive")
    payload = {"area_id": area_id, "session_id": "proactive-s1",
               "attraction_id": f"{area_id}-3"}
    with TestClient(app) as client:
        first = client.post("/api/public/proactive/trigger", json=payload).json()
        assert first["triggered"] is True and first["content"]
        second = client.post("/api/public/proactive/trigger", json=payload).json()
        assert second["triggered"] is True
        third = client.post("/api/public/proactive/trigger", json=payload).json()
        assert third["triggered"] is False and third["reason"] == "rate_limited"

        responded = client.post(
            f"/api/public/proactive/{first['id']}/respond",
            json={"action": "dismissed"}).json()
        assert responded["status"] == "dismissed"

        pref = client.put("/api/public/proactive/pref",
                          params={"area_id": area_id, "session_id": "off-s1"},
                          json={"enabled": False}).json()
        assert pref["proactive_enabled"] is False
        blocked = client.post("/api/public/proactive/trigger", json={
            "area_id": area_id, "session_id": "off-s1",
            "attraction_id": f"{area_id}-3"}).json()
        assert blocked["triggered"] is False and blocked["reason"] == "guest_disabled"


# ---------------- FR-09 / FR-10：报告与大屏 ----------------

def _seed_qa(area_id: str, count: int = 12) -> None:
    with session() as conn:
        questions = ["门票多少钱", "开放时间是几点", "怎么走路线", "灵山大佛多高"]
        for index in range(count):
            conn.execute(
                """INSERT INTO qa_log (area_id, session_id, question, answer, model,
                                       latency_ms, satisfied)
                   VALUES (?, ?, ?, '回答', 'test', 1200, ?)""",
                (area_id, f"s{index % 3}", questions[index % len(questions)],
                 1 if index % 4 else 0))


def test_report_generate_list_export_and_dashboard():
    area_id = _seed_area("pytest_report")
    _seed_qa(area_id, 12)
    today = date.today().isoformat()
    with TestClient(app) as client:
        headers = _headers(client)
        created = client.post("/api/admin/reports", headers=headers, json={
            "area_id": area_id, "start_date": today, "end_date": today,
            "compare": True})
        assert created.status_code == 201, created.text
        report = created.json()
        assert report["metrics"]["questions"] == 12
        assert report["metrics"]["satisfaction_rate"] is not None
        assert report["categories"] and report["suggestions"]
        assert "compare" in report
        report_id = report["id"]

        listed = client.get("/api/admin/reports", headers=headers,
                            params={"area_id": area_id}).json()
        assert any(item["id"] == report_id for item in listed)
        detail = client.get(f"/api/admin/reports/{report_id}", headers=headers).json()
        assert detail["payload"]["metrics"]["questions"] == 12

        exported = client.get(f"/api/admin/reports/{report_id}/export",
                              headers=headers, params={"format": "csv"})
        assert exported.status_code == 200 and "游客感受度报告" in exported.text

        dashboard = client.get("/api/admin/dashboard", headers=headers,
                               params={"area_id": area_id, "range": "today"}).json()
        assert dashboard["metrics"]["questions"] == 12
        assert dashboard["trend"] and dashboard["areas"] and dashboard["pipeline"]

        samples = client.get("/api/admin/stats/questions", headers=headers,
                             params={"area_id": area_id}).json()
        assert samples and any(item["question"] == "门票多少钱" for item in samples)

        tested = client.post("/api/admin/search-test", headers=headers, json={
            "area_id": area_id, "q": "门票多少钱"}).json()
        assert "suggestions" in tested and tested["top_score"] == 0


def test_dashboard_rejects_bad_date():
    with TestClient(app) as client:
        headers = _headers(client)
        response = client.get("/api/admin/dashboard", headers=headers,
                              params={"start": "2026-13-01", "end": "2026-12-01"})
        assert response.status_code == 400


# ---------------- FR-11：账号 / 角色 / 锁定 / 审计 ----------------

def test_login_returns_roles_refresh_and_refresh_works():
    with TestClient(app) as client:
        response = client.post("/api/admin/login",
                               json={"username": "admin", "password": "admin"})
        data = response.json()
        assert data["role"] == "super_admin"
        assert data["access_token"] and data["refresh_token"]
        refreshed = client.post("/api/admin/refresh",
                                json={"refresh_token": data["refresh_token"]})
        assert refreshed.status_code == 200
        assert refreshed.json()["access_token"]
        me = client.get("/api/admin/me",
                        headers={"Authorization": "Bearer " + data["access_token"]}).json()
        assert me["role"] == "super_admin"


def test_lockout_after_five_failures_and_admin_reset():
    username = "lock_" + uuid.uuid4().hex[:6]
    with TestClient(app) as client:
        headers = _headers(client)
        created = client.post("/api/admin/users", headers=headers, json={
            "username": username, "password": "secret1", "role": "viewer"})
        assert created.status_code == 201, created.text
        user_id = created.json()["id"]

        for _ in range(5):
            response = client.post("/api/admin/login",
                                   json={"username": username, "password": "wrong"})
        assert response.status_code == 423
        locked = client.post("/api/admin/login",
                             json={"username": username, "password": "secret1"})
        assert locked.status_code == 423

        reset = client.patch(f"/api/admin/users/{user_id}", headers=headers,
                             json={"password": "secret2"})
        assert reset.status_code == 200
        ok = client.post("/api/admin/login",
                         json={"username": username, "password": "secret2"})
        assert ok.status_code == 200

        audit = client.get("/api/admin/audit", headers=headers,
                           params={"actor": username}).json()
        assert any(item["action"] == "login_failed" for item in audit)


def test_role_permissions_are_enforced_server_side():
    username = "viewer_" + uuid.uuid4().hex[:6]
    with TestClient(app) as client:
        headers = _headers(client)
        client.post("/api/admin/users", headers=headers, json={
            "username": username, "password": "secret1", "role": "viewer"})
        viewer = {"Authorization": "Bearer " + _login(client, username, "secret1")}

        assert client.get("/api/admin/dashboard", headers=viewer).status_code == 200
        assert client.post("/api/admin/avatars", headers=viewer, json={
            "area_id": "lingshan", "name": "越权"}).status_code == 403
        assert client.get("/api/admin/users", headers=viewer).status_code == 403
        assert client.get("/api/admin/audit", headers=viewer).status_code == 403


# ---------------- FR-13：场景切换 ----------------

def test_scene_list_and_switch_respects_enabled_flag():
    area_id = _seed_area("pytest_scene")
    with TestClient(app) as client:
        scenes = client.get("/api/public/scenes").json()
        assert any(item["id"] == area_id for item in scenes)

        switched = client.post("/api/public/scenes/switch", json={
            "to_area_id": area_id, "from_area_id": "lingshan",
            "session_id": "old-session"}).json()
        assert switched["area_id"] == area_id
        assert switched["session_id"] != "old-session"

        headers = _headers(client)
        assert client.patch(f"/api/admin/areas/{area_id}/settings", headers=headers,
                            json={"enabled": False}).status_code == 200
        blocked = client.post("/api/public/scenes/switch",
                              json={"to_area_id": area_id})
        assert blocked.status_code == 409


# ---------------- FR-14：克隆任务 ----------------

def test_clone_task_requires_authorization_and_can_be_cancelled():
    area_id = _seed_area("pytest_clone")
    sample = b"RIFF" + b"\0" * (12 * 1024)
    with TestClient(app) as client:
        headers = _headers(client)
        denied = client.post(
            "/api/admin/clone/tasks", headers=headers,
            data={"area_id": area_id, "task_type": "voice", "authorized": "false"},
            files={"sample": ("sample.wav", sample, "audio/wav")})
        assert denied.status_code == 400

        created = client.post(
            "/api/admin/clone/tasks", headers=headers,
            data={"area_id": area_id, "task_type": "voice", "authorized": "true"},
            files={"sample": ("sample.wav", sample, "audio/wav")})
        assert created.status_code == 201, created.text
        task = created.json()
        assert task["status"] in {"queued", "running"} and task["authorized"] is True

        cancelled = client.post(f"/api/admin/clone/tasks/{task['id']}/cancel",
                                headers=headers)
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "cancelled"
        assert client.get(f"/api/admin/clone/tasks/{task['id']}",
                          headers=headers).json()["status"] == "cancelled"


# ---------------- 3.1.4：版本前缀 / API Key ----------------

def test_api_v1_alias_and_api_key_quota_fields():
    area_id = _seed_area("pytest_apikey")
    with TestClient(app) as client:
        assert client.get("/api/v1/public/scenes").status_code == 200
        headers = _headers(client)
        key = client.post("/api/admin/api-keys", headers=headers, json={
            "client_name": "pytest-client", "daily_limit": 2}).json()
        assert key["key"].startswith("xj_")

        for _ in range(2):
            response = client.post("/api/public/search",
                                   json={"area_id": area_id, "q": "门票"},
                                   headers={"X-API-Key": key["key"]})
            assert response.status_code == 200
        limited = client.post("/api/public/search",
                              json={"area_id": area_id, "q": "门票"},
                              headers={"X-API-Key": key["key"]})
        assert limited.status_code == 429
