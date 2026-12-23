#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机开源声音克隆 worker：F5-TTS v1 Base。

前一代 OpenVoice V2 会损失较多目标音色细节；本 worker 改用 F5-TTS 的
参考音频 + 参考文本零样本克隆，在 WSL CUDA 上运行。它只被主后端通过
HTTP 调用（默认 127.0.0.1:8770），不使用任何商业 TTS 接口。

请求必须带三个声线相关的字段：
    speaker_wav     参考 WAV（建议 3–15 秒单人清晰人声）
    reference_text  与参考音频逐字对应的文字（不能为空）
    text            要合成的回答
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import threading
import time
import traceback
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

BACKEND = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = BACKEND / "models" / "f5-tts"
MAX_TEXT_CHARS = 1500

_state = {"loaded": False, "error": "", "device": "cuda:0", "tts": None, "infer_lock": threading.Lock()}


def log(message: str) -> None:
    print(f"[local-f5] {message}", flush=True)


def _to_wsl_path(value: str) -> str:
    raw = str(value or "")
    match = re.match(r"^([A-Za-z]):[\\/](.*)$", raw)
    if match:
        return "/mnt/" + match.group(1).lower() + "/" + match.group(2).replace("\\", "/")
    return raw


def _install_f5_audio_compat() -> None:
    """WSL 没装 torchcodec；F5 的推理只读取 WAV，soundfile 足够。"""
    import soundfile as sf
    import torch
    import torchaudio

    # f5_tts.model.__init__ 会导入训练专用的 Trainer（依赖 accelerate/ema_pytorch/wandb），
    # 推理用不到；先放一个空模块避免为训练依赖装一堆无关库。
    trainer_stub = types.ModuleType("f5_tts.model.trainer")
    trainer_stub.Trainer = object
    sys.modules.setdefault("f5_tts.model.trainer", trainer_stub)

    def load_wav(path, *args, **kwargs):
        wav, sr = sf.read(path, dtype="float32", always_2d=True)
        return torch.from_numpy(wav.T).contiguous(), sr

    torchaudio.load = load_wav

    from f5_tts import api as f5api

    # 官方 preprocess 会调用 pydub/ffmpeg 并把超过 12 秒的参考音频自动裁短；
    # 本产品的入口已经要求用户上传 ≤15 秒且参考文字与音频匹配的 WAV。
    f5api.preprocess_ref_audio_text = lambda ref_file, ref_text, show_info=print: (ref_file, ref_text)


def load_engine(model_dir: str, device: str) -> None:
    try:
        _install_f5_audio_compat()
        import torch
        from f5_tts.api import F5TTS
        root = Path(model_dir)
        ckpt = root / "model_1250000.safetensors"
        vocab = root / "vocab.txt"
        vocoder = root / "vocos-mel-24khz"
        for path, expected in ((ckpt, True), (vocab, True), (vocoder, False)):
            if expected and not path.is_file():
                raise RuntimeError(f"F5-TTS 模型文件不完整：{path}")
        target = "cuda:0" if device.lower() != "cpu" and torch.cuda.is_available() else "cpu"
        log(f"loading F5-TTS v1 Base on {target} ...")
        started = time.time()
        tts = F5TTS(
            model="F5TTS_v1_Base",
            ckpt_file=str(ckpt),
            vocab_file=str(vocab),
            vocoder_local_path=str(vocoder),
            device=target,
        )
        _state.update({"loaded": True, "error": "", "device": target, "tts": tts})
        log(f"loaded in {time.time() - started:.1f}s: F5-TTS v1 Base (F5TTS_v1_Base)")
    except Exception as exc:  # noqa: BLE001
        _state["error"] = str(exc)[:500]
        log("LOAD FAILED: " + _state["error"])
        traceback.print_exc()


def _normalize_ref_text(text: str) -> str:
    value = (text or "").strip()
    if value and not re.search(r"[.。!！?？;；]$", value):
        value += "。"
    return value


def synth(text: str, speaker_wav: str, reference_text: str, speed: float = 1.0) -> bytes:
    import numpy as np
    import soundfile as sf

    if not _state["loaded"]:
        raise RuntimeError("模型尚未加载：" + (_state["error"] or "等待启动"))
    text = (text or "").strip()
    reference_text = _normalize_ref_text(reference_text)
    if not text:
        raise ValueError("text 不能为空")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"text 超过 {MAX_TEXT_CHARS} 字")
    if not reference_text:
        raise ValueError("reference_text 不能为空：F5-TTS 需要参考录音的文字稿")
    reference = _to_wsl_path(speaker_wav)
    if not os.path.isfile(reference):
        raise ValueError("speaker_wav 参考音频不存在：" + reference[:120])
    speed = max(0.7, min(1.3, float(speed or 1.0)))
    started = time.time()
    with _state["infer_lock"]:
        wav, sample_rate, _spec = _state["tts"].infer(
            ref_file=reference, ref_text=reference_text,
            # F5 的参考音频是声线的一部分；不能读取任意路径之外的文件。
            gen_text=text, nfe_step=32, cfg_strength=2.0,
            speed=speed, seed=None, remove_silence=False,
        )
    audio = np.asarray(wav, dtype=np.float32).reshape(-1)
    # 轻度归一化：降低上一版“整体音量偏小导致听起来有很多底噪”的问题。
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > 0:
        audio = audio * min(1.0, 0.92 / peak)
    buffer = io.BytesIO()
    sf.write(buffer, audio, int(sample_rate), format="WAV", subtype="PCM_16")
    log(f"synth {len(text)} chars -> {len(audio) / max(1, sample_rate):.1f}s in {time.time() - started:.1f}s")
    return buffer.getvalue()


class Handler(BaseHTTPRequestHandler):
    server_version = "xj-local-f5/1.0"

    def log_message(self, fmt, *args):  # noqa: N802
        if getattr(self, "path", "") not in ("/health", "/health/"):
            log(fmt % args)

    def _json(self, code: int, data: dict) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        if self.path.rstrip("/") in ("", "/health"):
            self._json(200, {"ok": bool(_state["loaded"]), "loaded": bool(_state["loaded"]),
                             "device": _state["device"], "error": _state["error"],
                             "engine": "F5-TTS v1 Base"})
        else:
            self._json(404, {"detail": "not found"})

    def do_POST(self):  # noqa: N802
        if self.path.rstrip("/") != "/synthesize":
            self._json(404, {"detail": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0 or length > 2 * 1024 * 1024:
                raise ValueError("请求体过大或为空")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            audio = synth(body.get("text", ""), body.get("speaker_wav", ""),
                          body.get("reference_text", ""), body.get("speed", 1.0))
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(audio)))
            self.end_headers()
            self.wfile.write(audio)
        except Exception as exc:  # noqa: BLE001
            log("synthesize ERROR: " + str(exc)[:500])
            self._json(500, {"detail": str(exc)[:700]})


def main() -> int:
    parser = argparse.ArgumentParser(description="本机 F5-TTS v1 Base 克隆 worker")
    parser.add_argument("--host", default=os.getenv("XJ_LOCAL_TTS_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.getenv("XJ_LOCAL_TTS_PORT", "8770")))
    parser.add_argument("--model-dir", default=os.getenv("XJ_F5_MODEL_DIR", str(DEFAULT_MODEL)))
    parser.add_argument("--device", default=os.getenv("XJ_LOCAL_TTS_DEVICE", "cuda:0"))
    args = parser.parse_args()
    load_engine(args.model_dir, args.device)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    log(f"listening on http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
