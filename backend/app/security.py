# -*- coding: utf-8 -*-
"""管理端登录令牌：标准 JWT（HS256），不引入额外依赖（SRS 3.1.4 / FR-11）。

访问令牌短期有效（config.app.token_hours，SRS 建议 2 小时），刷新令牌长期有效
（config.app.refresh_token_hours，SRS 建议 7 天）。令牌里带角色，配合
require_role() 做服务端权限校验，不依赖前端隐藏按钮。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from fastapi import Header, HTTPException

from app.config import get_config
from app.services.accounts import ROLE_LEVEL

_HEADER = {"alg": "HS256", "typ": "JWT"}


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _segment(data: dict) -> str:
    return _b64encode(json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                      .encode("utf-8"))


def _sign(signing_input: str) -> str:
    secret = get_config().app.secret.encode("utf-8")
    digest = hmac.new(secret, signing_input.encode("ascii"), hashlib.sha256).digest()
    return _b64encode(digest)


def make_token(user: str, role: str = "admin", kind: str = "access",
               hours: float | None = None) -> str:
    app = get_config().app
    if hours is None:
        default = getattr(app, "refresh_token_hours", 168) if kind == "refresh" \
            else getattr(app, "token_hours", 2)
        hours = float(default)
    now = int(time.time())
    header = _segment(_HEADER)
    payload = _segment({
        "sub": user, "role": role, "typ": kind,
        "iat": now, "exp": now + int(hours * 3600),
    })
    signing_input = f"{header}.{payload}"
    return f"{signing_input}.{_sign(signing_input)}"


def verify_token(token: str, kind: str | None = "access") -> dict | None:
    """返回 {username, role, kind}；签名错误、过期或类型不匹配返回 None。"""
    try:
        header, payload, signature = token.split(".")
        if not hmac.compare_digest(_sign(f"{header}.{payload}"), signature):
            return None
        data = json.loads(_b64decode(payload).decode("utf-8"))
        if int(data.get("exp", 0)) < time.time():
            return None
        token_kind = str(data.get("typ") or "access")
        if kind is not None and token_kind != kind:
            return None
        role = str(data.get("role") or "admin")
        return {"username": str(data.get("sub") or ""),
                "role": role if role in ROLE_LEVEL else "viewer",
                "kind": token_kind}
    except Exception:
        return None


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="请先登录")
    return authorization.split(" ", 1)[1].strip()


def _identity(authorization: str | None) -> dict:
    data = verify_token(_bearer(authorization))
    if not data:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")
    return data


async def require_admin(authorization: str | None = Header(default=None)) -> str:
    """兼容旧接口：只要令牌有效就放行，返回用户名。"""
    return _identity(authorization)["username"]


def require_role(*roles: str):
    """依赖工厂：只允许指定角色（或更高角色）访问。

    用法：def x(_: dict = Depends(require_role("admin")))
    super_admin 永远放行；viewer 只能访问显式允许 viewer 的接口。
    """
    allowed = {role for role in roles if role in ROLE_LEVEL}
    if not allowed:
        raise ValueError("require_role 需要至少一个合法角色")

    async def dependency(authorization: str | None = Header(default=None)) -> dict:
        identity = _identity(authorization)
        level = ROLE_LEVEL.get(identity["role"], 0)
        if identity["role"] == "super_admin" or level >= min(ROLE_LEVEL[r] for r in allowed):
            return identity
        raise HTTPException(status_code=403, detail="当前角色没有该操作权限")

    return dependency
