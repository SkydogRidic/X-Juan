# -*- coding: utf-8 -*-
"""豆包声音复刻声线库。

一条 voice_profile 就是一个独立音色，创建后不会因为再训练或切换而改写。
训练调用火山引擎豆包语音 V3 的 voice_clone / get_voice；合成走单向流式
TTS（seed-icl-2.0）用于后台试听，以及 XMOV 不可用时的 2D 后备链路。

凭据只从 config.voice 或环境变量读取，接口返回永远不带密钥。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
import uuid
import wave
from pathlib import Path

import requests

from app.config import BASE_DIR, get_config
from app.db import session

logger = logging.getLogger(__name__)

PROVIDER = "doubao"
LOCAL_PROVIDER = "local_f5"
LOCAL_MODEL = "f5-tts-v1"
DEFAULT_MODEL = "seed-icl-2.0"
DEFAULT_BASE_URL = "https://openspeech.bytedance.com"
ALLOWED_AUDIO_EXT = {".wav", ".mp3", ".m4a", ".ogg", ".aac", ".pcm"}
MAX_SAMPLE_BYTES = 10 * 1024 * 1024          # 豆包 V3 文档：音频最大 10 MB
TRAIN_POLL_SECONDS = 2.0
TRAIN_TIMEOUT_SECONDS = 240

_ENV = {
    "api_key": ("DOUBAO_TTS_API_KEY", "DOUBAO_SPEECH_API_KEY", "VOLC_TTS_API_KEY"),
    "app_id": ("DOUBAO_TTS_APP_ID", "DOUBAO_SPEECH_APP_ID", "VOLC_TTS_APP_ID"),
    "access_token": ("DOUBAO_TTS_ACCESS_TOKEN", "DOUBAO_SPEECH_ACCESS_TOKEN", "VOLC_TTS_ACCESS_TOKEN"),
    "base_url": ("DOUBAO_SPEECH_BASE_URL", "DOUBAO_TTS_BASE_URL"),
}


class VoiceError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
        self.message = message


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _sample_storage_ref(path: Path) -> str:
    """把本机上传路径存成相对 BACKEND 的引用，数据库随项目移动后仍能找到。"""
    try:
        return path.resolve().relative_to(BASE_DIR.resolve()).as_posix()
    except ValueError:
        return str(path)


def _sample_file_path(value: object) -> Path:
    path = Path(str(value or ""))
    return path if path.is_absolute() else BASE_DIR / path


def _cfg(name: str, default: str = "") -> str:
    section = getattr(get_config(), "voice", None)
    return str(getattr(section, name, "") or "").strip() or default


def auth_settings() -> dict:
    """读取豆包语音凭据（不打印、不返回给前端）。新 API Key 优先。"""
    def pick(field: str, env_names: tuple[str, ...], default: str = "") -> str:
        value = _cfg(field)
        if value:
            return value
        for name in env_names:
            found = os.getenv(name, "").strip()
            if found:
                return found
        return default

    return {
        "api_key": pick("api_key", _ENV["api_key"]),
        "app_id": pick("app_id", _ENV["app_id"]),
        "access_token": pick("access_token", _ENV["access_token"]),
        "base_url": pick("base_url", _ENV["base_url"], DEFAULT_BASE_URL).rstrip("/"),
    }


def auth_mode(auth: dict | None = None) -> str:
    auth = auth or auth_settings()
    if auth.get("api_key"):
        return "api_key"
    if auth.get("app_id") and auth.get("access_token"):
        return "legacy"
    return "none"


def provider_status() -> dict:
    auth = auth_settings()
    mode = auth_mode(auth)
    return {
        "provider": PROVIDER,
        "model": DEFAULT_MODEL,
        "base_url": auth["base_url"],
        "configured": mode != "none",
        "auth_mode": mode,
        "has_api_key": bool(auth["api_key"]),
        "has_legacy_credentials": bool(auth["app_id"] and auth["access_token"]),
        "api_key_hint": ("…" + auth["api_key"][-4:]) if auth["api_key"] else "",
        "app_id": auth["app_id"],
        "env_names": {
            "api_key": "DOUBAO_TTS_API_KEY",
            "app_id": "DOUBAO_TTS_APP_ID",
            "access_token": "DOUBAO_TTS_ACCESS_TOKEN",
        },
        "message": {
            "api_key": "已配置豆包语音 API Key",
            "legacy": "已配置豆包语音 AppID + Access Token（旧版）",
            "none": "未配置豆包语音凭据；试听/训练不可用",
        }[mode],
    }


def xmov_provider_config(model: str | None = None) -> dict:
    """把后台声音凭据里的火山 AppID / Access Token 组成 XMOV HSPro2 的 provider_config。"""
    auth = auth_settings()
    app_id = str(auth.get("app_id") or "").strip()
    access_token = str(auth.get("access_token") or "").strip()
    if not app_id or not access_token:
        return {}
    config = {"app_id": app_id, "access_token": access_token}
    # XMOV 的 cluster 对应火山 TTS 的模型资源 ID；复刻 2.0 音色必须走 seed-icl-2.0，
    # 否则即使 AppID/AccessToken 正确，也会返回 TTSA_ERROR 2003。
    if model:
        config["cluster"] = model
        if str(model).startswith("seed-"):
            # 火山 V3 声音复刻资源需要走双向流式 WebSocket；HSPro2 的默认
            # api_url 是平台旧地址，自定义火山凭据时需要显式指定 V3 地址。
            config["api_url"] = "wss://openspeech.bytedance.com/api/v3/tts/bidirection"
    return config


def _training_headers(model: str, auth: dict | None = None) -> dict:
    auth = auth or auth_settings()
    headers = {"Content-Type": "application/json", "X-Api-Request-Id": str(uuid.uuid4())}
    if auth.get("api_key"):
        headers["X-Api-Key"] = auth["api_key"]
    elif auth.get("app_id") and auth.get("access_token"):
        # V3 训练/查询接口使用 X-Api-App-Key；TTS 合成接口用 X-Api-App-Id，
        # 两个头名不同，不能直接复用。
        headers["X-Api-App-Key"] = auth["app_id"]
        headers["X-Api-Access-Key"] = auth["access_token"]
    else:
        raise VoiceError("未配置豆包语音凭据（管理后台的语音设置或 DOUBAO_TTS_* 环境变量）", 503)
    return headers


def _tts_headers(model: str, auth: dict | None = None) -> dict:
    auth = auth or auth_settings()
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "X-Api-Request-Id": str(uuid.uuid4()),
        "X-Api-Resource-Id": model or DEFAULT_MODEL,
    }
    if auth.get("api_key"):
        headers["X-Api-Key"] = auth["api_key"]
    elif auth.get("app_id") and auth.get("access_token"):
        headers["X-Api-App-Id"] = auth["app_id"]
        headers["X-Api-Access-Key"] = auth["access_token"]
    else:
        raise VoiceError("未配置豆包语音凭据（管理后台的语音设置或 DOUBAO_TTS_* 环境变量）", 503)
    return headers


def _json_body(response: requests.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        body = {}
    return body if isinstance(body, dict) else {}


def _error_text(body: dict, response: requests.Response) -> str:
    parts = []
    for key in ("message", "msg", "error", "detail"):
        value = body.get(key)
        if value:
            parts.append(str(value))
    if body.get("code") not in (None, 0, 20000000):
        parts.append(f"code={body.get('code')}")
    return ("；".join(parts) or response.text[:300] or f"HTTP {response.status_code}")[:500]


def _voice_payload(row: sqlite3.Row | dict) -> dict:
    data = dict(row)
    data["authorized"] = bool(data.get("authorized"))
    data["sample_attached"] = bool(data.get("sample_file"))
    data.pop("sample_file", None)
    if data.get("provider") == PROVIDER:
        data["xmov_provider"] = "HSPro2"
        config = xmov_provider_config(str(data.get("model") or ""))
        if config:
            data["xmov_provider_config"] = config
    return data


def list_voices(conn: sqlite3.Connection) -> list[dict]:
    found = conn.execute(
        """SELECT * FROM voice_profile
           WHERE status != 'archived'
           ORDER BY (status = 'ready') DESC, created_at DESC, rowid DESC""").fetchall()
    return [_voice_payload(item) for item in found]


def get_voice(conn: sqlite3.Connection, voice_id: str) -> dict:
    found = conn.execute("SELECT * FROM voice_profile WHERE id=?", (voice_id,)).fetchone()
    if not found or found["status"] == "archived":
        raise LookupError("音色不存在")
    return _voice_payload(found)


def get_voice_row(conn: sqlite3.Connection, voice_id: str) -> dict:
    found = conn.execute("SELECT * FROM voice_profile WHERE id=?", (voice_id,)).fetchone()
    if not found:
        raise LookupError("音色不存在")
    return dict(found)


def delete_voice(conn: sqlite3.Connection, voice_id: str) -> dict:
    """删除本地声线记录及专属样本文件；不改豆包控制台里的远端音色。"""
    found = conn.execute("SELECT * FROM voice_profile WHERE id=?", (voice_id,)).fetchone()
    if not found:
        raise LookupError("音色不存在")
    row = dict(found)
    if row.get("status") == "training":
        raise VoiceError("声线正在训练中，等训练结束或失败后再删除", 409)
    refs = conn.execute(
        "SELECT area_id, name, status FROM avatar_config WHERE voice_id=?", (voice_id,)
    ).fetchall()
    if refs:
        areas = "、".join(f"{item['name']}({item['area_id']})" for item in refs)
        raise VoiceError(f"这条声线仍被数字人形象使用：{areas}。请先切换到其他声线再删除", 409)
    conn.execute("DELETE FROM voice_profile WHERE id=?", (voice_id,))
    # 只清理 voice_id 自己在上传目录下的样本文件夹，避免误删外部路径。
    sample_ref = row.get("sample_file") or ""
    if sample_ref:
        sample_path = _sample_file_path(sample_ref).resolve()
        upload_root = (BASE_DIR / "data" / "uploads" / "voices").resolve()
        if upload_root in sample_path.parents and sample_path.parent.name == voice_id:
            shutil.rmtree(sample_path.parent, ignore_errors=True)
    return {"deleted": True, "id": voice_id, "name": row.get("name") or voice_id}


def create_import_voice(conn: sqlite3.Connection, *, name: str, speaker_id: str,
                        model: str = DEFAULT_MODEL, speaker_kind: str = "slot",
                        authorized: bool = False, created_by: str = "") -> dict:
    """把控制台已有、训练成功的音色登记进本地库；不重新训练，不覆盖已有条目。"""
    name = (name or "").strip()[:80]
    speaker_id = (speaker_id or "").strip()
    if not name:
        raise VoiceError("请填写音色名称")
    if not speaker_id:
        raise VoiceError("请填写豆包声音复刻返回的 speaker_id")
    if not authorized:
        raise VoiceError("请先确认已取得该声音的授权")
    if speaker_kind not in ("slot", "custom"):
        raise VoiceError("speaker_kind 只能是 slot / custom")
    voice_id = "voice_" + uuid.uuid4().hex[:12]
    try:
        conn.execute(
            """INSERT INTO voice_profile
               (id, name, provider, model, speaker_id, speaker_kind, status, progress,
                source, authorized, created_by)
               VALUES (?, ?, ?, ?, ?, ?, 'ready', 100, 'import', 1, ?)""",
            (voice_id, name, PROVIDER, model or DEFAULT_MODEL, speaker_id,
             speaker_kind, created_by[:60]))
    except sqlite3.IntegrityError:
        raise VoiceError("这个豆包音色已经入库，换一个名称不会改变原来的音色条目", 409) from None
    return get_voice(conn, voice_id)


def create_training_voice(conn: sqlite3.Connection, *, name: str, sample: tuple[bytes, str],
                          authorized: bool, created_by: str = "",
                          model: str = DEFAULT_MODEL, speaker_slot: str = "",
                          reference_text: str = "") -> dict:
    """上传样本并创建训练任务。样本文件落盘；真正的训练由 start_training 在后台执行。"""
    name = (name or "").strip()[:80]
    if not name:
        raise VoiceError("请填写音色名称")
    if not authorized:
        raise VoiceError("请先确认已取得该声音的授权")
    data, filename = sample
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_AUDIO_EXT:
        raise VoiceError(f"样本格式只支持 {', '.join(sorted(ALLOWED_AUDIO_EXT))}")
    if not data:
        raise VoiceError("样本为空")
    if len(data) > MAX_SAMPLE_BYTES:
        raise VoiceError("样本超过豆包语音 10MB 的限制", 413)
    voice_id = "voice_" + uuid.uuid4().hex[:12]
    speaker_slot = (speaker_slot or "").strip()
    if speaker_slot:
        speaker_id, kind = speaker_slot, "slot"
    else:
        # 后付费音色：自定义代号规则要求以英文字母开头、8–256 位、只用字母数字-_。
        speaker_id, kind = f"xjvoice_{uuid.uuid4().hex[:16]}", "custom"
    folder = Path(get_config().app.upload_dir) / "voices" / voice_id
    folder.mkdir(parents=True, exist_ok=True)
    sample_path = folder / f"sample{ext}"
    sample_path.write_bytes(data)
    try:
        conn.execute(
            """INSERT INTO voice_profile
               (id, name, provider, model, speaker_id, speaker_kind, status, progress,
                source, sample_name, sample_file, sample_sha256, sample_bytes,
                reference_text, authorized, created_by, error)
               VALUES (?, ?, ?, ?, ?, ?, 'training', 15, 'train', ?, ?, ?, ?, ?, 1, ?, '')""",
            (voice_id, name, PROVIDER, model or DEFAULT_MODEL, speaker_id, kind,
             filename[:200], _sample_storage_ref(sample_path), hashlib.sha256(data).hexdigest(),
             len(data), reference_text[:500], created_by[:60]))
    except sqlite3.IntegrityError:
        # speaker_slot 重复：保留原条目，绝不覆盖
        import shutil
        shutil.rmtree(folder, ignore_errors=True)
        raise VoiceError("这个预付费音色槽位已有记录；请换一个槽位或使用后付费新音色", 409) from None
    return get_voice(conn, voice_id)


def create_local_voice(conn: sqlite3.Connection, *, name: str, sample: tuple[bytes, str],
                       authorized: bool, created_by: str = "", reference_text: str = "") -> dict:
    """用开源 F5-TTS v1 Base 做零样本声音克隆：保存参考音频 + 对应文字，不联网、不微调权重。

    每条声线对应独立参考音频文件；后续换样本会新建条目，旧声线保留。
    """
    name = (name or "").strip()[:80]
    if not name:
        raise VoiceError("请填写音色名称")
    if not authorized:
        raise VoiceError("请先确认已取得该声音的授权")
    reference_text = (reference_text or "").strip()
    if not reference_text:
        raise VoiceError("请填写参考录音的文字稿；F5-TTS 需要音频与文字逐字对应")
    if len(reference_text) > 500:
        raise VoiceError("参考录音文字稿最多 500 字")
    data, filename = sample
    if Path(filename or "").suffix.lower() != ".wav":
        raise VoiceError("本机开源声线目前只接受 WAV（建议单人、3–15 秒、无背景音乐）")
    if not data:
        raise VoiceError("样本为空")
    if len(data) > 50 * 1024 * 1024:
        raise VoiceError("WAV 样本超过 50MB 上限", 413)
    try:
        with _wave_reader(data) as reader:
            frames, rate = reader.getnframes(), reader.getframerate()
            channels = reader.getnchannels()
    except (wave.Error, EOFError) as exc:
        raise VoiceError("这不是可读的 PCM WAV 文件：" + str(exc)[:80]) from None
    duration = frames / float(rate or 1)
    if duration < 2:
        raise VoiceError("样本太短：至少需要 2 秒清晰人声，建议 3–15 秒")
    if duration > 20:
        raise VoiceError("F5-TTS 的这段参考音频过长：请裁剪到 3–15 秒，并把对应文字填到「参考录音文字」")
    if channels not in (1, 2):
        raise VoiceError("只支持单声道或双声道 WAV")
    voice_id = "voice_" + uuid.uuid4().hex[:12]
    folder = Path(get_config().app.upload_dir) / "voices" / voice_id
    folder.mkdir(parents=True, exist_ok=True)
    sample_path = folder / "sample.wav"
    sample_path.write_bytes(data)
    conn.execute(
        """INSERT INTO voice_profile
           (id, name, provider, model, speaker_id, speaker_kind, status, progress,
            source, sample_name, sample_file, sample_sha256, sample_bytes,
            reference_text, authorized, created_by, error)
           VALUES (?, ?, ?, ?, ?, 'local', 'ready', 100, 'local', ?, ?, ?, ?, ?, 1, ?, '')""",
        (voice_id, name, LOCAL_PROVIDER, LOCAL_MODEL, voice_id, filename[:200],
         _sample_storage_ref(sample_path), hashlib.sha256(data).hexdigest(), len(data),
         reference_text[:500], created_by[:60]))
    return get_voice(conn, voice_id)


class _WaveReader:
    """wave.open 需要 file-like；这里把 bytes 包成 BinaryIO 上下文。"""

    def __init__(self, data: bytes):
        import io
        self._io = io.BytesIO(data)

    def __enter__(self):
        self._reader = wave.open(self._io, "rb")
        return self._reader

    def __exit__(self, *args):
        self._reader.close()


def _wave_reader(data: bytes):
    return _WaveReader(data)


def start_training(voice_id: str) -> None:
    """在后台线程里调用供应商训练；在线接口只返回任务状态，不阻塞请求线程。"""
    threading.Thread(target=_run_training, args=(voice_id,), daemon=True).start()


def _update_voice(voice_id: str, **fields) -> None:
    fields["updated_at"] = _now()
    sets = ", ".join(f"{key}=?" for key in fields)
    with session() as conn:
        conn.execute(f"UPDATE voice_profile SET {sets} WHERE id=?",
                     (*fields.values(), voice_id))


def _run_training(voice_id: str) -> None:
    try:
        with session() as conn:
            row = get_voice_row(conn, voice_id)
        _update_voice(voice_id, status="training", progress=40, error="")
        _train_remote(row)
        _update_voice(voice_id, status="ready", progress=100, error="")
    except Exception as exc:  # noqa: BLE001 后台线程失败必须落库
        logger.warning("豆包声音复刻训练失败 voice=%s: %s", voice_id, exc)
        try:
            _update_voice(voice_id, status="failed", progress=100, error=str(exc)[:500])
        except Exception:  # noqa: BLE001 数据库不可用时只记日志
            logger.exception("写入音色训练失败状态时出错 voice=%s", voice_id)


def _train_remote(row: dict) -> None:
    """调用 voice_clone 后轮询 get_voice 直到 2/4（成功）或 3（失败）。"""
    auth = auth_settings()
    model = row.get("model") or DEFAULT_MODEL
    headers = _training_headers(model, auth)
    sample_path = _sample_file_path(row.get("sample_file"))
    if not sample_path.is_file():
        raise VoiceError("训练样本文件不存在")
    data = sample_path.read_bytes()
    ext = sample_path.suffix.lower().lstrip(".")
    payload = {
        "speaker_id": "custom_speaker_id" if row.get("speaker_kind") == "custom" else row["speaker_id"],
        "audio": {"data": base64.b64encode(data).decode("ascii"), "format": ext},
        "language": 0,
    }
    if row.get("speaker_kind") == "custom":
        payload["custom_speaker_id"] = row["speaker_id"]
    # reference_text 只在用户提供了“音频里念的文字”时发送；没有就不发，避免编造文本。
    reference_text = (row.get("reference_text") or "").strip()
    if reference_text:
        payload["text"] = reference_text
    try:
        response = requests.post(
            auth["base_url"] + "/api/v3/tts/voice_clone",
            headers=headers, json=payload, timeout=(10, 120))
    except requests.RequestException as exc:
        raise VoiceError(f"连接豆包声音复刻失败：{exc}", 502) from None
    body = _json_body(response)
    if response.status_code >= 400 or body.get("code") not in (None, 0):
        raise VoiceError("豆包声音复刻拒绝训练：" + _error_text(body, response), 502)

    deadline = time.monotonic() + TRAIN_TIMEOUT_SECONDS
    last_error = ""
    while time.monotonic() < deadline:
        try:
            query = requests.post(
                auth["base_url"] + "/api/v3/tts/get_voice",
                headers=_training_headers(model, auth),
                json=({"speaker_id": "custom_speaker_id",
                       "custom_speaker_id": row["speaker_id"]}
                      if row.get("speaker_kind") == "custom"
                      else {"speaker_id": row["speaker_id"]}),
                timeout=(10, 30))
        except requests.RequestException as exc:
            last_error = str(exc)
            time.sleep(TRAIN_POLL_SECONDS)
            continue
        result = _json_body(query)
        if query.status_code >= 400 or result.get("code") not in (None, 0, 20000000):
            last_error = _error_text(result, query)
            time.sleep(TRAIN_POLL_SECONDS)
            continue
        payload_result = result.get("data") if isinstance(result.get("data"), dict) else result
        status = payload_result.get("status")
        if status in (2, 4):
            return
        if status == 3:
            raise VoiceError("豆包声音复刻训练失败（status=3）" + (f"：{last_error}" if last_error else ""), 502)
        time.sleep(TRAIN_POLL_SECONDS)
    raise VoiceError("等待豆包声音复刻训练结果超时，请稍后刷新音色库", 504)


def _check_remote(row: dict) -> dict:
    """查询供应商侧音色状态；用于后台“检查音色”按钮。"""
    auth = auth_settings()
    body = ({"speaker_id": "custom_speaker_id", "custom_speaker_id": row["speaker_id"]}
            if row.get("speaker_kind") == "custom" else {"speaker_id": row["speaker_id"]})
    try:
        response = requests.post(
            auth["base_url"] + "/api/v3/tts/get_voice",
            headers=_training_headers(row.get("model") or DEFAULT_MODEL, auth),
            json=body, timeout=(10, 30))
    except requests.RequestException as exc:
        raise VoiceError(f"连接豆包语音失败：{exc}", 502) from None
    result = _json_body(response)
    if response.status_code >= 400:
        raise VoiceError("豆包语音查询失败：" + _error_text(result, response), 502)
    return result


def check_voice(voice_id: str) -> dict:
    with session() as conn:
        row = get_voice_row(conn, voice_id)
    if row.get("provider") == LOCAL_PROVIDER:
        info = local_tts_status()
        return {
            "id": voice_id, "speaker_id": row["speaker_id"],
            "status": 2 if info["available"] else None,
            "model_type": None, "message": info["message"],
        }
    result = _check_remote(row)
    payload = result.get("data") if isinstance(result.get("data"), dict) else result
    return {
        "id": voice_id,
        "speaker_id": row["speaker_id"],
        "status": payload.get("status"),
        "model_type": payload.get("model_type"),
        "message": result.get("message") or "",
    }


def _sse_payloads(response: requests.Response):
    """解析豆包单向 SSE / NDJSON：只关心 data JSON，忽略 event 名与空行。"""
    for raw in response.iter_lines(decode_unicode=False):
        if not raw:
            continue
        line = raw.decode("utf-8", errors="ignore").strip()
        if not line or line.startswith("event:") or line.startswith("id:"):
            continue
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            yield item


def _synthesize_remote(text: str, row: dict | VoiceError, speed: float = 1.0,
                       fmt: str = "mp3", sample_rate: int = 24000) -> tuple[bytes, str]:
    if isinstance(row, VoiceError):
        raise row
    auth = auth_settings()
    model = row.get("model") or DEFAULT_MODEL
    headers = _tts_headers(model, auth)
    speed = max(0.8, min(1.5, float(speed or 1.0)))
    payload = {
        "user": {"uid": "xiaojuan-guide"},
        "req_params": {
            "text": text,
            "speaker": row["speaker_id"],
            "audio_params": {
                "format": fmt,
                "sample_rate": int(sample_rate),
                # 豆包语速：-50=0.5x，0=1x，100=2x
                "speech_rate": int(round((speed - 1) * 80)),
            },
            # 豆包 V3 的 req_params.additions 类型是 JSON 字符串，不能直接传对象。
            "additions": json.dumps({"disable_markdown_filter": True}, ensure_ascii=False, separators=(",", ":")),
        },
    }
    try:
        response = requests.post(
            auth["base_url"] + "/api/v3/tts/unidirectional/sse",
            headers=headers, json=payload, stream=True, timeout=(10, 90))
    except requests.RequestException as exc:
        raise VoiceError(f"连接豆包语音合成失败：{exc}", 502) from None
    try:
        if response.status_code >= 400:
            raise VoiceError("豆包语音合成拒绝请求：" + _error_text(_json_body(response), response), 502)
        chunks: list[bytes] = []
        for item in _sse_payloads(response):
            code = item.get("code")
            if code not in (None, 0, 20000000):
                raise VoiceError("豆包语音合成失败：" + str(item.get("message") or f"code={code}"), 502)
            audio = item.get("data")
            if isinstance(audio, str) and audio:
                try:
                    chunks.append(base64.b64decode(audio))
                except (ValueError, TypeError):
                    continue
            if code == 20000000:
                break
        audio = b"".join(chunks)
        if not audio:
            raise VoiceError("豆包语音合成没有返回音频", 502)
        return audio, "audio/mpeg" if fmt == "mp3" else "audio/wav"
    finally:
        response.close()


def local_tts_url() -> str:
    return (_cfg("local_url") or os.getenv("XJ_LOCAL_TTS_URL", "").strip()
            or "http://127.0.0.1:8770").rstrip("/")


def local_tts_status() -> dict:
    """本机开源 TTS worker 的可用状态（无凭据、不出互联网）。"""
    url = local_tts_url()
    try:
        response = requests.get(url + "/health", timeout=1.5)
        body = _json_body(response)
        if response.status_code == 200 and body.get("ok"):
            return {
                "provider": LOCAL_PROVIDER, "engine": "F5-TTS v1 Base",
                "url": url, "available": True, "loaded": bool(body.get("loaded")),
                "device": body.get("device", ""), "message": "本机开源声音引擎就绪",
            }
    except requests.RequestException:
        pass
    return {
                "provider": LOCAL_PROVIDER, "engine": "F5-TTS v1 Base", "url": url,
        "available": False, "loaded": False, "device": "",
        "message": "本机开源声音引擎未启动或依赖尚未安装",
    }


def _synthesize_local(text: str, voice: dict, speed: float = 1.0) -> tuple[bytes, str]:
    sample_file = _sample_file_path(voice.get("sample_file"))
    if not str(voice.get("sample_file") or "") or not sample_file.is_file():
        raise VoiceError("这个本机声线的参考音频文件不存在，请重新创建声线")
    speed = max(0.7, min(1.3, float(speed or 1.0)))
    reference_text = str(voice.get("reference_text") or "").strip()
    if not reference_text:
        raise VoiceError("这个本机声线没有参考文字稿（旧版声线），请在声音库重新创建一条 F5-TTS 声线")
    try:
        response = requests.post(
            local_tts_url() + "/synthesize",
            json={"text": text, "speaker_wav": str(sample_file),
                  "reference_text": reference_text, "speed": speed},
            timeout=(5, 240))
    except requests.RequestException as exc:
        raise VoiceError("本机开源声音引擎未启动，请先运行 start-demo.ps1：" + str(exc)[:160], 503) from None
    if response.status_code >= 400:
        detail = response.text[:300]
        try:
            detail = str(_json_body(response).get("detail") or detail)
        except Exception:  # noqa: BLE001
            pass
        raise VoiceError("本机开源声音合成失败：" + detail, 502)
    if not response.content:
        raise VoiceError("本机开源声音引擎没有返回音频", 502)
    return response.content, response.headers.get("content-type", "audio/wav").split(";")[0]


def synthesize(text: str, voice: dict, speed: float = 1.0,
               fmt: str = "mp3", max_chars: int = 300) -> tuple[bytes, str]:
    text = (text or "").strip()
    if not text:
        raise VoiceError("试听文本不能为空")
    if len(text) > max_chars:
        raise VoiceError(f"文本最长 {max_chars} 字", 422)
    if voice.get("status") != "ready":
        raise VoiceError("这个音色还没有就绪，暂时不能试听")
    if voice.get("provider") == LOCAL_PROVIDER:
        return _synthesize_local(text, voice, speed=speed)
    return _synthesize_remote(text, voice, speed=speed, fmt=fmt)


def list_ready(conn: sqlite3.Connection) -> list[dict]:
    return [item for item in list_voices(conn) if item["status"] == "ready"]


def voice_for_runtime(conn: sqlite3.Connection, voice_ref: str) -> dict | None:
    """给前端 XMOV 用：只给非敏感的供应商/音色标识，不带豆包密钥。"""
    if not voice_ref:
        return None
    found = conn.execute(
        "SELECT id, name, provider, model, speaker_id, status FROM voice_profile WHERE id=?",
        (voice_ref,)).fetchone()
    if not found or found["status"] != "ready":
        return None
    item = dict(found)
    item["xmov_provider"] = "HSPro2" if item["provider"] == PROVIDER else ""
    item["language"] = "zh"
    return item


def assign_to_active_avatar(conn: sqlite3.Connection, voice_id: str, area_id: str) -> dict:
    """切换景区当前生效音色：只改 avatar_config.voice_id，旧音色条目原样保留。"""
    with_voice = get_voice(conn, voice_id)
    if with_voice["status"] != "ready":
        raise VoiceError("音色还没有就绪，不能设为当前讲解音色")
    avatar = conn.execute(
        """SELECT id FROM avatar_config
           WHERE area_id=? AND status='active' ORDER BY id DESC LIMIT 1""",
        (area_id,)).fetchone()
    if not avatar:
        raise LookupError("这个景区还没有启用的数字人形象")
    conn.execute(
        "UPDATE avatar_config SET voice_id=?, updated_at=datetime('now','localtime') WHERE id=?",
        (voice_id, avatar["id"]))
    return {"avatar_id": int(avatar["id"]), "area_id": area_id, "voice_id": voice_id,
            "voice": voice_for_runtime(conn, voice_id)}
