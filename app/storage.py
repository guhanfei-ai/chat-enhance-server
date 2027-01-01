"""通道隔离对象存储：默认落盘本地 DATA_DIR/objects/，开启 COS_ENABLED 后无缝对接腾讯云 COS（纯 Python S3v4 签名，零额外 SDK 依赖）。"""
from __future__ import annotations

import hashlib
import hmac
import logging
import mimetypes
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx
from fastapi import HTTPException

from . import config as cfg_mod
from .db import db
from .settings_store import settings_store

log = logging.getLogger("chat_enhance_server.storage")

_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9._/-]{3,255}$")
_SAFE_EXT_RE = re.compile(r"^\.[A-Za-z0-9]{1,10}$")


def max_object_bytes() -> int:
    s = settings_store.ensure_loaded()
    return int(s["sync"].get("max_object_bytes") or 104857600)


def channel_namespace(channel_id: str) -> str:
    return f"channel_{channel_id}_sync"


def validate_object_key(raw_key: str) -> str:
    key = (raw_key or "").strip().lstrip("/")
    if not key or ".." in key or "\\" in key or not _SAFE_KEY_RE.fullmatch(key):
        raise ValueError("非法 object_key")
    return key


def _pick_ext(original_name: str | None, mime_type: str | None) -> str:
    if original_name:
        ext = Path(original_name).suffix.lower()
        if _SAFE_EXT_RE.fullmatch(ext):
            return ext
    if mime_type:
        guessed = mimetypes.guess_extension(mime_type.split(";")[0].strip()) or ""
        if _SAFE_EXT_RE.fullmatch(guessed):
            return guessed
    return ".bin"


# ---------------- 腾讯云 COS（S3v4 兼容，纯标准库签名 + httpx） ----------------

def resolve_cos_base_url(bucket: str, region: str, endpoint: str = "") -> str:
    b = (bucket or "").strip()
    r = (region or "").strip() or "ap-shanghai"
    ep = (endpoint or "").strip().rstrip("/")
    if ep:
        parsed = urlparse(ep)
        host = (parsed.netloc or "").lower()
        if b and host and not host.startswith(f"{b.lower()}."):
            if host.startswith("cos.") and host.endswith(".myqcloud.com"):
                scheme = parsed.scheme or "https"
                return f"{scheme}://{b}.{parsed.netloc}"
        return ep
    if not b:
        raise ValueError("请填写 COS 存储桶名称（COS_BUCKET）或自定义端点（COS_ENDPOINT）")
    return f"https://{b}.cos.{r}.myqcloud.com"


def cos_remote_key(object_key: str, prefix: str = "") -> str:
    clean_key = validate_object_key(object_key)
    p = (prefix or "").strip().strip("/")
    return f"{p}/{clean_key}" if p else clean_key


def sigv4_sign_headers(
    *,
    method: str,
    url: str,
    payload: bytes,
    region: str,
    secret_id: str,
    secret_key: str,
    query_params: dict[str, str] | None = None,
    extra_headers: dict[str, str] | None = None,
    now_utc: datetime | None = None,
) -> tuple[str, dict[str, str]]:
    parsed = urlparse(url)
    host = parsed.netloc
    canonical_uri = quote(parsed.path or "/", safe="/-_.~")

    canonical_query = ""
    full_url = url
    if query_params:
        sorted_items = sorted((str(k), str(v)) for k, v in query_params.items())
        canonical_query = "&".join(
            f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted_items
        )
        full_url = f"{url}?{urlencode(sorted_items)}"

    dt = now_utc or datetime.now(timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    headers_lower: dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if extra_headers:
        for k, v in extra_headers.items():
            kl = k.strip().lower()
            if kl:
                headers_lower[kl] = str(v).strip()

    sorted_keys = sorted(headers_lower.keys())
    canonical_headers = "".join(f"{k}:{headers_lower[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    reg = (region or "").strip() or "ap-shanghai"
    credential_scope = f"{date_stamp}/{reg}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    def _hmac(key_bytes: bytes, msg: str) -> bytes:
        return hmac.new(key_bytes, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = _hmac(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac(k_date, reg)
    k_service = _hmac(k_region, "s3")
    k_signing = _hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out = {k: v for k, v in headers_lower.items() if k != "host"}
    out["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return full_url, out


def _env_cos_cfg() -> dict[str, str]:
    cfg = cfg_mod.boot_config
    return {
        "region": cfg.cos_region,
        "bucket": cfg.cos_bucket,
        "secret_id": cfg.cos_secret_id,
        "secret_key": cfg.cos_secret_key,
        "endpoint": cfg.cos_endpoint,
        "prefix": cfg.cos_prefix,
    }


async def cos_head_object(
    client: httpx.AsyncClient,
    object_key: str,
    cos_cfg: dict[str, str],
) -> tuple[bool, int | None]:
    base_url = resolve_cos_base_url(cos_cfg["bucket"], cos_cfg["region"], cos_cfg.get("endpoint", ""))
    rkey = cos_remote_key(object_key, cos_cfg.get("prefix", ""))
    url, headers = sigv4_sign_headers(
        method="HEAD",
        url=f"{base_url}/{rkey}",
        payload=b"",
        region=cos_cfg["region"],
        secret_id=cos_cfg["secret_id"],
        secret_key=cos_cfg["secret_key"],
    )
    resp = await client.head(url, headers=headers)
    if resp.status_code == 200:
        cl = resp.headers.get("content-length")
        return True, int(cl) if cl and cl.isdigit() else None
    if resp.status_code == 404:
        return False, None
    raise RuntimeError(f"COS HEAD {rkey} 失败：HTTP {resp.status_code}")


async def cos_put_object(
    client: httpx.AsyncClient,
    object_key: str,
    data: bytes,
    cos_cfg: dict[str, str],
    *,
    mime_type: str = "application/octet-stream",
    sha256_hex: str = "",
) -> None:
    base_url = resolve_cos_base_url(cos_cfg["bucket"], cos_cfg["region"], cos_cfg.get("endpoint", ""))
    rkey = cos_remote_key(object_key, cos_cfg.get("prefix", ""))
    extra = {"content-type": mime_type}
    if sha256_hex:
        extra["x-amz-meta-sha256"] = sha256_hex
    url, headers = sigv4_sign_headers(
        method="PUT",
        url=f"{base_url}/{rkey}",
        payload=data,
        region=cos_cfg["region"],
        secret_id=cos_cfg["secret_id"],
        secret_key=cos_cfg["secret_key"],
        extra_headers=extra,
    )
    resp = await client.put(url, content=data, headers=headers)
    if resp.status_code not in (200, 201, 204):
        raise RuntimeError(f"COS PUT {rkey} 失败：HTTP {resp.status_code} {resp.text[:160]}")


async def cos_get_object(
    client: httpx.AsyncClient,
    object_key: str,
    cos_cfg: dict[str, str],
) -> tuple[bytes, str] | None:
    base_url = resolve_cos_base_url(cos_cfg["bucket"], cos_cfg["region"], cos_cfg.get("endpoint", ""))
    rkey = cos_remote_key(object_key, cos_cfg.get("prefix", ""))
    url, headers = sigv4_sign_headers(
        method="GET",
        url=f"{base_url}/{rkey}",
        payload=b"",
        region=cos_cfg["region"],
        secret_id=cos_cfg["secret_id"],
        secret_key=cos_cfg["secret_key"],
    )
    resp = await client.get(url, headers=headers)
    if resp.status_code == 200:
        ct = (resp.headers.get("content-type") or "application/octet-stream").split(";")[0].strip()
        return resp.content, ct
    if resp.status_code == 404:
        return None
    raise RuntimeError(f"COS GET {rkey} 失败：HTTP {resp.status_code}")


async def cos_list_objects(
    client: httpx.AsyncClient,
    cos_cfg: dict[str, str],
    *,
    max_items: int = 5000,
) -> list[dict[str, Any]]:
    """通过标准 S3 ListObjectsV2 列出前缀下全部对象，返回相对 object_key 与 size。"""
    base_url = resolve_cos_base_url(cos_cfg["bucket"], cos_cfg["region"], cos_cfg.get("endpoint", ""))
    prefix_clean = (cos_cfg.get("prefix") or "").strip().strip("/")
    list_prefix = f"{prefix_clean}/" if prefix_clean else ""

    items: list[dict[str, Any]] = []
    continuation_token = ""

    while len(items) < max_items:
        q: dict[str, str] = {"list-type": "2", "max-keys": "1000"}
        if list_prefix:
            q["prefix"] = list_prefix
        if continuation_token:
            q["continuation-token"] = continuation_token

        url, headers = sigv4_sign_headers(
            method="GET",
            url=f"{base_url}/",
            payload=b"",
            region=cos_cfg["region"],
            secret_id=cos_cfg["secret_id"],
            secret_key=cos_cfg["secret_key"],
            query_params=q,
        )
        resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            raise RuntimeError(f"COS ListObjects 失败：HTTP {resp.status_code} {resp.text[:200]}")

        root = ET.fromstring(resp.text)
        # 兼容带或不带 S3 XML namespace
        def _find_all(parent: ET.Element, tag: str) -> list[ET.Element]:
            return [el for el in parent if el.tag.endswith(f"}}{tag}") or el.tag == tag]

        def _find_text(parent: ET.Element, tag: str) -> str:
            for el in parent:
                if el.tag.endswith(f"}}{tag}") or el.tag == tag:
                    return (el.text or "").strip()
            return ""

        for node in _find_all(root, "Contents"):
            raw_k = _find_text(node, "Key")
            size_raw = _find_text(node, "Size")
            if not raw_k or raw_k.endswith("/"):
                continue
            rel = raw_k[len(list_prefix) :] if (list_prefix and raw_k.startswith(list_prefix)) else raw_k
            rel = rel.lstrip("/")
            if not rel:
                continue
            items.append({"object_key": rel, "size_bytes": int(size_raw) if size_raw.isdigit() else 0})
            if len(items) >= max_items:
                break

        is_truncated = _find_text(root, "IsTruncated").lower() == "true"
        continuation_token = _find_text(root, "NextContinuationToken")
        if not is_truncated or not continuation_token:
            break

    return items


# ---------------- 通道对象读写入口 ----------------

async def put_channel_object(
    channel_id: str,
    *,
    data: bytes,
    mime_type: str | None,
    original_name: str | None,
    device_id: str | None,
) -> dict[str, Any]:
    limit = max_object_bytes()
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="上传文件不能为空")
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"附件大小超过限制 ({limit} bytes)")

    clean_mime = (mime_type or "application/octet-stream").split(";")[0].strip()[:128] or "application/octet-stream"
    ext = _pick_ext(original_name, clean_mime)
    digest = hashlib.sha256(data).hexdigest()
    now = datetime.now(timezone.utc)
    ns = channel_namespace(channel_id)
    object_key = f"{ns}/{now.strftime('%Y%m')}/{uuid.uuid4().hex}{ext}"

    root = cfg_mod.boot_config.objects_dir.resolve()
    target = (root / object_key).resolve()
    if root not in target.parents:
        raise HTTPException(status_code=400, detail="非法对象路径")

    if cfg_mod.boot_config.use_cos:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                await cos_put_object(
                    client,
                    object_key,
                    data,
                    _env_cos_cfg(),
                    mime_type=clean_mime,
                    sha256_hex=digest,
                )
        except Exception as exc:
            log.error("COS upload failed for %s: %s", object_key, exc)
            raise HTTPException(status_code=502, detail=f"上传至腾讯云 COS 失败：{exc}") from exc
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    clean_name = Path(original_name or target.name).name[:255]
    created_iso = now.isoformat(timespec="seconds")
    await db.execute(
        """INSERT INTO sync_objects
           (channel_id, object_key, original_name, mime_type, size_bytes, sha256, device_id, created_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (channel_id, object_key, clean_name, clean_mime, len(data), digest, (device_id or "").strip()[:128], created_iso),
    )
    return {
        "object_key": object_key,
        "original_name": clean_name,
        "mime_type": clean_mime,
        "size_bytes": len(data),
        "sha256": digest,
    }


async def read_channel_object(channel_id: str, raw_key: str) -> tuple[bytes, str]:
    try:
        clean_key = validate_object_key(raw_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    prefix = f"{channel_namespace(channel_id)}/"
    if not clean_key.startswith(prefix):
        raise HTTPException(status_code=403, detail=f"禁止跨通道访问非 {channel_id} 命名空间对象")

    row = await db.fetch_one(
        "SELECT mime_type FROM sync_objects WHERE channel_id = %s AND object_key = %s AND is_delete = 0",
        (channel_id, clean_key),
    )
    root = cfg_mod.boot_config.objects_dir.resolve()
    target = (root / clean_key).resolve()
    if root not in target.parents:
        raise HTTPException(status_code=400, detail="非法对象路径")

    if target.is_file():
        mime_type = str((row or {}).get("mime_type") or mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        return target.read_bytes(), mime_type

    if cfg_mod.boot_config.use_cos:
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                fetched = await cos_get_object(client, clean_key, _env_cos_cfg())
        except Exception as exc:
            log.error("COS read failed for %s: %s", clean_key, exc)
            raise HTTPException(status_code=502, detail=f"从腾讯云 COS 读取附件失败：{exc}") from exc
        if fetched is not None:
            data, cos_mime = fetched
            mime_type = str((row or {}).get("mime_type") or cos_mime or "application/octet-stream")
            return data, mime_type

    raise HTTPException(status_code=404, detail="对象不存在")
