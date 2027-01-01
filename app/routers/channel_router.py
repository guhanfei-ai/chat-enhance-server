"""通道开放路由（/api/channel/{id_or_alias}/* 与 /api/channel/activate）。

同时支持通道编号（000~999）与通道别名（default 或自定义别名），物理隔离 SYNC / ASR / TTS。
"""
from __future__ import annotations

import asyncio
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

router = APIRouter(prefix="/api/channel", tags=["channels"])


class ChannelActivateIn(BaseModel):
    activation_code: str = Field(..., min_length=8, max_length=500)
    device_id: str | None = Field(default=None, max_length=120)
    device_model: str | None = Field(default=None, max_length=120)
    os_name: str | None = Field(default=None, max_length=64)
    os_version: str | None = Field(default=None, max_length=64)
    app_name: str | None = Field(default=None, max_length=64)
    app_version: str | None = Field(default=None, max_length=64)


class ChannelAsrPatchIn(BaseModel):
    model: str = Field(..., min_length=1, max_length=128)


class ChannelTtsPatchIn(BaseModel):
    voice: str | None = Field(default=None, min_length=1, max_length=128)
    rate: float | None = Field(default=None, ge=0.5, le=2.0)


class ChannelTtsSynthesizeIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    voice: str | None = Field(default=None, max_length=128)
    rate: float | None = Field(default=None, ge=0.5, le=2.0)


def _origin_base(request: Request) -> str:
    configured = settings_store.ensure_loaded()["site"].get("public_base_url") or ""
    if configured:
        return configured.rstrip("/")
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("host") or request.url.netloc or "localhost:9090").strip()
    return f"{proto}://{host}"


async def _require_channel(
    id_or_alias: str,
    request: Request,
    *,
    capability: str | None = None,
) -> dict[str, Any]:
    tok = extract_bearer_or_access_token(request.headers)
    row, err_code = await ch_svc.authenticate_channel(id_or_alias, tok)
    if err_code == "CHANNEL_NOT_FOUND":
        raise HTTPException(status_code=404, detail={"error": {"code": "CHANNEL_NOT_FOUND", "message": f"通道 {id_or_alias} 不存在"}})
    if err_code == "CHANNEL_DISABLED":
        raise HTTPException(status_code=403, detail={"error": {"code": "CHANNEL_DISABLED", "message": f"通道 {id_or_alias} 已停用"}})
    if err_code or not row:
        raise HTTPException(status_code=401, detail={"error": {"code": "CHANNEL_UNAUTHORIZED", "message": "缺少或错误的通道访问令牌"}})

    if capability and not int(row.get(f"{capability}_enabled") or 0):
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "CAPABILITY_DISABLED", "message": f"当前通道未开通 {capability.upper()} 能力"}},
        )

    telemetry = ch_svc.extract_client_telemetry(
        request.headers,
        client_host=request.client.host if request.client else None,
    )
    await ch_svc.record_device_activity(str(row["channel_id"]), telemetry, endpoint=request.url.path)
    return row


@router.post("/activate")
async def activate_channel(body: ChannelActivateIn, request: Request) -> dict[str, Any]:
    telemetry = ch_svc.extract_client_telemetry(
        request.headers,
        client_host=request.client.host if request.client else None,
        body_overrides=body.model_dump(exclude={"activation_code"}),
    )
    payload, err = await ch_svc.activate_channel_by_code(
        body.activation_code,
        telemetry=telemetry,
        origin_base=_origin_base(request),
    )
    if err == "RATE_LIMITED":
        raise HTTPException(status_code=429, detail={"error": {"code": "RATE_LIMITED", "message": "尝试次数过多，请稍后再试"}})
    if err == "CHANNEL_DISABLED":
        raise HTTPException(status_code=403, detail={"error": {"code": "CHANNEL_DISABLED", "message": "该通道已停用"}})
    if err and err.startswith("DEVICE_LIMIT_REACHED:"):
        cap = err.split(":", 1)[1]
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "DEVICE_LIMIT_REACHED", "message": f"已达最大绑定设备数上限（{cap} 台）"}},
        )
    if err or not payload:
        raise HTTPException(status_code=401, detail={"error": {"code": "INVALID_ACTIVATION_CODE", "message": "激活码无效"}})
    return payload


@router.get("/{id_or_alias}/manifest")
async def channel_manifest(id_or_alias: str, request: Request) -> dict[str, Any]:
    row = await _require_channel(id_or_alias, request)
    ch = ch_svc.serialize_channel(row, origin_base=_origin_base(request))
    return {
        "ok": True,
        "channel_id": ch["channel_id"],
        "alias": ch["alias"],
        "name": ch["name"],
        "capabilities": ch["capabilities"],
        "asr": ch["asr"] if ch["capabilities"]["asr"] else None,
        "tts": ch["tts"] if ch["capabilities"]["tts"] else None,
        "limits": ch["limits"],
        "endpoints": ch["endpoints"],
    }


# ---------------- SYNC ----------------

@router.get("/{id_or_alias}/sync/handshake", response_model=HandshakeOut)
async def channel_sync_handshake(id_or_alias: str, request: Request) -> HandshakeOut:
    row = await _require_channel(id_or_alias, request, capability="sync")
    return await sync_service.get_handshake(str(row["channel_id"]))


@router.get("/{id_or_alias}/sync/changes", response_model=ChangesPullOut)
async def channel_sync_pull(
    id_or_alias: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    limit: int | None = Query(default=None, ge=1, le=1000),
    entity_type: EntityTypeLiteral | None = Query(default=None),
) -> ChangesPullOut:
    row = await _require_channel(id_or_alias, request, capability="sync")
    return await sync_service.pull_changes(
        str(row["channel_id"]),
        after_seq=after_seq,
        limit=limit,
        entity_type=entity_type,
    )


@router.post("/{id_or_alias}/sync/changes", response_model=ChangesPushOut)
async def channel_sync_push(id_or_alias: str, body: ChangesPushIn, request: Request) -> ChangesPushOut:
    row = await _require_channel(id_or_alias, request, capability="sync")
    return await sync_service.push_changes(str(row["channel_id"]), body)


@router.post("/{id_or_alias}/sync/objects", response_model=ObjectUploadOut, status_code=201)
async def channel_sync_upload(
    id_or_alias: str,
    request: Request,
    file: UploadFile = File(...),
    device_id: str | None = Form(default=None),
) -> ObjectUploadOut:
    row = await _require_channel(id_or_alias, request, capability="sync")
    raw = await file.read()
    return await sync_service.upload_object(
        str(row["channel_id"]),
        raw=raw,
        mime_type=file.content_type,
        original_name=file.filename,
        device_id=device_id,
    )


@router.get("/{id_or_alias}/sync/objects")
async def channel_sync_download(
    id_or_alias: str,
    request: Request,
    key: str = Query(..., min_length=1, max_length=255),
) -> Response:
    row = await _require_channel(id_or_alias, request, capability="sync")
    data, mime_type = await sync_service.download_object(str(row["channel_id"]), key)
    return Response(
        content=data,
        media_type=mime_type,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---------------- ASR ----------------

@router.get("/{id_or_alias}/asr/settings")
async def channel_asr_settings(id_or_alias: str, request: Request) -> dict[str, Any]:
    row = await _require_channel(id_or_alias, request, capability="asr")
    ch = ch_svc.serialize_channel(row)
    return {
        "channel_id": ch["channel_id"],
        "alias": ch["alias"],
        "model": ch["asr"]["model"],
        "allowed_models": ch["asr"]["allowed_models"],
        "locked": ch["asr"]["locked"],
        "options": ch["asr"]["options"],
        "updated_at": ch["updated_at"],
    }


@router.patch("/{id_or_alias}/asr/settings")
async def channel_asr_patch(id_or_alias: str, body: ChannelAsrPatchIn, request: Request) -> dict[str, Any]:
    row = await _require_channel(id_or_alias, request, capability="asr")
    try:
        ch = await ch_svc.update_client_asr_choice(row, body.model)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail={"error": {"code": "CHANNEL_MODEL_FORBIDDEN", "message": str(exc)}})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_ASR_MODEL", "message": str(exc)}})
    return {
        "channel_id": ch["channel_id"],
        "alias": ch["alias"],
        "model": ch["asr"]["model"],
        "allowed_models": ch["asr"]["allowed_models"],
        "locked": ch["asr"]["locked"],
        "options": ch["asr"]["options"],
        "updated_at": ch["updated_at"],
    }


@router.websocket("/{id_or_alias}/asr/stream")
async def channel_asr_stream(id_or_alias: str, ws: WebSocket) -> None:
    tok = extract_bearer_or_access_token(ws.headers, ws.query_params)
    row, err_code = await ch_svc.authenticate_channel(id_or_alias, tok)
    if err_code or not row:
        await ws.close(code=4401 if err_code == "CHANNEL_UNAUTHORIZED" else 4403, reason=err_code or "Unauthorized")
        return
    if not int(row.get("asr_enabled") or 0):
        await ws.close(code=4403, reason="CAPABILITY_DISABLED")
        return

    cid = str(row["channel_id"])
    ch = ch_svc.serialize_channel(row)
    requested_model = (ws.query_params.get("model") or "").strip()
    if requested_model:
        if not ch["is_owner"] and requested_model not in ch["asr"]["allowed_models"]:
            await ws.close(code=4403, reason="CHANNEL_MODEL_FORBIDDEN")
            return
        model = requested_model
    else:
        model = ch["asr"]["model"]

    daily_limit = int(row.get("daily_asr_limit") or 0)
    ok_quota, _, _ = await ch_svc.check_and_consume_daily_quota(cid, kind="asr", limit=daily_limit)
    if not ok_quota:
        await ws.close(code=4429, reason="DAILY_QUOTA_EXCEEDED")
        return

    await ws.accept()
    telemetry = ch_svc.extract_client_telemetry(ws.headers, client_host=ws.client.host if ws.client else None)
    await ch_svc.record_device_activity(cid, telemetry, endpoint="/asr/stream", asr_model=model)

    try:
        sample_rate = int(ws.query_params.get("sample_rate") or "16000")
    except ValueError:
        sample_rate = 16000
    if sample_rate not in (8000, 16000, 24000, 48000):
        sample_rate = 16000

    max_sec = int(settings_store.ensure_loaded()["channels"].get("max_asr_duration_sec") or 60)
    try:
        await asyncio.wait_for(
            asr_service.run_asr_websocket_session(ws, model=model, sample_rate=sample_rate, use_hotwords=ch["is_owner"]),
            timeout=float(max_sec),
        )
    except asyncio.TimeoutError:
        try:
            await ws.send_json({"event": "error", "message": f"单次语音已达时长上限（{max_sec} 秒）"})
            await ws.close(code=4408, reason="ASR_MAX_DURATION")
        except Exception:
            pass


# ---------------- TTS ----------------

@router.get("/{id_or_alias}/tts/settings")
async def channel_tts_settings(id_or_alias: str, request: Request) -> dict[str, Any]:
    row = await _require_channel(id_or_alias, request, capability="tts")
    ch = ch_svc.serialize_channel(row)
    return {
        "channel_id": ch["channel_id"],
        "alias": ch["alias"],
        "voice": ch["tts"]["voice"],
        "rate": ch["tts"]["rate"],
        "allowed_voices": ch["tts"]["allowed_voices"],
        "mobile_voices": ch["tts"]["allowed_voices"],
        "locked": ch["tts"]["locked"],
        "options": ch["tts"]["options"],
        "mobile_options": ch["tts"]["options"],
        "updated_at": ch["updated_at"],
    }


@router.patch("/{id_or_alias}/tts/settings")
async def channel_tts_patch(id_or_alias: str, body: ChannelTtsPatchIn, request: Request) -> dict[str, Any]:
    row = await _require_channel(id_or_alias, request, capability="tts")
    try:
        ch = await ch_svc.update_client_tts_choice(row, target_voice=body.voice, target_rate=body.rate)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail={"error": {"code": "CHANNEL_VOICE_FORBIDDEN", "message": str(exc)}})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_TTS_VOICE", "message": str(exc)}})
    return {
        "channel_id": ch["channel_id"],
        "alias": ch["alias"],
        "voice": ch["tts"]["voice"],
        "rate": ch["tts"]["rate"],
        "allowed_voices": ch["tts"]["allowed_voices"],
        "mobile_voices": ch["tts"]["allowed_voices"],
        "locked": ch["tts"]["locked"],
        "options": ch["tts"]["options"],
        "mobile_options": ch["tts"]["options"],
        "updated_at": ch["updated_at"],
    }


@router.post("/{id_or_alias}/tts/synthesize")
async def channel_tts_synthesize(id_or_alias: str, body: ChannelTtsSynthesizeIn, request: Request) -> Response:
    row = await _require_channel(id_or_alias, request, capability="tts")
    cid = str(row["channel_id"])
    ch = ch_svc.serialize_channel(row)
    target_voice = (body.voice or "").strip() or ch["tts"]["voice"]
    if not ch["is_owner"] and target_voice not in ch["tts"]["allowed_voices"]:
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "CHANNEL_VOICE_FORBIDDEN", "message": f"当前通道无权使用音色 {target_voice}"}},
        )
    daily_limit = int(row.get("daily_tts_limit") or 0)
    ok_quota, _, _ = await ch_svc.check_and_consume_daily_quota(
        cid, kind="tts", limit=daily_limit, chars=len(body.text.strip())
    )
    if not ok_quota:
        raise HTTPException(
            status_code=429,
            detail={"error": {"code": "DAILY_QUOTA_EXCEEDED", "message": f"今日语音合成次数已达上限（{daily_limit}）"}},
        )
    target_rate = body.rate if body.rate is not None else float(ch["tts"]["rate"])
    return await tts_service.synthesize_tts_audio(text=body.text, voice_id=target_voice, rate=target_rate)
