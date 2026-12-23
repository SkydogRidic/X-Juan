# -*- coding: utf-8 -*-
"""config.yaml 加载。

沿用 lmam 分支约定：yaml 顶层分组 -> 同名属性，配置集中、代码里不写死路径。
相对路径以 backend/ 为基准解析。
"""
from __future__ import annotations

import json
import os
import tempfile
from functools import lru_cache
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/
DEFAULT_CONFIG_PATH = BASE_DIR / "config.yaml"

REQUIRED_GROUPS = ("app", "embedding", "retrieval", "llm", "chunking")
RUNTIME_SETTINGS_NAME = "runtime_settings.json"


class Section:
    """一段配置，键 -> 属性。"""

    def __init__(self, data: dict):
        for key, value in (data or {}).items():
            setattr(self, key, value)

    def get(self, key, default=None):
        return getattr(self, key, default)


class Config:
    def __init__(self, data: dict):
        self.raw = dict(data)
        for key, value in self.raw.items():
            if isinstance(value, dict):
                setattr(self, key, Section(value))
            else:
                setattr(self, key, value)
        self._resolve_paths()

    def _resolve_paths(self):
        def resolve(relative: str) -> str:
            if not relative:
                return ""
            path = Path(relative)
            return str(path if path.is_absolute() else (BASE_DIR / path).resolve())

        if hasattr(self, "app"):
            self.app.db_path = resolve(getattr(self.app, "db_path", "data/xiaojuan.db"))
            self.app.upload_dir = resolve(getattr(self.app, "upload_dir", "data/uploads"))
        if hasattr(self, "embedding"):
            self.embedding.bge_model_path = resolve(
                getattr(self.embedding, "bge_model_path", ""))
        seed = getattr(self, "seed", None)
        if seed is not None:
            seed.package_dir = resolve(getattr(seed, "package_dir", ""))
        skills = getattr(self, "skills", None)
        if skills is not None:
            skills.dir = resolve(getattr(skills, "dir", "skills"))

    def get(self, key, default=None):
        return self.raw.get(key, default)


def load_config(path: str | os.PathLike | None = None) -> Config:
    config_path = Path(path or os.environ.get("XJ_CONFIG") or DEFAULT_CONFIG_PATH)
    with open(config_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if not isinstance(data, dict) or not data:
        raise ValueError(f"配置文件为空或格式不对: {config_path}")
    missing = [key for key in REQUIRED_GROUPS if key not in data]
    if missing:
        raise KeyError(f"config.yaml 缺少必填分组: {missing}")
    # 管理后台保存的模型配置等覆盖值放在数据库同目录的 runtime_settings.json，
    # 不进源码、不写 config.yaml。每次重新加载配置时合并，保存后清缓存立即生效。
    overrides = _read_runtime_settings(_runtime_path(data))
    if overrides:
        _deep_merge(data, overrides)
    return Config(data)


@lru_cache(maxsize=1)
def get_config() -> Config:
    return load_config()


def _runtime_path(data: dict) -> Path:
    """运行时覆盖文件与数据库放在一起；测试用临时 XJ_CONFIG 时也随之隔离。"""
    app = data.get("app") or {}
    raw = app.get("db_path") or "data/xiaojuan.db"
    db_path = Path(str(raw))
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path
    return db_path.parent / RUNTIME_SETTINGS_NAME


def _read_runtime_settings(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _deep_merge(target: dict, overrides: dict) -> None:
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        else:
            target[key] = value


def runtime_settings_path() -> Path:
    """当前生效配置对应的 runtime_settings.json 路径。"""
    cfg = get_config()
    return Path(cfg.app.db_path).parent / RUNTIME_SETTINGS_NAME


def save_runtime_settings(section: str, updates: dict) -> Path:
    """合并保存某个配置分组的覆盖值，并清掉配置缓存。

    只保存传入的字段，因此密钥留空 / 不传时可以保留已有值。模型设置接口用它把
    管理后台的修改写到数据库同目录；这些值不会写回 config.yaml，也不会进版本库。
    """
    path = runtime_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = _read_runtime_settings(path)
    group = data.setdefault(section, {})
    if not isinstance(group, dict):
        group = data[section] = {}
    group.update(updates)
    # 先写同目录临时文件再 replace，避免进程中断留下半截 JSON。临时文件必须放到
    # 数据库同目录：不同安装环境的系统 TEMP 权限可能不同，而这个目录一定可写。
    fd, tmp_name = tempfile.mkstemp(prefix=".runtime-", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
    get_config.cache_clear()
    return path
