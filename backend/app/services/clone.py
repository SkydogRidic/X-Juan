# -*- coding: utf-8 -*-
"""旧版声纹克隆 / 面容复刻的异步任务骨架（SRS FR-14 / UC-12）。

这里保留的是任务生命周期与授权约束：提交 → 排队 → 取消 / 失败。原来的成功分支是
`simulated: true` 的演示结果，会造出假的 clone_voice_*，已经停用。真正的豆包声音复刻
走 `services.voice` + `/api/admin/voices/import|train`，它保存独立 voice_profile，
绝不覆盖旧声线。面容复刻尚未接真实服务。

必须遵守的约束（已在代码里落实）：
  - 未勾选书面授权不允许提交（异常事件流 2b）；
  - 只在管理端使用，公开接口不暴露；
  - 任务异步执行，不占用在线问答链路；
  - 取消 / 删除会清理素材目录（授权撤回后一键删除）。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from app.config import get_config
from app.db import session

TASK_TYPES = {"voice", "face", "both"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov"}
MAX_SAMPLE_BYTES = 50 * 1024 * 1024
MIN_AUDIO_BYTES = 10 * 1024
STAGE_SECONDS = 1.2


class CloneError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _root() -> Path:
    return Path(get_config().app.upload_dir) / "clone"


def _payload(row: sqlite3.Row | dict) -> dict:
    data = dict(row)
    data["authorized"] = bool(data.get("authorized"))
    if data.get("result_json"):
        try:
            data["result"] = json.loads(data["result_json"])
        except ValueError:
            data["result"] = {}
    else:
        data["result"] = None
    data.pop("result_json", None)
    return data


def _get(conn: sqlite3.Connection, task_id: str) -> dict:
    found = conn.execute("SELECT * FROM clone_task WHERE id=?", (task_id,)).fetchone()
    if not found:
        raise LookupError("克隆任务不存在")
    return _payload(found)


def _ext(name: str) -> str:
    return Path(name or "").suffix.lower()


def create_task(conn: sqlite3.Connection, *, area_id: str, username: str,
                task_type: str, authorized: bool,
                sample: tuple[bytes, str] | None = None,
                photo: tuple[bytes, str] | None = None) -> dict:
    if task_type not in TASK_TYPES:
        raise CloneError("task_type 只能是 voice / face / both")
    if not authorized:
        raise CloneError("必须先取得真人导游的书面授权并勾选授权声明")
    if not conn.execute("SELECT 1 FROM scenic_area WHERE id=?", (area_id,)).fetchone():
        raise CloneError("景区不存在", status=404)
    if task_type in ("voice", "both"):
        if not sample or not sample[0]:
            raise CloneError("声纹克隆需要上传录音样本")
        if _ext(sample[1]) not in AUDIO_EXT:
            raise CloneError(f"录音格式只支持 {', '.join(sorted(AUDIO_EXT))}")
        if len(sample[0]) < MIN_AUDIO_BYTES:
            raise CloneError("录音样本太短，请上传至少 1 分钟的清晰录音")
        if len(sample[0]) > MAX_SAMPLE_BYTES:
            raise CloneError("录音超过 50MB 限制", status=413)
    if task_type in ("face", "both"):
        if not photo or not photo[0]:
            raise CloneError("面容复刻需要上传照片或短视频")
        if _ext(photo[1]) not in IMAGE_EXT:
            raise CloneError(f"形象素材只支持 {', '.join(sorted(IMAGE_EXT))}")
        if len(photo[0]) > MAX_SAMPLE_BYTES:
            raise CloneError("形象素材超过 50MB 限制", status=413)

    task_id = uuid.uuid4().hex
    folder = _root() / task_id
    folder.mkdir(parents=True, exist_ok=True)
    sample_path = photo_path = ""
    try:
        if sample:
            sample_path = str(folder / f"sample{_ext(sample[1])}")
            Path(sample_path).write_bytes(sample[0])
        if photo:
            photo_path = str(folder / f"photo{_ext(photo[1])}")
            Path(photo_path).write_bytes(photo[0])
        conn.execute(
            """INSERT INTO clone_task
               (id, area_id, username, task_type, status, progress, authorized,
                sample_file, photo_file)
               VALUES (?, ?, ?, ?, 'queued', 0, 1, ?, ?)""",
            (task_id, area_id, username, task_type, sample_path, photo_path))
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return _get(conn, task_id)


def start_task(task_id: str) -> None:
    """提交事务之后再启动线程，避免后台读不到尚未提交的任务行。"""
    threading.Thread(target=run_task, args=(task_id,), daemon=True).start()


def run_task(task_id: str) -> None:
    """后台执行。外部克隆服务接在 _train_voice / _build_face 里。"""
    stages = [(15, "校验素材"), (40, "提取声纹 / 人脸特征"),
              (70, "训练音色模型"), (90, "生成形象资产"), (100, "打包入库")]
    try:
        if not _update(task_id, status="running", progress=5):
            return
        for progress, _label in stages:
            time.sleep(STAGE_SECONDS)
            if not _update(task_id, progress=progress):
                return   # 已被取消
        task = _read(task_id)
        if not task or task["status"] != "running":
            return   # 最后一步之后被取消 / 删除：不能覆盖取消状态
        raise RuntimeError(
            "旧版克隆入口已停用，不会生成假音色。声音请到「声音库」导入 speaker_id "
            "或上传样本训练新声线（/api/admin/voices/import、/api/admin/voices/train）；"
            "面容复刻暂未接真实服务。")
    except Exception as exc:  # noqa: BLE001 失败要落库，不能静默
        with session() as conn:
            conn.execute(
                """UPDATE clone_task SET status='failed', error=?,
                       updated_at=datetime('now','localtime'),
                       finished_at=datetime('now','localtime')
                   WHERE id=? AND status != 'cancelled'""",
                (str(exc)[:500], task_id))


def _update(task_id: str, *, status: str | None = None, progress: int | None = None) -> bool:
    """更新进度；任务已被取消则返回 False，线程应尽快退出。"""
    with session() as conn:
        row = conn.execute(
            "SELECT status FROM clone_task WHERE id=?", (task_id,)).fetchone()
        if not row or row["status"] == "cancelled":
            return False
        sets, params = [], []
        if status:
            sets.append("status=?")
            params.append(status)
        if progress is not None:
            sets.append("progress=?")
            params.append(progress)
        sets.append("updated_at=datetime('now','localtime')")
        params.append(task_id)
        cursor = conn.execute(
            f"UPDATE clone_task SET {', '.join(sets)} WHERE id=? AND status != 'cancelled'",
            params)
    return cursor.rowcount > 0


def _read(task_id: str) -> dict | None:
    with session() as conn:
        found = conn.execute("SELECT * FROM clone_task WHERE id=?", (task_id,)).fetchone()
        return dict(found) if found else None


def get_task(conn: sqlite3.Connection, task_id: str) -> dict:
    return _get(conn, task_id)


def list_tasks(conn: sqlite3.Connection, status: str | None = None,
               limit: int = 50) -> list[dict]:
    clause, params = "", []
    if status:
        clause, params = "WHERE status=?", [status]
    found = conn.execute(
        f"SELECT * FROM clone_task {clause} ORDER BY created_at DESC, rowid DESC LIMIT ?",
        params + [max(1, min(limit, 200))]).fetchall()
    return [_payload(item) for item in found]


def cancel_task(conn: sqlite3.Connection, task_id: str) -> dict:
    task = _get(conn, task_id)
    if task["status"] not in ("queued", "running"):
        raise CloneError("只有排队中或执行中的任务可以取消", status=409)
    conn.execute(
        """UPDATE clone_task SET status='cancelled', updated_at=datetime('now','localtime'),
               finished_at=datetime('now','localtime') WHERE id=?""", (task_id,))
    shutil.rmtree(_root() / task_id, ignore_errors=True)
    return _get(conn, task_id)


def delete_task(conn: sqlite3.Connection, task_id: str) -> None:
    task = _get(conn, task_id)
    if task["status"] == "running":
        raise CloneError("任务执行中，请先取消", status=409)
    conn.execute("DELETE FROM clone_task WHERE id=?", (task_id,))
    shutil.rmtree(_root() / task_id, ignore_errors=True)
