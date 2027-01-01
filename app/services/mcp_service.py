"""内置 MCP Server 业务与工具注册中心（懒人模式）。

实现零第三方依赖的标准 MCP Streamable HTTP（JSON-RPC 2.0）协议：
- 动态按 setting.json -> mcp.enabled_tools 过滤暴露工具列表与执行权限；
- 严格遵守安全边界：不暴露管理员改密、关闭 MFA 或第三方厂商明文 API Key；
- 为用户自动生成一段可直接复制粘贴给自己 AI 助手的接入指引。
"""
from __future__ import annotations

import json
from typing import Any

from .. import config as cfg_mod
from ..db import db
from ..settings_store import DEFAULT_MCP_ENABLED_TOOLS, settings_store
from . import asr_service, channel_service as ch_svc, migration_service as mig_svc, tts_service

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS_CATALOG: list[dict[str, Any]] = [
    # ---- 观测与巡检 ----
    {
        "name": "ces_observe_overview",
        "title": "运行态势观测",
        "group": "观测与巡检",
        "access": "read",
        "default_enabled": True,
        "description": "获取 Chat Enhance Server 的运行态势，包括通道数、设备总数、今日 ASR/TTS 调用量、语音厂商就绪度及基础底座状态。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "ces_migration_status",
        "title": "数据库与迁移状态",
        "group": "观测与巡检",
        "access": "read",
        "default_enabled": True,
        "description": "查看当前数据库引擎（SQLite/MySQL）、各业务表行数、本地 data.db 体积及历史备份清单（只读）。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    # ---- 多通道管理 ----
    {
        "name": "ces_list_channels",
        "title": "列出全部通道",
        "group": "多通道管理",
        "access": "read",
        "default_enabled": True,
        "description": "列出所有隔离通道（000 主通道及 001~999 通道），包含编号、别名、启用状态、能力开关、配额与今日用量。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_secrets": {
                    "type": "boolean",
                    "description": "是否在结果中包含完整访问 Token 与 16 位激活码（默认 false）",
                    "default": False,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_get_channel",
        "title": "查询单个通道详情",
        "group": "多通道管理",
        "access": "read",
        "default_enabled": True,
        "description": "按通道编号（如 000/001）或别名（如 default/family）查询单个通道的完整配置与接入地址。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id_or_alias": {"type": "string", "description": "通道编号或别名，例如 000、001、default、family"},
                "include_secrets": {"type": "boolean", "description": "是否返回完整 Token 与激活码（默认 true）", "default": True},
            },
            "required": ["id_or_alias"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_create_channel",
        "title": "新建隔离通道",
        "group": "多通道管理",
        "access": "write",
        "default_enabled": True,
        "description": "创建一个新的 001~999 隔离通道，可指定别名、显示名称、SYNC/ASR/TTS 开关、设备数上限与每日配额。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel_id": {"type": "string", "description": "可选 3 位编号 001~999，留空自动分配"},
                "alias": {"type": "string", "description": "可选全局唯一别名，如 family / alice"},
                "name": {"type": "string", "description": "通道显示名称"},
                "note": {"type": "string", "description": "可选备注"},
                "sync_enabled": {"type": "boolean", "default": True},
                "asr_enabled": {"type": "boolean", "default": True},
                "tts_enabled": {"type": "boolean", "default": True},
                "max_devices": {"type": "integer", "minimum": 0, "maximum": 50},
                "daily_asr_limit": {"type": "integer", "minimum": 0, "maximum": 100000},
                "daily_tts_limit": {"type": "integer", "minimum": 0, "maximum": 100000},
                "asr_model": {"type": "string"},
                "asr_allowed_models": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                "tts_voice": {"type": "string"},
                "tts_allowed_voices": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_update_channel",
        "title": "更新通道配置",
        "group": "多通道管理",
        "access": "write",
        "default_enabled": True,
        "description": "修改指定通道的别名、名称、备注、能力开关、设备与每日配额、默认模型/音色及 1~3 项白名单。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id_or_alias": {"type": "string", "description": "目标通道编号或当前别名"},
                "alias": {"type": "string", "description": "新别名（支持随时修改并自动映射）"},
                "name": {"type": "string"},
                "note": {"type": "string"},
                "sync_enabled": {"type": "boolean"},
                "asr_enabled": {"type": "boolean"},
                "tts_enabled": {"type": "boolean"},
                "max_devices": {"type": "integer", "minimum": 0, "maximum": 50},
                "daily_asr_limit": {"type": "integer", "minimum": 0, "maximum": 100000},
                "daily_tts_limit": {"type": "integer", "minimum": 0, "maximum": 100000},
                "asr_model": {"type": "string"},
                "asr_allowed_models": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                "tts_voice": {"type": "string"},
                "tts_allowed_voices": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
            },
            "required": ["id_or_alias"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_toggle_channel",
        "title": "启停隔离通道",
        "group": "多通道管理",
        "access": "write",
        "default_enabled": True,
        "description": "启用或停用指定隔离通道（001~999；主通道 000 不可停用）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id_or_alias": {"type": "string", "description": "目标通道编号或别名"},
                "is_active": {"type": "boolean", "description": "true 为启用，false 为停用"},
            },
            "required": ["id_or_alias", "is_active"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_rotate_channel_secret",
        "title": "轮换通道凭证",
        "group": "多通道管理",
        "access": "write",
        "default_enabled": True,
        "description": "轮换指定通道的访问 Token 或 16 位激活码，返回最新凭证。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id_or_alias": {"type": "string", "description": "通道编号或别名"},
                "target": {
                    "type": "string",
                    "enum": ["token", "activation_code"],
                    "description": "token 表示轮换访问令牌，activation_code 表示重置 16 位激活码",
                },
            },
            "required": ["id_or_alias", "target"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_delete_channel",
        "title": "删除隔离通道",
        "group": "多通道管理",
        "access": "danger",
        "default_enabled": False,
        "description": "软删除指定隔离通道（001~999；主通道 000 禁止删除）。默认关闭，高危操作请按需开放。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id_or_alias": {"type": "string", "description": "待删除的通道编号或别名"},
            },
            "required": ["id_or_alias"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_list_channel_devices",
        "title": "查看通道已连接设备",
        "group": "多通道管理",
        "access": "read",
        "default_enabled": True,
        "description": "列出指定通道下已绑定的客户端设备（含设备型号、系统、最近 IP 与活跃时间）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id_or_alias": {"type": "string", "description": "通道编号或别名"},
            },
            "required": ["id_or_alias"],
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_unbind_channel_device",
        "title": "解绑通道设备",
        "group": "多通道管理",
        "access": "write",
        "default_enabled": True,
        "description": "按设备记录 ID 解绑指定通道下的设备，释放设备名额。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id_or_alias": {"type": "string", "description": "通道编号或别名"},
                "device_row_id": {"type": "integer", "description": "ces_list_channel_devices 返回的设备 id"},
            },
            "required": ["id_or_alias", "device_row_id"],
            "additionalProperties": False,
        },
    },
    # ---- SYNC 与语音配置 ----
    {
        "name": "ces_get_settings",
        "title": "读取站点与语音配置",
        "group": "SYNC与语音配置",
        "access": "read",
        "default_enabled": True,
        "description": "读取当前站点名称、Public Base URL、SYNC 限流、通道默认配额、默认语音策略与厂商就绪度（密钥自动脱敏）。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "ces_update_sync_site_settings",
        "title": "修改站点与 SYNC 限流",
        "group": "SYNC与语音配置",
        "access": "write",
        "default_enabled": True,
        "description": "更新服务名、Public Base URL、SYNC 单批变更上限、单附件体积上限或新通道默认配额。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "server_name": {"type": "string"},
                "public_base_url": {"type": "string"},
                "max_batch_items": {"type": "integer", "minimum": 20, "maximum": 1000},
                "max_object_mb": {"type": "integer", "minimum": 1, "maximum": 500},
                "default_max_devices": {"type": "integer", "minimum": 0, "maximum": 50},
                "default_daily_asr_limit": {"type": "integer", "minimum": 0, "maximum": 100000},
                "default_daily_tts_limit": {"type": "integer", "minimum": 0, "maximum": 100000},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_update_voice_policy",
        "title": "修改默认语音策略",
        "group": "SYNC与语音配置",
        "access": "write",
        "default_enabled": True,
        "description": "更新主通道 000 的默认 ASR 模型、默认 TTS 音色、默认语速（0.5~2.0）或自定义识别热词列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "default_asr_model": {"type": "string"},
                "default_tts_voice": {"type": "string"},
                "default_tts_rate": {"type": "number", "minimum": 0.5, "maximum": 2.0},
                "hotwords": {"type": "array", "items": {"type": "string"}},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "ces_get_voice_catalog",
        "title": "获取内置模型与音色清单",
        "group": "SYNC与语音配置",
        "access": "read",
        "default_enabled": True,
        "description": "返回服务内置支持的全部 ASR 语音识别模型与 TTS 朗读音色列表。",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]

MCP_TOOL_NAMES: set[str] = {t["name"] for t in MCP_TOOLS_CATALOG}
MCP_READONLY_TOOLS: list[str] = [t["name"] for t in MCP_TOOLS_CATALOG if t["access"] == "read"]


def build_mcp_client_snippets(origin_base: str, raw_token: str, include_token: bool = True) -> dict[str, Any]:
    endpoint = f"{origin_base.rstrip('/')}/mcp"
    token_display = raw_token if (include_token and raw_token) else "<YOUR_CES_MCP_TOKEN>"
    mcp_json = json.dumps(
        {
            "mcpServers": {
                "chat-enhance-server": {
                    "type": "http",
                    "url": endpoint,
                    "headers": {
                        "Authorization": f"Bearer {token_display}",
                    },
                }
            }
        },
        indent=2,
        ensure_ascii=False,
    )
    ai_prompt = (
        "请帮我把下面这个远程 MCP Server（Chat Enhance Server / CES）挂载到你当前的 MCP 配置中，"
        "以便我后续直接用自然语言让你帮我管理同步通道、查询运行观测、调整语音策略和解绑设备。\n\n"
        f"- 服务名称：chat-enhance-server\n"
        f"- 传输协议：Streamable HTTP（JSON-RPC 2.0 over HTTP POST）\n"
        f"- MCP Endpoint：{endpoint}\n"
        f"- 认证请求头：Authorization: Bearer {token_display}\n\n"
        "标准 MCP 配置片段（可直接合并到你的 mcpServers 配置中）：\n"
        f"```json\n{mcp_json}\n```\n\n"
        "挂载完成后，请立即调用 `ces_observe_overview` 工具验证连接是否通畅，并向我汇报当前服务状态。"
    )
    return {
        "endpoint": endpoint,
        "mcp_json": mcp_json,
        "ai_prompt": ai_prompt,
    }


def get_admin_mcp_payload(origin_base: str) -> dict[str, Any]:
    st = settings_store.get_mcp_state(include_token=True)
    enabled_set = set(st["enabled_tools"])
    tools_view = [
        {
            "name": t["name"],
            "title": t["title"],
            "group": t["group"],
            "access": t["access"],
            "default_enabled": t["default_enabled"],
            "description": t["description"],
            "enabled": t["name"] in enabled_set,
        }
        for t in MCP_TOOLS_CATALOG
    ]
    snippets_real = build_mcp_client_snippets(origin_base, st["token"], include_token=True)
    snippets_masked = build_mcp_client_snippets(origin_base, "", include_token=False)
    return {
        "ok": True,
        "mcp": st,
        "endpoint": snippets_real["endpoint"],
        "snippets": {
            "with_token": snippets_real,
            "without_token": snippets_masked,
        },
        "tools": tools_view,
        "presets": {
            "all": [t["name"] for t in MCP_TOOLS_CATALOG],
            "readonly": list(MCP_READONLY_TOOLS),
            "recommended": list(DEFAULT_MCP_ENABLED_TOOLS),
        },
    }


def _strip_channel_secrets(item: dict[str, Any]) -> dict[str, Any]:
    cleaned = dict(item)
    cleaned.pop("token", None)
    cleaned.pop("activation_code", None)
    return cleaned


async def _execute_tool(name: str, args: dict[str, Any], origin_base: str) -> Any:
    if name == "ces_observe_overview":
        s = settings_store.get_public_admin_view()
        channels = await ch_svc.list_channels(origin_base=origin_base)
        cfg = cfg_mod.boot_config
        return {
            "server_name": s["site"]["server_name"],
            "db_engine": db.engine,
            "listen": f"{cfg.host}:{cfg.port}",
            "channels_total": len(channels),
            "channels_active": sum(1 for c in channels if c["is_active"]),
            "devices_total": sum(int(c["stats"]["device_count"]) for c in channels),
            "today_asr_total": sum(int(c["stats"]["today_asr_count"]) for c in channels),
            "today_tts_total": sum(int(c["stats"]["today_tts_count"]) for c in channels),
            "providers_ready": {k: bool(v["configured"]) for k, v in s["providers"].items()},
            "default_asr_model": s["voice"]["default_asr_model"],
            "default_tts_voice": s["voice"]["default_tts_voice"],
            "mfa_enabled": s["auth"]["mfa_enabled"],
            "is_default_password": s["auth"]["is_default_password"],
        }

    if name == "ces_migration_status":
        return await mig_svc.get_migration_status()

    if name == "ces_list_channels":
        include_secrets = bool(args.get("include_secrets", False))
        items = await ch_svc.list_channels(origin_base=origin_base)
        return {
            "count": len(items),
            "items": items if include_secrets else [_strip_channel_secrets(x) for x in items],
        }

    if name == "ces_get_channel":
        key = str(args.get("id_or_alias") or "").strip()
        if not key:
            raise ValueError("缺少 id_or_alias 参数")
        include_secrets = bool(args.get("include_secrets", True))
        items = await ch_svc.list_channels(origin_base=origin_base)
        key_low = key.lower()
        for item in items:
            if item["channel_id"] == key or (item.get("alias") or "").lower() == key_low:
                return item if include_secrets else _strip_channel_secrets(item)
        raise LookupError(f"未找到通道：{key}")

    if name == "ces_create_channel":
        return await ch_svc.create_channel(dict(args), origin_base=origin_base)

    if name == "ces_update_channel":
        key = str(args.get("id_or_alias") or "").strip()
        if not key:
            raise ValueError("缺少 id_or_alias 参数")
        patch = {k: v for k, v in args.items() if k != "id_or_alias"}
        return await ch_svc.update_channel(key, patch, origin_base=origin_base)

    if name == "ces_toggle_channel":
        key = str(args.get("id_or_alias") or "").strip()
        if not key or "is_active" not in args:
            raise ValueError("缺少 id_or_alias 或 is_active 参数")
        return await ch_svc.update_channel(key, {"is_active": bool(args["is_active"])}, origin_base=origin_base)

    if name == "ces_rotate_channel_secret":
        key = str(args.get("id_or_alias") or "").strip()
        target = str(args.get("target") or "").strip()
        if target == "token":
            return await ch_svc.rotate_channel_token(key, origin_base=origin_base)
        if target == "activation_code":
            return await ch_svc.rotate_activation_code(key, origin_base=origin_base)
        raise ValueError("target 必须是 token 或 activation_code")

    if name == "ces_delete_channel":
        key = str(args.get("id_or_alias") or "").strip()
        await ch_svc.soft_delete_channel(key)
        return {"deleted": True, "id_or_alias": key}

    if name == "ces_list_channel_devices":
        key = str(args.get("id_or_alias") or "").strip()
        items = await ch_svc.list_channel_devices(key)
        return {"count": len(items), "items": items}

    if name == "ces_unbind_channel_device":
        key = str(args.get("id_or_alias") or "").strip()
        row_id = int(args.get("device_row_id") or 0)
        await ch_svc.remove_channel_device(key, row_id)
        return {"unbound": True, "id_or_alias": key, "device_row_id": row_id}

    if name == "ces_get_settings":
        return settings_store.get_public_admin_view()

    if name == "ces_update_sync_site_settings":
        patch: dict[str, Any] = {}
        site: dict[str, Any] = {}
        if "server_name" in args:
            site["server_name"] = args["server_name"]
        if "public_base_url" in args:
            site["public_base_url"] = args["public_base_url"]
        if site:
            patch["site"] = site
        sy: dict[str, Any] = {}
        if "max_batch_items" in args:
            sy["max_batch_items"] = int(args["max_batch_items"])
        if "max_object_mb" in args:
            sy["max_object_bytes"] = int(args["max_object_mb"]) * 1024 * 1024
        if sy:
            patch["sync"] = sy
        ch: dict[str, Any] = {}
        for k in ("default_max_devices", "default_daily_asr_limit", "default_daily_tts_limit"):
            if k in args:
                ch[k] = int(args[k])
        if ch:
            patch["channels"] = ch
        return settings_store.update_from_admin(patch)

    if name == "ces_update_voice_policy":
        voice_patch: dict[str, Any] = {}
        for k in ("default_asr_model", "default_tts_voice", "default_tts_rate", "hotwords"):
            if k in args:
                voice_patch[k] = args[k]
        updated = settings_store.update_from_admin({"voice": voice_patch})
        try:
            await ch_svc.update_channel(
                ch_svc.OWNER_CHANNEL_ID,
                {
                    "asr_model": updated["voice"].get("default_asr_model"),
                    "tts_voice": updated["voice"].get("default_tts_voice"),
                    "tts_rate": updated["voice"].get("default_tts_rate"),
                },
            )
        except Exception:
            pass
        return updated["voice"]

    if name == "ces_get_voice_catalog":
        return {
            "asr": asr_service.build_owner_asr_settings_payload(),
            "tts": tts_service.build_owner_tts_settings_payload(),
        }

    raise LookupError(f"未知工具：{name}")


async def handle_mcp_jsonrpc(payload: dict[str, Any], origin_base: str) -> dict[str, Any] | None:
    req_id = payload.get("id")
    method = str(payload.get("method") or "")
    params = payload.get("params") if isinstance(payload.get("params"), dict) else {}

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def err(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    if method == "notifications/initialized" or (method.startswith("notifications/") and req_id is None):
        return None

    if method == "ping":
        return ok({})

    if method == "initialize":
        s = settings_store.ensure_loaded()
        return ok(
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": "chat-enhance-server",
                    "title": s["site"].get("server_name") or "Chat Enhance Server",
                    "version": "0.1.0",
                },
            }
        )

    if method == "tools/list":
        enabled_set = set(settings_store.get_mcp_state()["enabled_tools"])
        tools = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in MCP_TOOLS_CATALOG
            if t["name"] in enabled_set
        ]
        return ok({"tools": tools})

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        enabled_set = set(settings_store.get_mcp_state()["enabled_tools"])
        if tool_name not in MCP_TOOL_NAMES:
            return err(-32601, f"Tool not found: {tool_name}")
        if tool_name not in enabled_set:
            return err(-32601, f"Tool is disabled by administrator: {tool_name}")
        try:
            result = await _execute_tool(tool_name, tool_args, origin_base)
            return ok(
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(result, ensure_ascii=False, indent=2),
                        }
                    ],
                    "isError": False,
                }
            )
        except Exception as exc:
            return ok(
                {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                }
            )

    return err(-32601, f"Method not found: {method}")
