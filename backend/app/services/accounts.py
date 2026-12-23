# -*- coding: utf-8 -*-
"""管理端账号：口令哈希、角色、连续失败锁定、审计日志（SRS FR-11 / 3.3.2）。

口令不落明文：PBKDF2-HMAC-SHA256 + 每用户随机盐，库里的 password_hash 只是派生值。
登录连续失败 5 次锁定 15 分钟（SRS UC-09 备选事件流 2a）。

角色由低到高：viewer < operator < admin < super_admin。
    viewer      只看数据（大屏、报告、热词）
    operator    内容编辑（审核知识块、处理反馈）
    admin       景区 / 文档 / 数字人配置等日常管理
    super_admin 账号管理与全部权限
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
from datetime import datetime, timedelta

from app.config import get_config

ROLES = ("viewer", "operator", "admin", "super_admin")
ROLE_LEVEL = {name: index for index, name in enumerate(ROLES)}
MAX_FAILED_ATTEMPTS = 5
LOCK_MINUTES = 15
PBKDF2_ROUNDS = 120_000
_TIME_FMT = "%Y-%m-%d %H:%M:%S"


class AccountError(Exception):
    """账号相关错误，status 直接作为 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now()


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS)
    return digest.hex(), salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    candidate, _ = hash_password(password, salt)
    return hmac.compare_digest(candidate, password_hash)


def ensure_admin(conn: sqlite3.Connection) -> None:
    """首次启动把 config.yaml 的管理员写进 admin_user（之后改密码以库为准）。"""
    cfg = get_config().app
    username = str(getattr(cfg, "admin_user", "admin"))
    found = conn.execute(
        "SELECT id FROM admin_user WHERE username=?", (username,)).fetchone()
    if found:
        return
    password_hash, salt = hash_password(str(getattr(cfg, "admin_password", "admin")))
    conn.execute(
        """INSERT INTO admin_user (username, password_hash, salt, role, status)
           VALUES (?, ?, ?, 'super_admin', 'active')""",
        (username, password_hash, salt))


def _audit(conn: sqlite3.Connection, actor: str, action: str, *,
           role: str = "", target_type: str = "", target_id: str = "",
           detail: str = "", ip: str = "") -> None:
    conn.execute(
        """INSERT INTO audit_log (actor, role, action, target_type, target_id, detail, ip)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (actor, role, action, target_type, str(target_id), detail, ip))


def authenticate(conn: sqlite3.Connection, username: str, password: str,
                 ip: str = "") -> dict:
    """校验账号口令，处理锁定与失败计数，成功返回用户信息。"""
    user = conn.execute(
        "SELECT * FROM admin_user WHERE username=?", (username,)).fetchone()
    if not user:
        # 不泄露账号是否存在：与口令错误同一个提示
        _audit(conn, username, "login_failed", detail="账号不存在", ip=ip)
        raise AccountError("账号或密码错误")

    if user["status"] != "active":
        _audit(conn, username, "login_failed", role=user["role"], detail="账号已停用", ip=ip)
        raise AccountError("账号已停用，请联系超级管理员", status=403)

    locked_until = user["locked_until"]
    if locked_until and datetime.strptime(locked_until, _TIME_FMT) > _now():
        _audit(conn, username, "login_locked", role=user["role"],
               detail=f"锁定至 {locked_until}", ip=ip)
        raise AccountError(f"连续登录失败，账号锁定至 {locked_until}", status=423)

    if not verify_password(password, user["password_hash"], user["salt"]):
        attempts = int(user["failed_attempts"]) + 1
        locked = None
        if attempts >= MAX_FAILED_ATTEMPTS:
            locked = (_now() + timedelta(minutes=LOCK_MINUTES)).strftime(_TIME_FMT)
        conn.execute(
            "UPDATE admin_user SET failed_attempts=?, locked_until=? WHERE id=?",
            (attempts, locked, user["id"]))
        _audit(conn, username, "login_failed", role=user["role"],
               detail=f"第 {attempts} 次口令错误" + (f"，锁定至 {locked}" if locked else ""), ip=ip)
        if locked:
            raise AccountError(f"连续登录失败 {MAX_FAILED_ATTEMPTS} 次，账号锁定 {LOCK_MINUTES} 分钟",
                               status=423)
        raise AccountError("账号或密码错误")

    conn.execute(
        """UPDATE admin_user SET failed_attempts=0, locked_until=NULL,
               last_login_at=datetime('now','localtime') WHERE id=?""",
        (user["id"],))
    _audit(conn, username, "login", role=user["role"], ip=ip)
    return {"id": user["id"], "username": user["username"], "role": user["role"]}


def get_user(conn: sqlite3.Connection, username: str) -> dict | None:
    found = conn.execute(
        """SELECT id, username, role, status, failed_attempts, locked_until,
                  created_at, last_login_at
           FROM admin_user WHERE username=?""", (username,)).fetchone()
    return dict(found) if found else None


def list_users(conn: sqlite3.Connection) -> list[dict]:
    return [dict(row) for row in conn.execute(
        """SELECT id, username, role, status, failed_attempts, locked_until,
                  created_at, last_login_at
           FROM admin_user ORDER BY id""")]


def create_user(conn: sqlite3.Connection, username: str, password: str,
                role: str = "operator", actor: str = "", ip: str = "") -> dict:
    username = (username or "").strip()
    if not username or len(username) > 40:
        raise AccountError("用户名不能为空且不超过 40 字", status=400)
    if len(password or "") < 6:
        raise AccountError("密码至少 6 位", status=400)
    if role not in ROLES:
        raise AccountError(f"角色只能是 {', '.join(ROLES)}", status=400)
    if conn.execute("SELECT 1 FROM admin_user WHERE username=?", (username,)).fetchone():
        raise AccountError("用户名已存在", status=409)
    password_hash, salt = hash_password(password)
    cur = conn.execute(
        """INSERT INTO admin_user (username, password_hash, salt, role)
           VALUES (?, ?, ?, ?)""", (username, password_hash, salt, role))
    _audit(conn, actor, "user.create", role="", target_type="admin_user",
           target_id=str(cur.lastrowid), detail=f"创建 {username}（{role}）", ip=ip)
    return get_user(conn, username) or {}


def update_user(conn: sqlite3.Connection, user_id: int, *,
                role: str | None = None, status: str | None = None,
                password: str | None = None, actor: str = "", ip: str = "") -> dict:
    user = conn.execute("SELECT * FROM admin_user WHERE id=?", (user_id,)).fetchone()
    if not user:
        raise AccountError("账号不存在", status=404)
    if user["role"] == "super_admin" and ((role is not None and role != "super_admin")
                                          or status == "disabled"):
        remaining = conn.execute(
            """SELECT COUNT(*) FROM admin_user
               WHERE role='super_admin' AND status='active' AND id<>?""",
            (user_id,)).fetchone()[0]
        if remaining == 0:
            raise AccountError("至少保留一个可用的超级管理员", status=400)
    changes: list[str] = []
    params: list = []
    if role is not None:
        if role not in ROLES:
            raise AccountError(f"角色只能是 {', '.join(ROLES)}", status=400)
        changes.append("role=?")
        params.append(role)
    if status is not None:
        if status not in ("active", "disabled"):
            raise AccountError("状态只能是 active / disabled", status=400)
        changes.append("status=?")
        params.append(status)
    if password is not None:
        if len(password) < 6:
            raise AccountError("密码至少 6 位", status=400)
        password_hash, salt = hash_password(password)
        changes.extend(["password_hash=?", "salt=?", "failed_attempts=0", "locked_until=NULL"])
        params.extend([password_hash, salt])
    if not changes:
        return dict(user)
    params.append(user_id)
    conn.execute(f"UPDATE admin_user SET {', '.join(changes)} WHERE id=?", params)
    _audit(conn, actor, "user.update", target_type="admin_user", target_id=str(user_id),
           detail=f"更新 {user['username']}：{', '.join(changes)}", ip=ip)
    found = conn.execute("SELECT * FROM admin_user WHERE id=?", (user_id,)).fetchone()
    data = dict(found)
    data.pop("password_hash", None)
    data.pop("salt", None)
    return data


def delete_user(conn: sqlite3.Connection, user_id: int, actor: str = "", ip: str = "") -> None:
    user = conn.execute("SELECT * FROM admin_user WHERE id=?", (user_id,)).fetchone()
    if not user:
        raise AccountError("账号不存在", status=404)
    if user["username"] == actor:
        raise AccountError("不能删除当前登录的账号", status=400)
    remaining = conn.execute(
        "SELECT COUNT(*) FROM admin_user WHERE role='super_admin' AND status='active'"
    ).fetchone()[0]
    if user["role"] == "super_admin" and remaining <= 1:
        raise AccountError("至少保留一个可用的超级管理员", status=400)
    conn.execute("DELETE FROM admin_user WHERE id=?", (user_id,))
    _audit(conn, actor, "user.delete", target_type="admin_user", target_id=str(user_id),
           detail=f"删除 {user['username']}", ip=ip)


def audit(conn: sqlite3.Connection, actor: str, action: str, *,
          role: str = "", target_type: str = "", target_id: str = "",
          detail: str = "", ip: str = "") -> None:
    """供其他模块写审计日志（登录之外的业务操作）。"""
    _audit(conn, actor, action, role=role, target_type=target_type,
           target_id=target_id, detail=detail, ip=ip)


def list_audit(conn: sqlite3.Connection, *, actor: str | None = None,
               action: str | None = None, start: str | None = None,
               end: str | None = None, limit: int = 100) -> list[dict]:
    clauses, params = [], []
    if actor:
        clauses.append("actor=?")
        params.append(actor)
    if action:
        clauses.append("action LIKE ?")
        params.append(f"%{action}%")
    if start:
        clauses.append("date(created_at) >= date(?)")
        params.append(start)
    if end:
        clauses.append("date(created_at) <= date(?)")
        params.append(end)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(int(limit), 500)))
    return [dict(row) for row in conn.execute(
        f"SELECT * FROM audit_log {where} ORDER BY id DESC LIMIT ?", params)]
