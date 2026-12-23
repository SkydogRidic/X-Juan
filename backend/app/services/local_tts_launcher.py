# -*- coding: utf-8 -*-
"""随主后端一起启停 WSL 里的本机开源声音引擎（Windows / WSL 环境）。"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

from app.config import BASE_DIR, get_config

logger = logging.getLogger(__name__)


def _wsl_path(path: Path) -> str:
    text = str(path).replace("\\", "/")
    match = re.match(r"^([A-Za-z]):/(.*)$", text)
    if match:
        return "/mnt/" + match.group(1).lower() + "/" + match.group(2)
    return text


def _script() -> Path:
    return BASE_DIR / "scripts" / "local_tts_wsl.sh"


def _run(action: str) -> None:
    script = _script()
    if not script.is_file():
        raise RuntimeError(f"本机 TTS 启动脚本不存在：{script}")
    if os.name == "nt":
        wsl = shutil.which("wsl.exe") or "wsl.exe"
        distro = str(getattr(getattr(get_config(), "voice", None), "wsl_distro", "Ubuntu") or "Ubuntu")
        argv = [wsl, "-d", distro, "--", "bash", _wsl_path(script), action]
    else:
        argv = ["bash", str(script), action]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "local tts launcher failed").strip()[:500])
    if result.stdout.strip():
        logger.info("local-tts: %s", result.stdout.strip()[:300])


def enabled() -> bool:
    return bool(getattr(getattr(get_config(), "voice", None), "local_autostart", False))


def start_worker() -> None:
    try:
        _run("start")
    except Exception as exc:  # noqa: BLE001 声音引擎起不来不能挡住问答与页面
        logger.warning("本机开源声音引擎启动失败：%s", exc)


def stop_worker() -> None:
    try:
        _run("stop")
    except Exception as exc:  # noqa: BLE001
        logger.info("停止本机开源声音引擎时未成功：%s", exc)
