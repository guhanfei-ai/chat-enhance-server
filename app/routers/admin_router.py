"""Web 管理后台控制面 API（登录、改密、MFA、setting.json 热配置、通道管理）。"""
from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import config as cfg_mod
from ..auth import (
    ADMIN_MFA_TRUST_COOKIE,
    ADMIN_SESSION_COOKIE,
    ADMIN_SUDO_COOKIE,
    ADMIN_SUDO_TTL_SECONDS,
    get_authenticated_admin,
    has_valid_mfa_daily_trust,
    issue_admin_session,
    issue_admin_sudo_token,
    issue_mfa_challenge_token,
    issue_mfa_daily_trust_token,
    require_admin,
    require_admin_step_up,
    verify_mfa_challenge_token,
    verify_step_up_credentials,
)
from ..crypto_utils import (
    build_otpauth_uri,
    build_qr_svg_data_uri,
    generate_recovery_codes,
    generate_totp_secret,
    verify_totp,
)
from ..db import db
from ..services import (
    asr_service,
    channel_service as ch_svc,
    mcp_service as mcp_svc,
    migration_service as mig_svc,
    tts_service,
)
from ..settings_store import settings_store

router = APIRouter(prefix="/api/admin", tags=["admin"])


class LoginIn(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class MfaLoginVerifyIn(BaseModel):
    challenge_token: str = Field(..., min_length=8)
    code: str = Field(..., min_length=6, max_length=32)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=6, max_length=128)


class MfaEnableIn(BaseModel):
    code: str = Field(..., min_length=6, max_length=16)


class MfaDisableIn(BaseModel):
    password: str = Field(default="", max_length=128)
    code: str = Field(default="", max_length=32)
    app_secret: str = Field(default="", max_length=256)


class MfaPolicyIn(BaseModel):
    mfa_policy: str = Field(..., pattern="^(every_login|daily_first)$")


class StepUpIn(BaseModel):
    password: str = Field(..., min_length=1, max_length=128)
    code: str = Field(default="", max_length=32)


class ChannelCreateIn(BaseModel):
    channel_id: str | None = Field(default=None, max_length=16)
    alias: str | None = Field(default=None, max_length=32)
    name: str = Field(..., min_length=1, max_length=64)
    note: str = Field(default="", max_length=300)
    sync_enabled: bool = True
    asr_enabled: bool = True
    tts_enabled: bool = True
    asr_allowed_models: list[str] | None = None
    asr_model: str | None = None
    tts_allowed_voices: list[str] | None = None
    tts_voice: str | None = None
    tts_rate: float = Field(default=1.0, ge=0.5, le=2.0)
    max_devices: int | None = Field(default=None, ge=0, le=50)
    daily_asr_limit: int | None = Field(default=None, ge=0, le=100000)
    daily_tts_limit: int | None = Field(default=None, ge=0, le=100000)


class MigrationMysqlIn(BaseModel):
    host: str = Field(default="", max_length=255)
    port: int = Field(default=3306, ge=1, le=65535)
    user: str = Field(default="", max_length=128)
    password: str = Field(default="", max_length=256)
    database: str = Field(default="", max_length=128)
    use_env_mysql: bool = False
    fallback_env_password: bool = False
    overwrite_target: bool = False
    backup_existing_sqlite: bool = True
    auto_update_env: bool = False


class MigrationCosIn(BaseModel):
    region: str = Field(default="ap-shanghai", max_length=64)
    bucket: str = Field(default="", max_length=128)
    secret_id: str = Field(default="", max_length=256)
    secret_key: str = Field(default="", max_length=256)
    endpoint: str = Field(default="", max_length=255)
    prefix: str = Field(default="/objects", max_length=128)
    fallback_env_credentials: bool = True
    overwrite_existing: bool = False
    auto_update_env: bool = False


class McpPatchIn(BaseModel):
    enabled: bool | None = None
    enabled_tools: list[str] | None = None
    token_ttl_days: int | None = Field(default=None, ge=0, le=3650)
    token_expires_at: str | None = Field(default=None, max_length=64)


class McpTokenRotateIn(BaseModel):
    token_ttl_days: int | None = Field(default=None, ge=0, le=3650)
    token_expires_at: str | None = Field(default=None, max_length=64)


class McpTokenCustomIn(BaseModel):
    token: str = Field(..., min_length=16, max_length=256)
    token_ttl_days: int | None = Field(default=None, ge=0, le=3650)
    token_expires_at: str | None = Field(default=None, max_length=64)


class ChannelPatchIn(BaseModel):
    alias: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, min_length=1, max_length=64)
    note: str | None = Field(default=None, max_length=300)
    is_active: bool | None = None
    sync_enabled: bool | None = None
    asr_enabled: bool | None = None
    tts_enabled: bool | None = None
    asr_allowed_models: list[str] | None = None
    asr_model: str | None = None
    tts_allowed_voices: list[str] | None = None
    tts_voice: str | None = None
    tts_rate: float | None = Field(default=None, ge=0.5, le=2.0)
    max_devices: int | None = Field(default=None, ge=0, le=50)
    daily_asr_limit: int | None = Field(default=None, ge=0, le=100000)
    daily_tts_limit: int | None = Field(default=None, ge=0, le=100000)


def _origin_base(request: Request) -> str:
    configured = settings_store.ensure_loaded()["site"].get("public_base_url") or ""
    if configured:
        return configured.rstrip("/")
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("host") or request.url.netloc or f"127.0.0.1:{cfg_mod.boot_config.port}").strip()
    return f"{proto}://{host}"


def _set_admin_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=ADMIN_SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=86400 * 7,
        path="/",
    )


def _raise_channel_err(exc: Exception) -> None:
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail={"error": {"code": "FORBIDDEN", "message": str(exc)}})
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail={"error": {"code": "NOT_FOUND", "message": str(exc)}})
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_PARAM", "message": str(exc)}})
    raise exc


# ---------------- Auth & MFA ----------------

@router.get("/auth/status")
async def auth_status(request: Request) -> dict[str, Any]:
    s = settings_store.ensure_loaded()
    admin = get_authenticated_admin(request)
    cfg = cfg_mod.boot_config
    return {
        "authenticated": admin is not None,
        "username": s["auth"]["username"],
        "server_name": s["site"]["server_name"],
        "is_default_password": bool(s["auth"].get("is_default_password", False)) if admin else False,
        "mfa_enabled": bool(s["auth"].get("mfa_enabled", False)),
        "runtime": {
            "db_engine": db.engine,
            "host": cfg.host,
            "port": cfg.port,
            "settings_file": cfg.settings_file.name,
        },
    }


@router.post("/auth/login")
async def admin_login(body: LoginIn, request: Request, response: Response) -> dict[str, Any]:
    if not settings_store.verify_admin_password(body.username, body.password):
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "INVALID_CREDENTIALS", "message": "用户名或密码错误"}},
        )
    s = settings_store.ensure_loaded()
    mfa_enabled, _, _ = settings_store.get_mfa_secrets()
    mfa_policy = str(s["auth"].get("mfa_policy") or "every_login")
    if mfa_enabled:
        if not (mfa_policy == "daily_first" and has_valid_mfa_daily_trust(request)):
            return {
                "ok": True,
                "mfa_required": True,
                "challenge_token": issue_mfa_challenge_token(),
            }
    token = issue_admin_session()
    _set_admin_cookie(response, token)
    return {
        "ok": True,
        "mfa_required": False,
        "token": token,
        "is_default_password": bool(s["auth"].get("is_default_password", False)),
    }


@router.post("/auth/mfa/verify")
async def admin_mfa_verify(body: MfaLoginVerifyIn, response: Response) -> dict[str, Any]:
    if not verify_mfa_challenge_token(body.challenge_token):
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "INVALID_CHALLENGE", "message": "二次验证会话已过期，请重新登录"}},
        )
    mfa_enabled, active_secret, _ = settings_store.get_mfa_secrets()
    if not mfa_enabled or not active_secret:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "MFA_NOT_ENABLED", "message": "当前未开启 MFA"}},
        )
    valid = verify_totp(active_secret, body.code) or settings_store.consume_recovery_code(body.code)
    if not valid:
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "INVALID_MFA_CODE", "message": "动态验证码或恢复码不正确"}},
        )
    token = issue_admin_session()
    _set_admin_cookie(response, token)
    response.set_cookie(
        key=ADMIN_MFA_TRUST_COOKIE,
        value=issue_mfa_daily_trust_token(),
        httponly=True,
        samesite="lax",
        max_age=86400,
        path="/",
    )
    s = settings_store.ensure_loaded()
    return {
        "ok": True,
        "token": token,
        "is_default_password": bool(s["auth"].get("is_default_password", False)),
    }


@router.post("/auth/logout")
async def admin_logout(response: Response) -> dict[str, Any]:
    response.delete_cookie(ADMIN_SESSION_COOKIE, path="/")
    response.delete_cookie(ADMIN_SUDO_COOKIE, path="/")
    return {"ok": True}


@router.post("/auth/step-up")
async def admin_step_up(body: StepUpIn, request: Request, response: Response) -> dict[str, Any]:
    require_admin(request)
    verify_step_up_credentials(body.password, body.code)
    sudo_tok = issue_admin_sudo_token(ADMIN_SUDO_TTL_SECONDS)
    response.set_cookie(
        key=ADMIN_SUDO_COOKIE,
        value=sudo_tok,
        httponly=True,
        samesite="lax",
        max_age=ADMIN_SUDO_TTL_SECONDS,
        path="/",
    )
    return {"ok": True, "ttl_seconds": ADMIN_SUDO_TTL_SECONDS}


@router.post("/auth/password")
async def admin_change_password(body: PasswordChangeIn, request: Request, response: Response) -> dict[str, Any]:
    require_admin(request)
    # 若已绑定 MFA，修改管理员密码前必须通过高敏二次确认（密码 + 动态码/恢复码）
    if settings_store.get_mfa_secrets()[0]:
        require_admin_step_up(request)
    try:
        settings_store.change_admin_password(body.current_password, body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "PASSWORD_ERROR", "message": str(exc)}})
    new_token = issue_admin_session()
    _set_admin_cookie(response, new_token)
    response.delete_cookie(ADMIN_SUDO_COOKIE, path="/")
    return {"ok": True, "token": new_token}


@router.post("/auth/mfa/setup")
async def admin_mfa_setup(request: Request) -> dict[str, Any]:
    require_admin(request)
    secret_b32 = generate_totp_secret()
    settings_store.start_mfa_setup(secret_b32)
    s = settings_store.ensure_loaded()
    uri = build_otpauth_uri(
        secret_b32,
        account=s["auth"]["username"],
        issuer=s["site"]["server_name"] or "Chat Enhance Server",
    )
    return {
        "ok": True,
        "secret": secret_b32,
        "otpauth_uri": uri,
        "qr_svg_data_uri": build_qr_svg_data_uri(uri),
    }


@router.post("/auth/mfa/enable")
async def admin_mfa_enable(body: MfaEnableIn, request: Request) -> dict[str, Any]:
    require_admin(request)
    _, _, pending_secret = settings_store.get_mfa_secrets()
    if not pending_secret:
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "MFA_NO_PENDING", "message": "请先生成 MFA 绑定密钥"}},
        )
    if not verify_totp(pending_secret, body.code):
        raise HTTPException(
            status_code=400,
            detail={"error": {"code": "INVALID_MFA_CODE", "message": "6 位动态验证码不正确，请检查设备时间后重试"}},
        )
    recovery_codes = generate_recovery_codes(8)
    settings_store.enable_mfa(pending_secret, recovery_codes)
    return {"ok": True, "mfa_enabled": True, "recovery_codes": recovery_codes}


def _verify_mfa_disable_or_reset(body: MfaDisableIn) -> None:
    """校验关闭/重置 MFA 的合法权限：常规（密码 + 动态码/恢复码）或紧急强制（粘贴 .env 的 APP_SECRET）。"""
    app_sec = (body.app_secret or "").strip()
    if app_sec:
        expected = cfg_mod.boot_config.app_secret
        if not expected or not hmac.compare_digest(app_sec, expected):
            raise HTTPException(
                status_code=401,
                detail={"error": {"code": "INVALID_APP_SECRET", "message": "APP_SECRET 不匹配，请从服务器 .env 中核对后粘贴"}},
            )
        return

    s = settings_store.ensure_loaded()
    if not body.password or not settings_store.verify_admin_password(s["auth"]["username"], body.password):
        raise HTTPException(status_code=401, detail={"error": {"code": "INVALID_CREDENTIALS", "message": "管理员密码不正确"}})
    mfa_enabled, active_secret, _ = settings_store.get_mfa_secrets()
    if mfa_enabled:
        valid = bool(body.code) and (verify_totp(active_secret, body.code) or settings_store.consume_recovery_code(body.code))
        if not valid:
            raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_MFA_CODE", "message": "动态码或恢复码不正确"}})


@router.patch("/auth/mfa/policy")
async def admin_mfa_policy(body: MfaPolicyIn, request: Request) -> dict[str, Any]:
    require_admin(request)
    require_admin_step_up(request)
    try:
        saved = settings_store.set_mfa_policy(body.mfa_policy)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_PARAM", "message": str(exc)}})
    return {"ok": True, "mfa_policy": saved}


@router.post("/auth/mfa/disable")
async def admin_mfa_disable(body: MfaDisableIn, request: Request, response: Response) -> dict[str, Any]:
    require_admin(request)
    mfa_enabled, _, _ = settings_store.get_mfa_secrets()
    if not mfa_enabled:
        return {"ok": True, "mfa_enabled": False}
    _verify_mfa_disable_or_reset(body)
    settings_store.disable_mfa()
    response.delete_cookie(ADMIN_MFA_TRUST_COOKIE, path="/")
    response.delete_cookie(ADMIN_SUDO_COOKIE, path="/")
    return {"ok": True, "mfa_enabled": False}


@router.post("/auth/mfa/reset")
async def admin_mfa_reset(body: MfaDisableIn, request: Request, response: Response) -> dict[str, Any]:
    require_admin(request)
    mfa_enabled, _, _ = settings_store.get_mfa_secrets()
    if mfa_enabled:
        _verify_mfa_disable_or_reset(body)
        settings_store.disable_mfa()
    response.delete_cookie(ADMIN_MFA_TRUST_COOKIE, path="/")
    response.delete_cookie(ADMIN_SUDO_COOKIE, path="/")
    secret_b32 = generate_totp_secret()
    settings_store.start_mfa_setup(secret_b32)
    s = settings_store.ensure_loaded()
    uri = build_otpauth_uri(
        secret_b32,
        account=s["auth"]["username"],
        issuer=s["site"]["server_name"] or "Chat Enhance Server",
    )
    return {
        "ok": True,
        "mfa_enabled": False,
        "secret": secret_b32,
        "otpauth_uri": uri,
        "qr_svg_data_uri": build_qr_svg_data_uri(uri),
    }


# ---------------- Settings (setting.json) & Catalog ----------------

@router.get("/settings")
async def get_settings(request: Request) -> dict[str, Any]:
    require_admin(request)
    cfg = cfg_mod.boot_config
    return {
        "ok": True,
        "settings": settings_store.get_public_admin_view(),
        "runtime": {
            "host": cfg.host,
            "port": cfg.port,
            "db_engine": db.engine,
            "data_dir": str(cfg.data_dir),
            "logs_dir": str(cfg.logs_dir),
            "settings_file": str(cfg.settings_file),
            "mysql_enabled": cfg.use_mysql,
        },
    }


@router.patch("/settings")
async def patch_settings(patch: dict[str, Any], request: Request) -> dict[str, Any]:
    require_admin(request)
    updated = settings_store.update_from_admin(patch)
    # 同步 default 主通道的默认 ASR/TTS 选项
    voice = updated.get("voice") or {}
    try:
        await ch_svc.update_channel(
            ch_svc.OWNER_CHANNEL_ID,
            {
                "asr_model": voice.get("default_asr_model"),
                "tts_voice": voice.get("default_tts_voice"),
                "tts_rate": voice.get("default_tts_rate"),
            },
        )
    except Exception:
        pass
    return {"ok": True, "settings": updated}


@router.get("/catalog")
async def get_catalog(request: Request) -> dict[str, Any]:
    require_admin(request)
    return {
        "ok": True,
        "asr": asr_service.build_owner_asr_settings_payload(),
        "tts": tts_service.build_owner_tts_settings_payload(),
    }


# ---------------- Channels Management ----------------

@router.get("/channels")
async def admin_list_channels(request: Request) -> dict[str, Any]:
    require_admin(request)
    items = await ch_svc.list_channels(origin_base=_origin_base(request))
    return {"ok": True, "items": items}


@router.post("/channels", status_code=201)
async def admin_create_channel(body: ChannelCreateIn, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        item = await ch_svc.create_channel(body.model_dump(), origin_base=_origin_base(request))
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True, "item": item}


@router.patch("/channels/{id_or_alias}")
async def admin_update_channel(id_or_alias: str, body: ChannelPatchIn, request: Request) -> dict[str, Any]:
    require_admin(request)
    patch = body.model_dump(exclude_unset=True)
    try:
        item = await ch_svc.update_channel(id_or_alias, patch, origin_base=_origin_base(request))
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True, "item": item}


@router.post("/channels/{id_or_alias}/rotate-token")
async def admin_rotate_token(id_or_alias: str, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        item = await ch_svc.rotate_channel_token(id_or_alias, origin_base=_origin_base(request))
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True, "item": item}


@router.post("/channels/{id_or_alias}/rotate-activation-code")
async def admin_rotate_activation_code(id_or_alias: str, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        item = await ch_svc.rotate_activation_code(id_or_alias, origin_base=_origin_base(request))
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True, "item": item}


@router.get("/channels/{id_or_alias}/devices")
async def admin_list_devices(id_or_alias: str, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        items = await ch_svc.list_channel_devices(id_or_alias)
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True, "items": items}


@router.delete("/channels/{id_or_alias}/devices/{device_row_id}")
async def admin_delete_device(id_or_alias: str, device_row_id: int, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        await ch_svc.remove_channel_device(id_or_alias, device_row_id)
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True}


@router.post("/channels/{id_or_alias}/lock")
async def admin_lock_channel(id_or_alias: str, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        item = await ch_svc.set_channel_locked(id_or_alias, True, origin_base=_origin_base(request))
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True, "item": item}


@router.post("/channels/{id_or_alias}/unlock")
async def admin_unlock_channel(
    id_or_alias: str,
    request: Request,
    body: StepUpIn | None = None,
) -> dict[str, Any]:
    require_admin(request)
    pwd = (body.password if body else "") or (request.headers.get("x-admin-password") or "")
    code = (body.code if body else "") or (request.headers.get("x-admin-mfa-code") or "")
    if not pwd:
        mfa_enabled = settings_store.get_mfa_secrets()[0]
        raise HTTPException(
            status_code=403,
            detail={
                "error": {
                    "code": "STEP_UP_REQUIRED",
                    "mfa_enabled": mfa_enabled,
                    "message": "解锁通道需要验证管理员密码与 MFA 动态码" if mfa_enabled else "解锁通道需要验证管理员密码",
                }
            },
        )
    verify_step_up_credentials(pwd, code)
    try:
        item = await ch_svc.set_channel_locked(id_or_alias, False, origin_base=_origin_base(request))
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True, "item": item}


@router.delete("/channels/{id_or_alias}")
async def admin_delete_channel(id_or_alias: str, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        await ch_svc.soft_delete_channel(id_or_alias)
    except Exception as exc:
        _raise_channel_err(exc)
    return {"ok": True}


# ---------------- Data Migration (SQLite <-> MySQL) ----------------

@router.get("/migration/status")
async def admin_migration_status(request: Request) -> dict[str, Any]:
    require_admin(request)
    return {"ok": True, **(await mig_svc.get_migration_status())}


@router.post("/migration/test-mysql")
async def admin_migration_test_mysql(body: MigrationMysqlIn, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        return await mig_svc.test_mysql_connection(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "MYSQL_CONNECT_FAILED", "message": str(exc)}})


@router.post("/migration/to-mysql")
async def admin_migrate_to_mysql(body: MigrationMysqlIn, request: Request) -> dict[str, Any]:
    require_admin_step_up(request)
    try:
        return await mig_svc.migrate_sqlite_to_mysql(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "MIGRATION_ERROR", "message": str(exc)}})
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail={"error": {"code": "MIGRATION_VERIFY_FAILED", "message": str(exc)}})


@router.post("/migration/to-sqlite")
async def admin_migrate_to_sqlite(body: MigrationMysqlIn, request: Request) -> dict[str, Any]:
    require_admin_step_up(request)
    try:
        return await mig_svc.migrate_mysql_to_sqlite(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "MIGRATION_ERROR", "message": str(exc)}})
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail={"error": {"code": "MIGRATION_VERIFY_FAILED", "message": str(exc)}})


@router.post("/migration/test-cos")
async def admin_migration_test_cos(body: MigrationCosIn, request: Request) -> dict[str, Any]:
    require_admin(request)
    try:
        return await mig_svc.test_cos_connection(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "COS_CONNECT_FAILED", "message": str(exc)}})


@router.post("/migration/to-cos")
async def admin_migrate_to_cos(body: MigrationCosIn, request: Request) -> dict[str, Any]:
    require_admin_step_up(request)
    try:
        return await mig_svc.migrate_local_to_cos(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "MIGRATION_ERROR", "message": str(exc)}})


@router.post("/migration/from-cos")
async def admin_migrate_from_cos(body: MigrationCosIn, request: Request) -> dict[str, Any]:
    require_admin_step_up(request)
    try:
        return await mig_svc.migrate_cos_to_local(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "MIGRATION_ERROR", "message": str(exc)}})


# ---------------- Built-in MCP Server (懒人模式) ----------------

@router.get("/mcp")
async def admin_get_mcp(request: Request) -> dict[str, Any]:
    require_admin(request)
    return mcp_svc.get_admin_mcp_payload(_origin_base(request))


@router.patch("/mcp")
async def admin_patch_mcp(body: McpPatchIn, request: Request) -> dict[str, Any]:
    require_admin_step_up(request)
    try:
        settings_store.update_mcp_config(
            enabled=body.enabled,
            enabled_tools=body.enabled_tools,
            allowed_tool_names=mcp_svc.MCP_TOOL_NAMES,
            token_ttl_days=body.token_ttl_days,
            token_expires_at=body.token_expires_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_PARAM", "message": str(exc)}})
    return mcp_svc.get_admin_mcp_payload(_origin_base(request))


@router.post("/mcp/token/rotate")
async def admin_rotate_mcp_token(body: McpTokenRotateIn, request: Request) -> dict[str, Any]:
    require_admin_step_up(request)
    try:
        settings_store.rotate_mcp_token(
            ttl_days=body.token_ttl_days,
            custom_expires_at=body.token_expires_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_PARAM", "message": str(exc)}})
    return mcp_svc.get_admin_mcp_payload(_origin_base(request))


@router.post("/mcp/token/custom")
async def admin_custom_mcp_token(body: McpTokenCustomIn, request: Request) -> dict[str, Any]:
    require_admin_step_up(request)
    try:
        settings_store.set_custom_mcp_token(
            body.token,
            ttl_days=body.token_ttl_days,
            custom_expires_at=body.token_expires_at,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_PARAM", "message": str(exc)}})
    return mcp_svc.get_admin_mcp_payload(_origin_base(request))


@router.delete("/mcp/token/history")
async def admin_clear_mcp_token_history(request: Request) -> dict[str, Any]:
    require_admin_step_up(request)
    settings_store.clear_mcp_token_history()
    return mcp_svc.get_admin_mcp_payload(_origin_base(request))
