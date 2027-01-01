"""内置 MCP Server HTTP 入口（Streamable HTTP / JSON-RPC 2.0）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from .. import config as cfg_mod
from ..services import mcp_service
from ..settings_store import settings_store

router = APIRouter(tags=["mcp"])


def _extract_mcp_token(request: Request) -> str:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.headers.get("x-ces-mcp-token") or "").strip()


def _origin_base(request: Request) -> str:
    configured = settings_store.ensure_loaded()["site"].get("public_base_url") or ""
    if configured:
        return configured.rstrip("/")
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip()
    host = (request.headers.get("host") or request.url.netloc or f"127.0.0.1:{cfg_mod.boot_config.port}").strip()
    return f"{proto}://{host}"


def _require_mcp_auth(request: Request) -> None:
    token = _extract_mcp_token(request)
    ok, reason = settings_store.verify_mcp_token(token)
    if ok:
        return
    if reason == "MCP_DISABLED":
        raise HTTPException(
            status_code=403,
            detail={"error": {"code": "MCP_DISABLED", "message": "MCP Server 未开启，请先在后台「懒人模式」中启用"}},
        )
    if reason == "TOKEN_EXPIRED":
        raise HTTPException(
            status_code=401,
            detail={"error": {"code": "TOKEN_EXPIRED", "message": "MCP Token 已过期，请在后台重新设置有效期或重置 Token"}},
        )
    raise HTTPException(
        status_code=401,
        detail={"error": {"code": "UNAUTHORIZED", "message": "MCP Token 无效或缺失"}},
    )


@router.get("/mcp")
async def mcp_info(request: Request) -> dict[str, Any]:
    _require_mcp_auth(request)
    return {
        "ok": True,
        "server": "chat-enhance-server",
        "protocol": "mcp-streamable-http",
        "protocolVersion": mcp_service.MCP_PROTOCOL_VERSION,
        "hint": "Send JSON-RPC 2.0 POST requests to /mcp with Authorization: Bearer <token>",
    }


@router.post("/mcp")
async def mcp_rpc(request: Request) -> Response:
    _require_mcp_auth(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_JSON", "message": "请求体不是合法 JSON"}})

    origin = _origin_base(request)
    if isinstance(body, list):
        responses = []
        for item in body:
            if isinstance(item, dict):
                res = await mcp_service.handle_mcp_jsonrpc(item, origin)
                if res is not None:
                    responses.append(res)
        if not responses:
            return Response(status_code=202)
        import json

        return Response(content=json.dumps(responses, ensure_ascii=False), media_type="application/json")

    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail={"error": {"code": "INVALID_REQUEST", "message": "无效的 JSON-RPC 请求"}})

    res = await mcp_service.handle_mcp_jsonrpc(body, origin)
    if res is None:
        return Response(status_code=202)
    import json

    return Response(content=json.dumps(res, ensure_ascii=False), media_type="application/json")
