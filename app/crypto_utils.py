"""纯标准库安全与密码学工具集（零外部 C/Rust 加密依赖）。

提供：
- scrypt 加盐密码哈希与校验
- Encrypt-then-MAC（SHA-256 计数器流 + HMAC-SHA256）敏感字段加密落盘
- HMAC-SHA256 无状态后台会话令牌签发与验签
- 标准 RFC 4226 / RFC 6238 TOTP MFA 密钥生成、校验与 otpauth:// URI
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from typing import Any
from urllib.parse import quote


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode("ascii") + "$" + base64.b64encode(dk).decode("ascii")


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or not stored_hash.startswith("scrypt$"):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3:
        return False
    try:
        salt = base64.b64decode(parts[1])
        expected = base64.b64decode(parts[2])
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def mask_secret(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}...{s[-4:]}"


def _derive_keys(master_secret: str, purpose: str) -> tuple[bytes, bytes]:
    seed = f"chat-enhance-server:{purpose}:{master_secret}".encode("utf-8")
    enc_key = hashlib.sha256(b"enc:" + seed).digest()
    mac_key = hashlib.sha256(b"mac:" + seed).digest()
    return enc_key, mac_key


def encrypt_text(plaintext: str, master_secret: str, *, purpose: str = "secret") -> str:
    if not plaintext:
        return ""
    enc_key, mac_key = _derive_keys(master_secret, purpose)
    nonce = secrets.token_bytes(16)
    pt = plaintext.encode("utf-8")
    ks = bytearray()
    counter = 0
    while len(ks) < len(pt):
        ks.extend(hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
    ct = bytes(a ^ b for a, b in zip(pt, ks[: len(pt)]))
    tag = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
    return "enc:v1:" + base64.urlsafe_b64encode(nonce + tag + ct).decode("ascii")


def decrypt_text(ciphertext: str | None, master_secret: str, *, purpose: str = "secret") -> str:
    if not ciphertext:
        return ""
    if not ciphertext.startswith("enc:v1:"):
        return ciphertext
    try:
        blob = base64.urlsafe_b64decode(ciphertext[7:].encode("ascii"))
        if len(blob) < 49:
            return ""
        nonce, tag, ct = blob[:16], blob[16:48], blob[48:]
        enc_key, mac_key = _derive_keys(master_secret, purpose)
        expected = hmac.new(mac_key, nonce + ct, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            return ""
        ks = bytearray()
        counter = 0
        while len(ks) < len(ct):
            ks.extend(hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest())
            counter += 1
        return bytes(a ^ b for a, b in zip(ct, ks[: len(ct)])).decode("utf-8")
    except Exception:
        return ""


def sign_session_token(payload: dict[str, Any], master_secret: str, ttl_seconds: int = 86400 * 7) -> str:
    body = {
        **payload,
        "iat": int(time.time()),
        "exp": int(time.time()) + ttl_seconds,
    }
    raw = base64.urlsafe_b64encode(
        json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    _, mac_key = _derive_keys(master_secret, "admin_session")
    sig = base64.urlsafe_b64encode(hmac.new(mac_key, raw.encode("ascii"), hashlib.sha256).digest()).decode("ascii")
    return f"{raw}.{sig}"


def verify_session_token(token: str | None, master_secret: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    raw, sig = token.split(".", 1)
    _, mac_key = _derive_keys(master_secret, "admin_session")
    expected = base64.urlsafe_b64encode(
        hmac.new(mac_key, raw.encode("ascii"), hashlib.sha256).digest()
    ).decode("ascii")
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        padded = raw + "=" * (-len(raw) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


# ---------------------------------------------------------------- TOTP MFA (RFC 6238)

def generate_totp_secret(length_bytes: int = 20) -> str:
    raw = secrets.token_bytes(length_bytes)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def generate_recovery_codes(count: int = 8) -> list[str]:
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    codes: list[str] = []
    for _ in range(count):
        part1 = "".join(secrets.choice(alphabet) for _ in range(4))
        part2 = "".join(secrets.choice(alphabet) for _ in range(4))
        codes.append(f"{part1}-{part2}")
    return codes


def compute_totp(secret_b32: str, *, for_time: int | None = None, step: int = 30, digits: int = 6) -> str:
    normalized = secret_b32.strip().replace(" ", "").upper()
    padded = normalized + "=" * (-len(normalized) % 8)
    key = base64.b32decode(padded, casefold=True)
    counter = int((for_time if for_time is not None else time.time()) // step)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(code_int % (10**digits)).zfill(digits)


def verify_totp(secret_b32: str, code: str, *, window: int = 1, now_ts: int | None = None) -> bool:
    clean = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(clean) != 6:
        return False
    base_ts = int(now_ts if now_ts is not None else time.time())
    for delta in range(-window, window + 1):
        try:
            expected = compute_totp(secret_b32, for_time=base_ts + delta * 30)
            if hmac.compare_digest(clean, expected):
                return True
        except Exception:
            return False
    return False


def build_otpauth_uri(secret_b32: str, account: str = "admin", issuer: str = "Chat Enhance Server") -> str:
    label = quote(f"{issuer}:{account}")
    iss = quote(issuer)
    return f"otpauth://totp/{label}?secret={secret_b32}&issuer={iss}&algorithm=SHA1&digits=6&period=30"


def build_qr_svg_data_uri(text: str) -> str:
    """在服务端本地生成纯矢量 SVG 二维码 Data URI（零外部请求，确保 TOTP 密钥绝不外泄）。"""
    import segno

    qr = segno.make(text, error="m")
    return qr.svg_data_uri(scale=6, border=2, dark="#0f172a", light="#ffffff")
