"""多厂商语音合成服务（阿里云百炼 / 火山云豆包 / MiniMax）。

所有云厂商 API 凭证均从同级目录 setting.json 热读取，无需重启进程。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import uuid
from typing import Any
from urllib.parse import quote

import httpx
import websockets
from fastapi import HTTPException
from fastapi.responses import Response

from ..settings_store import DEFAULT_MOBILE_VOICES, DEFAULT_TTS_RATE, DEFAULT_TTS_VOICE, settings_store

log = logging.getLogger("chat_enhance_server.tts")

_DASHSCOPE_QWEN_TTS_URL = (
    "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
)
_VOLC_CUSTOM_V3_RE = re.compile(r"^[A-Za-z0-9._-]{3,96}$")
_MINIMAX_CUSTOM_VOICE_RE = re.compile(r"^[A-Za-z0-9._() -]{3,110}$")

TTS_PROVIDER_CATALOG: list[dict[str, Any]] = [
    {
        "id": "aliyun",
        "name": "阿里云百炼",
        "en": "ALIYUN DASHSCOPE",
        "subtitle": "Qwen-Audio-3.1-TTS-Plus · Qwen3-TTS · CosyVoice",
        "status": "ready",
    },
    {
        "id": "volcengine",
        "name": "火山云豆包",
        "en": "VOLCENGINE DOUBAO",
        "subtitle": "豆包语音合成 Seed-TTS 3.0 / 2.0 / 1.0",
        "status": "ready",
    },
    {
        "id": "minimax",
        "name": "MiniMax",
        "en": "MINIMAX SPEECH",
        "subtitle": "海螺语音大模型 Speech 2.8 HD · Speech 2.6 Turbo",
        "status": "ready",
    },
]
TTS_PROVIDER_BY_ID: dict[str, dict[str, Any]] = {p["id"]: p for p in TTS_PROVIDER_CATALOG}

TTS_VOICE_CATALOG: list[dict[str, Any]] = [
    {
        "id": "qwen31:longanqian_v3.1",
        "provider": "aliyun",
        "voice": "longanqian_v3.1",
        "engine": "qwen31",
        "model": "qwen-audio-3.1-tts-plus",
        "name": "龙安倩 · 3.1旗舰",
        "short_label": "龙安倩",
        "gender": "女声",
        "tier": "Qwen-Audio-3.1-TTS-Plus",
        "description": "清润知性女声，咬字干净利落。",
        "tags": ["默认旗舰", "清润知性", "原生变速"],
    },
    {
        "id": "qwen31:longanlingxin_v3.1",
        "provider": "aliyun",
        "voice": "longanlingxin_v3.1",
        "engine": "qwen31",
        "model": "qwen-audio-3.1-tts-plus",
        "name": "龙安灵心 · 3.1旗舰",
        "short_label": "龙安灵心",
        "gender": "女声",
        "tier": "Qwen-Audio-3.1-TTS-Plus",
        "description": "温柔灵动女声，适合日常对话与陪伴播报。",
        "tags": ["温柔自然", "原生变速"],
    },
    {
        "id": "qwen31:xunanchuan_v3.1",
        "provider": "aliyun",
        "voice": "xunanchuan_v3.1",
        "engine": "qwen31",
        "model": "qwen-audio-3.1-tts-plus",
        "name": "徐南川 · 3.1旗舰",
        "short_label": "徐南川",
        "gender": "男声",
        "tier": "Qwen-Audio-3.1-TTS-Plus",
        "description": "沉稳清朗男声，适合深度阅读与长文播报。",
        "tags": ["沉稳男声", "原生变速"],
    },
    {
        "id": "qwen3:Cherry",
        "provider": "aliyun",
        "voice": "Cherry",
        "engine": "qwen3",
        "model": "qwen3-tts-flash",
        "name": "Cherry · Qwen3",
        "short_label": "Cherry",
        "gender": "女声",
        "tier": "Qwen3-TTS-Flash",
        "description": "自然拟人女声，响应快捷。",
        "tags": ["自然拟人", "低延迟"],
    },
    {
        "id": "volcengine3:multi_female_tuanzi_v3_uranus_bigtts",
        "provider": "volcengine",
        "voice": "multi_female_tuanzi_v3_uranus_bigtts",
        "engine": "volcengine_v3",
        "model": "doubao-seed-tts-3.0",
        "name": "团子 · 豆包 3.0",
        "short_label": "团子3.0",
        "gender": "女声",
        "tier": "Doubao-Seed-TTS 3.0",
        "description": "亲切轻快女声，停顿自然有呼吸感。",
        "tags": ["豆包3.0", "原生变速"],
    },
    {
        "id": "volcengine3:multi_male_shenyeboke_v3_uranus_bigtts",
        "provider": "volcengine",
        "voice": "multi_male_shenyeboke_v3_uranus_bigtts",
        "engine": "volcengine_v3",
        "model": "doubao-seed-tts-3.0",
        "name": "深夜播客 · 豆包 3.0",
        "short_label": "深夜播客",
        "gender": "男声",
        "tier": "Doubao-Seed-TTS 3.0",
        "description": "低沉磁性播客男声，适合长段思考朗读。",
        "tags": ["豆包3.0", "播客质感"],
    },
    {
        "id": "minimax28:Chinese (Mandarin)_Lyrical_Voice",
        "provider": "minimax",
        "voice": "Chinese (Mandarin)_Lyrical_Voice",
        "engine": "minimax_28",
        "model": "speech-2.8-hd",
        "name": "抒情女声 · Speech 2.8 HD",
        "short_label": "抒情女声",
        "gender": "女声",
        "tier": "MiniMax Speech 2.8 HD",
        "description": "细腻柔和、情感丰富的中文女声。",
        "tags": ["MiniMax 2.8", "高清音质"],
    },
    {
        "id": "minimax28:Chinese (Mandarin)_Gentleman",
        "provider": "minimax",
        "voice": "Chinese (Mandarin)_Gentleman",
        "engine": "minimax_28",
        "model": "speech-2.8-hd",
        "name": "儒雅绅士 · Speech 2.8 HD",
        "short_label": "儒雅绅士",
        "gender": "男声",
        "tier": "MiniMax Speech 2.8 HD",
        "description": "温润从容的中文男声。",
        "tags": ["MiniMax 2.8", "高清音质"],
    },
]

TTS_VOICE_BY_ID: dict[str, dict[str, Any]] = {item["id"]: item for item in TTS_VOICE_CATALOG}


def clamp_rate(value: float | None) -> float:
    if value is None:
        return DEFAULT_TTS_RATE
    return round(max(0.5, min(2.0, float(value))), 2)


def enrich_voice_option(spec: dict[str, Any]) -> dict[str, Any]:
    provider_id = str(spec.get("provider") or "aliyun")
    provider_meta = TTS_PROVIDER_BY_ID.get(provider_id) or {}
    return {**spec, "provider_name": str(provider_meta.get("name") or provider_id)}


def resolve_voice_spec(voice_id: str) -> dict[str, Any] | None:
    key = (voice_id or "").strip()
    if key in TTS_VOICE_BY_ID:
        return TTS_VOICE_BY_ID[key]
    if key.startswith("volcengine3:"):
        raw_voice = key[len("volcengine3:") :].strip()
        if _VOLC_CUSTOM_V3_RE.fullmatch(raw_voice):
            return {
                "id": f"volcengine3:{raw_voice}",
                "provider": "volcengine",
                "voice": raw_voice,
                "engine": "volcengine_v3",
                "model": "doubao-seed-tts-3.0",
                "name": f"自定义 3.0 · {raw_voice}",
                "short_label": raw_voice,
                "gender": "自定义",
                "tier": "豆包语音 3.0 · 自定义音色",
                "description": "自定义火山豆包 3.0 音色 ID。",
                "tags": ["自定义3.0", "原生变速"],
            }
    if key.startswith("minimax28:"):
        raw_voice = key[len("minimax28:") :].strip()
        if _MINIMAX_CUSTOM_VOICE_RE.fullmatch(raw_voice):
            return {
                "id": f"minimax28:{raw_voice}",
                "provider": "minimax",
                "voice": raw_voice,
                "engine": "minimax_28",
                "model": "speech-2.8-hd",
                "name": f"自定义 2.8 · {raw_voice}",
                "short_label": raw_voice,
                "gender": "自定义",
                "tier": "MiniMax Speech 2.8 HD · 自定义音色",
                "description": "自定义 MiniMax 2.8 音色 ID。",
                "tags": ["自定义2.8", "原生变速"],
            }
    if key.startswith("minimax26t:"):
        raw_voice = key[len("minimax26t:") :].strip()
        if _MINIMAX_CUSTOM_VOICE_RE.fullmatch(raw_voice):
            return {
                "id": f"minimax26t:{raw_voice}",
                "provider": "minimax",
                "voice": raw_voice,
                "engine": "minimax_26_turbo",
                "model": "speech-2.6-turbo",
                "name": f"自定义 2.6 · {raw_voice}",
                "short_label": raw_voice,
                "gender": "自定义",
                "tier": "MiniMax Speech 2.6 Turbo · 自定义音色",
                "description": "自定义 MiniMax 2.6 Turbo 音色 ID。",
                "tags": ["自定义2.6", "原生变速"],
            }
    return None


def build_owner_tts_settings_payload() -> dict[str, Any]:
    s = settings_store.ensure_loaded()
    creds = settings_store.get_provider_credentials()
    voice = str(s["voice"].get("default_tts_voice") or DEFAULT_TTS_VOICE)
    if resolve_voice_spec(voice) is None:
        voice = DEFAULT_TTS_VOICE
    rate = clamp_rate(s["voice"].get("default_tts_rate"))
    mobile_voices = list(s["voice"].get("mobile_voices") or DEFAULT_MOBILE_VOICES)

    aliyun_ok = bool(creds["aliyun"]["api_key"])
    volc_ok = creds["volcengine"]["auth_mode"] != "none"
    minimax_ok = bool(creds["minimax"]["api_key"])

    providers = []
    for p in TTS_PROVIDER_CATALOG:
        pid = p["id"]
        if pid == "aliyun":
            providers.append({**p, "configured": aliyun_ok, "auth_mode": "api_key" if aliyun_ok else "none"})
        elif pid == "volcengine":
            providers.append({**p, "configured": volc_ok, "auth_mode": creds["volcengine"]["auth_mode"]})
        else:
            providers.append({**p, "configured": minimax_ok, "auth_mode": "api_key" if minimax_ok else "none"})

    active_provider = str((resolve_voice_spec(voice) or {}).get("provider") or "aliyun")
    active_configured = (
        volc_ok if active_provider == "volcengine" else (minimax_ok if active_provider == "minimax" else aliyun_ok)
    )
    enriched_options = [enrich_voice_option(item) for item in TTS_VOICE_CATALOG]
    mobile_options = [enrich_voice_option(spec) for vid in mobile_voices if (spec := resolve_voice_spec(vid))]

    return {
        "voice": voice,
        "default_voice": DEFAULT_TTS_VOICE,
        "rate": rate,
        "default_rate": DEFAULT_TTS_RATE,
        "mobile_voices": mobile_voices,
        "mobile_options": mobile_options,
        "source": "setting.json",
        "configured": active_configured,
        "updated_at": s["voice"].get("updated_at") or s.get("updated_at"),
        "providers": providers,
        "options": enriched_options,
    }


async def _synthesize_qwen3(*, api_key: str, model: str, voice_name: str, text: str) -> tuple[bytes, str]:
    payload = {"model": model, "input": {"text": text, "voice": voice_name, "language_type": "Auto"}}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
        resp = await client.post(_DASHSCOPE_QWEN_TTS_URL, headers=headers, json=payload)
        if resp.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail={"error": {"code": "TTS_UPSTREAM_ERROR", "message": f"阿里云 Qwen3-TTS 失败: {resp.text[:200]}"}},
            )
        audio_url = str(((resp.json().get("output") or {}).get("audio") or {}).get("url") or "").strip()
        if not audio_url:
            raise HTTPException(status_code=502, detail={"error": {"code": "TTS_EMPTY_AUDIO", "message": "未返回音频地址"}})
        audio_resp = await client.get(audio_url)
        if audio_resp.status_code != 200 or not audio_resp.content:
            raise HTTPException(status_code=502, detail={"error": {"code": "TTS_AUDIO_FETCH_FAILED", "message": "下载音频失败"}})
        media_type = (audio_resp.headers.get("content-type") or "audio/wav").split(";")[0].strip()
        return audio_resp.content, media_type if media_type.startswith("audio/") else "audio/wav"


async def _synthesize_dashscope_ws(
    *, api_key: str, ws_url: str, model: str, voice_name: str, text: str, rate: float
) -> tuple[bytes, str]:
    task_id = uuid.uuid4().hex
    run_task_msg = {
        "header": {"action": "run-task", "task_id": task_id, "streaming": "duplex"},
        "payload": {
            "task_group": "audio",
            "task": "tts",
            "function": "SpeechSynthesizer",
            "model": model,
            "parameters": {
                "text_type": "PlainText",
                "voice": voice_name,
                "format": "mp3",
                "sample_rate": 22050,
                "volume": 50,
                "rate": rate,
                "pitch": 1.0,
            },
            "input": {},
        },
    }
    continue_msg = {
        "header": {"action": "continue-task", "task_id": task_id, "streaming": "duplex"},
        "payload": {"input": {"text": text}},
    }
    finish_msg = {
        "header": {"action": "finish-task", "task_id": task_id, "streaming": "duplex"},
        "payload": {"input": {}},
    }

    chunks: list[bytes] = []
    sent_text = False
    try:
        async with asyncio.timeout(30.0):
            async with websockets.connect(
                ws_url,
                additional_headers={"Authorization": f"Bearer {api_key}"},
                open_timeout=10,
                ping_interval=20,
                ping_timeout=20,
                max_size=8 * 1024 * 1024,
            ) as upstream:
                await upstream.send(json.dumps(run_task_msg, ensure_ascii=False))
                async for raw in upstream:
                    if isinstance(raw, (bytes, bytearray)):
                        chunks.append(bytes(raw))
                        continue
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    header = msg.get("header") or {}
                    event = str(header.get("event") or "")
                    if event == "task-started" and not sent_text:
                        sent_text = True
                        await upstream.send(json.dumps(continue_msg, ensure_ascii=False))
                        await upstream.send(json.dumps(finish_msg, ensure_ascii=False))
                    elif event == "task-finished":
                        break
                    elif event == "task-failed":
                        err_msg = str(header.get("error_message") or header.get("error_code") or "语音合成失败")
                        raise HTTPException(
                            status_code=502,
                            detail={"error": {"code": "TTS_UPSTREAM_ERROR", "message": f"阿里云语音合成失败: {err_msg}"}},
                        )
    except HTTPException:
        raise
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail={"error": {"code": "TTS_TIMEOUT", "message": "阿里云语音合成超时"}}) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail={"error": {"code": "TTS_UPSTREAM_ERROR", "message": f"阿里云连接异常: {exc}"}}) from exc

    audio_bytes = b"".join(chunks)
    if not audio_bytes:
        raise HTTPException(status_code=502, detail={"error": {"code": "TTS_EMPTY_AUDIO", "message": "未返回音频数据"}})
    return audio_bytes, "audio/mpeg"


async def _synthesize_volcengine_v3(
    *, creds: dict[str, str], voice_id: str, model_id: str, text: str, rate: float
) -> tuple[bytes, str]:
    api_key = creds["api_key"]
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail={"error": {"code": "TTS_NOT_CONFIGURED", "message": "管理后台尚未配置火山云 API Key"}},
        )
    url = f"{creds['tts_v3_base_url'].rstrip('/')}/api/v3/text-to-speech/{quote(voice_id, safe='')}/streaming"
    headers = {"X-Api-Key": api_key, "Content-Type": "application/json", "X-Request-Id": str(uuid.uuid4())}
    payload = {
        "text": text,
        "model_id": model_id or "doubao-seed-tts-3.0",
        "language_code": "auto",
        "output_format": {"format": "mp3", "sample_rate": 24000, "bit_rate": 64000},
        "voice_settings": {"speed": rate, "volume": 1.0, "pitch": 0, "fidelity_boost": True},
        "enable_subtitle": False,
        "enable_markdown_filter": False,
        "enable_inline_tag": False,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
        resp = await client.post(url, headers=headers, json=payload)
    if resp.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail={"error": {"code": "TTS_UPSTREAM_ERROR", "message": f"火山云 3.0 HTTP {resp.status_code}: {resp.text[:200]}"}},
        )
    audio_parts: list[bytes] = []
    for raw_line in resp.text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        ev = json.loads(line)
        if not isinstance(ev, dict):
            continue
        et = str(ev.get("event") or "").lower()
        if et == "error":
            err_obj = ev.get("error") if isinstance(ev.get("error"), dict) else {}
            raise HTTPException(
                status_code=502,
                detail={"error": {"code": "TTS_UPSTREAM_ERROR", "message": f"火山云 3.0 失败: {err_obj.get('message') or 'ERROR'}"}},
            )
        if et == "audio":
            b64_chunk = ev.get("audio") or ev.get("data")
            if isinstance(b64_chunk, str) and b64_chunk.strip():
                audio_parts.append(base64.b64decode(b64_chunk))
        elif et == "final":
            break
    audio_bytes = b"".join(audio_parts)
    if not audio_bytes:
        raise HTTPException(status_code=502, detail={"error": {"code": "TTS_EMPTY_AUDIO", "message": "火山云未返回音频"}})
    return audio_bytes, "audio/mpeg"


async def _synthesize_minimax(
    *, api_key: str, tts_url: str, model: str, voice_id: str, text: str, rate: float
) -> tuple[bytes, str]:
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "text": text,
        "stream": False,
        "language_boost": "auto",
        "output_format": "hex",
        "voice_setting": {"voice_id": voice_id, "speed": rate, "vol": 1.0, "pitch": 0},
        "audio_setting": {"sample_rate": 32000, "bitrate": 128000, "format": "mp3", "channel": 1},
        "subtitle_enable": False,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
        resp = await client.post(tts_url, headers=headers, json=payload)
        if resp.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail={"error": {"code": "TTS_UPSTREAM_ERROR", "message": f"MiniMax HTTP {resp.status_code}: {resp.text[:200]}"}},
            )
        if (resp.headers.get("content-type") or "").lower().startswith("audio/"):
            return resp.content, "audio/mpeg"
        data = resp.json()
        base_resp = data.get("base_resp") if isinstance(data, dict) else None
        if isinstance(base_resp, dict) and base_resp.get("status_code") not in (None, 0):
            raise HTTPException(
                status_code=502,
                detail={"error": {"code": "TTS_UPSTREAM_ERROR", "message": f"MiniMax 合成失败: {base_resp.get('status_msg')}"}},
            )
        raw_audio = str(((data.get("data") or {}).get("audio") if isinstance(data, dict) else "") or "").strip()
        if not raw_audio:
            raise HTTPException(status_code=502, detail={"error": {"code": "TTS_EMPTY_AUDIO", "message": "MiniMax 未返回音频"}})
        if raw_audio.startswith(("http://", "https://")):
            dl = await client.get(raw_audio)
            return dl.content, "audio/mpeg"
        return bytes.fromhex(raw_audio), "audio/mpeg"


async def synthesize_tts_audio(*, text: str, voice_id: str, rate: float) -> Response:
    clean_text = text.strip()
    if not clean_text:
        raise HTTPException(status_code=400, detail={"error": {"code": "EMPTY_TEXT", "message": "合成文本不能为空"}})
    spec = resolve_voice_spec(voice_id)
    if not spec:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_TTS_VOICE", "message": f"不支持的音色: {voice_id}"}})

    creds = settings_store.get_provider_credentials()
    target_rate = clamp_rate(rate)

    if spec["provider"] == "volcengine":
        audio_bytes, media_type = await _synthesize_volcengine_v3(
            creds=creds["volcengine"],
            voice_id=spec["voice"],
            model_id=spec["model"],
            text=clean_text,
            rate=target_rate,
        )
    elif spec["provider"] == "minimax":
        api_key = creds["minimax"]["api_key"]
        if not api_key:
            raise HTTPException(
                status_code=503,
                detail={"error": {"code": "TTS_NOT_CONFIGURED", "message": "管理后台尚未配置 MiniMax API Key"}},
            )
        audio_bytes, media_type = await _synthesize_minimax(
            api_key=api_key,
            tts_url=creds["minimax"]["tts_url"],
            model=spec["model"],
            voice_id=spec["voice"],
            text=clean_text,
            rate=target_rate,
        )
    else:
        api_key = creds["aliyun"]["api_key"]
        if not api_key:
            raise HTTPException(
                status_code=503,
                detail={"error": {"code": "TTS_NOT_CONFIGURED", "message": "管理后台尚未配置阿里云百炼 API Key"}},
            )
        if spec["engine"] == "qwen3":
            audio_bytes, media_type = await _synthesize_qwen3(
                api_key=api_key, model=spec["model"], voice_name=spec["voice"], text=clean_text
            )
        else:
            audio_bytes, media_type = await _synthesize_dashscope_ws(
                api_key=api_key,
                ws_url=creds["aliyun"]["asr_ws_url"],
                model=spec["model"],
                voice_name=spec["voice"],
                text=clean_text,
                rate=target_rate,
            )

    return Response(
        content=audio_bytes,
        media_type=media_type,
        headers={
            "X-TTS-Provider": spec["provider"],
            "X-TTS-Voice": voice_id,
            "X-TTS-Model": spec["model"],
            "X-TTS-Server-Rate": "0" if spec["engine"] == "qwen3" else "1",
            "Cache-Control": "no-store",
        },
    )
