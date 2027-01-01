"""物理隔离 BYO SYNC v1 服务（统一兼容 SQLite 与 MySQL 双引擎）。"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from ..db import UnifiedCursor, db
from ..schemas import (
    ChangesPullOut,
    ChangesPushIn,
    ChangesPushOut,
    ConversationOut,
    EntityPushResult,
    EntityTypeLiteral,
    GroupOut,
    HandshakeOut,
    MessageOut,
    ObjectUploadOut,
    VaultOut,
    VaultPushResult,
)
from ..settings_store import settings_store
from ..storage import max_object_bytes, put_channel_object, read_channel_object

SYNC_PROTOCOL_VERSION = 1


def _sync_limits() -> tuple[int, int, int]:
    sy = settings_store.ensure_loaded()["sync"]
    max_batch = max(20, int(sy.get("max_batch_items") or 200))
    default_limit = max(20, int(sy.get("default_pull_limit") or 200))
    max_limit = max(default_limit, int(sy.get("max_pull_limit") or 500))
    return max_batch, default_limit, max_limit


def _now_ms() -> int:
    return int(time.time() * 1000)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ms_to_iso(ms: int | None) -> str | None:
    if ms is None or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat(timespec="milliseconds")


def _iso_to_ms(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        dt = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000))
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * 1000))
    except Exception:
        return None


def _parse_json_list(raw: Any) -> list[dict[str, Any]] | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            parsed = json.loads(s)
            return parsed if isinstance(parsed, list) else None
        except Exception:
            return None
    return None


def _encode_continuation(val: str | dict[str, Any] | list[Any] | None) -> str | None:
    if val is None:
        return None
    if isinstance(val, str):
        return val
    return json.dumps(val, ensure_ascii=False)


def _row_to_group(row: dict[str, Any]) -> GroupOut:
    return GroupOut(
        id=str(row["entity_id"]),
        project_key=str(row.get("project_key") or "default"),
        name=str(row.get("name") or ""),
        is_default=bool(int(row.get("is_default") or 0)),
        pinned=bool(int(row.get("pinned") or 0)),
        sort_order=int(row.get("sort_order") or 0),
        created_at=int(row.get("created_at_ms") or 0),
        updated_at=int(row.get("updated_at_ms") or 0),
        deleted=bool(int(row.get("is_delete") or 0)),
        deleted_at=_iso_to_ms(row.get("deleted_at")),
        sync_seq=int(row.get("sync_seq") or 0),
        last_device_id=str(row.get("last_device_id") or ""),
    )


def _row_to_conversation(row: dict[str, Any]) -> ConversationOut:
    return ConversationOut(
        id=str(row["entity_id"]),
        project_key=str(row.get("project_key") or "default"),
        group_id=str(row.get("group_id") or ""),
        title=str(row.get("title") or ""),
        last_snippet=row.get("last_snippet"),
        pinned=bool(int(row.get("pinned") or 0)),
        created_at=int(row.get("created_at_ms") or 0),
        updated_at=int(row.get("updated_at_ms") or 0),
        deleted=bool(int(row.get("is_delete") or 0)),
        deleted_at=_iso_to_ms(row.get("deleted_at")),
        sync_seq=int(row.get("sync_seq") or 0),
        last_device_id=str(row.get("last_device_id") or ""),
    )


def _row_to_message(row: dict[str, Any]) -> MessageOut:
    return MessageOut(
        id=str(row["entity_id"]),
        conversation_id=str(row.get("conversation_id") or ""),
        role=str(row.get("role") or "user"),
        content=str(row.get("content") or ""),
        thinking_content=row.get("thinking_content"),
        continuation_json=row.get("continuation_json"),
        error=row.get("error_text"),
        attachments_json=_parse_json_list(row.get("attachments_json")),
        created_at=int(row.get("created_at_ms") or 0),
        updated_at=int(row.get("updated_at_ms") or 0),
        deleted=bool(int(row.get("is_delete") or 0)),
        deleted_at=_iso_to_ms(row.get("deleted_at")),
        sync_seq=int(row.get("sync_seq") or 0),
        last_device_id=str(row.get("last_device_id") or ""),
    )


def _row_to_vault(row: dict[str, Any]) -> VaultOut:
    return VaultOut(
        vault_key=str(row["vault_key"]),
        revision=int(row.get("revision") or 1),
        cipher_alg=str(row.get("cipher_alg") or "AES-256-GCM"),
        kdf=str(row.get("kdf") or "PBKDF2-SHA256"),
        kdf_iterations=int(row.get("kdf_iterations") or 210000),
        salt_b64=str(row.get("salt_b64") or ""),
        nonce_b64=str(row.get("nonce_b64") or ""),
        ciphertext_b64=str(row.get("ciphertext_b64") or ""),
        updated_at=int(row.get("updated_at_ms") or 0),
        deleted=bool(int(row.get("is_delete") or 0)),
        deleted_at=_iso_to_ms(row.get("deleted_at")),
        sync_seq=int(row.get("sync_seq") or 0),
        last_device_id=str(row.get("last_device_id") or ""),
    )


async def _get_latest_seq(cur: UnifiedCursor, channel_id: str) -> int:
    await cur.execute("SELECT COALESCE(MAX(seq), 0) AS latest_seq FROM sync_seq WHERE channel_id = %s", (channel_id,))
    row = await cur.fetchone()
    return int((row or {}).get("latest_seq") or 0)


async def _alloc_seq(cur: UnifiedCursor, channel_id: str, entity_type: str, entity_key: str, device_id: str) -> int:
    await cur.execute(
        "INSERT INTO sync_seq (channel_id, entity_type, entity_key, device_id, created_at) VALUES (%s, %s, %s, %s, %s)",
        (channel_id, entity_type, entity_key[:128], device_id[:128], _utc_iso()),
    )
    return cur.lastrowid


async def get_handshake(channel_id: str) -> HandshakeOut:
    max_batch, _, _ = _sync_limits()
    row = await db.fetch_one(
        "SELECT COALESCE(MAX(seq), 0) AS latest_seq FROM sync_seq WHERE channel_id = %s",
        (channel_id,),
    )
    return HandshakeOut(
        ok=True,
        protocol_version=SYNC_PROTOCOL_VERSION,
        latest_seq=int((row or {}).get("latest_seq") or 0),
        server_time_ms=_now_ms(),
        supports_attachments=True,
        max_batch_items=max_batch,
        max_object_bytes=max_object_bytes(),
    )


async def pull_changes(
    channel_id: str,
    *,
    after_seq: int = 0,
    limit: int | None = None,
    entity_type: EntityTypeLiteral | None = None,
) -> ChangesPullOut:
    _, default_limit, max_limit = _sync_limits()
    safe_after = max(0, int(after_seq))
    safe_limit = max(1, min(int(limit or default_limit), max_limit))
    fetch_n = safe_limit + 1

    latest_row = await db.fetch_one(
        "SELECT COALESCE(MAX(seq), 0) AS latest_seq FROM sync_seq WHERE channel_id = %s",
        (channel_id,),
    )
    latest_seq = int((latest_row or {}).get("latest_seq") or 0)

    if entity_type == "groups":
        rows = await db.fetch_all(
            "SELECT * FROM sync_groups WHERE channel_id = %s AND sync_seq > %s ORDER BY sync_seq ASC LIMIT %s",
            (channel_id, safe_after, fetch_n),
        )
        has_more = len(rows) > safe_limit
        page = rows[:safe_limit]
        next_seq = int(page[-1]["sync_seq"]) if page else safe_after
        return ChangesPullOut(
            after_seq=safe_after,
            next_seq=next_seq,
            latest_seq=latest_seq,
            has_more=has_more,
            entity_type=entity_type,
            server_time_ms=_now_ms(),
            groups=[_row_to_group(r) for r in page],
        )

    if entity_type == "conversations":
        rows = await db.fetch_all(
            "SELECT * FROM sync_conversations WHERE channel_id = %s AND sync_seq > %s ORDER BY sync_seq ASC LIMIT %s",
            (channel_id, safe_after, fetch_n),
        )
        has_more = len(rows) > safe_limit
        page = rows[:safe_limit]
        next_seq = int(page[-1]["sync_seq"]) if page else safe_after
        return ChangesPullOut(
            after_seq=safe_after,
            next_seq=next_seq,
            latest_seq=latest_seq,
            has_more=has_more,
            entity_type=entity_type,
            server_time_ms=_now_ms(),
            conversations=[_row_to_conversation(r) for r in page],
        )

    if entity_type == "messages":
        rows = await db.fetch_all(
            "SELECT * FROM sync_messages WHERE channel_id = %s AND sync_seq > %s ORDER BY sync_seq ASC LIMIT %s",
            (channel_id, safe_after, fetch_n),
        )
        has_more = len(rows) > safe_limit
        page = rows[:safe_limit]
        next_seq = int(page[-1]["sync_seq"]) if page else safe_after
        return ChangesPullOut(
            after_seq=safe_after,
            next_seq=next_seq,
            latest_seq=latest_seq,
            has_more=has_more,
            entity_type=entity_type,
            server_time_ms=_now_ms(),
            messages=[_row_to_message(r) for r in page],
        )

    if entity_type == "vault":
        rows = await db.fetch_all(
            "SELECT * FROM sync_vault WHERE channel_id = %s AND sync_seq > %s ORDER BY sync_seq ASC LIMIT %s",
            (channel_id, safe_after, fetch_n),
        )
        has_more = len(rows) > safe_limit
        page = rows[:safe_limit]
        next_seq = int(page[-1]["sync_seq"]) if page else safe_after
        return ChangesPullOut(
            after_seq=safe_after,
            next_seq=next_seq,
            latest_seq=latest_seq,
            has_more=has_more,
            entity_type=entity_type,
            server_time_ms=_now_ms(),
            vault=[_row_to_vault(r) for r in page],
        )

    merged: list[tuple[int, int, str, dict[str, Any]]] = []
    queries = (
        (0, "groups", "SELECT * FROM sync_groups WHERE channel_id = %s AND sync_seq > %s ORDER BY sync_seq ASC LIMIT %s"),
        (1, "conversations", "SELECT * FROM sync_conversations WHERE channel_id = %s AND sync_seq > %s ORDER BY sync_seq ASC LIMIT %s"),
        (2, "messages", "SELECT * FROM sync_messages WHERE channel_id = %s AND sync_seq > %s ORDER BY sync_seq ASC LIMIT %s"),
        (3, "vault", "SELECT * FROM sync_vault WHERE channel_id = %s AND sync_seq > %s ORDER BY sync_seq ASC LIMIT %s"),
    )
    for order_idx, kind, sql in queries:
        for r in await db.fetch_all(sql, (channel_id, safe_after, fetch_n)):
            merged.append((int(r["sync_seq"]), order_idx, kind, r))

    merged.sort(key=lambda item: (item[0], item[1]))
    has_more = len(merged) > safe_limit
    page_items = merged[:safe_limit]

    groups_out: list[GroupOut] = []
    convs_out: list[ConversationOut] = []
    msgs_out: list[MessageOut] = []
    vault_out: list[VaultOut] = []
    for _seq, _ord, kind, r in page_items:
        if kind == "groups":
            groups_out.append(_row_to_group(r))
        elif kind == "conversations":
            convs_out.append(_row_to_conversation(r))
        elif kind == "messages":
            msgs_out.append(_row_to_message(r))
        else:
            vault_out.append(_row_to_vault(r))

    if has_more:
        next_seq = page_items[-1][0]
    elif page_items:
        next_seq = max(page_items[-1][0], latest_seq)
    else:
        next_seq = max(safe_after, latest_seq)

    return ChangesPullOut(
        after_seq=safe_after,
        next_seq=next_seq,
        latest_seq=latest_seq,
        has_more=has_more,
        entity_type=None,
        server_time_ms=_now_ms(),
        groups=groups_out,
        conversations=convs_out,
        messages=msgs_out,
        vault=vault_out,
    )


async def push_changes(channel_id: str, body: ChangesPushIn) -> ChangesPushOut:
    max_batch, _, _ = _sync_limits()
    total = len(body.groups) + len(body.conversations) + len(body.messages) + len(body.vault)
    if total > max_batch:
        raise HTTPException(status_code=400, detail=f"单批变更条目数 ({total}) 超过上限 {max_batch}")

    device_id = body.client_device_id.strip()[:128]
    now_ms = _now_ms()
    group_results: list[EntityPushResult] = []
    conv_results: list[EntityPushResult] = []
    msg_results: list[EntityPushResult] = []
    vault_results: list[VaultPushResult] = []

    async with db.transaction() as cur:
        for g in body.groups:
            await cur.execute(
                "SELECT * FROM sync_groups WHERE channel_id = %s AND entity_id = %s FOR UPDATE",
                (channel_id, g.id),
            )
            existing = await cur.fetchone()
            incoming_updated = g.updated_at or now_ms
            incoming_created = g.created_at or incoming_updated
            if existing is not None and incoming_updated < int(existing["updated_at_ms"]):
                group_results.append(
                    EntityPushResult(
                        id=g.id,
                        status="skipped_stale",
                        sync_seq=int(existing["sync_seq"]),
                        server_record=_row_to_group(existing).model_dump(),
                    )
                )
                continue
            seq = await _alloc_seq(cur, channel_id, "groups", g.id, device_id)
            del_flag = 1 if g.deleted else 0
            del_iso = _ms_to_iso(g.deleted_at or incoming_updated) if g.deleted else None
            if existing is None:
                await cur.execute(
                    """INSERT INTO sync_groups
                       (channel_id, entity_id, project_key, name, is_default, pinned, sort_order,
                        created_at_ms, updated_at_ms, sync_seq, last_device_id, is_delete, deleted_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        channel_id, g.id, g.project_key or "default", g.name,
                        1 if g.is_default else 0, 1 if g.pinned else 0, int(g.sort_order),
                        incoming_created, incoming_updated, seq, device_id, del_flag, del_iso,
                    ),
                )
            else:
                await cur.execute(
                    """UPDATE sync_groups
                       SET project_key=%s, name=%s, is_default=%s, pinned=%s, sort_order=%s,
                           created_at_ms=%s, updated_at_ms=%s, sync_seq=%s,
                           last_device_id=%s, is_delete=%s, deleted_at=%s
                       WHERE channel_id=%s AND entity_id=%s""",
                    (
                        g.project_key or "default", g.name,
                        1 if g.is_default else 0, 1 if g.pinned else 0, int(g.sort_order),
                        int(existing["created_at_ms"]) or incoming_created,
                        incoming_updated, seq, device_id, del_flag, del_iso,
                        channel_id, g.id,
                    ),
                )
            group_results.append(EntityPushResult(id=g.id, status="accepted", sync_seq=seq))

        for conv in body.conversations:
            await cur.execute(
                "SELECT * FROM sync_conversations WHERE channel_id = %s AND entity_id = %s FOR UPDATE",
                (channel_id, conv.id),
            )
            existing = await cur.fetchone()
            incoming_updated = conv.updated_at or now_ms
            incoming_created = conv.created_at or incoming_updated
            if existing is not None and incoming_updated < int(existing["updated_at_ms"]):
                conv_results.append(
                    EntityPushResult(
                        id=conv.id,
                        status="skipped_stale",
                        sync_seq=int(existing["sync_seq"]),
                        server_record=_row_to_conversation(existing).model_dump(),
                    )
                )
                continue
            seq = await _alloc_seq(cur, channel_id, "conversations", conv.id, device_id)
            del_flag = 1 if conv.deleted else 0
            del_iso = _ms_to_iso(conv.deleted_at or incoming_updated) if conv.deleted else None
            if existing is None:
                await cur.execute(
                    """INSERT INTO sync_conversations
                       (channel_id, entity_id, project_key, group_id, title, last_snippet, pinned,
                        created_at_ms, updated_at_ms, sync_seq, last_device_id, is_delete, deleted_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        channel_id, conv.id, conv.project_key or "default", conv.group_id,
                        conv.title, conv.last_snippet, 1 if conv.pinned else 0,
                        incoming_created, incoming_updated, seq, device_id, del_flag, del_iso,
                    ),
                )
            else:
                await cur.execute(
                    """UPDATE sync_conversations
                       SET project_key=%s, group_id=%s, title=%s, last_snippet=%s, pinned=%s,
                           created_at_ms=%s, updated_at_ms=%s, sync_seq=%s,
                           last_device_id=%s, is_delete=%s, deleted_at=%s
                       WHERE channel_id=%s AND entity_id=%s""",
                    (
                        conv.project_key or "default", conv.group_id, conv.title,
                        conv.last_snippet, 1 if conv.pinned else 0,
                        int(existing["created_at_ms"]) or incoming_created,
                        incoming_updated, seq, device_id, del_flag, del_iso,
                        channel_id, conv.id,
                    ),
                )
            conv_results.append(EntityPushResult(id=conv.id, status="accepted", sync_seq=seq))

        for m in body.messages:
            await cur.execute(
                "SELECT * FROM sync_messages WHERE channel_id = %s AND entity_id = %s FOR UPDATE",
                (channel_id, m.id),
            )
            existing = await cur.fetchone()
            incoming_updated = m.updated_at or m.created_at or now_ms
            incoming_created = m.created_at or incoming_updated
            if existing is not None and not m.deleted and incoming_updated < int(existing["updated_at_ms"]):
                msg_results.append(
                    EntityPushResult(
                        id=m.id,
                        status="skipped_stale",
                        sync_seq=int(existing["sync_seq"]),
                        server_record=_row_to_message(existing).model_dump(),
                    )
                )
                continue
            seq = await _alloc_seq(cur, channel_id, "messages", m.id, device_id)
            del_flag = 1 if m.deleted else 0
            del_iso = _ms_to_iso(m.deleted_at or incoming_updated) if m.deleted else None
            att_json = json.dumps(m.attachments_json, ensure_ascii=False) if m.attachments_json is not None else None
            cont_raw = _encode_continuation(m.continuation_json)
            if existing is None:
                await cur.execute(
                    """INSERT INTO sync_messages
                       (channel_id, entity_id, conversation_id, role, content, thinking_content,
                        continuation_json, error_text, attachments_json,
                        created_at_ms, updated_at_ms, sync_seq, last_device_id, is_delete, deleted_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        channel_id, m.id, m.conversation_id, m.role, m.content, m.thinking_content,
                        cont_raw, m.error, att_json,
                        incoming_created, incoming_updated, seq, device_id, del_flag, del_iso,
                    ),
                )
            else:
                await cur.execute(
                    """UPDATE sync_messages
                       SET conversation_id=%s, role=%s, content=%s, thinking_content=%s,
                           continuation_json=%s, error_text=%s, attachments_json=%s,
                           created_at_ms=%s, updated_at_ms=%s, sync_seq=%s,
                           last_device_id=%s, is_delete=%s, deleted_at=%s
                       WHERE channel_id=%s AND entity_id=%s""",
                    (
                        m.conversation_id, m.role, m.content, m.thinking_content,
                        cont_raw, m.error, att_json,
                        int(existing["created_at_ms"]) or incoming_created,
                        incoming_updated, seq, device_id, del_flag, del_iso,
                        channel_id, m.id,
                    ),
                )
            msg_results.append(EntityPushResult(id=m.id, status="accepted", sync_seq=seq))

        for v in body.vault:
            await cur.execute(
                "SELECT * FROM sync_vault WHERE channel_id = %s AND vault_key = %s FOR UPDATE",
                (channel_id, v.vault_key),
            )
            existing = await cur.fetchone()
            incoming_updated = v.updated_at or now_ms
            del_flag = 1 if v.deleted else 0
            del_iso = _ms_to_iso(v.deleted_at or incoming_updated) if v.deleted else None

            if existing is None:
                if v.expected_revision != 0:
                    vault_results.append(
                        VaultPushResult(vault_key=v.vault_key, status="conflict", revision=0, sync_seq=0, latest=None)
                    )
                    continue
                new_rev = 1
                seq = await _alloc_seq(cur, channel_id, "vault", v.vault_key, device_id)
                await cur.execute(
                    """INSERT INTO sync_vault
                       (channel_id, vault_key, revision, cipher_alg, kdf, kdf_iterations,
                        salt_b64, nonce_b64, ciphertext_b64,
                        updated_at_ms, sync_seq, last_device_id, is_delete, deleted_at)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        channel_id, v.vault_key, new_rev, v.cipher_alg, v.kdf, int(v.kdf_iterations),
                        v.salt_b64, v.nonce_b64, v.ciphertext_b64,
                        incoming_updated, seq, device_id, del_flag, del_iso,
                    ),
                )
                vault_results.append(
                    VaultPushResult(vault_key=v.vault_key, status="accepted", revision=new_rev, sync_seq=seq)
                )
                continue

            cur_rev = int(existing["revision"])
            if (
                v.expected_revision == cur_rev - 1
                and existing["ciphertext_b64"] == v.ciphertext_b64
                and existing["nonce_b64"] == v.nonce_b64
                and existing["salt_b64"] == v.salt_b64
            ):
                vault_results.append(
                    VaultPushResult(vault_key=v.vault_key, status="accepted", revision=cur_rev, sync_seq=int(existing["sync_seq"]))
                )
                continue

            if v.expected_revision != cur_rev:
                vault_results.append(
                    VaultPushResult(
                        vault_key=v.vault_key,
                        status="conflict",
                        revision=cur_rev,
                        sync_seq=int(existing["sync_seq"]),
                        latest=_row_to_vault(existing),
                    )
                )
                continue

            new_rev = cur_rev + 1
            seq = await _alloc_seq(cur, channel_id, "vault", v.vault_key, device_id)
            await cur.execute(
                """UPDATE sync_vault
                   SET revision=%s, cipher_alg=%s, kdf=%s, kdf_iterations=%s,
                       salt_b64=%s, nonce_b64=%s, ciphertext_b64=%s,
                       updated_at_ms=%s, sync_seq=%s, last_device_id=%s,
                       is_delete=%s, deleted_at=%s
                   WHERE channel_id=%s AND vault_key=%s""",
                (
                    new_rev, v.cipher_alg, v.kdf, int(v.kdf_iterations),
                    v.salt_b64, v.nonce_b64, v.ciphertext_b64,
                    incoming_updated, seq, device_id, del_flag, del_iso,
                    channel_id, v.vault_key,
                ),
            )
            vault_results.append(
                VaultPushResult(vault_key=v.vault_key, status="accepted", revision=new_rev, sync_seq=seq)
            )

        server_seq = await _get_latest_seq(cur, channel_id)

    return ChangesPushOut(
        ok=True,
        server_seq=server_seq,
        server_time_ms=_now_ms(),
        groups=group_results,
        conversations=conv_results,
        messages=msg_results,
        vault=vault_results,
    )


async def upload_object(
    channel_id: str,
    *,
    raw: bytes,
    mime_type: str | None,
    original_name: str | None,
    device_id: str | None,
) -> ObjectUploadOut:
    asset = await put_channel_object(
        channel_id,
        data=raw,
        mime_type=mime_type,
        original_name=original_name,
        device_id=device_id,
    )
    return ObjectUploadOut(
        ok=True,
        object_key=str(asset["object_key"]),
        name=str(asset.get("original_name") or Path(str(asset["object_key"])).name),
        mime_type=str(asset.get("mime_type") or "application/octet-stream"),
        size_bytes=int(asset.get("size_bytes") or len(raw)),
        sha256=str(asset.get("sha256") or ""),
    )


async def download_object(channel_id: str, key: str) -> tuple[bytes, str]:
    return await read_channel_object(channel_id, key)
