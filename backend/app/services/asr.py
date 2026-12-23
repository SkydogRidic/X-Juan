# -*- coding: utf-8 -*-
"""本机 faster-whisper 录音转写。

模型懒加载；找不到模型/依赖时给出可读状态，问答和数字人仍正常。默认先查配置与
环境变量，再查 backend/models/faster-whisper-large-v3 和本机 WSL 已有模型路径。
音频只在进程内解码，不上传云端。
"""
from __future__ import annotations

import io
import logging
import os
import threading
import time
from pathlib import Path

from app.config import BASE_DIR, get_config

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_model = None
_model_path = ""
_load_error = ""

_DEFAULT_CANDIDATES = (
    BASE_DIR / "models" / "faster-whisper-large-v3",
    Path(r"\\wsl.localhost\Ubuntu\root\Model\faster-whisper-large-v3"),
)


def _cfg(name: str, default=None):
    section = getattr(get_config(), "asr", None)
    return getattr(section, name, default)


def _resolve_model_path() -> Path | None:
    configured = os.getenv("XJ_ASR_MODEL_PATH", "").strip() or str(_cfg("model_path", "") or "").strip()
    candidates = [Path(configured)] if configured else list(_DEFAULT_CANDIDATES)
    for candidate in candidates:
        try:
            if candidate.is_dir() and (candidate / "model.bin").is_file():
                return candidate
        except OSError:
            continue
    return None


def status() -> dict:
    path = _resolve_model_path()
    return {
        "provider": "faster-whisper",
        "enabled": bool(_cfg("enabled", True)),
        "model": "faster-whisper-large-v3",
        "model_path": str(path) if path else "",
        "available": bool(path) and bool(_cfg("enabled", True)),
        "loaded": _model is not None,
        "error": _load_error,
        "message": (
            "已加载本机转写模型" if _model is not None
            else "已找到模型，首次识别时加载" if path else "未找到 faster-whisper 模型；请安装或配置模型路径"
        ),
    }


def _get_model():
    global _model, _model_path, _load_error
    if not _cfg("enabled", True):
        raise RuntimeError("本机语音识别未启用")
    with _lock:
        if _model is not None:
            return _model
        path = _resolve_model_path()
        if path is None:
            raise RuntimeError("未找到 faster-whisper 模型，请把模型放到 backend/models/faster-whisper-large-v3 或设置 XJ_ASR_MODEL_PATH")
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("未安装 faster-whisper，请执行 pip install -r requirements.txt") from exc
        started = time.perf_counter()
        try:
            _model = WhisperModel(
                str(path), device=str(_cfg("device", "cpu") or "cpu"),
                compute_type=str(_cfg("compute_type", "int8") or "int8"),
                cpu_threads=int(_cfg("cpu_threads", 4) or 4),
                download_root=str(BASE_DIR / "models"),
            )
        except Exception as exc:  # noqa: BLE001 模型加载失败要有可读信息
            _load_error = str(exc)[:500]
            logger.warning("加载 faster-whisper 失败：%s", exc)
            raise RuntimeError("加载本机语音识别模型失败：" + _load_error) from exc
        _model_path = str(path)
        _load_error = ""
        logger.info("faster-whisper 模型加载完成：%s，%.1fs", path, time.perf_counter() - started)
        return _model


def warmup() -> None:
    try:
        _get_model()
    except Exception as exc:  # noqa: BLE001 后台预热失败不能影响服务
        logger.info("faster-whisper 预热未完成：%s", exc)


def transcribe(data: bytes, filename: str = "speech.webm") -> dict:
    """把浏览器上传的音频转成中文文本；返回 text 与耗时。"""
    if not data:
        raise ValueError("录音为空")
    if len(data) > 20 * 1024 * 1024:
        raise ValueError("录音超过 20MB 上限")
    model = _get_model()
    language = str(_cfg("language", "zh") or "zh").split("-")[0]
    started = time.perf_counter()
    try:
        # BytesIO 是文件对象；faster-whisper/PyAV 会按内容识别 webm/ogg/wav，不依赖扩展名。
        bio = io.BytesIO(data)
        segments, info = model.transcribe(
            bio, language=language, beam_size=5, vad_filter=True,
            condition_on_previous_text=False, without_timestamps=True)
        text = "".join(segment.text for segment in segments).strip()
    except Exception as exc:  # noqa: BLE001 转码/模型错误变成可读错误
        logger.warning("语音转写失败：%s", exc)
        raise RuntimeError("语音识别失败，请重新录一次或改用文字输入") from exc
    return {
        "text": text[:2000],
        "language": getattr(info, "language", language),
        "duration_sec": round(float(getattr(info, "duration", 0) or 0), 2),
        "took_ms": int((time.perf_counter() - started) * 1000),
    }
