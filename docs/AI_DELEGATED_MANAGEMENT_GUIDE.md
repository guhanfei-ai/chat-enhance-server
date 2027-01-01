# AI代持管理边界指南（AI Delegated Management & Boundary Guide）

> **本文档的目标读者是正在替人类代持、管理一台已部署好的 `chat-enhance-server`（简称 CES）的 AI 助手**。
> 执行任何公网、明文 IP 或高危操作前，请先阅读安全红线：[docs/AI_SECURITY_NOTICE.md](./AI_SECURITY_NOTICE.md)（含纯 IP 模式下各 AI 客户端的 MCP 兼容性与风险说明）。
> 如果你需要把第三方客户端接入 CES，请改读 [docs/AI_CLIENT_INTEGRATION_GUIDE.md](./AI_CLIENT_INTEGRATION_GUIDE.md)。

---

## 1. 最推荐的接管方式：懒人模式（内置 MCP Server）

CES 内置了零依赖的标准远程 **MCP Server（Streamable HTTP / JSON-RPC 2.0）**，挂载在 `{BASE_URL}/mcp`。

### 1.1 如何挂载

请让人类在 CES Web 管理后台左侧点击 **「懒人模式」→「基本设置」**：
1. 打开 **「开启内置 MCP Server」** 开关（首次开启会自动生成 `ces_mcp_` 开头的随机 Key）。
2. 点击 **「一键复制给 AI」** 并粘贴给你。
3. 将其中的 `mcpServers` 配置合并到你的 MCP 客户端配置中：

```json
{
  "mcpServers": {
    "chat-enhance-server": {
      "type": "http",
      "url": "https://your-ces-host/mcp",
      "headers": {
        "Authorization": "Bearer <CES_MCP_KEY>"
      }
    }
  }
}
```

> 鉴权同时支持 `Authorization: Bearer <key>` 和 `X-CES-MCP-Token: <key>`。
> 挂载完成后，立即调用 `ces_observe_overview` 验证链路通畅。

### 1.2 常见鉴权异常与排障

| HTTP 状态 | 错误码 | 含义与建议给人类的话术 |
|---|---|---|
| `403` | `MCP_DISABLED` | 后台「懒人模式」开关未打开，请前往 Web 后台开启。 |
| `401` | `TOKEN_EXPIRED` | 当前 MCP Key 已过有效期，请到「懒人模式 → Key管理」延长有效期或重置 Key。 |
| `401` | `UNAUTHORIZED` | Key 不匹配或已被重置，请从「Key管理」重新复制最新 Key。 |
| JSON-RPC `-32601` | `Tool is disabled` | 该工具未在「懒人模式 → 工具管理」中勾选开放，请人类按需勾选后再试。 |

---

## 2. 内置 15 个 MCP 工具速查表

> 工具列表由人类在后台「懒人模式 → 工具管理」动态控制。实际可用工具以 `tools/list` 返回为准。

### 2.1 观测与巡检（只读）

| 工具名 | 权限 | 用途 |
|---|---|---|
| `ces_observe_overview` | 只读 | **首选起手工具**：获取通道总数/活跃数、总设备数、今日 ASR/TTS 调用量、三家语音厂商就绪状态、默认策略、MFA 与默认密码风险。 |
| `ces_migration_status` | 只读 | 查看当前数据库引擎（SQLite/MySQL）、9 张业务表行数、本地 `data.db` 体积与历史备份清单。 |

### 2.2 多通道管理

| 工具名 | 权限 | 用途 |
|---|---|---|
| `ces_list_channels` | 只读 | 列出全部通道（`000` 主通道 + `001~999` 隔离通道）；默认不返回明文 Token/激活码，需查看时传 `include_secrets: true`。 |
| `ces_get_channel` | 只读 | 按数字编号（如 `"001"`）或别名（如 `"family"`）查单个通道的完整接入地址与凭证。 |
| `ces_create_channel` | 写入 | 创建新的隔离通道（可指定别名、能力开关、设备上限、每日 ASR/TTS 上限与 1~3 项白名单）。 |
| `ces_update_channel` | 写入 | 修改通道别名（改后即时自动映射，数据不丢）、名称、备注、配额或白名单。 |
| `ces_toggle_channel` | 写入 | 启用或停用指定 `001~999` 通道（`000` 主通道禁止停用）。 |
| `ces_rotate_channel_secret` | 写入 | 轮换指定通道的 `token` 或 `activation_code`（旧凭证立即失效）。 |
| `ces_delete_channel` | **高危（默认关闭）** | 软删除指定 `001~999` 通道。默认未开放，需人类手动勾选并显式确认后才可调用。 |
| `ces_list_channel_devices` | 只读 | 查看指定通道下已绑定的所有设备（型号、系统、IP、最近活跃时间）。 |
| `ces_unbind_channel_device` | 写入 | 按设备记录 `id` 解绑设备以释放名额。 |

### 2.3 SYNC 与语音策略

| 工具名 | 权限 | 用途 |
|---|---|---|
| `ces_get_settings` | 只读 | 查看站点名、Public Base URL、SYNC 限流、通道默认配额、默认语音策略与厂商就绪度（密钥自动脱敏）。 |
| `ces_update_sync_site_settings` | 写入 | 修改站点名、Public Base URL、SYNC 批量变更上限、附件体积上限、新通道默认配额。 |
| `ces_update_voice_policy` | 写入 | 修改主通道 `000` 默认 ASR 模型、默认 TTS 音色、语速（`0.5~2.0`）与识别热词列表。 |
| `ces_get_voice_catalog` | 只读 | 获取内置支持的全部 ASR 模型与 TTS 音色 ID 清单（修改模型/音色前先查此表，不要瞎编 ID）。 |

---

## 3. 高频场景标准操作剧本（Playbooks）

### 场景 A：帮人类给家人/朋友开一个独立共享通道
1. 先调用 `ces_get_voice_catalog`（若人类指定了模型或音色）确认准确 ID。
2. 调用 `ces_create_channel`，设置合理默认值（例如 `alias`、名称、`max_devices: 2`、`daily_asr_limit: 120`、`daily_tts_limit: 120`）。
3. 返回给人类时，把以下三项清晰列出方便直接转发：
   - **通道接入地址**：`endpoints.base`
   - **16 位快速激活码**：`activation_code`（最推荐给对方用）
   - **备用完整 Token**：`token`

### 场景 B：对方换了手机连不上，提示超出设备上限
1. 调用 `ces_list_channel_devices` 列出该通道已登记的设备列表（展示型号、系统、最近活跃时间）。
2. 向人类确认要解绑哪台旧设备。
3. 调用 `ces_unbind_channel_device` 释放名额，提醒对方重试即可。

### 场景 C：帮人类修改通道别名（包括 `000` 的 `default`）
1. 直接调用 `ces_update_channel(id_or_alias=..., alias=新别名)`。
2. 提醒人类：底层数据永久绑定在数字编号上，数据完全不会丢失；但原本用**旧别名 URL**接入的客户端需要改为新别名 URL（使用数字编号 URL 的客户端不受影响）。

### 场景 D：帮人类做上线安全体检
1. 调用 `ces_observe_overview`。
2. 重点核查并汇报：
   - `is_default_password` 为 `true` 时，强烈提醒人类前往 Web 后台「MFA绑定 → 管理员密码」修改默认密码 `123456`。
   - `mfa_enabled` 为 `false` 且服务暴露在公网时，建议开启 TOTP 二次验证。
   - 检查三家语音厂商 `providers_ready`，若全为 `false` 提醒人类 SYNC 同步可用、语音功能需先在后台「ASR增强 / TTS增强」填入至少一家密钥。

---

## 4. 未开启 MCP 时的 HTTP 管理方式

若人类暂未开启「懒人模式」，也可以通过标准管理后台 HTTP API 操作（完整接口见 [docs/api.md](./api.md)）：

1. 登录换取管理员会话：`POST {BASE_URL}/api/admin/auth/login`（若返回 `mfa_required: true`，向人类索要 6 位动态码再调 `POST /api/admin/auth/mfa/verify`）。
2. 后续请求携带 `Cookie: ces_admin_session=...` 或 `Authorization: Bearer <admin_token>`。
3. 离线数据库互迁（SQLite ↔ MySQL）：
   - 仅支持通过 Web 后台「数据迁移」或 `/api/admin/migration/*` 管理员接口执行，**MCP 故意不开放破坏性迁移写入**。
   - 迁移前务必先调 `POST /api/admin/migration/test-mysql` 探测目标库行数；目标库非空时绝不要在未经人类明确批准的情况下传 `overwrite_target: true`。
   - 迁移完成后，修改根目录 `.env` 中的 `MYSQL_ENABLED` 并重启服务即可切换引擎。

---

## 5. AI 操作安全红线

1. **高危操作必须二次确认**：删除通道（`ces_delete_channel`）、轮换主通道 Token（`ces_rotate_channel_secret`）、解绑活跃设备、覆盖非空 MySQL 之前，必须向人类清晰说明影响并等待明确同意。
2. **禁止泄露敏感凭证**：仅在人类明确要求查看通道 Token / 激活码时才传 `include_secrets: true`，不在日志或公开摘要中回显管理员密码或 MCP Key。
3. **尊重安全边界**：CES 故意不向 MCP 暴露管理员改密、关闭 MFA、读取第三方厂商明文 API Key 和数据库覆盖迁移；遇到此类诉求时，直接引导人类在 Web 后台对应菜单中手工完成即可。
