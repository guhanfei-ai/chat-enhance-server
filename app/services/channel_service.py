"""通道制控制面与鉴权服务（000=default 主通道 + 001~999 物理隔离通道，支持编号与别名双解析）。"""
from __future__ import annotations

import json
import re
import secrets
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from .. import config as cfg_mod
from ..crypto_utils import decrypt_text, encrypt_text, mask_secret, sha256_hex
from ..db import db
from ..settings_store import DEFAULT_ASR_MODEL, DEFAULT_TTS_RATE, DEFAULT_TTS_VOICE, settings_store
from .asr_service import ASR_MODEL_BY_ID
from .tts_service import clamp_rate, enrich_voice_option, resolve_voice_spec

OWNER_CHANNEL_ID = "000"
OWNER_CHANNEL_ALIAS = "default"
CHANNEL_ID_RE = re.compile(r"^[0-9]{3}$")
CHANNEL_ALIAS_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_RESERVED_ALIASES = {"activate", "admin", "health", "healthz", "api", "sync", "asr", "tts"}

ACTIVATION_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
ACTIVATION_CODE_LEN = 16
MAX_ALLOWED_CHOICES = 3
_ACTIVATE_FAIL_WINDOW_SEC = 60.0
_ACTIVATE_MAX_FAILS_PER_WINDOW = 10
_activate_fail_buckets: dict[str, deque[float]] = {}
_CN_TZ = timezone(timedelta(hours=8))


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today_str() -> str:
    return datetime.now(_CN_TZ).strftime("%Y-%m-%d")


def _secret() -> str:
    return cfg_mod.boot_config.app_secret


def _generate_channel_token(channel_id: str) -> str:
    return f"ch{channel_id}_{secrets.token_hex(20)}"


def _generate_activation_code() -> str:
    return "".join(secrets.choice(ACTIVATION_ALPHABET) for _ in range(ACTIVATION_CODE_LEN))


def format_activation_code(raw16: str) -> str:
    clean = normalize_activation_code(raw16)
    if len(clean) != ACTIVATION_CODE_LEN:
        return raw16
    return f"{clean[0:4]}-{clean[4:8]}-{clean[8:12]}-{clean[12:16]}"


def normalize_activation_code(raw: str) -> str:
    return "".join(ch for ch in (raw or "").upper() if ch in ACTIVATION_ALPHABET)


def _validate_alias(alias: str | None) -> str | None:
    if alias is None:
        return None
    clean = alias.strip().lower()
    if not clean:
        return None
    if clean in _RESERVED_ALIASES:
        raise ValueError(f"别名 {clean} 为系统保留字")
    if CHANNEL_ID_RE.fullmatch(clean):
        raise ValueError("通道别名不能为纯 3 位数字")
    if not CHANNEL_ALIAS_RE.fullmatch(clean):
        raise ValueError("通道别名需为 2~32 位小写字母、数字或连字符，且以字母开头")
    return clean


def _parse_str_list(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        parsed = json.loads(str(raw))
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except Exception:
        pass
    return []


def _normalize_asr_whitelist(allowed: list[str] | None, current_model: str | None, *, unlimited: bool = False) -> tuple[list[str], str]:
    valid_all = list(ASR_MODEL_BY_ID.keys())
    if unlimited:
        chosen = (current_model or DEFAULT_ASR_MODEL).strip()
        if chosen not in ASR_MODEL_BY_ID:
            chosen = DEFAULT_ASR_MODEL
        return valid_all, chosen

    cleaned: list[str] = []
    for m in allowed or []:
        mid = str(m).strip()
        if mid in ASR_MODEL_BY_ID and mid not in cleaned:
            cleaned.append(mid)
    if not cleaned:
        fallback = (current_model or "").strip()
        cleaned = [fallback if fallback in ASR_MODEL_BY_ID else DEFAULT_ASR_MODEL]
    cleaned = cleaned[:MAX_ALLOWED_CHOICES]
    chosen = (current_model or cleaned[0]).strip()
    if chosen not in cleaned:
        chosen = cleaned[0]
    return cleaned, chosen


def _normalize_tts_whitelist(allowed: list[str] | None, current_voice: str | None, *, unlimited: bool = False) -> tuple[list[str], str]:
    if unlimited:
        chosen = (current_voice or DEFAULT_TTS_VOICE).strip()
        if resolve_voice_spec(chosen) is None:
            chosen = DEFAULT_TTS_VOICE
        cleaned = [chosen]
        return cleaned, chosen

    cleaned: list[str] = []
    for v in allowed or []:
        vid = str(v).strip()
        if resolve_voice_spec(vid) is not None and vid not in cleaned:
            cleaned.append(vid)
    if not cleaned:
        fallback = (current_voice or "").strip()
        cleaned = [fallback if resolve_voice_spec(fallback) else DEFAULT_TTS_VOICE]
    cleaned = cleaned[:MAX_ALLOWED_CHOICES]
    chosen = (current_voice or cleaned[0]).strip()
    if chosen not in cleaned:
        chosen = cleaned[0]
    return cleaned, chosen


async def ensure_default_channel() -> dict[str, Any]:
    """确保 000（固定别名 default）主通道存在。"""
    existing = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (OWNER_CHANNEL_ID,))
    env_tok = cfg_mod.boot_config.default_channel_token
    if existing is not None:
        if env_tok:
            tok_hash = sha256_hex(env_tok)
            if existing.get("token_hash") != tok_hash:
                await db.execute(
                    """UPDATE channels
                       SET token_hash=%s, token_preview=%s, token_ciphertext=%s, is_active=1, is_delete=0, updated_at=%s
                       WHERE channel_id=%s""",
                    (
                        tok_hash,
                        mask_secret(env_tok),
                        encrypt_text(env_tok, _secret(), purpose="channel_token"),
                        _utc_iso(),
                        OWNER_CHANNEL_ID,
                    ),
                )
                existing = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (OWNER_CHANNEL_ID,))
        return existing  # type: ignore[return-value]

    raw_token = env_tok or _generate_channel_token(OWNER_CHANNEL_ID)
    raw_act = _generate_activation_code()
    now = _utc_iso()
    s = settings_store.ensure_loaded()
    default_asr = str(s["voice"].get("default_asr_model") or DEFAULT_ASR_MODEL)
    default_tts = str(s["voice"].get("default_tts_voice") or DEFAULT_TTS_VOICE)
    default_rate = clamp_rate(s["voice"].get("default_tts_rate"))

    await db.execute(
        """INSERT INTO channels
           (channel_id, alias, name, note, token_hash, token_preview, token_ciphertext,
            activation_code_hash, activation_code_ciphertext,
            is_owner, is_active, sync_enabled, asr_enabled, tts_enabled,
            asr_allowed_models_json, asr_model, tts_allowed_voices_json, tts_voice, tts_rate,
            max_devices, daily_asr_limit, daily_tts_limit, is_delete, created_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 1, 1, 1, 1, 1, %s, %s, %s, %s, %s, 0, 0, 0, 0, %s, %s)""",
        (
            OWNER_CHANNEL_ID,
            OWNER_CHANNEL_ALIAS,
            "默认通道",
            "系统默认主通道（编号 000 不可变，初始别名 default 可随时修改）",
            sha256_hex(raw_token),
            mask_secret(raw_token),
            encrypt_text(raw_token, _secret(), purpose="channel_token"),
            sha256_hex(raw_act),
            encrypt_text(raw_act, _secret(), purpose="channel_activation"),
            json.dumps(list(ASR_MODEL_BY_ID.keys()), ensure_ascii=False),
            default_asr,
            json.dumps([default_tts], ensure_ascii=False),
            default_tts,
            default_rate,
            now,
            now,
        ),
    )
    row = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (OWNER_CHANNEL_ID,))
    assert row is not None
    return row


async def resolve_channel_row(id_or_alias: str) -> dict[str, Any] | None:
    """支持通过通道编号（000~999）或通道别名（default / custom）查找有效通道。"""
    key = (id_or_alias or "").strip()
    if not key:
        return None
    if CHANNEL_ID_RE.fullmatch(key):
        return await db.fetch_one(
            "SELECT * FROM channels WHERE channel_id = %s AND is_delete = 0",
            (key,),
        )
    return await db.fetch_one(
        "SELECT * FROM channels WHERE alias = %s AND is_delete = 0",
        (key.lower(),),
    )


def serialize_channel(
    row: dict[str, Any],
    *,
    include_secrets: bool = False,
    today_usage: dict[str, Any] | None = None,
    device_count: int = 0,
    origin_base: str = "",
) -> dict[str, Any]:
    cid = str(row["channel_id"])
    alias = row.get("alias") or None
    is_owner = bool(int(row.get("is_owner") or 0)) or cid == OWNER_CHANNEL_ID

    asr_allowed = _parse_str_list(row.get("asr_allowed_models_json"))
    asr_model = str(row.get("asr_model") or DEFAULT_ASR_MODEL)
    if is_owner:
        asr_allowed = list(ASR_MODEL_BY_ID.keys())
        if asr_model not in ASR_MODEL_BY_ID:
            asr_model = DEFAULT_ASR_MODEL
    else:
        if not asr_allowed:
            asr_allowed = [asr_model if asr_model in ASR_MODEL_BY_ID else DEFAULT_ASR_MODEL]
        if asr_model not in asr_allowed:
            asr_model = asr_allowed[0]

    tts_allowed = _parse_str_list(row.get("tts_allowed_voices_json"))
    tts_voice = str(row.get("tts_voice") or DEFAULT_TTS_VOICE)
    if not tts_allowed:
        tts_allowed = [tts_voice if resolve_voice_spec(tts_voice) else DEFAULT_TTS_VOICE]
    if not is_owner and tts_voice not in tts_allowed:
        tts_voice = tts_allowed[0]

    asr_options = [ASR_MODEL_BY_ID[m] for m in asr_allowed if m in ASR_MODEL_BY_ID]
    tts_options = [enrich_voice_option(spec) for v in tts_allowed if (spec := resolve_voice_spec(v))]

    raw_token = decrypt_text(row.get("token_ciphertext"), _secret(), purpose="channel_token") if include_secrets else None
    raw_act = decrypt_text(row.get("activation_code_ciphertext"), _secret(), purpose="channel_activation") if include_secrets else None

    base = (origin_base or settings_store.ensure_loaded()["site"].get("public_base_url") or "").rstrip("/")
    path_key = alias or cid
    prefix = f"{base}/api/channel/{path_key}" if base else f"/api/channel/{path_key}"

    return {
        "id": int(row["id"]),
        "channel_id": cid,
        "alias": alias,
        "name": str(row["name"]),
        "note": str(row.get("note") or ""),
        "is_owner": is_owner,
        "deletable": not is_owner,
        "is_active": bool(int(row.get("is_active") or 0)),
        "is_locked": True if is_owner else bool(int(row.get("is_locked") or 0)),
        "token_preview": str(row.get("token_preview") or ""),
        "token": raw_token,
        "activation_code": format_activation_code(raw_act) if raw_act else None,
        "capabilities": {
            "sync": bool(int(row.get("sync_enabled") or 0)),
            "asr": bool(int(row.get("asr_enabled") or 0)),
            "tts": bool(int(row.get("tts_enabled") or 0)),
        },
        "asr": {
            "model": asr_model,
            "allowed_models": asr_allowed,
            "locked": (not is_owner) and len(asr_allowed) <= 1,
            "options": asr_options,
        },
        "tts": {
            "voice": tts_voice,
            "rate": clamp_rate(row.get("tts_rate")),
            "allowed_voices": tts_allowed,
            "locked": (not is_owner) and len(tts_allowed) <= 1,
            "options": tts_options,
        },
        "limits": {
            "max_devices": int(row.get("max_devices") or 0),
            "daily_asr_limit": int(row.get("daily_asr_limit") or 0),
            "daily_tts_limit": int(row.get("daily_tts_limit") or 0),
        },
        "stats": {
            "device_count": device_count,
            "today_asr_count": int((today_usage or {}).get("asr_count") or 0),
            "today_tts_count": int((today_usage or {}).get("tts_count") or 0),
            "today_tts_chars": int((today_usage or {}).get("tts_chars") or 0),
        },
        "endpoints": {
            "base": prefix,
            "sync": f"{prefix}/sync",
            "asr_settings": f"{prefix}/asr/settings",
            "asr_stream": f"{prefix}/asr/stream",
            "tts_settings": f"{prefix}/tts/settings",
            "tts_synthesize": f"{prefix}/tts/synthesize",
            "manifest": f"{prefix}/manifest",
        },
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


async def list_channels(*, origin_base: str = "") -> list[dict[str, Any]]:
    await ensure_default_channel()
    rows = await db.fetch_all("SELECT * FROM channels WHERE is_delete = 0 ORDER BY channel_id ASC")
    today = _today_str()
    usage_rows = await db.fetch_all("SELECT * FROM channel_daily_usage WHERE usage_date = %s", (today,))
    usage_map = {str(r["channel_id"]): r for r in usage_rows}
    dev_rows = await db.fetch_all(
        "SELECT channel_id, COUNT(*) AS cnt FROM channel_devices WHERE is_delete = 0 GROUP BY channel_id"
    )
    dev_map = {str(r["channel_id"]): int(r["cnt"] or 0) for r in dev_rows}
    return [
        serialize_channel(
            r,
            include_secrets=True,
            today_usage=usage_map.get(str(r["channel_id"])),
            device_count=dev_map.get(str(r["channel_id"]), 0),
            origin_base=origin_base,
        )
        for r in rows
    ]


async def _pick_next_channel_id() -> str:
    rows = await db.fetch_all("SELECT channel_id FROM channels")
    used = {str(r["channel_id"]) for r in rows}
    for num in range(1, 1000):
        cand = f"{num:03d}"
        if cand not in used:
            return cand
    raise ValueError("通道编号 001~999 已全部用尽")


async def create_channel(payload: dict[str, Any], *, origin_base: str = "") -> dict[str, Any]:
    await ensure_default_channel()
    raw_cid = (payload.get("channel_id") or "").strip()
    if raw_cid:
        if raw_cid == OWNER_CHANNEL_ID:
            raise PermissionError("000 为系统默认主通道编号，不可重复创建")
        if not CHANNEL_ID_RE.fullmatch(raw_cid):
            raise ValueError("通道编号必须为 001~999 的三位数字")
        dup = await db.fetch_one("SELECT id FROM channels WHERE channel_id = %s", (raw_cid,))
        if dup:
            raise ValueError(f"通道编号 {raw_cid} 已存在")
        cid = raw_cid
    else:
        cid = await _pick_next_channel_id()

    alias = _validate_alias(payload.get("alias"))
    if alias:
        dup_alias = await db.fetch_one("SELECT id FROM channels WHERE alias = %s AND is_delete = 0", (alias,))
        if dup_alias:
            raise ValueError(f"通道别名 {alias} 已被占用")

    s = settings_store.ensure_loaded()
    ch_defaults = s["channels"]
    asr_allowed, asr_model = _normalize_asr_whitelist(payload.get("asr_allowed_models"), payload.get("asr_model"))
    tts_allowed, tts_voice = _normalize_tts_whitelist(payload.get("tts_allowed_voices"), payload.get("tts_voice"))

    raw_token = _generate_channel_token(cid)
    raw_act = _generate_activation_code()
    now = _utc_iso()

    await db.execute(
        """INSERT INTO channels
           (channel_id, alias, name, note, token_hash, token_preview, token_ciphertext,
            activation_code_hash, activation_code_ciphertext,
            is_owner, is_active, sync_enabled, asr_enabled, tts_enabled,
            asr_allowed_models_json, asr_model, tts_allowed_voices_json, tts_voice, tts_rate,
            max_devices, daily_asr_limit, daily_tts_limit, is_delete, created_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 0, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s)""",
        (
            cid,
            alias,
            str(payload.get("name") or f"Channel {cid}").strip()[:64],
            str(payload.get("note") or "").strip()[:300],
            sha256_hex(raw_token),
            mask_secret(raw_token),
            encrypt_text(raw_token, _secret(), purpose="channel_token"),
            sha256_hex(raw_act),
            encrypt_text(raw_act, _secret(), purpose="channel_activation"),
            1 if payload.get("sync_enabled", True) else 0,
            1 if payload.get("asr_enabled", True) else 0,
            1 if payload.get("tts_enabled", True) else 0,
            json.dumps(asr_allowed, ensure_ascii=False),
            asr_model,
            json.dumps(tts_allowed, ensure_ascii=False),
            tts_voice,
            clamp_rate(payload.get("tts_rate", DEFAULT_TTS_RATE)),
            int(payload.get("max_devices") if payload.get("max_devices") is not None else ch_defaults["default_max_devices"]),
            int(payload.get("daily_asr_limit") if payload.get("daily_asr_limit") is not None else ch_defaults["default_daily_asr_limit"]),
            int(payload.get("daily_tts_limit") if payload.get("daily_tts_limit") is not None else ch_defaults["default_daily_tts_limit"]),
            now,
            now,
        ),
    )
    row = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (cid,))
    assert row is not None
    return serialize_channel(row, include_secrets=True, origin_base=origin_base)


async def update_channel(id_or_alias: str, patch: dict[str, Any], *, origin_base: str = "") -> dict[str, Any]:
    row = await resolve_channel_row(id_or_alias)
    if not row:
        raise LookupError(f"通道 {id_or_alias} 不存在")
    cid = str(row["channel_id"])
    is_owner = cid == OWNER_CHANNEL_ID

    alias = row.get("alias")
    if "alias" in patch:
        new_alias = _validate_alias(patch["alias"])
        if new_alias and new_alias != alias:
            dup = await db.fetch_one(
                "SELECT id FROM channels WHERE alias = %s AND channel_id <> %s AND is_delete = 0",
                (new_alias, cid),
            )
            if dup:
                raise ValueError(f"通道别名 {new_alias} 已被占用")
        alias = new_alias

    asr_allowed, asr_model = _normalize_asr_whitelist(
        patch.get("asr_allowed_models") if "asr_allowed_models" in patch else _parse_str_list(row.get("asr_allowed_models_json")),
        patch.get("asr_model") if "asr_model" in patch else row.get("asr_model"),
        unlimited=is_owner,
    )
    tts_allowed, tts_voice = _normalize_tts_whitelist(
        patch.get("tts_allowed_voices") if "tts_allowed_voices" in patch else _parse_str_list(row.get("tts_allowed_voices_json")),
        patch.get("tts_voice") if "tts_voice" in patch else row.get("tts_voice"),
        unlimited=is_owner,
    )

    is_locked = bool(int(row.get("is_locked") or 0))
    if is_locked and ("is_active" in patch) and not bool(patch["is_active"]):
        raise PermissionError("通道已锁定，请先解锁后再停用")

    is_active = 1 if is_owner else (1 if patch.get("is_active", bool(int(row["is_active"]))) else 0)
    await db.execute(
        """UPDATE channels
           SET alias=%s, name=%s, note=%s, is_active=%s,
               sync_enabled=%s, asr_enabled=%s, tts_enabled=%s,
               asr_allowed_models_json=%s, asr_model=%s,
               tts_allowed_voices_json=%s, tts_voice=%s, tts_rate=%s,
               max_devices=%s, daily_asr_limit=%s, daily_tts_limit=%s, updated_at=%s
           WHERE channel_id=%s""",
        (
            alias,
            str(patch.get("name") if patch.get("name") is not None else row["name"]).strip()[:64],
            str(patch.get("note") if patch.get("note") is not None else row["note"]).strip()[:300],
            is_active,
            1 if patch.get("sync_enabled", bool(int(row["sync_enabled"]))) else 0,
            1 if patch.get("asr_enabled", bool(int(row["asr_enabled"]))) else 0,
            1 if patch.get("tts_enabled", bool(int(row["tts_enabled"]))) else 0,
            json.dumps(asr_allowed, ensure_ascii=False),
            asr_model,
            json.dumps(tts_allowed, ensure_ascii=False),
            tts_voice,
            clamp_rate(patch.get("tts_rate") if patch.get("tts_rate") is not None else row.get("tts_rate")),
            int(patch.get("max_devices") if patch.get("max_devices") is not None else row["max_devices"]),
            int(patch.get("daily_asr_limit") if patch.get("daily_asr_limit") is not None else row["daily_asr_limit"]),
            int(patch.get("daily_tts_limit") if patch.get("daily_tts_limit") is not None else row["daily_tts_limit"]),
            _utc_iso(),
            cid,
        ),
    )
    updated = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (cid,))
    assert updated is not None
    return serialize_channel(updated, include_secrets=True, origin_base=origin_base)


async def rotate_channel_token(id_or_alias: str, *, origin_base: str = "") -> dict[str, Any]:
    row = await resolve_channel_row(id_or_alias)
    if not row:
        raise LookupError(f"通道 {id_or_alias} 不存在")
    cid = str(row["channel_id"])
    raw_token = _generate_channel_token(cid)
    await db.execute(
        "UPDATE channels SET token_hash=%s, token_preview=%s, token_ciphertext=%s, updated_at=%s WHERE channel_id=%s",
        (sha256_hex(raw_token), mask_secret(raw_token), encrypt_text(raw_token, _secret(), purpose="channel_token"), _utc_iso(), cid),
    )
    updated = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (cid,))
    assert updated is not None
    return serialize_channel(updated, include_secrets=True, origin_base=origin_base)


async def rotate_activation_code(id_or_alias: str, *, origin_base: str = "") -> dict[str, Any]:
    row = await resolve_channel_row(id_or_alias)
    if not row:
        raise LookupError(f"通道 {id_or_alias} 不存在")
    cid = str(row["channel_id"])
    raw_act = _generate_activation_code()
    await db.execute(
        "UPDATE channels SET activation_code_hash=%s, activation_code_ciphertext=%s, updated_at=%s WHERE channel_id=%s",
        (sha256_hex(raw_act), encrypt_text(raw_act, _secret(), purpose="channel_activation"), _utc_iso(), cid),
    )
    updated = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (cid,))
    assert updated is not None
    return serialize_channel(updated, include_secrets=True, origin_base=origin_base)


async def set_channel_locked(id_or_alias: str, locked: bool, *, origin_base: str = "") -> dict[str, Any]:
    row = await resolve_channel_row(id_or_alias)
    if not row:
        raise LookupError(f"通道 {id_or_alias} 不存在")
    cid = str(row["channel_id"])
    if cid == OWNER_CHANNEL_ID:
        raise PermissionError("默认主通道 000 为永久锁定状态，不可解锁")
    await db.execute(
        "UPDATE channels SET is_locked=%s, updated_at=%s WHERE channel_id=%s",
        (1 if locked else 0, _utc_iso(), cid),
    )
    updated = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (cid,))
    assert updated is not None
    return serialize_channel(updated, include_secrets=True, origin_base=origin_base)


async def soft_delete_channel(id_or_alias: str) -> None:
    row = await resolve_channel_row(id_or_alias)
    if not row:
        raise LookupError(f"通道 {id_or_alias} 不存在")
    cid = str(row["channel_id"])
    if cid == OWNER_CHANNEL_ID:
        raise PermissionError("默认主通道 000 (default) 不可删除")
    if bool(int(row.get("is_locked") or 0)):
        raise PermissionError("通道已锁定，请先解锁后再删除")
    now = _utc_iso()
    await db.execute(
        "UPDATE channels SET is_delete=1, is_active=0, alias=NULL, deleted_at=%s, updated_at=%s WHERE channel_id=%s",
        (now, now, cid),
    )


async def authenticate_channel(id_or_alias: str, raw_token: str) -> tuple[dict[str, Any] | None, str | None]:
    row = await resolve_channel_row(id_or_alias)
    if not row:
        return None, "CHANNEL_NOT_FOUND"
    if not int(row.get("is_active") or 0):
        return None, "CHANNEL_DISABLED"
    tok = (raw_token or "").strip()
    if not tok:
        return None, "CHANNEL_UNAUTHORIZED"
    if sha256_hex(tok) != str(row.get("token_hash") or ""):
        return None, "CHANNEL_UNAUTHORIZED"
    return row, None


async def authenticate_default_channel(raw_token: str) -> tuple[dict[str, Any] | None, str | None]:
    await ensure_default_channel()
    return await authenticate_channel(OWNER_CHANNEL_ID, raw_token)


def extract_client_telemetry(
    headers: Mapping[str, str],
    *,
    client_host: str | None = None,
    body_overrides: dict[str, Any] | None = None,
) -> dict[str, str]:
    ov = body_overrides or {}
    forwarded = (headers.get("x-forwarded-for") or "").split(",")[0].strip()
    ip = forwarded or (headers.get("x-real-ip") or "").strip() or (client_host or "")
    device_id = str(ov.get("device_id") or headers.get("x-device-id") or "").strip()[:120]
    device_model = str(ov.get("device_model") or headers.get("x-device-model") or "").strip()[:120]
    os_name = str(ov.get("os_name") or headers.get("x-os-name") or "").strip()[:64]
    os_version = str(ov.get("os_version") or headers.get("x-os-version") or "").strip()[:64]
    app_name = str(ov.get("app_name") or headers.get("x-app-name") or "").strip()[:64]
    app_version = str(ov.get("app_version") or headers.get("x-app-version") or "").strip()[:64]
    device_key = device_id or sha256_hex(f"{ip}|{device_model}|{os_name}|{headers.get('user-agent', '')}")[:24]
    return {
        "ip": ip[:64],
        "device_key": device_key[:120],
        "device_id": device_id,
        "device_model": device_model,
        "os_name": os_name,
        "os_version": os_version,
        "app_name": app_name,
        "app_version": app_version,
    }


async def record_device_activity(
    channel_id: str,
    telemetry: dict[str, str],
    *,
    endpoint: str = "",
    asr_model: str | None = None,
    tts_voice: str | None = None,
    mark_activated: bool = False,
) -> None:
    dkey = telemetry.get("device_key") or "unknown"
    now = _utc_iso()
    existing = await db.fetch_one(
        "SELECT * FROM channel_devices WHERE channel_id = %s AND device_key = %s",
        (channel_id, dkey),
    )
    if existing is None:
        await db.execute(
            """INSERT INTO channel_devices
               (channel_id, device_key, device_id, device_model, os_name, os_version,
                app_name, app_version, last_ip, last_endpoint, last_asr_model, last_tts_voice,
                activated_at, last_seen_at, is_delete)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0)""",
            (
                channel_id,
                dkey,
                telemetry.get("device_id") or "",
                telemetry.get("device_model") or "",
                telemetry.get("os_name") or "",
                telemetry.get("os_version") or "",
                telemetry.get("app_name") or "",
                telemetry.get("app_version") or "",
                telemetry.get("ip") or "",
                endpoint[:160],
                (asr_model or "")[:128],
                (tts_voice or "")[:128],
                now if mark_activated else None,
                now,
            ),
        )
    else:
        await db.execute(
            """UPDATE channel_devices
               SET device_id=%s, device_model=%s, os_name=%s, os_version=%s,
                   app_name=%s, app_version=%s, last_ip=%s, last_endpoint=%s,
                   last_asr_model=%s, last_tts_voice=%s,
                   activated_at=%s, last_seen_at=%s, is_delete=0, deleted_at=NULL
               WHERE id=%s""",
            (
                telemetry.get("device_id") or existing.get("device_id") or "",
                telemetry.get("device_model") or existing.get("device_model") or "",
                telemetry.get("os_name") or existing.get("os_name") or "",
                telemetry.get("os_version") or existing.get("os_version") or "",
                telemetry.get("app_name") or existing.get("app_name") or "",
                telemetry.get("app_version") or existing.get("app_version") or "",
                telemetry.get("ip") or existing.get("last_ip") or "",
                endpoint[:160] or existing.get("last_endpoint") or "",
                (asr_model or existing.get("last_asr_model") or "")[:128],
                (tts_voice or existing.get("last_tts_voice") or "")[:128],
                existing.get("activated_at") or (now if mark_activated else None),
                now,
                existing["id"],
            ),
        )


async def list_channel_devices(id_or_alias: str) -> list[dict[str, Any]]:
    row = await resolve_channel_row(id_or_alias)
    if not row:
        raise LookupError(f"通道 {id_or_alias} 不存在")
    cid = str(row["channel_id"])
    return await db.fetch_all(
        "SELECT * FROM channel_devices WHERE channel_id = %s AND is_delete = 0 ORDER BY last_seen_at DESC",
        (cid,),
    )


async def remove_channel_device(id_or_alias: str, device_row_id: int) -> None:
    row = await resolve_channel_row(id_or_alias)
    if not row:
        raise LookupError(f"通道 {id_or_alias} 不存在")
    cid = str(row["channel_id"])
    await db.execute(
        "UPDATE channel_devices SET is_delete=1, deleted_at=%s WHERE channel_id=%s AND id=%s",
        (_utc_iso(), cid, device_row_id),
    )


def _check_activate_rate_limit(ip: str) -> bool:
    now = time.monotonic()
    bucket = _activate_fail_buckets.setdefault(ip or "unknown", deque())
    while bucket and now - bucket[0] > _ACTIVATE_FAIL_WINDOW_SEC:
        bucket.popleft()
    return len(bucket) < _ACTIVATE_MAX_FAILS_PER_WINDOW


def _record_activate_failure(ip: str) -> None:
    bucket = _activate_fail_buckets.setdefault(ip or "unknown", deque())
    bucket.append(time.monotonic())


async def activate_channel_by_code(
    raw_code: str,
    *,
    telemetry: dict[str, str],
    origin_base: str,
) -> tuple[dict[str, Any] | None, str | None]:
    ip = telemetry.get("ip") or ""
    if not _check_activate_rate_limit(ip):
        return None, "RATE_LIMITED"
    code16 = normalize_activation_code(raw_code)
    if len(code16) != ACTIVATION_CODE_LEN:
        _record_activate_failure(ip)
        return None, "INVALID_ACTIVATION_CODE"

    row = await db.fetch_one(
        "SELECT * FROM channels WHERE activation_code_hash = %s AND is_delete = 0",
        (sha256_hex(code16),),
    )
    if not row:
        _record_activate_failure(ip)
        return None, "INVALID_ACTIVATION_CODE"
    if not int(row.get("is_active") or 0):
        return None, "CHANNEL_DISABLED"

    token = decrypt_text(row.get("token_ciphertext"), _secret(), purpose="channel_token")
    if not token:
        return None, "CHANNEL_TOKEN_UNAVAILABLE"

    cid = str(row["channel_id"])
    max_dev = int(row.get("max_devices") or 0)
    if max_dev > 0:
        dkey = telemetry.get("device_key") or "unknown"
        existing_dev = await db.fetch_one(
            "SELECT id FROM channel_devices WHERE channel_id = %s AND device_key = %s AND is_delete = 0 AND activated_at IS NOT NULL",
            (cid, dkey),
        )
        if not existing_dev:
            cnt_row = await db.fetch_one(
                "SELECT COUNT(*) AS cnt FROM channel_devices WHERE channel_id = %s AND is_delete = 0 AND activated_at IS NOT NULL",
                (cid,),
            )
            if int((cnt_row or {}).get("cnt") or 0) >= max_dev:
                return None, f"DEVICE_LIMIT_REACHED:{max_dev}"

    await record_device_activity(cid, telemetry, endpoint="/activate", mark_activated=True)
    ch = serialize_channel(row, include_secrets=False, origin_base=origin_base)
    return {
        "ok": True,
        "channel_id": cid,
        "alias": ch["alias"],
        "name": ch["name"],
        "token": token,
        "base_url": ch["endpoints"]["base"],
        "capabilities": ch["capabilities"],
        "endpoints": ch["endpoints"],
        "asr": ch["asr"] if ch["capabilities"]["asr"] else None,
        "tts": ch["tts"] if ch["capabilities"]["tts"] else None,
        "limits": ch["limits"],
    }, None


async def check_and_consume_daily_quota(
    channel_id: str,
    *,
    kind: str,
    limit: int,
    chars: int = 0,
) -> tuple[bool, int, int]:
    """检查并原子递增当日 ASR / TTS 用量；limit <= 0 代表不限次。"""
    today = _today_str()
    now = _utc_iso()
    async with db.transaction() as cur:
        await cur.execute(
            "SELECT * FROM channel_daily_usage WHERE channel_id = %s AND usage_date = %s FOR UPDATE",
            (channel_id, today),
        )
        row = await cur.fetchone()
        cur_asr = int((row or {}).get("asr_count") or 0)
        cur_tts = int((row or {}).get("tts_count") or 0)
        cur_chars = int((row or {}).get("tts_chars") or 0)

        used = cur_asr if kind == "asr" else cur_tts
        if limit > 0 and used >= limit:
            return False, used, limit

        next_asr = cur_asr + (1 if kind == "asr" else 0)
        next_tts = cur_tts + (1 if kind == "tts" else 0)
        next_chars = cur_chars + (chars if kind == "tts" else 0)

        if row is None:
            await cur.execute(
                """INSERT INTO channel_daily_usage (channel_id, usage_date, asr_count, tts_count, tts_chars, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (channel_id, today, next_asr, next_tts, next_chars, now),
            )
        else:
            await cur.execute(
                """UPDATE channel_daily_usage
                   SET asr_count=%s, tts_count=%s, tts_chars=%s, updated_at=%s
                   WHERE id=%s""",
                (next_asr, next_tts, next_chars, now, row["id"]),
            )
        return True, (next_asr if kind == "asr" else next_tts), limit


async def update_client_asr_choice(row: dict[str, Any], target_model: str) -> dict[str, Any]:
    cid = str(row["channel_id"])
    is_owner = cid == OWNER_CHANNEL_ID
    model = target_model.strip()
    if model not in ASR_MODEL_BY_ID:
        raise ValueError(f"不支持的 ASR 模型: {model}")
    if not is_owner:
        allowed = _parse_str_list(row.get("asr_allowed_models_json"))
        if model not in allowed:
            raise PermissionError(f"通道 {cid} 无权切换到模型 {model}")
    await db.execute(
        "UPDATE channels SET asr_model=%s, updated_at=%s WHERE channel_id=%s",
        (model, _utc_iso(), cid),
    )
    if is_owner:
        settings_store.update_from_admin({"voice": {"default_asr_model": model}})
    updated = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (cid,))
    assert updated is not None
    return serialize_channel(updated)


async def update_client_tts_choice(
    row: dict[str, Any],
    *,
    target_voice: str | None = None,
    target_rate: float | None = None,
) -> dict[str, Any]:
    cid = str(row["channel_id"])
    is_owner = cid == OWNER_CHANNEL_ID
    next_voice = str(row.get("tts_voice") or DEFAULT_TTS_VOICE)
    next_rate = clamp_rate(row.get("tts_rate"))

    if target_voice is not None:
        v = target_voice.strip()
        if resolve_voice_spec(v) is None:
            raise ValueError(f"不支持的 TTS 音色: {v}")
        if not is_owner:
            allowed = _parse_str_list(row.get("tts_allowed_voices_json"))
            if v not in allowed:
                raise PermissionError(f"通道 {cid} 无权切换到音色 {v}")
        next_voice = v
    if target_rate is not None:
        next_rate = clamp_rate(target_rate)

    await db.execute(
        "UPDATE channels SET tts_voice=%s, tts_rate=%s, updated_at=%s WHERE channel_id=%s",
        (next_voice, next_rate, _utc_iso(), cid),
    )
    if is_owner:
        settings_store.update_from_admin({"voice": {"default_tts_voice": next_voice, "default_tts_rate": next_rate}})
    updated = await db.fetch_one("SELECT * FROM channels WHERE channel_id = %s", (cid,))
    assert updated is not None
    return serialize_channel(updated)
