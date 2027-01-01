"""Studio 工作台主通道接口（/api/v1/studio/* 与免版本简写 /api/*）。

专为主通道 000 设计：
- 版本化 Studio 标准路径：/api/v1/studio/sync/*, /api/v1/studio/asr/*, /api/v1/studio/tts/*
- 简洁直连路径：/api/sync/*, /api/asr/*, /api/tts/*
全部绑定主通道 000 访问令牌鉴权。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, WebSocket
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..auth import extract_bearer_or_access_token
from ..schemas import (
    ChangesPullOut,
    ChangesPushIn,
    ChangesPushOut,
    EntityTypeLiteral,
    HandshakeOut,
    ObjectUploadOut,
)
from ..services import asr_service, channel_service as ch_svc, sync_service, tts_service
from ..settings_store import settings_store

router = APIRouter(tags=["studio"])


class StudioAsrPatchIn(BaseModel):
    model: str = Field(..., min_length=1, max_length=128)


class StudioTtsPatchIn(BaseModel):
    voice: str | None = Field(default=None, min_length=1, max_length=128)
    rate: float | None = Field(default=None, ge=0.5, le=2.0)
    mobile_voices: list[str] | None = Field(default=None, max_length=100)


class StudioTtsSynthesizeIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    voice: str | None = Field(default=None, max_length=128)
    rate: float | None = Field(default=None, ge=0.5, le=2.0)


async def _require_master_channel(request: Request, *, capability: str | None = None) -> dict[str, Any]:
    tok = extract_bearer_or_access_token(request.headers)
    row, err = await ch_svc.authenticate_default_channel(tok)
    if err or not row:
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "UNAUTHORIZED", "message": "缺少或错误的主通道访问令牌"}},
        )
    if capability and not int(row.get(f"{capability}_enabled") or 0):
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "CAPABILITY_DISABLED", "message": f"主通道未开通 {capability.upper()} 能力"}},
        )
    telemetry = ch_svc.extract_client_telemetry(
        request.headers,
        client_host=request.client.host if request.client else None,
    )
    await ch_svc.record_device_activity(ch_svc.OWNER_CHANNEL_ID, telemetry, endpoint=request.url.path)
    return row


# ---------------- SYNC ----------------

@router.get("/api/v1/studio/sync/handshake", response_model=HandshakeOut)
@router.get("/api/sync/handshake", response_model=HandshakeOut)
async def studio_handshake(request: Request) -> HandshakeOut:
    await _require_master_channel(request, capability="sync")
    return await sync_service.get_handshake(ch_svc.OWNER_CHANNEL_ID)


@router.get("/api/v1/studio/sync/changes", response_model=ChangesPullOut)
@router.get("/api/sync/changes", response_model=ChangesPullOut)
async def studio_pull_changes(
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    limit: int | None = Query(default=None, ge=1, le=1000),
    entity_type: EntityTypeLiteral | None = Query(default=None),
) -> ChangesPullOut:
    await _require_master_channel(request, capability="sync")
    return await sync_service.pull_changes(
        ch_svc.OWNER_CHANNEL_ID,
        after_seq=after_seq,
        limit=limit,
        entity_type=entity_type,
    )


@router.post("/api/v1/studio/sync/changes", response_model=ChangesPushOut)
@router.post("/api/sync/changes", response_model=ChangesPushOut)
async def studio_push_changes(body: ChangesPushIn, request: Request) -> ChangesPushOut:
    await _require_master_channel(request, capability="sync")
    return await sync_service.push_changes(ch_svc.OWNER_CHANNEL_ID, body)


@router.post("/api/v1/studio/sync/objects", response_model=ObjectUploadOut, status_code=201)
@router.post("/api/sync/objects", response_model=ObjectUploadOut, status_code=201)
async def studio_upload_object(
    request: Request,
    file: UploadFile = File(...),
    device_id: str | None = Form(default=None),
) -> ObjectUploadOut:
    await _require_master_channel(request, capability="sync")
    raw = await file.read()
    return await sync_service.upload_object(
        ch_svc.OWNER_CHANNEL_ID,
        raw=raw,
        mime_type=file.content_type,
        original_name=file.filename,
        device_id=device_id,
    )


@router.get("/api/v1/studio/sync/objects")
@router.get("/api/sync/objects")
async def studio_download_object(
    request: Request,
    key: str = Query(..., min_length=1, max_length=255),
) -> Response:
    await _require_master_channel(request, capability="sync")
    data, mime_type = await sync_service.download_object(ch_svc.OWNER_CHANNEL_ID, key)
    return Response(
        content=data,
        media_type=mime_type,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---------------- ASR ----------------

@router.get("/api/v1/studio/asr/settings")
@router.get("/api/asr/settings")
async def studio_get_asr_settings(request: Request) -> dict[str, Any]:
    await _require_master_channel(request, capability="asr")
    return asr_service.build_owner_asr_settings_payload()


@router.patch("/api/v1/studio/asr/settings")
@router.patch("/api/asr/settings")
async def studio_patch_asr_settings(body: StudioAsrPatchIn, request: Request) -> dict[str, Any]:
    row = await _require_master_channel(request, capability="asr")
    try:
        await ch_svc.update_client_asr_choice(row, body.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_ASR_MODEL", "message": str(exc)}})
    return asr_service.build_owner_asr_settings_payload()


async def _handle_studio_asr_ws(ws: WebSocket) -> None:
    tok = extract_bearer_or_access_token(ws.headers, ws.query_params)
    row, err = await ch_svc.authenticate_default_channel(tok)
    if err or not row:
        await ws.close(code=4401, reason="Unauthorized")
        return
    if not int(row.get("asr_enabled") or 0):
        await ws.close(code=4403, reason="CAPABILITY_DISABLED")
        return
    await ws.accept()
    requested = (ws.query_params.get("model") or "").strip()
    s = settings_store.ensure_loaded()
    model = requested if requested in asr_service.ASR_MODEL_BY_ID else str(s["voice"].get("default_asr_model") or "fun-asr-realtime")
    try:
        sample_rate = int(ws.query_params.get("sample_rate") or "16000")
    except ValueError:
        sample_rate = 16000
    if sample_rate not in (8000, 16000, 24000, 48000):
        sample_rate = 16000
    await asr_service.run_asr_websocket_session(ws, model=model, sample_rate=sample_rate, use_hotwords=True)


@router.websocket("/api/v1/studio/asr/stream")
async def studio_asr_stream_v1(ws: WebSocket) -> None:
    await _handle_studio_asr_ws(ws)


@router.websocket("/api/asr/stream")
async def studio_asr_stream_short(ws: WebSocket) -> None:
    await _handle_studio_asr_ws(ws)


# ---------------- TTS ----------------

@router.get("/api/v1/studio/tts/settings")
@router.get("/api/tts/settings")
async def studio_get_tts_settings(request: Request) -> dict[str, Any]:
    await _require_master_channel(request, capability="tts")
    return tts_service.build_owner_tts_settings_payload()


@router.patch("/api/v1/studio/tts/settings")
@router.patch("/api/tts/settings")
async def studio_patch_tts_settings(body: StudioTtsPatchIn, request: Request) -> dict[str, Any]:
    row = await _require_master_channel(request, capability="tts")
    if body.voice is None and body.rate is None and body.mobile_voices is None:
        raise HTTPException(status_code=400, detail={"error": {"code": "EMPTY_PATCH", "message": "缺少需要更新的参数"}})
    try:
        if body.voice is not None or body.rate is not None:
            await ch_svc.update_client_tts_choice(row, target_voice=body.voice, target_rate=body.rate)
        if body.mobile_voices is not None:
            valid_list = [v.strip() for v in body.mobile_voices if tts_service.resolve_voice_spec(v.strip())]
            if not valid_list:
                raise ValueError("音色推送列表至少需要一个有效音色")
            settings_store.update_from_admin({"voice": {"mobile_voices": valid_list}})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_TTS_VOICE", "message": str(exc)}})
    return tts_service.build_owner_tts_settings_payload()


@router.post("/api/v1/studio/tts/synthesize")
@router.post("/api/tts/synthesize")
async def studio_synthesize_tts(body: StudioTtsSynthesizeIn, request: Request) -> Response:
    await _require_master_channel(request, capability="tts")
    s = settings_store.ensure_loaded()
    target_voice = (body.voice or "").strip() or str(s["voice"].get("default_tts_voice") or "qwen31:longanqian_v3.1")
    target_rate = body.rate if body.rate is not None else float(s["voice"].get("default_tts_rate") or 1.0)
    return await tts_service.synthesize_tts_audio(text=body.text, voice_id=target_voice, rate=target_rate)
