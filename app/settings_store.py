"""同级目录 setting.json 动态配置管理中心。

设计原则：
1. 与 .env 位于同一根目录，文件名固定为 setting.json；
2. 首次启动若不存在则自动按默认模板生成（含默认管理员 admin / 123456 哈希与关闭态 MFA）；
3. 所有业务参数与云厂商密钥均可在 Web 界面动态修改、热生效，无需重启服务；
4. 敏感凭据（云厂商 API Key、TOTP Secret）使用 APP_SECRET 加密落盘，密码仅存 scrypt 哈希。
"""
from __future__ import annotations

import copy
import hmac
import json
import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config as cfg_mod
from .crypto_utils import (
    decrypt_text,
    encrypt_text,
    hash_password,
    mask_secret,
    sha256_hex,
    verify_password,
)

DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "123456"

DEFAULT_ASR_MODEL = "fun-asr-realtime"
DEFAULT_TTS_VOICE = "qwen31:longanqian_v3.1"
DEFAULT_TTS_RATE = 1.0
DEFAULT_MOBILE_VOICES: list[str] = [
    "qwen31:longanqian_v3.1",
    "qwen31:longanlingxin_v3.1",
    "qwen31:xunanchuan_v3.1",
    "volcengine3:multi_female_tuanzi_v3_uranus_bigtts",
    "volcengine3:multi_male_shenyeboke_v3_uranus_bigtts",
    "minimax28:Chinese (Mandarin)_Lyrical_Voice",
    "minimax28:Chinese (Mandarin)_Gentleman",
]

DEFAULT_MCP_ENABLED_TOOLS: list[str] = [
    "ces_observe_overview",
    "ces_migration_status",
    "ces_list_channels",
    "ces_get_channel",
    "ces_create_channel",
    "ces_update_channel",
    "ces_toggle_channel",
    "ces_rotate_channel_secret",
    "ces_list_channel_devices",
    "ces_unbind_channel_device",
    "ces_get_settings",
    "ces_update_sync_site_settings",
    "ces_update_voice_policy",
    "ces_get_voice_catalog",
]


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _default_settings_dict() -> dict[str, Any]:
    return {
        "version": 1,
        "site": {
            "server_name": "Chat Enhance Server",
            "public_base_url": "",
        },
        "auth": {
            "username": DEFAULT_ADMIN_USERNAME,
            "password_hash": hash_password(DEFAULT_ADMIN_PASSWORD),
            "is_default_password": True,
            "session_version": 1,
            "mfa_enabled": False,
            "mfa_policy": "every_login",
            "mfa_secret_enc": "",
            "mfa_pending_secret_enc": "",
            "mfa_recovery_hashes": [],
        },
        "sync": {
            "max_batch_items": 200,
            "default_pull_limit": 200,
            "max_pull_limit": 500,
            "max_object_bytes": 104857600,
        },
        "channels": {
            "default_max_devices": 2,
            "default_daily_asr_limit": 120,
            "default_daily_tts_limit": 120,
            "max_asr_duration_sec": 60,
        },
        "providers": {
            "aliyun": {
                "api_key_enc": "",
                "asr_ws_url": "wss://dashscope.aliyuncs.com/api-ws/v1/inference",
                "vocabulary_id": "",
            },
            "volcengine": {
                "api_key_enc": "",
                "app_id": "",
                "access_key_enc": "",
                "asr_ws_url": "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async",
                "tts_url": "https://openspeech.bytedance.com/api/v3/tts/unidirectional",
                "tts_v3_base_url": "https://voice.cn-beijing.volces.com",
            },
            "minimax": {
                "api_key_enc": "",
                "asr_url": "https://api.minimaxi.com/v1/speech_to_text",
                "tts_url": "https://api.minimaxi.com/v1/t2a_v2",
            },
        },
        "voice": {
            "default_asr_model": DEFAULT_ASR_MODEL,
            "default_tts_voice": DEFAULT_TTS_VOICE,
            "default_tts_rate": DEFAULT_TTS_RATE,
            "mobile_voices": list(DEFAULT_MOBILE_VOICES),
            "hotwords": [],
            "updated_at": _utc_iso(),
        },
        "mcp": {
            "enabled": False,
            "token_hash": "",
            "token_preview": "",
            "token_enc": "",
            "token_created_at": "",
            "token_expires_at": "",
            "token_ttl_days": 0,
            "token_history": [],
            "enabled_tools": list(DEFAULT_MCP_ENABLED_TOOLS),
        },
        "updated_at": _utc_iso(),
    }


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class SettingsStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cache: dict[str, Any] | None = None
        self._cache_path: Path | None = None
        self._cache_mtime_ns: int | None = None

    @property
    def file_path(self) -> Path:
        return cfg_mod.boot_config.settings_file

    @property
    def secret(self) -> str:
        return cfg_mod.boot_config.app_secret

    def reset_cache(self) -> None:
        with self._lock:
            self._cache = None
            self._cache_path = None
            self._cache_mtime_ns = None

    def ensure_loaded(self) -> dict[str, Any]:
        with self._lock:
            path = self.file_path
            cur_mtime_ns: int | None = None
            if path.is_file():
                try:
                    cur_mtime_ns = path.stat().st_mtime_ns
                except OSError:
                    cur_mtime_ns = None
            if (
                self._cache is not None
                and self._cache_path == path
                and cur_mtime_ns is not None
                and self._cache_mtime_ns == cur_mtime_ns
            ):
                return copy.deepcopy(self._cache)
            defaults = _default_settings_dict()
            if path.is_file():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        merged = _deep_merge(defaults, raw)
                        # 若用户从 setting.example.json 复制而来（password_hash 留空），自动补齐默认密码哈希
                        if not str(merged["auth"].get("password_hash") or "").strip():
                            merged["auth"]["password_hash"] = defaults["auth"]["password_hash"]
                            merged["auth"]["is_default_password"] = True
                            self._atomic_write(path, merged)
                    else:
                        merged = defaults
                except Exception:
                    merged = defaults
            else:
                merged = defaults
                self._atomic_write(path, merged)
            self._cache = merged
            self._cache_path = path
            try:
                self._cache_mtime_ns = path.stat().st_mtime_ns
            except OSError:
                self._cache_mtime_ns = None
            return copy.deepcopy(merged)

    def _atomic_write(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = copy.deepcopy(data)
            data["updated_at"] = _utc_iso()
            path = self.file_path
            self._atomic_write(path, data)
            self._cache = data
            self._cache_path = path
            try:
                self._cache_mtime_ns = path.stat().st_mtime_ns
            except OSError:
                self._cache_mtime_ns = None
            return copy.deepcopy(data)

    # ---------------- Secret helpers ----------------

    def get_provider_credentials(self) -> dict[str, dict[str, str]]:
        s = self.ensure_loaded()
        p = s["providers"]
        sec = self.secret
        volc_api_key = decrypt_text(p["volcengine"].get("api_key_enc"), sec, purpose="provider")
        volc_app_id = str(p["volcengine"].get("app_id") or "").strip()
        volc_access_key = decrypt_text(p["volcengine"].get("access_key_enc"), sec, purpose="provider")
        volc_auth_mode = (
            "app_token"
            if (volc_app_id and volc_access_key)
            else ("api_key" if volc_api_key else "none")
        )
        return {
            "aliyun": {
                "api_key": decrypt_text(p["aliyun"].get("api_key_enc"), sec, purpose="provider"),
                "asr_ws_url": str(p["aliyun"].get("asr_ws_url") or "wss://dashscope.aliyuncs.com/api-ws/v1/inference").strip(),
                "vocabulary_id": str(p["aliyun"].get("vocabulary_id") or "").strip(),
            },
            "volcengine": {
                "api_key": volc_api_key,
                "app_id": volc_app_id,
                "access_key": volc_access_key,
                "auth_mode": volc_auth_mode,
                "asr_ws_url": str(p["volcengine"].get("asr_ws_url") or "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async").strip(),
                "tts_url": str(p["volcengine"].get("tts_url") or "https://openspeech.bytedance.com/api/v3/tts/unidirectional").strip(),
                "tts_v3_base_url": str(p["volcengine"].get("tts_v3_base_url") or "https://voice.cn-beijing.volces.com").strip(),
            },
            "minimax": {
                "api_key": decrypt_text(p["minimax"].get("api_key_enc"), sec, purpose="provider"),
                "asr_url": str(p["minimax"].get("asr_url") or "https://api.minimaxi.com/v1/speech_to_text").strip(),
                "tts_url": str(p["minimax"].get("tts_url") or "https://api.minimaxi.com/v1/t2a_v2").strip(),
            },
        }

    def get_public_admin_view(self) -> dict[str, Any]:
        s = self.ensure_loaded()
        creds = self.get_provider_credentials()
        return {
            "site": copy.deepcopy(s["site"]),
            "auth": {
                "username": s["auth"]["username"],
                "is_default_password": bool(s["auth"].get("is_default_password", False)),
                "mfa_enabled": bool(s["auth"].get("mfa_enabled", False)),
                "mfa_policy": str(s["auth"].get("mfa_policy") or "every_login"),
                "recovery_codes_remaining": len(s["auth"].get("mfa_recovery_hashes") or []),
            },
            "sync": copy.deepcopy(s["sync"]),
            "channels": copy.deepcopy(s["channels"]),
            "providers": {
                "aliyun": {
                    "configured": bool(creds["aliyun"]["api_key"]),
                    "api_key_masked": mask_secret(creds["aliyun"]["api_key"]),
                    "asr_ws_url": creds["aliyun"]["asr_ws_url"],
                    "vocabulary_id": creds["aliyun"]["vocabulary_id"],
                },
                "volcengine": {
                    "configured": bool(creds["volcengine"]["api_key"] or (creds["volcengine"]["app_id"] and creds["volcengine"]["access_key"])),
                    "auth_mode": creds["volcengine"]["auth_mode"],
                    "api_key_masked": mask_secret(creds["volcengine"]["api_key"]),
                    "app_id": creds["volcengine"]["app_id"],
                    "access_key_masked": mask_secret(creds["volcengine"]["access_key"]),
                    "asr_ws_url": creds["volcengine"]["asr_ws_url"],
                    "tts_url": creds["volcengine"]["tts_url"],
                    "tts_v3_base_url": creds["volcengine"]["tts_v3_base_url"],
                },
                "minimax": {
                    "configured": bool(creds["minimax"]["api_key"]),
                    "api_key_masked": mask_secret(creds["minimax"]["api_key"]),
                    "asr_url": creds["minimax"]["asr_url"],
                    "tts_url": creds["minimax"]["tts_url"],
                },
            },
            "voice": copy.deepcopy(s["voice"]),
            "updated_at": s.get("updated_at"),
        }

    def update_from_admin(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            s = self.ensure_loaded()
            sec = self.secret

            if isinstance(patch.get("site"), dict):
                site = patch["site"]
                if "server_name" in site and isinstance(site["server_name"], str):
                    s["site"]["server_name"] = site["server_name"].strip()[:80] or "Chat Enhance Server"
                if "public_base_url" in site and isinstance(site["public_base_url"], str):
                    s["site"]["public_base_url"] = site["public_base_url"].strip().rstrip("/")[:300]

            if isinstance(patch.get("sync"), dict):
                sy = patch["sync"]
                if "max_batch_items" in sy:
                    s["sync"]["max_batch_items"] = max(20, min(1000, int(sy["max_batch_items"])))
                if "default_pull_limit" in sy:
                    s["sync"]["default_pull_limit"] = max(20, min(500, int(sy["default_pull_limit"])))
                if "max_pull_limit" in sy:
                    s["sync"]["max_pull_limit"] = max(s["sync"]["default_pull_limit"], min(1000, int(sy["max_pull_limit"])))
                if "max_object_bytes" in sy:
                    s["sync"]["max_object_bytes"] = max(1024 * 1024, min(500 * 1024 * 1024, int(sy["max_object_bytes"])))

            if isinstance(patch.get("channels"), dict):
                ch = patch["channels"]
                if "default_max_devices" in ch:
                    s["channels"]["default_max_devices"] = max(0, min(50, int(ch["default_max_devices"])))
                if "default_daily_asr_limit" in ch:
                    s["channels"]["default_daily_asr_limit"] = max(0, min(100000, int(ch["default_daily_asr_limit"])))
                if "default_daily_tts_limit" in ch:
                    s["channels"]["default_daily_tts_limit"] = max(0, min(100000, int(ch["default_daily_tts_limit"])))
                if "max_asr_duration_sec" in ch:
                    s["channels"]["max_asr_duration_sec"] = max(10, min(300, int(ch["max_asr_duration_sec"])))

            if isinstance(patch.get("providers"), dict):
                pr = patch["providers"]
                if isinstance(pr.get("aliyun"), dict):
                    a = pr["aliyun"]
                    if a.get("clear_api_key") is True:
                        s["providers"]["aliyun"]["api_key_enc"] = ""
                    elif isinstance(a.get("api_key"), str) and a["api_key"].strip():
                        s["providers"]["aliyun"]["api_key_enc"] = encrypt_text(a["api_key"].strip(), sec, purpose="provider")
                    if isinstance(a.get("asr_ws_url"), str) and a["asr_ws_url"].strip():
                        s["providers"]["aliyun"]["asr_ws_url"] = a["asr_ws_url"].strip()
                    if isinstance(a.get("vocabulary_id"), str):
                        s["providers"]["aliyun"]["vocabulary_id"] = a["vocabulary_id"].strip()

                if isinstance(pr.get("volcengine"), dict):
                    v = pr["volcengine"]
                    if v.get("clear_api_key") is True:
                        s["providers"]["volcengine"]["api_key_enc"] = ""
                    elif isinstance(v.get("api_key"), str) and v["api_key"].strip():
                        s["providers"]["volcengine"]["api_key_enc"] = encrypt_text(v["api_key"].strip(), sec, purpose="provider")
                    if isinstance(v.get("app_id"), str):
                        s["providers"]["volcengine"]["app_id"] = v["app_id"].strip()
                    if v.get("clear_access_key") is True:
                        s["providers"]["volcengine"]["access_key_enc"] = ""
                    elif isinstance(v.get("access_key"), str) and v["access_key"].strip():
                        s["providers"]["volcengine"]["access_key_enc"] = encrypt_text(v["access_key"].strip(), sec, purpose="provider")
                    if isinstance(v.get("asr_ws_url"), str) and v["asr_ws_url"].strip():
                        s["providers"]["volcengine"]["asr_ws_url"] = v["asr_ws_url"].strip()
                    if isinstance(v.get("tts_url"), str) and v["tts_url"].strip():
                        s["providers"]["volcengine"]["tts_url"] = v["tts_url"].strip()
                    if isinstance(v.get("tts_v3_base_url"), str) and v["tts_v3_base_url"].strip():
                        s["providers"]["volcengine"]["tts_v3_base_url"] = v["tts_v3_base_url"].strip().rstrip("/")

                if isinstance(pr.get("minimax"), dict):
                    m = pr["minimax"]
                    if m.get("clear_api_key") is True:
                        s["providers"]["minimax"]["api_key_enc"] = ""
                    elif isinstance(m.get("api_key"), str) and m["api_key"].strip():
                        s["providers"]["minimax"]["api_key_enc"] = encrypt_text(m["api_key"].strip(), sec, purpose="provider")
                    if isinstance(m.get("asr_url"), str) and m["asr_url"].strip():
                        s["providers"]["minimax"]["asr_url"] = m["asr_url"].strip()
                    if isinstance(m.get("tts_url"), str) and m["tts_url"].strip():
                        s["providers"]["minimax"]["tts_url"] = m["tts_url"].strip()

            if isinstance(patch.get("voice"), dict):
                vc = patch["voice"]
                if isinstance(vc.get("default_asr_model"), str) and vc["default_asr_model"].strip():
                    s["voice"]["default_asr_model"] = vc["default_asr_model"].strip()
                if isinstance(vc.get("default_tts_voice"), str) and vc["default_tts_voice"].strip():
                    s["voice"]["default_tts_voice"] = vc["default_tts_voice"].strip()
                if "default_tts_rate" in vc and vc["default_tts_rate"] is not None:
                    rate = max(0.5, min(2.0, float(vc["default_tts_rate"])))
                    s["voice"]["default_tts_rate"] = round(rate, 2)
                if isinstance(vc.get("mobile_voices"), list):
                    cleaned = [str(x).strip() for x in vc["mobile_voices"] if str(x).strip()]
                    if cleaned:
                        s["voice"]["mobile_voices"] = list(dict.fromkeys(cleaned))
                if isinstance(vc.get("hotwords"), list):
                    s["voice"]["hotwords"] = [str(x).strip() for x in vc["hotwords"] if str(x).strip()][:200]
                s["voice"]["updated_at"] = _utc_iso()

            self.save(s)
            return self.get_public_admin_view()

    # ---------------- Admin Auth & MFA ----------------

    def verify_admin_password(self, username: str, password: str) -> bool:
        s = self.ensure_loaded()
        if username.strip() != s["auth"]["username"]:
            return False
        return verify_password(password, str(s["auth"].get("password_hash") or ""))

    def change_admin_password(self, current_password: str, new_password: str) -> None:
        with self._lock:
            s = self.ensure_loaded()
            if not verify_password(current_password, str(s["auth"].get("password_hash") or "")):
                raise ValueError("当前密码不正确")
            if len(new_password) < 6:
                raise ValueError("新密码长度不能少于 6 位")
            s["auth"]["password_hash"] = hash_password(new_password)
            s["auth"]["is_default_password"] = False
            s["auth"]["session_version"] = int(s["auth"].get("session_version") or 1) + 1
            self.save(s)

    def start_mfa_setup(self, pending_secret: str) -> None:
        with self._lock:
            s = self.ensure_loaded()
            s["auth"]["mfa_pending_secret_enc"] = encrypt_text(pending_secret, self.secret, purpose="mfa")
            self.save(s)

    def get_mfa_secrets(self) -> tuple[bool, str, str]:
        s = self.ensure_loaded()
        enabled = bool(s["auth"].get("mfa_enabled", False))
        active = decrypt_text(s["auth"].get("mfa_secret_enc"), self.secret, purpose="mfa")
        pending = decrypt_text(s["auth"].get("mfa_pending_secret_enc"), self.secret, purpose="mfa")
        return enabled, active, pending

    def enable_mfa(self, secret_b32: str, recovery_codes: list[str]) -> None:
        with self._lock:
            s = self.ensure_loaded()
            s["auth"]["mfa_enabled"] = True
            s["auth"]["mfa_secret_enc"] = encrypt_text(secret_b32, self.secret, purpose="mfa")
            s["auth"]["mfa_pending_secret_enc"] = ""
            s["auth"]["mfa_recovery_hashes"] = [sha256_hex(c.replace("-", "").upper()) for c in recovery_codes]
            self.save(s)

    def disable_mfa(self) -> None:
        with self._lock:
            s = self.ensure_loaded()
            s["auth"]["mfa_enabled"] = False
            s["auth"]["mfa_secret_enc"] = ""
            s["auth"]["mfa_pending_secret_enc"] = ""
            s["auth"]["mfa_recovery_hashes"] = []
            self.save(s)

    def set_mfa_policy(self, policy: str) -> str:
        clean = (policy or "").strip()
        if clean not in {"every_login", "daily_first"}:
            raise ValueError("mfa_policy 仅支持 every_login 或 daily_first")
        with self._lock:
            s = self.ensure_loaded()
            s["auth"]["mfa_policy"] = clean
            self.save(s)
            return clean

    def consume_recovery_code(self, raw_code: str) -> bool:
        clean = "".join(ch for ch in (raw_code or "").upper() if ch.isalnum())
        if len(clean) < 6:
            return False
        target = sha256_hex(clean)
        with self._lock:
            s = self.ensure_loaded()
            hashes: list[str] = list(s["auth"].get("mfa_recovery_hashes") or [])
            if target not in hashes:
                return False
            hashes.remove(target)
            s["auth"]["mfa_recovery_hashes"] = hashes
            self.save(s)
            return True

    # ---------------- Built-in MCP Server (懒人模式) ----------------

    @staticmethod
    def _compute_expires_at(ttl_days: int | None, custom_expires_at: str | None) -> tuple[int, str]:
        if custom_expires_at is not None and str(custom_expires_at).strip():
            raw = str(custom_expires_at).strip()
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                else:
                    dt = dt.astimezone(timezone.utc)
            except ValueError:
                raise ValueError("过期时间格式无效，请使用 ISO 8601 时间格式")
            return -1, dt.isoformat(timespec="seconds")
        days = int(ttl_days or 0)
        if days < 0 or days > 3650:
            raise ValueError("有效天数必须在 0（永不过期）~ 3650 之间")
        if days == 0:
            return 0, ""
        dt = datetime.now(timezone.utc) + timedelta(days=days)
        return days, dt.isoformat(timespec="seconds")

    @staticmethod
    def _is_expired(expires_at: str) -> bool:
        if not expires_at:
            return False
        try:
            dt = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return datetime.now(timezone.utc) > dt
        except ValueError:
            return False

    def get_mcp_state(self, *, include_token: bool = False) -> dict[str, Any]:
        s = self.ensure_loaded()
        m = s.get("mcp") or {}
        expires_at = str(m.get("token_expires_at") or "")
        token_enc = str(m.get("token_enc") or "")
        raw_token = decrypt_text(token_enc, self.secret, purpose="mcp_token") if (include_token and token_enc) else ""
        return {
            "enabled": bool(m.get("enabled", False)),
            "has_token": bool(m.get("token_hash")),
            "token_preview": str(m.get("token_preview") or ""),
            "token": raw_token if include_token else "",
            "token_created_at": str(m.get("token_created_at") or ""),
            "token_expires_at": expires_at,
            "token_ttl_days": int(m.get("token_ttl_days") or 0),
            "token_expired": self._is_expired(expires_at),
            "token_history": list(m.get("token_history") or []),
            "enabled_tools": list(m.get("enabled_tools") or []),
        }

    def _set_mcp_token_in_dict(
        self,
        s: dict[str, Any],
        raw_token: str,
        *,
        ttl_days: int | None = None,
        custom_expires_at: str | None = None,
        archive_reason: str = "已重置",
    ) -> None:
        m = s["mcp"]
        if m.get("token_hash") and m.get("token_preview"):
            hist = list(m.get("token_history") or [])
            hist.insert(
                0,
                {
                    "preview": str(m.get("token_preview") or ""),
                    "created_at": str(m.get("token_created_at") or ""),
                    "revoked_at": _utc_iso(),
                    "reason": archive_reason,
                },
            )
            m["token_history"] = hist[:20]
        m["token_hash"] = sha256_hex(raw_token)
        m["token_preview"] = mask_secret(raw_token)
        m["token_enc"] = encrypt_text(raw_token, self.secret, purpose="mcp_token")
        m["token_created_at"] = _utc_iso()
        if ttl_days is not None or (custom_expires_at is not None):
            days, exp = self._compute_expires_at(ttl_days, custom_expires_at)
            m["token_ttl_days"] = days
            m["token_expires_at"] = exp

    def update_mcp_config(
        self,
        *,
        enabled: bool | None = None,
        enabled_tools: list[str] | None = None,
        allowed_tool_names: set[str] | None = None,
        token_ttl_days: int | None = None,
        token_expires_at: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            s = self.ensure_loaded()
            m = s["mcp"]
            if enabled is not None:
                m["enabled"] = bool(enabled)
                # 首次开启若尚无 Token，自动签发一个默认高强度 Token
                if m["enabled"] and not m.get("token_hash"):
                    self._set_mcp_token_in_dict(s, f"ces_mcp_{secrets.token_urlsafe(24)}")
            if enabled_tools is not None:
                cleaned = [str(x).strip() for x in enabled_tools if str(x).strip()]
                if allowed_tool_names is not None:
                    cleaned = [x for x in cleaned if x in allowed_tool_names]
                m["enabled_tools"] = list(dict.fromkeys(cleaned))
            if token_ttl_days is not None or token_expires_at is not None:
                days, exp = self._compute_expires_at(token_ttl_days, token_expires_at)
                m["token_ttl_days"] = days
                m["token_expires_at"] = exp
            self.save(s)
            return self.get_mcp_state(include_token=True)

    def rotate_mcp_token(
        self,
        *,
        ttl_days: int | None = None,
        custom_expires_at: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            s = self.ensure_loaded()
            raw = f"ces_mcp_{secrets.token_urlsafe(24)}"
            if ttl_days is None and custom_expires_at is None:
                # 沿用当前 ttl 策略（若是固定天数则按当前时间重新计算）
                cur_days = int(s["mcp"].get("token_ttl_days") or 0)
                if cur_days >= 0:
                    ttl_days = cur_days
            self._set_mcp_token_in_dict(s, raw, ttl_days=ttl_days, custom_expires_at=custom_expires_at)
            self.save(s)
            return self.get_mcp_state(include_token=True)

    def set_custom_mcp_token(
        self,
        raw_token: str,
        *,
        ttl_days: int | None = None,
        custom_expires_at: str | None = None,
    ) -> dict[str, Any]:
        cleaned = (raw_token or "").strip()
        if len(cleaned) < 16 or len(cleaned) > 256:
            raise ValueError("自定义 MCP Token 长度需在 16 ~ 256 个字符之间")
        if any(ch.isspace() for ch in cleaned):
            raise ValueError("自定义 MCP Token 不能包含空白字符")
        with self._lock:
            s = self.ensure_loaded()
            self._set_mcp_token_in_dict(s, cleaned, ttl_days=ttl_days, custom_expires_at=custom_expires_at)
            self.save(s)
            return self.get_mcp_state(include_token=True)

    def clear_mcp_token_history(self) -> dict[str, Any]:
        with self._lock:
            s = self.ensure_loaded()
            s["mcp"]["token_history"] = []
            self.save(s)
            return self.get_mcp_state(include_token=True)

    def verify_mcp_token(self, raw_token: str) -> tuple[bool, str]:
        s = self.ensure_loaded()
        m = s.get("mcp") or {}
        if not bool(m.get("enabled", False)):
            return False, "MCP_DISABLED"
        stored_hash = str(m.get("token_hash") or "")
        if not stored_hash or not raw_token:
            return False, "UNAUTHORIZED"
        if not hmac.compare_digest(sha256_hex(raw_token.strip()), stored_hash):
            return False, "UNAUTHORIZED"
        if self._is_expired(str(m.get("token_expires_at") or "")):
            return False, "TOKEN_EXPIRED"
        return True, "OK"


settings_store = SettingsStore()
