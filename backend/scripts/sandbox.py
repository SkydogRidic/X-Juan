# -*- coding: utf-8 -*-
"""给“要在真实库上试、又不能写真库”的脚本用：把库复制到临时目录，配一份指向副本的临时配置。

scripts/eval_chat.py 使用。
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent          # backend/


def make_sandbox(prefix: str) -> tuple[Path, dict]:
    """复制 config.yaml 指向的库，写一份指向副本的临时配置，并让应用读它。

    返回 (临时目录, 解析后的配置)；用完由调用方 shutil.rmtree(临时目录)。
    必须在应用第一次读配置之前调用（之后 get_config 会把结果缓存起来）。
    """
    raw = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    db_copy = tmp / "sandbox.db"
    # 用 sqlite 的在线备份复制，WAL 里没合并的内容也会带上
    source = sqlite3.connect(f"file:{(ROOT / raw['app']['db_path']).as_posix()}?mode=ro", uri=True)
    target = sqlite3.connect(db_copy)
    with target:
        source.backup(target)
    source.close()
    target.close()
    raw["app"]["db_path"] = db_copy.as_posix()
    raw["app"]["upload_dir"] = (tmp / "uploads").as_posix()
    (tmp / "config.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    os.environ["XJ_CONFIG"] = str(tmp / "config.yaml")
    return tmp, raw
