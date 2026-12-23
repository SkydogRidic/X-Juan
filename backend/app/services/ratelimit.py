# -*- coding: utf-8 -*-
"""轻量限流与接口密钥日配额（SRS 3.1.4（6）、FR-15）。

进程内滑动窗口，够单机演示用；多实例部署时应换成 Redis。被限流时返回 429 与 Retry-After，
不泄露内部队列长度。接口密钥的日用量落 api_key_usage 表，跨进程重启仍然有效。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import date

_LOCKS: dict[str, list[float]] = {}
_GUARD = threading.Lock()


def allow(key: str, limit: int, window_sec: int = 60) -> tuple[bool, int]:
    """返回 (是否放行, 建议等待秒数)。key 一般是 "ip:/path"。"""
    limit = max(1, int(limit))
    now = time.monotonic()
    with _GUARD:
        hits = [stamp for stamp in _LOCKS.get(key, []) if now - stamp < window_sec]
        if len(hits) >= limit:
            retry = max(1, int(window_sec - (now - hits[0])))
            _LOCKS[key] = hits
            return False, retry
        hits.append(now)
        _LOCKS[key] = hits
        if len(_LOCKS) > 10_000:   # 防内存膨胀：清掉整窗已过期的键
            for name in [name for name, stamps in _LOCKS.items()
                         if not stamps or now - stamps[-1] >= window_sec]:
                _LOCKS.pop(name, None)
    return True, 0


def reset() -> None:
    """测试用：清空进程内窗口。"""
    with _GUARD:
        _LOCKS.clear()


def consume_api_quota(conn: sqlite3.Connection, key_id: int, daily_limit: int) -> bool:
    """接口密钥当日配额 -1；超限返回 False。调用方负责 429。"""
    day = date.today().isoformat()
    used = conn.execute(
        "SELECT used FROM api_key_usage WHERE key_id=? AND day=?",
        (key_id, day)).fetchone()
    current = int(used["used"]) if used else 0
    if current >= max(1, int(daily_limit)):
        return False
    conn.execute(
        """INSERT INTO api_key_usage (key_id, day, used) VALUES (?, ?, 1)
           ON CONFLICT(key_id, day) DO UPDATE SET used = used + 1""",
        (key_id, day))
    return True
