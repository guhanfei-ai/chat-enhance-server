"""BYO Sync v1 开放协议 Pydantic 数据契约。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

EntityTypeLiteral = Literal["groups", "conversations", "messages", "vault"]


class HandshakeOut(BaseModel):
    ok: bool = True
    protocol_version: int = 1
    latest_seq: int = 0
    server_time_ms: int
    supports_attachments: bool = True
    max_batch_items: int = 200
    max_object_bytes: int = 104857600


class GroupIn(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    project_key: str = Field(default="default", min_length=1, max_length=128)
    name: str = Field(default="", max_length=255)
    is_default: bool = False
    pinned: bool = False
    sort_order: int = 0
    created_at: int = Field(default=0, ge=0)
    updated_at: int = Field(default=0, ge=0)
    deleted: bool = False
    deleted_at: int | None = Field(default=None, ge=0)


class GroupOut(BaseModel):
    id: str
    project_key: str
    name: str
    is_default: bool
    pinned: bool
    sort_order: int
    created_at: int
    updated_at: int
    deleted: bool
    deleted_at: int | None
    sync_seq: int
    last_device_id: str


class ConversationIn(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    project_key: str = Field(default="default", min_length=1, max_length=128)
    group_id: str = Field(..., min_length=1, max_length=64)
    title: str = Field(default="", max_length=500)
    last_snippet: str | None = None
    pinned: bool = False
    created_at: int = Field(default=0, ge=0)
    updated_at: int = Field(default=0, ge=0)
    deleted: bool = False
    deleted_at: int | None = Field(default=None, ge=0)


class ConversationOut(BaseModel):
    id: str
    project_key: str
    group_id: str
    title: str
    last_snippet: str | None
    pinned: bool
    created_at: int
    updated_at: int
    deleted: bool
    deleted_at: int | None
    sync_seq: int
    last_device_id: str


class MessageIn(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    conversation_id: str = Field(..., min_length=1, max_length=64)
    role: str = Field(default="user", min_length=1, max_length=24)
    content: str = Field(default="")
    thinking_content: str | None = None
    continuation_json: str | dict[str, Any] | list[Any] | None = None
    error: str | None = None
    attachments_json: list[dict[str, Any]] | None = None
    created_at: int = Field(default=0, ge=0)
    updated_at: int = Field(default=0, ge=0)
    deleted: bool = False
    deleted_at: int | None = Field(default=None, ge=0)


class MessageOut(BaseModel):
    id: str
    conversation_id: str
    role: str
    content: str
    thinking_content: str | None
    continuation_json: str | None
    error: str | None
    attachments_json: list[dict[str, Any]] | None
    created_at: int
    updated_at: int
    deleted: bool
    deleted_at: int | None
    sync_seq: int
    last_device_id: str


class VaultIn(BaseModel):
    vault_key: str = Field(..., min_length=1, max_length=64)
    expected_revision: int = Field(..., ge=0)
    cipher_alg: str = Field(default="AES-256-GCM", min_length=1, max_length=32)
    kdf: str = Field(default="PBKDF2-SHA256", min_length=1, max_length=32)
    kdf_iterations: int = Field(default=210000, ge=1000)
    salt_b64: str = Field(..., min_length=1, max_length=255)
    nonce_b64: str = Field(..., min_length=1, max_length=255)
    ciphertext_b64: str = Field(..., min_length=1)
    updated_at: int = Field(default=0, ge=0)
    deleted: bool = False
    deleted_at: int | None = Field(default=None, ge=0)


class VaultOut(BaseModel):
    vault_key: str
    revision: int
    cipher_alg: str
    kdf: str
    kdf_iterations: int
    salt_b64: str
    nonce_b64: str
    ciphertext_b64: str
    updated_at: int
    deleted: bool
    deleted_at: int | None
    sync_seq: int
    last_device_id: str


class ChangesPullOut(BaseModel):
    ok: bool = True
    after_seq: int
    next_seq: int
    latest_seq: int
    has_more: bool
    entity_type: EntityTypeLiteral | None = None
    server_time_ms: int
    groups: list[GroupOut] = Field(default_factory=list)
    conversations: list[ConversationOut] = Field(default_factory=list)
    messages: list[MessageOut] = Field(default_factory=list)
    vault: list[VaultOut] = Field(default_factory=list)


class ChangesPushIn(BaseModel):
    client_device_id: str = Field(..., min_length=1, max_length=128)
    idempotency_key: str | None = Field(default=None, max_length=128)
    groups: list[GroupIn] = Field(default_factory=list)
    conversations: list[ConversationIn] = Field(default_factory=list)
    messages: list[MessageIn] = Field(default_factory=list)
    vault: list[VaultIn] = Field(default_factory=list)


class EntityPushResult(BaseModel):
    id: str
    status: Literal["accepted", "skipped_stale"]
    sync_seq: int
    server_record: dict[str, Any] | None = None


class VaultPushResult(BaseModel):
    vault_key: str
    status: Literal["accepted", "conflict"]
    revision: int
    sync_seq: int
    latest: VaultOut | None = None


class ChangesPushOut(BaseModel):
    ok: bool = True
    server_seq: int
    server_time_ms: int
    groups: list[EntityPushResult] = Field(default_factory=list)
    conversations: list[EntityPushResult] = Field(default_factory=list)
    messages: list[EntityPushResult] = Field(default_factory=list)
    vault: list[VaultPushResult] = Field(default_factory=list)


class ObjectUploadOut(BaseModel):
    ok: bool = True
    object_key: str
    name: str
    mime_type: str
    size_bytes: int
    sha256: str
