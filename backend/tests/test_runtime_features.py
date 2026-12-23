# -*- coding: utf-8 -*-
"""运行设置、豆包声线库、文本技能的回归测试（不访问外网）。"""
from __future__ import annotations

import json
import io
import uuid
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_config, runtime_settings_path
from app.db import session
from app.main import app
from app.services import asr, chat, llm, skills, voice


def _login(client: TestClient) -> dict:
    response = client.post("/api/admin/login", json={"username": "admin", "password": "admin"})
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


@pytest.fixture
def restore_runtime_settings():
    """每个用例结束恢复临时 runtime_settings.json，避免模型设置污染后续用例。"""
    path = runtime_settings_path()
    before = path.read_text(encoding="utf-8") if path.exists() else None
    yield
    if before is None:
        if path.exists():
            path.unlink()
    else:
        path.write_text(before, encoding="utf-8")
    get_config.cache_clear()


def _area() -> str:
    area_id = "pytest_ops_" + uuid.uuid4().hex[:6]
    with session() as conn:
        conn.execute(
            "INSERT INTO scenic_area (id, name, tag, intro) VALUES (?, ?, ?, ?)",
            (area_id, f"运营设置测试-{area_id[-6:]}", "pytest", "test"))
    return area_id


def _wav_bytes(seconds: int = 3, rate: int = 16000) -> bytes:
    data = io.BytesIO()
    with wave.open(data, "wb") as handle:
        handle.setnchannels(1); handle.setsampwidth(2); handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * rate * seconds)
    return data.getvalue()


def test_llm_settings_admin_roundtrip_masks_key(restore_runtime_settings, monkeypatch):
    with TestClient(app) as client:
        headers = _login(client)
        before = client.get("/api/admin/settings/llm", headers=headers)
        assert before.status_code == 200
        assert before.json()["has_key"] is False
        saved = client.patch("/api/admin/settings/llm", headers=headers, json={
            "api_base": "https://llm.example.invalid/v1", "model": "demo-model",
            "api_key": "sk-very-secret-1234", "timeout_sec": 8,
        })
        assert saved.status_code == 200, saved.text
        data = saved.json()
        assert data["saved"] is True and data["configured"] is True
        assert data["model"] == "demo-model" and data["key_hint"] == "…1234"
        assert "sk-very-secret-1234" not in saved.text
        # 设置确实写到了数据库目录下的运行时覆盖文件，且 config 缓存被清掉
        path = runtime_settings_path()
        assert json.loads(path.read_text(encoding="utf-8"))["llm"]["api_key"] == "sk-very-secret-1234"
        assert llm._settings()["model"] == "demo-model"
        # 再次 GET 仍只给提示，不把密钥回显给管理页面
        after = client.get("/api/admin/settings/llm", headers=headers)
        assert "sk-very-secret-1234" not in after.text
        assert after.json()["has_key"] is True
        # 不传 api_key 时保留原值
        changed = client.patch("/api/admin/settings/llm", headers=headers,
                               json={"model": "another-model"})
        assert changed.json()["has_key"] is True and changed.json()["model"] == "another-model"
        cleared = client.patch("/api/admin/settings/llm", headers=headers,
                               json={"clear_api_key": True})
        assert cleared.json()["has_key"] is False


def test_llm_test_connection_uses_unsaved_overrides(monkeypatch):
    seen = {}

    def fake_chat(settings, messages):
        seen.update(settings)
        seen["messages"] = messages
        return "OK"

    monkeypatch.setattr(llm, "_chat", fake_chat)
    with TestClient(app) as client:
        headers = _login(client)
        result = client.post("/api/admin/settings/llm/test", headers=headers, json={
            "api_base": "https://unsaved.example/v1", "model": "unsaved-model",
            "api_key": "sk-unsaved-key",
        })
        assert result.status_code == 200, result.text
        assert result.json()["ok"] is True and result.json()["reply"] == "OK"
        assert seen["api_base"] == "https://unsaved.example/v1"
        assert seen["model"] == "unsaved-model"
        # 测试不会把未保存的值写进配置
        assert llm._settings()["model"] != "unsaved-model"


def test_voice_import_is_immutable_and_can_switch_active_without_deleting_old():
    area_id = _area()
    with TestClient(app) as client:
        headers = _login(client)
        one = client.post("/api/admin/voices/import", headers=headers, json={
            "name": "第一条音色", "speaker_id": "S_test_" + uuid.uuid4().hex[:8],
            "speaker_kind": "slot", "authorized": True,
        })
        assert one.status_code == 201, one.text
        first = one.json()
        two = client.post("/api/admin/voices/import", headers=headers, json={
            "name": "第二条音色", "speaker_id": "S_test_" + uuid.uuid4().hex[:8],
            "speaker_kind": "slot", "authorized": True,
        })
        assert two.status_code == 201, two.text
        second = two.json()
        dup = client.post("/api/admin/voices/import", headers=headers, json={
            "name": "重复", "speaker_id": first["speaker_id"],
            "speaker_kind": "slot", "authorized": True,
        })
        assert dup.status_code == 409
        assert client.post("/api/admin/voices/import", headers=headers, json={
            "name": "没授权", "speaker_id": "S_no_auth_123456", "authorized": False,
        }).status_code == 400
        avatar = None
        for voice_id in (first["id"], second["id"]):
            switched = client.post(f"/api/admin/voices/{voice_id}/activate",
                                   headers=headers, json={"area_id": area_id})
            assert switched.status_code == 200, switched.text
            avatar = switched.json()
        listing = client.get("/api/admin/voices", headers=headers).json()
        assert {item["id"] for item in listing["items"]} >= {first["id"], second["id"]}
        public = client.get(f"/api/public/areas/{area_id}/avatar").json()
        assert public["voice_id"] == second["id"]
        assert public["voice"]["speaker_id"] == second["speaker_id"]
        assert public["voice"]["xmov_provider"] == "HSPro2"
        # 第一条没有被覆盖，也没有从库里消失
        still = next(item for item in listing["items"] if item["id"] == first["id"])
        assert still["speaker_id"] == first["speaker_id"] and still["name"] == "第一条音色"
        # 正在使用的声线不能删；切走后的未使用声线可以删。
        in_use = client.delete(f"/api/admin/voices/{second['id']}", headers=headers)
        assert in_use.status_code == 409
        deleted = client.delete(f"/api/admin/voices/{first['id']}", headers=headers)
        assert deleted.status_code == 200, deleted.text
        assert client.delete(f"/api/admin/voices/{first['id']}", headers=headers).status_code == 404
        listing = client.get("/api/admin/voices", headers=headers).json()
        assert all(item["id"] != first["id"] for item in listing["items"])
        _ = avatar


def test_voice_training_upload_and_background_result(monkeypatch):
    monkeypatch.setattr(voice, "auth_mode", lambda auth=None: "api_key")
    started = []
    monkeypatch.setattr(voice, "start_training", lambda voice_id: started.append(voice_id))
    payload = b"RIFF" + b"\x00" * 20000 + b"WAVE"
    with TestClient(app) as client:
        headers = _login(client)
        response = client.post("/api/admin/voices/train", headers=headers, data={
            "name": "待训练新音色", "authorized": "true", "reference_text": "测试参考文本",
        }, files={"sample": ("sample.wav", payload, "audio/wav")})
        assert response.status_code == 201, response.text
        item = response.json()
        assert item["status"] == "training" and item["id"].startswith("voice_")
        assert item["speaker_kind"] == "custom"
        assert started == [item["id"]]
        # 用假的远端训练跑后台步骤，验证结果确实写回 ready 并保留独立条目
        monkeypatch.setattr(voice, "_train_remote", lambda row: None)
        voice._run_training(item["id"])
        with session() as conn:
            ready = voice.get_voice(conn, item["id"])
        assert ready["status"] == "ready" and ready["progress"] == 100


def test_external_skill_bundles_profile_text_and_can_be_enabled(monkeypatch, tmp_path):
    skill_dir = tmp_path / "juan_pytest"
    person = skill_dir / "persons" / "pytestperson"
    person.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\ntitle: 测试原版技能\n---\n按人物档案说话。", encoding="utf-8")
    (skill_dir / "active.md").write_text("代号：pytestperson", encoding="utf-8")
    (person / "profile.md").write_text("PROFILE_CONTENT_FOR_TEST", encoding="utf-8")
    (person / "quotes.md").write_text("QUOTE_CONTENT_FOR_TEST", encoding="utf-8")
    empty_root = tmp_path / "empty"
    empty_root.mkdir()
    monkeypatch.setattr(skills, "_root", lambda: empty_root)
    monkeypatch.setattr(skills, "_external_dirs", lambda: [skill_dir])
    with TestClient(app) as client:
        headers = _login(client)
        initial = client.get("/api/admin/skills", headers=headers)
        assert initial.status_code == 200, initial.text
        item = next(item for item in initial.json() if item["name"] == "juan_pytest")
        # 临时目录里的 juan_pytest 不在默认启用名单里，启用后才注入
        assert item["enabled"] is False
        enabled = client.patch("/api/admin/skills/juan_pytest", headers=headers, json={"enabled": True})
        assert enabled.status_code == 200 and enabled.json()["enabled"] is True
        prompt = skills.prompt_text()
        assert "按人物档案说话。" in prompt
        assert "PROFILE_CONTENT_FOR_TEST" in prompt
        assert "QUOTE_CONTENT_FOR_TEST" in prompt
        built = chat.build_chat_messages("你好", [], "灵山胜境", skill_prompt=prompt)
        assert built[0]["role"] == "system" and "PROFILE_CONTENT_FOR_TEST" in built[0]["content"]
        client.patch("/api/admin/skills/juan_pytest", headers=headers, json={"enabled": False})
        assert skills.prompt_text() == ""


def test_persona_skill_drives_chat_and_ask_prompts(monkeypatch, tmp_path):
    """kind: persona 技能是基础系统提示词：SKILL.md 用于多轮，ask.md 用于单轮 /ask。"""
    root = tmp_path / "skills"
    folder = root / "pytest_persona"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\ntitle: 测试人设\nkind: persona\n---\n你是{area}的测试导游。",
        encoding="utf-8")
    (folder / "ask.md").write_text("单轮测试导游提示词。", encoding="utf-8")
    monkeypatch.setattr(skills, "_root", lambda: root)
    monkeypatch.setattr(skills, "_default_enabled", lambda: {"pytest_persona"})

    with session() as conn:
        listed = next(item for item in skills.list_skills(conn) if item["name"] == "pytest_persona")
    assert listed["kind"] == "persona" and listed["enabled"] is True

    built = chat.build_chat_messages("你好", [], "测试景区")
    assert built[0]["content"] == "你是测试景区的测试导游。"
    asked = llm.build_messages("门票多少钱", [])
    assert asked[0]["content"] == "单轮测试导游提示词。"
    assert skills.prompt_text() == ""        # 基础人设不会被当成“风格补充”重复注入

    # 改文件后下一次组消息立即读到新内容（不重启、不清缓存）
    (folder / "SKILL.md").write_text(
        "---\nkind: persona\n---\n你是{area}的新导游。", encoding="utf-8")
    assert chat.build_chat_messages("你好", [], "测试景区")[0]["content"] == "你是测试景区的新导游。"


def test_voice_provider_settings_are_saved_without_echoing_secrets(restore_runtime_settings):
    with TestClient(app) as client:
        headers = _login(client)
        saved = client.patch("/api/admin/settings/voice", headers=headers, json={
            "api_key": "doubao-secret-abcd", "base_url": "https://openspeech.bytedance.com",
        })
        assert saved.status_code == 200, saved.text
        assert saved.json()["configured"] is True and saved.json()["has_api_key"] is True
        assert "doubao-secret-abcd" not in saved.text
        state = client.get("/api/admin/settings/voice", headers=headers)
        assert "doubao-secret-abcd" not in state.text
        assert state.json()["api_key_hint"] == "…abcd"
        assert runtime_settings_path().is_file()


def test_tts_additions_is_json_string(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200

        def iter_lines(self, decode_unicode=False):
            yield ("data: " + json.dumps({"code": 20000000, "data": "YWJj"})).encode()

        def close(self):
            pass

    def fake_post(url, **kwargs):
        captured.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(voice.requests, "post", fake_post)
    monkeypatch.setattr(voice, "auth_settings", lambda: {
        "api_key": "test-key", "app_id": "", "access_token": "",
        "base_url": "https://openspeech.bytedance.com",
    })
    monkeypatch.setattr(voice, "_tts_headers", lambda model, auth=None: {})
    audio, content_type = voice._synthesize_remote(
        "你好", {"speaker_id": "S_test", "model": "seed-icl-2.0"})
    assert audio == b"abc" and content_type == "audio/mpeg"
    additions = captured["json"]["req_params"]["additions"]
    assert isinstance(additions, str)
    assert json.loads(additions)["disable_markdown_filter"] is True


def test_public_voice_audio_uses_active_voice_and_returns_audio(monkeypatch):
    area_id = _area()
    with TestClient(app) as client:
        headers = _login(client)
        created = client.post("/api/admin/voices/import", headers=headers, json={
            "name": "音频试听音色", "speaker_id": "S_audio_" + uuid.uuid4().hex[:8],
            "speaker_kind": "slot", "authorized": True,
        }).json()
        client.post(f"/api/admin/voices/{created['id']}/activate",
                    headers=headers, json={"area_id": area_id})
        called = {}

        def fake_synth(text, item, speed=1.0, fmt="mp3", max_chars=300):
            called.update({"text": text, "speaker": item["speaker_id"], "speed": speed,
                           "max_chars": max_chars})
            return b"ID3fake-audio", "audio/mpeg"

        monkeypatch.setattr(voice, "synthesize", fake_synth)
        audio = client.post("/api/public/voice/audio", json={
            "area_id": area_id, "text": "你好，我是小娟。", "speed": 1.1,
        })
        assert audio.status_code == 200, audio.text
        assert audio.content == b"ID3fake-audio"
        assert called["speaker"] == created["speaker_id"]
        assert called["max_chars"] == 1500


def test_asr_endpoint_returns_local_transcript_without_network(monkeypatch):
    monkeypatch.setattr(asr, "status", lambda: {"enabled": True})
    monkeypatch.setattr(asr, "transcribe", lambda data, filename="": {
        "text": "灵山大佛有多高", "language": "zh", "duration_sec": 1.2, "took_ms": 34,
    })
    with TestClient(app) as client:
        result = client.post("/api/public/asr/transcribe",
                             files={"file": ("speech.webm", b"fake-webm", "audio/webm")})
        assert result.status_code == 200, result.text
        assert result.json()["text"] == "灵山大佛有多高"
        assert "took_ms" in result.json()


def test_local_open_source_voice_can_be_created_switched_and_used(monkeypatch):
    area_id = _area()
    monkeypatch.setattr(voice, "_synthesize_local", lambda text, item, speed=1.0: (b"RIFFfake", "audio/wav"))
    with TestClient(app) as client:
        headers = _login(client)
        created = client.post("/api/admin/voices/local", headers=headers,
                              data={"name": "开源克隆声线", "authorized": "true", "reference_text": "你好，我是小娟。"},
                              files={"sample": ("sample.wav", _wav_bytes(), "audio/wav")})
        assert created.status_code == 201, created.text
        local = created.json()
        assert local["provider"] == "local_f5" and local["source"] == "local"
        assert local["status"] == "ready" and local["model"] == "f5-tts-v1"
        assert local["reference_text"] == "你好，我是小娟。"
        # 无效样本（非 WAV / 太短）不会进入声线库
        bad = client.post("/api/admin/voices/local", headers=headers,
                          data={"name": "坏样本", "authorized": "true", "reference_text": "你好。"},
                          files={"sample": ("sample.wav", b"not a wave", "audio/wav")})
        assert bad.status_code == 400
        missing_text = client.post("/api/admin/voices/local", headers=headers,
                                   data={"name": "没有文字稿", "authorized": "true"},
                                   files={"sample": ("sample.wav", _wav_bytes(), "audio/wav")})
        assert missing_text.status_code == 400
        activated = client.post(f"/api/admin/voices/{local['id']}/activate",
                                headers=headers, json={"area_id": area_id})
        assert activated.status_code == 200, activated.text
        public = client.get(f"/api/public/areas/{area_id}/avatar").json()
        assert public["voice_id"] == local["id"]
        assert public["voice"]["provider"] == "local_f5"
        assert public["voice"]["xmov_provider"] == ""
        # 本地声线走轻量 TTS worker，不调用豆包 HTTP
        audio = client.post("/api/public/voice/audio", json={
            "area_id": area_id, "text": "你好，我是小娟。"})
        assert audio.status_code == 200 and audio.content == b"RIFFfake"
