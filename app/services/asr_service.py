"""多厂商实时流式语音识别服务（阿里云百炼 / 火山云豆包 / MiniMax）。

所有云厂商 API 凭证均从同级目录 setting.json 热读取，改完立即生效，无需重启进程。
"""
from __future__ import annotations

import asyncio
import gzip
import io
import json
import logging
import struct
import uuid
import wave
from typing import Any

import httpx
import websockets
from fastapi import WebSocket, WebSocketDisconnect

from ..settings_store import DEFAULT_ASR_MODEL, settings_store

log = logging.getLogger("chat_enhance_server.asr")

_MAX_PRE_READY_BUFFER_BYTES = 512 * 1024
_MAX_MINIMAX_AUDIO_BYTES = 16 * 1024 * 1024

ASR_PROVIDER_CATALOG: list[dict[str, Any]] = [
    {
        "id": "aliyun",
        "name": "阿里云百炼",
        "en": "ALIYUN DASHSCOPE",
        "subtitle": "Fun-ASR · Qwen-Audio-3.1-ASR 实时流式语音识别",
        "status": "ready",
    },
    {
        "id": "volcengine",
        "name": "火山云豆包",
        "en": "VOLCENGINE DOUBAO",
        "subtitle": "豆包大模型流式语音识别 2.0 / 1.0",
        "status": "ready",
    },
    {
        "id": "minimax",
        "name": "MiniMax",
        "en": "MINIMAX ASR",
        "subtitle": "海螺语音转文字 asr-1.0（松手整段高精度转写）",
        "status": "ready",
    },
]

ASR_MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "id": "fun-asr-realtime",
        "provider": "aliyun",
        "provider_name": "阿里云百炼",
        "name": "Fun-ASR 实时语音识别",
        "short_label": "Fun-ASR",
        "tier": "经典流式",
        "description": "边说边出字流畅跟手、延迟低、标点稳定。",
        "tags": ["实时流式", "低延迟", "语义标点"],
    },
    {
        "id": "qwen-audio-3.1-asr-flash-message",
        "provider": "aliyun",
        "provider_name": "阿里云百炼",
        "name": "Qwen-Audio-3.1-ASR-Message",
        "short_label": "Qwen-3.1",
        "tier": "新一代语音大模型",
        "description": "强抗噪、懂语境、原生流式上屏。",
        "tags": ["大模型底座", "流式上屏", "语境纠错"],
    },
    {
        "id": "volcengine:seedasr-2.0",
        "provider": "volcengine",
        "provider_name": "火山云豆包",
        "resource_id": "volc.seedasr.sauc.duration",
        "name": "豆包语音识别大模型 2.0",
        "short_label": "豆包ASR 2.0",
        "tier": "火山旗舰流式",
        "description": "新一代大模型流式语音识别，语境理解与口语抗噪出色。",
        "tags": ["豆包2.0", "流式上屏", "强抗噪"],
    },
    {
        "id": "volcengine:bigasr-1.0",
        "provider": "volcengine",
        "provider_name": "火山云豆包",
        "resource_id": "volc.bigasr.sauc.duration",
        "name": "豆包语音识别大模型 1.0",
        "short_label": "豆包ASR 1.0",
        "tier": "火山经典流式",
        "description": "低延迟出字稳健，中英文混说流畅自然。",
        "tags": ["豆包1.0", "流式上屏", "中英混说"],
    },
    {
        "id": "minimax:asr-1.0",
        "provider": "minimax",
        "provider_name": "MiniMax",
        "name": "MiniMax ASR-1.0 高精度识别",
        "short_label": "MiniMax ASR",
        "tier": "整段高精度转写",
        "description": "全程采集音频，松手后整段高精度转写，标点自然。",
        "tags": ["整段高精度", "语义连贯"],
    },
]

ASR_MODEL_BY_ID: dict[str, dict[str, Any]] = {item["id"]: item for item in ASR_MODEL_CATALOG}


def build_owner_asr_settings_payload() -> dict[str, Any]:
    s = settings_store.ensure_loaded()
    creds = settings_store.get_provider_credentials()
    model = str(s["voice"].get("default_asr_model") or DEFAULT_ASR_MODEL)
    if model not in ASR_MODEL_BY_ID:
        model = DEFAULT_ASR_MODEL

    aliyun_ok = bool(creds["aliyun"]["api_key"])
    volc_ok = bool(creds["volcengine"]["api_key"])
    minimax_ok = bool(creds["minimax"]["api_key"])

    providers = []
    for p in ASR_PROVIDER_CATALOG:
        pid = p["id"]
        ok = aliyun_ok if pid == "aliyun" else (volc_ok if pid == "volcengine" else minimax_ok)
        providers.append({**p, "configured": ok, "auth_mode": "api_key" if ok else "none"})

    active_provider = str((ASR_MODEL_BY_ID.get(model) or {}).get("provider") or "aliyun")
    active_configured = (
        volc_ok if active_provider == "volcengine" else (minimax_ok if active_provider == "minimax" else aliyun_ok)
    )
    return {
        "model": model,
        "default_model": DEFAULT_ASR_MODEL,
        "source": "setting.json",
        "configured": active_configured,
        "vocabulary_configured": bool(creds["aliyun"]["vocabulary_id"]),
        "updated_at": s["voice"].get("updated_at") or s.get("updated_at"),
        "providers": providers,
        "options": ASR_MODEL_CATALOG,
    }


def _build_full_text(committed: dict[int, str], current_id: int | None, current_text: str) -> str:
    parts = [committed[sid] for sid in sorted(committed.keys()) if committed[sid]]
    if current_id is not None and current_text and current_id not in committed:
        parts.append(current_text)
    return "".join(parts)


async def _safe_send_json(ws: WebSocket, payload: dict[str, Any]) -> None:
    try:
        await ws.send_json(payload)
    except Exception:
        pass


def _volc_pack_full_client_request(payload_dict: dict[str, Any]) -> bytes:
    header = bytes([
        (0x1 << 4) | 0x1,
        (0x1 << 4) | 0x0,
        (0x1 << 4) | 0x1,
        0x00,
    ])
    body = gzip.compress(json.dumps(payload_dict, ensure_ascii=False).encode("utf-8"))
    return header + struct.pack(">I", len(body)) + body


def _volc_pack_audio_chunk(chunk: bytes, *, is_last: bool = False) -> bytes:
    flags = 0x2 if is_last else 0x0
    header = bytes([
        (0x1 << 4) | 0x1,
        (0x2 << 4) | flags,
        (0x0 << 4) | 0x1,
        0x00,
    ])
    body = gzip.compress(chunk)
    return header + struct.pack(">I", len(body)) + body


def _volc_parse_server_frame(frame: bytes) -> tuple[int, int, dict[str, Any] | str]:
    header_size = (frame[0] & 0x0F) * 4
    msg_type = (frame[1] >> 4) & 0x0F
    flags = frame[1] & 0x0F
    serialization = (frame[2] >> 4) & 0x0F
    compression = frame[2] & 0x0F
    payload = frame[header_size:]
    if msg_type == 0xF:
        err_code = struct.unpack(">I", payload[:4])[0] if len(payload) >= 4 else 0
        msg_len = struct.unpack(">I", payload[4:8])[0] if len(payload) >= 8 else 0
        msg_bytes = payload[8 : 8 + msg_len]
        if compression == 0x1 and msg_bytes:
            msg_bytes = gzip.decompress(msg_bytes)
        return msg_type, flags, f"code={err_code} {msg_bytes.decode('utf-8', errors='replace')}"
    offset = 4 if flags in (0x1, 0x3) else 0
    if len(payload) < offset + 4:
        return msg_type, flags, {}
    size = struct.unpack(">I", payload[offset : offset + 4])[0]
    body = payload[offset + 4 : offset + 4 + size]
    if compression == 0x1 and body:
        body = gzip.decompress(body)
    if serialization == 0x1 and body:
        try:
            return msg_type, flags, json.loads(body.decode("utf-8"))
        except Exception:
            return msg_type, flags, body.decode("utf-8", errors="replace")
    return msg_type, flags, body.decode("utf-8", errors="replace")


async def _run_volcengine_asr_stream(
    *,
    ws: WebSocket,
    model: str,
    resource_id: str,
    sample_rate: int,
    use_hotwords: bool,
) -> None:
    creds = settings_store.get_provider_credentials()["volcengine"]
    api_key = creds["api_key"]
    if not api_key:
        await _safe_send_json(ws, {"event": "error", "message": "管理后台尚未配置火山云 API Key"})
        await ws.close(code=4503)
        return

    ws_url = creds["asr_ws_url"]
    request_cfg: dict[str, Any] = {
        "model_name": "bigmodel",
        "enable_itn": True,
        "enable_punc": True,
        "result_type": "full",
    }
    if use_hotwords:
        hotwords = settings_store.ensure_loaded()["voice"].get("hotwords") or []
        if hotwords:
            request_cfg["corpus"] = {
                "context": json.dumps({"hotwords": [{"word": w} for w in hotwords[:100]]}, ensure_ascii=False)
            }

    init_payload = {
        "user": {"uid": "chat-enhance-server-user"},
        "audio": {"format": "pcm", "rate": sample_rate, "bits": 16, "channel": 1},
        "request": request_cfg,
    }

    last_sent_text = ""
    cancelled = False
    upstream_done = asyncio.Event()

    try:
        async with websockets.connect(
            ws_url,
            additional_headers={
                "X-Api-Key": api_key,
                "X-Api-Resource-Id": resource_id,
                "X-Api-Request-Id": str(uuid.uuid4()),
            },
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
            max_size=2 * 1024 * 1024,
        ) as upstream:
            await upstream.send(_volc_pack_full_client_request(init_payload))
            await _safe_send_json(ws, {"event": "ready", "model": model})

            async def pump_upstream() -> None:
                nonlocal last_sent_text
                try:
                    async for raw in upstream:
                        if cancelled or not isinstance(raw, (bytes, bytearray)):
                            continue
                        mt, flags, parsed = _volc_parse_server_frame(bytes(raw))
                        if mt == 0xF:
                            await _safe_send_json(ws, {"event": "error", "message": f"火山云识别失败: {parsed}"})
                            break
                        if isinstance(parsed, dict):
                            txt = str((parsed.get("result") or {}).get("text") or "")
                            is_final = bool(flags & 0x2)
                            if txt and txt != last_sent_text:
                                last_sent_text = txt
                                await _safe_send_json(ws, {"event": "partial", "text": txt, "sentence_end": is_final})
                            if is_final:
                                await _safe_send_json(ws, {"event": "finished", "text": last_sent_text})
                                break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not cancelled:
                        await _safe_send_json(ws, {"event": "error", "message": f"火山云识别连接中断: {exc}"})
                finally:
                    upstream_done.set()

            async def pump_client() -> None:
                nonlocal cancelled
                try:
                    while not upstream_done.is_set():
                        message = await ws.receive()
                        if message.get("type") == "websocket.disconnect":
                            cancelled = True
                            break
                        raw_bytes = message.get("bytes")
                        if raw_bytes:
                            await upstream.send(_volc_pack_audio_chunk(raw_bytes, is_last=False))
                            continue
                        raw_text = message.get("text")
                        if raw_text:
                            try:
                                ctrl = json.loads(raw_text)
                            except json.JSONDecodeError:
                                continue
                            action = str(ctrl.get("action") or "").lower()
                            if action == "finish":
                                await upstream.send(_volc_pack_audio_chunk(b"", is_last=True))
                                try:
                                    await asyncio.wait_for(upstream_done.wait(), timeout=8.0)
                                except asyncio.TimeoutError:
                                    await _safe_send_json(ws, {"event": "finished", "text": last_sent_text})
                                break
                            if action == "cancel":
                                cancelled = True
                                break
                except WebSocketDisconnect:
                    cancelled = True

            up_task = asyncio.create_task(pump_upstream())
            cl_task = asyncio.create_task(pump_client())
            done, pending = await asyncio.wait({up_task, cl_task}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await asyncio.gather(*done, return_exceptions=True)
    except Exception as exc:
        log.warning("volcengine asr connect failed: %s", exc)
        await _safe_send_json(ws, {"event": "error", "message": f"无法连接火山云语音服务: {exc}"})
    finally:
        try:
            await ws.close()
        except Exception:
            pass


async def _run_minimax_asr_stream(*, ws: WebSocket, model: str, sample_rate: int) -> None:
    creds = settings_store.get_provider_credentials()["minimax"]
    api_key = creds["api_key"]
    if not api_key:
        await _safe_send_json(ws, {"event": "error", "message": "管理后台尚未配置 MiniMax API Key"})
        await ws.close(code=4503)
        return

    asr_url = creds["asr_url"]
    pcm_chunks: list[bytes] = []
    audio_bytes_total = 0

    await _safe_send_json(ws, {"event": "ready", "model": model})
    try:
        while True:
            message = await ws.receive()
            if message.get("type") == "websocket.disconnect":
                break
            raw_bytes = message.get("bytes")
            if raw_bytes:
                if audio_bytes_total + len(raw_bytes) <= _MAX_MINIMAX_AUDIO_BYTES:
                    pcm_chunks.append(raw_bytes)
                    audio_bytes_total += len(raw_bytes)
                continue
            raw_text = message.get("text")
            if not raw_text:
                continue
            try:
                ctrl = json.loads(raw_text)
            except json.JSONDecodeError:
                continue
            action = str(ctrl.get("action") or "").lower()
            if action == "cancel":
                break
            if action == "finish":
                if audio_bytes_total == 0:
                    await _safe_send_json(ws, {"event": "finished", "text": ""})
                    break
                buf = io.BytesIO()
                with wave.open(buf, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(sample_rate)
                    wf.writeframes(b"".join(pcm_chunks))
                try:
                    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
                        resp = await client.post(
                            asr_url,
                            headers={"Authorization": f"Bearer {api_key}"},
                            data={"model": "asr-1.0", "response_format": "json"},
                            files={"file": ("speech.wav", buf.getvalue(), "audio/wav")},
                        )
                    if resp.status_code != 200:
                        await _safe_send_json(ws, {"event": "error", "message": f"MiniMax ASR HTTP {resp.status_code}"})
                    else:
                        data = resp.json()
                        base_resp = data.get("base_resp") if isinstance(data, dict) else None
                        if isinstance(base_resp, dict) and base_resp.get("status_code") not in (None, 0):
                            await _safe_send_json(
                                ws,
                                {"event": "error", "message": f"MiniMax ASR 失败: {base_resp.get('status_msg')}"},
                            )
                        else:
                            final_text = str(data.get("text") or "").strip() if isinstance(data, dict) else ""
                            await _safe_send_json(ws, {"event": "finished", "text": final_text})
                except Exception as exc:
                    await _safe_send_json(ws, {"event": "error", "message": f"MiniMax ASR 请求失败: {exc}"})
                break
    except WebSocketDisconnect:
        pass
    finally:
        try:
            await ws.close()
        except Exception:
            pass


async def run_asr_websocket_session(
    ws: WebSocket,
    *,
    model: str,
    sample_rate: int = 16000,
    use_hotwords: bool = True,
) -> None:
    """运行多厂商实时流式 ASR 会话（调用方已完成鉴权与 ws.accept）。"""
    spec = ASR_MODEL_BY_ID.get(model) or {}
    provider = spec.get("provider", "aliyun")
    if provider == "volcengine":
        await _run_volcengine_asr_stream(
            ws=ws,
            model=model,
            resource_id=str(spec.get("resource_id") or "volc.seedasr.sauc.duration"),
            sample_rate=sample_rate,
            use_hotwords=use_hotwords,
        )
        return
    if provider == "minimax":
        await _run_minimax_asr_stream(ws=ws, model=model, sample_rate=sample_rate)
        return

    creds = settings_store.get_provider_credentials()["aliyun"]
    api_key = creds["api_key"]
    if not api_key:
        await _safe_send_json(ws, {"event": "error", "message": "管理后台尚未配置阿里云百炼 API Key"})
        await ws.close(code=4503)
        return

    task_id = uuid.uuid4().hex
    ws_url = creds["asr_ws_url"]
    vocab_id = creds["vocabulary_id"] if use_hotwords else ""

    params: dict[str, Any] = {"format": "pcm", "sample_rate": sample_rate}
    if model.startswith("qwen-audio-3.1-asr"):
        params["intermediate_result_enabled"] = True
    else:
        params["semantic_punctuation_enabled"] = True
    if vocab_id:
        params["vocabulary_id"] = vocab_id

    run_task_msg = {
        "header": {"action": "run-task", "task_id": task_id, "streaming": "duplex"},
        "payload": {
            "task_group": "audio",
            "task": "asr",
            "function": "recognition",
            "model": model,
            "input": {},
            "parameters": params,
        },
    }
    finish_task_msg = {
        "header": {"action": "finish-task", "task_id": task_id, "streaming": "duplex"},
        "payload": {"input": {}},
    }

    committed: dict[int, str] = {}
    current_sentence_id: int | None = None
    current_partial = ""
    last_sent_text = ""
    upstream_ready = asyncio.Event()
    upstream_done = asyncio.Event()
    cancelled = False
    finish_requested = False
    pending_chunks: list[bytes] = []
    pending_bytes = 0

    try:
        async with websockets.connect(
            ws_url,
            additional_headers={"Authorization": f"Bearer {api_key}"},
            open_timeout=10,
            ping_interval=20,
            ping_timeout=20,
            max_size=2 * 1024 * 1024,
        ) as upstream:
            await upstream.send(json.dumps(run_task_msg, ensure_ascii=False))

            async def pump_upstream() -> None:
                nonlocal current_sentence_id, current_partial, last_sent_text
                try:
                    async for raw in upstream:
                        if cancelled or not isinstance(raw, str):
                            continue
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        header = msg.get("header") or {}
                        event = str(header.get("event") or "")
                        if event == "task-started":
                            upstream_ready.set()
                            while pending_chunks and not cancelled:
                                await upstream.send(pending_chunks.pop(0))
                            if finish_requested and not cancelled:
                                await upstream.send(json.dumps(finish_task_msg, ensure_ascii=False))
                            await _safe_send_json(ws, {"event": "ready", "model": model})
                        elif event == "result-generated":
                            sentence = (msg.get("payload") or {}).get("output", {}).get("sentence") or {}
                            if not isinstance(sentence, dict) or sentence.get("heartbeat"):
                                continue
                            raw_sid = sentence.get("sentence_id")
                            sid = int(raw_sid) if isinstance(raw_sid, int) else (current_sentence_id or 1)
                            text = str(sentence.get("text") or "")
                            is_end = bool(sentence.get("sentence_end"))
                            if is_end:
                                committed[sid] = text
                                if current_sentence_id == sid:
                                    current_sentence_id = None
                                    current_partial = ""
                            else:
                                current_sentence_id = sid
                                current_partial = text
                            full_text = _build_full_text(committed, current_sentence_id, current_partial)
                            if full_text != last_sent_text or is_end:
                                last_sent_text = full_text
                                await _safe_send_json(ws, {"event": "partial", "text": full_text, "sentence_end": is_end})
                        elif event == "task-finished":
                            full_text = _build_full_text(committed, current_sentence_id, current_partial)
                            await _safe_send_json(ws, {"event": "finished", "text": full_text})
                            break
                        elif event == "task-failed":
                            err_msg = str(header.get("error_message") or header.get("error_code") or "语音识别失败")
                            await _safe_send_json(ws, {"event": "error", "message": err_msg})
                            break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not cancelled:
                        await _safe_send_json(ws, {"event": "error", "message": f"识别连接中断: {exc}"})
                finally:
                    upstream_ready.set()
                    upstream_done.set()

            async def pump_client() -> None:
                nonlocal cancelled, finish_requested, pending_bytes
                try:
                    while not upstream_done.is_set():
                        message = await ws.receive()
                        if message.get("type") == "websocket.disconnect":
                            cancelled = True
                            break
                        raw_bytes = message.get("bytes")
                        if raw_bytes:
                            if upstream_ready.is_set():
                                await upstream.send(raw_bytes)
                            elif pending_bytes + len(raw_bytes) <= _MAX_PRE_READY_BUFFER_BYTES:
                                pending_chunks.append(raw_bytes)
                                pending_bytes += len(raw_bytes)
                            continue
                        raw_text = message.get("text")
                        if raw_text:
                            try:
                                ctrl = json.loads(raw_text)
                            except json.JSONDecodeError:
                                continue
                            action = str(ctrl.get("action") or "").lower()
                            if action == "finish":
                                finish_requested = True
                                if upstream_ready.is_set():
                                    await upstream.send(json.dumps(finish_task_msg, ensure_ascii=False))
                                try:
                                    await asyncio.wait_for(upstream_done.wait(), timeout=8.0)
                                except asyncio.TimeoutError:
                                    full_text = _build_full_text(committed, current_sentence_id, current_partial)
                                    await _safe_send_json(ws, {"event": "finished", "text": full_text})
                                break
                            if action == "cancel":
                                cancelled = True
                                break
                except WebSocketDisconnect:
                    cancelled = True

            up_task = asyncio.create_task(pump_upstream())
            cl_task = asyncio.create_task(pump_client())
            done, pending = await asyncio.wait({up_task, cl_task}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await asyncio.gather(*done, return_exceptions=True)
    except Exception as exc:
        log.warning("aliyun asr connect failed: %s", exc)
        await _safe_send_json(ws, {"event": "error", "message": f"无法连接阿里云语音服务: {exc}"})
    finally:
        try:
            await ws.close()
        except Exception:
            pass
