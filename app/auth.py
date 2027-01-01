"""后台管理员会话鉴权与客户端通道令牌提取工具。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from fastapi import HTTPException, Request

from . import config as cfg_mod
from .crypto_utils import sign_session_token, verify_session_token
from .settings_store import settings_store

ADMIN_SESSION_COOKIE = "chat_enhance_admin_session"
ADMIN_MFA_TRUST_COOKIE = "chat_enhance_mfa_daily"
ADMIN_SUDO_COOKIE = "chat_enhance_admin_sudo"
ADMIN_SUDO_TTL_SECONDS = 300


def extract_bearer_or_access_token(
    headers: Mapping[str, str],
    query_params: Mapping[str, str] | None = None,
) -> str:
    auth = (headers.get("authorization") or headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
        if tok:
            return tok
    x_tok = (headers.get("x-access-token") or headers.get("X-Access-Token") or "").strip()
    if x_tok:
        return x_tok
    if query_params:
        q_tok = (query_params.get("token") or "").strip()
        if q_tok:
            return q_tok
    return ""


def issue_admin_session() -> str:
    s = settings_store.ensure_loaded()
    return sign_session_token(
        {
            "sub": s["auth"]["username"],
            "sv": int(s["auth"].get("session_version") or 1),
            "kind": "admin",
        },
        cfg_mod.boot_config.app_secret,
    )


def issue_mfa_challenge_token() -> str:
    s = settings_store.ensure_loaded()
    return sign_session_token(
        {
            "sub": s["auth"]["username"],
            "sv": int(s["auth"].get("session_version") or 1),
            "kind": "mfa_pending",
        },
        cfg_mod.boot_config.app_secret,
        ttl_seconds=300,
    )


def verify_mfa_challenge_token(token: str | None) -> bool:
    payload = verify_session_token(token, cfg_mod.boot_config.app_secret)
    if not payload or payload.get("kind") != "mfa_pending":
        return False
    s = settings_store.ensure_loaded()
    return int(payload.get("sv") or 0) == int(s["auth"].get("session_version") or 1)


def _today_day_key() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def issue_mfa_daily_trust_token() -> str:
    s = settings_store.ensure_loaded()
    return sign_session_token(
        {
            "sub": s["auth"]["username"],
            "sv": int(s["auth"].get("session_version") or 1),
            "day": _today_day_key(),
            "kind": "mfa_daily_trust",
        },
        cfg_mod.boot_config.app_secret,
        ttl_seconds=86400,
    )


def has_valid_mfa_daily_trust(request: Request) -> bool:
    raw = request.cookies.get(ADMIN_MFA_TRUST_COOKIE)
    payload = verify_session_token(raw, cfg_mod.boot_config.app_secret)
    if not payload or payload.get("kind") != "mfa_daily_trust":
        return False
    if payload.get("day") != _today_day_key():
        return False
    s = settings_store.ensure_loaded()
    return int(payload.get("sv") or 0) == int(s["auth"].get("session_version") or 1)


def issue_admin_sudo_token(ttl_seconds: int = ADMIN_SUDO_TTL_SECONDS) -> str:
    s = settings_store.ensure_loaded()
    return sign_session_token(
        {
            "sub": s["auth"]["username"],
            "sv": int(s["auth"].get("session_version") or 1),
            "mfa": bool(s["auth"].get("mfa_enabled", False)),
            "kind": "admin_sudo",
        },
        cfg_mod.boot_config.app_secret,
        ttl_seconds=ttl_seconds,
    )


def has_valid_admin_sudo(request: Request) -> bool:
    raw = request.cookies.get(ADMIN_SUDO_COOKIE)
    payload = verify_session_token(raw, cfg_mod.boot_config.app_secret)
    if not payload or payload.get("kind") != "admin_sudo":
        return False
    s = settings_store.ensure_loaded()
    if int(payload.get("sv") or 0) != int(s["auth"].get("session_version") or 1):
        return False
    # 若期间开启了 MFA，旧的仅密码提权会话立即失效，需重新按 密码+MFA 提权
    if bool(s["auth"].get("mfa_enabled", False)) and not bool(payload.get("mfa", False)):
        return False
    return True


def verify_step_up_credentials(password: str, mfa_code: str = "") -> None:
    """高敏操作二次校验：未开 MFA 只验管理员密码；已开 MFA 必须同时验 管理员密码 + 动态码/恢复码。"""
    from .crypto_utils import verify_totp

    s = settings_store.ensure_loaded()
    if not password or not settings_store.verify_admin_password(s["auth"]["username"], password):
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "INVALID_CREDENTIALS", "message": "管理员密码不正确"}},
        )
    mfa_enabled, active_secret, _ = settings_store.get_mfa_secrets()
    if mfa_enabled:
        clean_code = (mfa_code or "").strip()
        valid = bool(clean_code) and (
            verify_totp(active_secret, clean_code) or settings_store.consume_recovery_code(clean_code)
        )
        if not valid:
            raise HTTPException(
                status_code=400,
                detail={"error": {"code": "INVALID_MFA_CODE", "message": "已开启 MFA，请输入正确的 6 位动态码或恢复码"}},
            )


def require_admin_step_up(request: Request) -> dict[str, Any]:
    """要求管理员已登录且通过高敏二次校验（5 分钟内 sudo Cookie 或请求头即时校验）。"""
    admin = require_admin(request)
    if has_valid_admin_sudo(request):
        return admin

    hdr_pwd = request.headers.get("x-admin-password") or ""
    hdr_mfa = request.headers.get("x-admin-mfa-code") or ""
    if hdr_pwd:
        verify_step_up_credentials(hdr_pwd, hdr_mfa)
        return admin

    s = settings_store.ensure_loaded()
    mfa_enabled = bool(s["auth"].get("mfa_enabled", False))
    raise HTTPException(
        status_code=403,
        detail={
            "error": {
                "code": "STEP_UP_REQUIRED",
                "mfa_enabled": mfa_enabled,
                "message": (
                    "该操作涉及敏感变更，请验证管理员密码与 6 位 MFA 动态码"
                    if mfa_enabled
                    else "该操作涉及敏感变更，请验证管理员密码"
                ),
            }
        },
    )


def get_authenticated_admin(request: Request) -> dict[str, Any] | None:
    raw = request.cookies.get(ADMIN_SESSION_COOKIE) or extract_bearer_or_access_token(request.headers)
    payload = verify_session_token(raw, cfg_mod.boot_config.app_secret)
    if not payload or payload.get("kind") != "admin":
        return None
    s = settings_store.ensure_loaded()
    if int(payload.get("sv") or 0) != int(s["auth"].get("session_version") or 1):
        return None
    return payload


def require_admin(request: Request) -> dict[str, Any]:
    admin = get_authenticated_admin(request)
    if not admin:
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "ADMIN_UNAUTHORIZED", "message": "请先登录管理后台"}},
        )
    return admin
