# API 接口文档

简体中文 | [English](./api.en.md)

> 服务启动后还可直接访问内置的交互式接口调试页 `GET /docs`（Swagger UI）与机器可读规范 `GET /openapi.json`。

---

## 1. 通用约定与鉴权

### 1.1 Base URL 与端口
- 默认监听地址：`http://0.0.0.0:9090`
- 示例 Base URL：`https://sync.example.com`（本地开发为 `http://127.0.0.1:9090`）

### 1.2 通道编号与别名规则
- **数字编号永久不变**：主通道固定为 `000`（不可删除），隔离通道为 `001` ~ `999`；所有同步数据、游标、设备与附件目录均物理绑定在数字编号上。
- **别名随时可改、自动映射**：`000` 初始默认别名为 `default`，`001` ~ `999` 可配置全局唯一别名（2~32 位小写字母、数字或连字符，须以字母开头，如 `family`、`alice`）。**包括 `000` 在内的所有通道别名均可随时在后台修改**，改完即刻自动映射到对应数字编号的同一份底层数据（旧别名立即失效且释放，数字编号路径永远有效）。
- 凡路径中包含 `{id_or_alias}` 的接口，均同时接受通道编号与通道别名（例如 `/api/channel/001/sync/handshake` 与 `/api/channel/family/sync/handshake` 完全等价）。

### 1.3 鉴权方式
- **通道接口**（`/api/channel/{id_or_alias}/*`、`/api/sync/*`、`/api/asr/*`、`/api/tts/*`、`/api/v1/studio/*`）：
  - Header 任选其一：`Authorization: Bearer <channel_token>` 或 `X-Access-Token: <channel_token>`
  - WebSocket 额外支持查询参数：`?token=<channel_token>`
  - 通道间严格物理隔离：通道 A 的 Token 无法访问通道 B 的任何数据、语音接口或附件对象。
- **管理后台接口**（`/api/admin/*`）：
  - 通过 `POST /api/admin/auth/login` 登录获取 `HttpOnly` Cookie（`chat_enhance_admin_session`）或 `Authorization: Bearer <admin_token>`。

### 1.4 通用错误响应格式
```json
{
  "detail": {
    "error": {
      "code": "CHANNEL_UNAUTHORIZED",
      "message": "缺少或错误的通道访问令牌"
    }
  }
}
```

---

## 2. 全量接口速查表

### 2.1 健康检查与激活

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/healthz` | 无 | 健康检查，返回当前数据库引擎与监听地址 |
| `POST` | `/api/channel/activate` | 无（激活码） | 使用 16 位激活码绑定设备并换取通道地址与专属 Token |

### 2.2 通道能力接口（支持编号 `000~999` 或别名 `default` / 自定义别名）

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/channel/{id_or_alias}/manifest` | 通道 Token | 获取通道能力开关、配额、白名单及各端点地址 |
| `GET` | `/api/channel/{id_or_alias}/sync/handshake` | 通道 Token | SYNC 协议握手，返回 `latest_seq` 与配额上限 |
| `GET` | `/api/channel/{id_or_alias}/sync/changes` | 通道 Token | 增量拉取或全量冷拉（支持 `entity_type` 分层分页） |
| `POST` | `/api/channel/{id_or_alias}/sync/changes` | 通道 Token | 批量推送变更（LWW 冲突裁决 + Vault 乐观锁） |
| `POST` | `/api/channel/{id_or_alias}/sync/objects` | 通道 Token | 上传不可变二进制附件对象 |
| `GET` | `/api/channel/{id_or_alias}/sync/objects` | 通道 Token | 按 `key` 下载附件对象（强校验通道命名空间） |
| `GET` | `/api/channel/{id_or_alias}/asr/settings` | 通道 Token | 查询当前生效的 ASR 模型与允许白名单 |
| `PATCH` | `/api/channel/{id_or_alias}/asr/settings` | 通道 Token | 在允许白名单内切换当前通道 ASR 模型 |
| `WS` | `/api/channel/{id_or_alias}/asr/stream` | 通道 Token | 实时流式语音识别 WebSocket（16kHz 16-bit PCM） |
| `GET` | `/api/channel/{id_or_alias}/tts/settings` | 通道 Token | 查询当前生效的 TTS 音色、语速与允许白名单 |
| `PATCH` | `/api/channel/{id_or_alias}/tts/settings` | 通道 Token | 在允许白名单内切换当前通道音色与语速 |
| `POST` | `/api/channel/{id_or_alias}/tts/synthesize` | 通道 Token | 将文本合成为音频二进制流（`audio/mpeg` / `audio/wav`） |

### 2.3 Studio 工作台主通道接口（绑定 `000` 主通道令牌）

> 本服务为主通道 `000` 提供版本化的 Studio 标准接口（`/api/v1/studio/*`），同时开放免版本前缀的简洁路径（`/api/*`），二者完全等价。

| 能力 | Studio 标准路径 | 简洁路径 | 说明 |
| --- | --- | --- | --- |
| SYNC 握手 | `GET /api/v1/studio/sync/handshake` | `GET /api/sync/handshake` | 主通道 `000` 同步握手 |
| SYNC 拉取 | `GET /api/v1/studio/sync/changes` | `GET /api/sync/changes` | 主通道 `000` 增量/全量拉取 |
| SYNC 推送 | `POST /api/v1/studio/sync/changes` | `POST /api/sync/changes` | 主通道 `000` 批量推送 |
| 对象上传 | `POST /api/v1/studio/sync/objects` | `POST /api/sync/objects` | 主通道 `000` 附件上传 |
| 对象下载 | `GET /api/v1/studio/sync/objects` | `GET /api/sync/objects` | 主通道 `000` 附件下载 |
| ASR 设置 | `GET/PATCH /api/v1/studio/asr/settings` | `GET/PATCH /api/asr/settings` | 主通道读写默认 ASR 模型 |
| ASR 流式 | `WS /api/v1/studio/asr/stream` | `WS /api/asr/stream` | 主通道实时语音识别 |
| TTS 设置 | `GET/PATCH /api/v1/studio/tts/settings` | `GET/PATCH /api/tts/settings` | 主通道读写默认音色、语速与推送音色 |
| TTS 合成 | `POST /api/v1/studio/tts/synthesize` | `POST /api/tts/synthesize` | 主通道语音合成 |

### 2.4 管理后台控制面 API（`/api/admin/*`）

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/admin/auth/status` | 可选 | 查询登录态、MFA 开关、运行数据库引擎与监听地址 |
| `POST` | `/api/admin/auth/login` | 无 | 管理员登录（默认 `admin / 123456`）；若开启 MFA 则返回 `challenge_token` |
| `POST` | `/api/admin/auth/mfa/verify` | 无（挑战令牌） | 提交 6 位 TOTP 验证码或恢复码完成登录 |
| `POST` | `/api/admin/auth/logout` | 可选 | 退出登录并清除会话 Cookie |
| `POST` | `/api/admin/auth/step-up` | 管理员 | 高敏操作二次验证（未开 MFA 验密码；已开 MFA 验密码 + 动态码/恢复码），签发 5 分钟提权 Cookie |
| `POST` | `/api/admin/auth/password` | 管理员（开 MFA 需二次确认） | 修改管理员密码（旧会话自动失效） |
| `POST` | `/api/admin/auth/mfa/setup` | 管理员 | 生成 TOTP Base32 密钥与 `otpauth://` URI |
| `POST` | `/api/admin/auth/mfa/enable` | 管理员 | 验证首个 6 位动态码以开启 MFA，返回 8 个一次性恢复码 |
| `POST` | `/api/admin/auth/mfa/disable` | 管理员 | 关闭 MFA（支持密码 + 动态码/恢复码，或粘贴 `.env` 的 `APP_SECRET` 强制关闭） |
| `POST` | `/api/admin/auth/mfa/reset` | 管理员 | 重置旧 MFA 并立即生成新 TOTP 密钥与二维码 SVG（同样支持 `APP_SECRET` 强制重置） |
| `PATCH` | `/api/admin/auth/mfa/policy` | 管理员（需二次确认） | 设置 MFA 验证频率（`every_login` 每次登录 / `daily_first` 每天首次登录） |
| `GET` | `/api/admin/settings` | 管理员 | 读取 `setting.json` 脱敏配置与运行底座状态 |
| `PATCH` | `/api/admin/settings` | 管理员 | 热更新 `setting.json`（站点、云厂商密钥、语音策略与配额） |
| `GET` | `/api/admin/catalog` | 管理员 | 获取内置 ASR 模型与 TTS 音色目录 |
| `GET` | `/api/admin/channels` | 管理员 | 列出所有有效通道（含今日用量与设备统计） |
| `POST` | `/api/admin/channels` | 管理员 | 新建 `001~999` 隔离通道（支持自定义唯一别名） |
| `PATCH` | `/api/admin/channels/{id_or_alias}` | 管理员 | 更新通道名称、别名、能力开关、白名单与配额 |
| `POST` | `/api/admin/channels/{id_or_alias}/rotate-token` | 管理员 | 轮换通道访问 Token |
| `POST` | `/api/admin/channels/{id_or_alias}/rotate-activation-code` | 管理员 | 轮换 16 位通道激活码 |
| `GET` | `/api/admin/channels/{id_or_alias}/devices` | 管理员 | 查看通道已登记/绑定设备列表 |
| `DELETE` | `/api/admin/channels/{id_or_alias}/devices/{device_row_id}` | 管理员 | 解绑指定设备以释放设备配额 |
| `POST` | `/api/admin/channels/{id_or_alias}/lock` | 管理员 | 锁定外部通道（锁定后禁止停用与删除） |
| `POST` | `/api/admin/channels/{id_or_alias}/unlock` | 管理员（需二次确认） | 解锁外部通道（未开 MFA 验密码；已开 MFA 验密码 + 动态码/恢复码） |
| `DELETE` | `/api/admin/channels/{id_or_alias}` | 管理员 | 软删除外部通道（`000 / default` 及已锁定通道禁止删除） |
| `GET` | `/api/admin/migration/status` | 管理员 | 查看当前数据库引擎、各表行数、本地 `data.db` 体积与历史备份 |
| `POST` | `/api/admin/migration/test-mysql` | 管理员 | 测试目标/源 MySQL 连通性并探测已有行数 |
| `POST` | `/api/admin/migration/to-mysql` | 管理员 | 离线全量将本地 SQLite（`data.db`）迁移至 MySQL（含行数校验） |
| `POST` | `/api/admin/migration/to-sqlite` | 管理员 | 离线全量从 MySQL 回迁至本地 SQLite（自动备份原库 + 完整性校验） |
| `POST` | `/api/admin/migration/test-cos` | 管理员 | 测试腾讯云 COS 连通性并统计前缀下已有对象数 |
| `POST` | `/api/admin/migration/to-cos` | 管理员 | 将本地 `./data/objects/` 附件 1:1 幂等迁入腾讯云 COS |
| `POST` | `/api/admin/migration/from-cos` | 管理员 | 从腾讯云 COS 全量下载回迁附件至本地 `./data/objects/` |
| `GET` | `/api/admin/mcp` | 管理员 | 读取懒人模式（内置 MCP Server）状态、Key、历史 Key、工具列表与 AI 接入指引 |
| `PATCH` | `/api/admin/mcp` | 管理员 | 开关内置 MCP Server、调整工具白名单或修改 Key 生效时间 |
| `POST` | `/api/admin/mcp/token/rotate` | 管理员 | 一键重置随机 MCP Key（旧 Key 自动失效并归档至历史列表） |
| `DELETE` | `/api/admin/mcp/token/history` | 管理员 | 清空历史 MCP Key 审计列表 |

### 2.5 懒人模式：内置 MCP Server（`/mcp`）

> 标准 Streamable HTTP（JSON-RPC 2.0 over HTTP POST），鉴权支持 `Authorization: Bearer <mcp_key>` 或 `X-CES-MCP-Token: <mcp_key>`，默认关闭，在后台「懒人模式」中开启。

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/mcp` | MCP Key | 探测 MCP Server 服务元数据与协议版本 |
| `POST` | `/mcp` | MCP Key | 标准 JSON-RPC 2.0 入口（`initialize`、`ping`、`tools/list`、`tools/call`） |

---

## 3. 核心协议详解

### 3.1 激活码换票：`POST /api/channel/activate`

请求体：
```json
{
  "activation_code": "ABCD-EFGH-JKLM-NPQR",
  "device_id": "device-uuid-001",
  "device_model": "iPhone",
  "os_name": "iOS",
  "os_version": "18.0"
}
```

成功响应（HTTP 200）：
```json
{
  "ok": true,
  "channel_id": "001",
  "alias": "family",
  "name": "Family Space",
  "token": "ch001_...",
  "base_url": "https://sync.example.com/api/channel/family",
  "capabilities": { "sync": true, "asr": true, "tts": true },
  "endpoints": {
    "base": "https://sync.example.com/api/channel/family",
    "sync": "https://sync.example.com/api/channel/family/sync",
    "asr_settings": "https://sync.example.com/api/channel/family/asr/settings",
    "asr_stream": "https://sync.example.com/api/channel/family/asr/stream",
    "tts_settings": "https://sync.example.com/api/channel/family/tts/settings",
    "tts_synthesize": "https://sync.example.com/api/channel/family/tts/synthesize",
    "manifest": "https://sync.example.com/api/channel/family/manifest"
  }
}
```

### 3.2 BYO SYNC v1 协议

1. **握手**：`GET .../sync/handshake`
   ```json
   {
     "ok": true,
     "protocol_version": 1,
     "latest_seq": 42,
     "server_time_ms": 1767225600000,
     "supports_attachments": true,
     "max_batch_items": 200,
     "max_object_bytes": 104857600
   }
   ```

2. **增量/冷拉**：`GET .../sync/changes?after_seq=0&limit=200&entity_type=groups`
   - `after_seq=0` 表示全量冷拉；
   - `entity_type` 可选 `groups` | `conversations` | `messages` | `vault`（分层冷拉避免外键顺序问题），省略时全实体按 `sync_seq` 混合升序返回。

3. **批量推送**：`POST .../sync/changes`
   ```json
   {
     "client_device_id": "mac-001",
     "groups": [{ "id": "g1", "name": "Default", "is_default": true, "created_at": 1767225600000, "updated_at": 1767225600000 }],
     "conversations": [{ "id": "c1", "group_id": "g1", "title": "Hello", "created_at": 1767225600000, "updated_at": 1767225600000 }],
     "messages": [{ "id": "m1", "conversation_id": "c1", "role": "user", "content": "Hi", "created_at": 1767225600000, "updated_at": 1767225600000 }],
     "vault": [{
       "vault_key": "providers_v1",
       "expected_revision": 0,
       "cipher_alg": "AES-256-GCM",
       "kdf": "PBKDF2-SHA256",
       "kdf_iterations": 210000,
       "salt_b64": "...",
       "nonce_b64": "...",
       "ciphertext_b64": "...",
       "updated_at": 1767225600000
     }]
   }
   ```
   - 单条陈旧（`updated_at < 服务端 updated_at`）返回局部 `status: "skipped_stale"` 并附带 `server_record`，不阻塞同批其它记录；
   - `vault` 采用 `expected_revision` 乐观锁：版本不一致返回 `status: "conflict"` 及最新 `latest` 密文包，服务端全程零明文密钥。

4. **附件对象上传与下载**：
   - 上传：`POST .../sync/objects`（`multipart/form-data`，字段 `file` + 可选 `device_id`），返回 `object_key`、`size_bytes`、`sha256`；
   - 下载：`GET .../sync/objects?key=<object_key>`，严格校验命名空间前缀（`channel_{cid}_sync/`），越权直接返回 `403`。

### 3.3 实时流式 ASR WebSocket 协议

- **连接地址**：`WS /api/channel/{id_or_alias}/asr/stream?sample_rate=16000&model=<可选>`
- **鉴权**：`Authorization: Bearer <token>`、`X-Access-Token: <token>` 或 `?token=<token>`
- **客户端发送**：
  - `Binary` 帧：16kHz / 16-bit LE / 单声道 PCM 音频分片
  - `Text` 帧（JSON）：
    - 结束录音并等待定稿：`{"action": "finish"}`
    - 取消本次识别：`{"action": "cancel"}`
- **服务端推送（Text JSON）**：
  - 就绪：`{"event": "ready", "model": "fun-asr-realtime"}`
  - 实时增量：`{"event": "partial", "text": "你好", "sentence_end": false}`
  - 最终定稿：`{"event": "finished", "text": "你好，世界。"}`
  - 异常：`{"event": "error", "message": "..."}`

### 3.4 语音合成：`POST .../tts/synthesize`

请求体：
```json
{
  "text": "你好，这是语音合成测试。",
  "voice": "qwen31:longanqian_v3.1",
  "rate": 1.0
}
```
- 响应体：二进制音频流（`Content-Type: audio/mpeg` 或 `audio/wav`）
- 响应头：`X-TTS-Provider`、`X-TTS-Voice`、`X-TTS-Model`、`X-TTS-Server-Rate`（`1` 表示服务端已完成变速，`0` 表示需客户端侧变速）。

---

## 4. 常见错误码速查

| HTTP / WS 状态 | 错误码 | 含义 |
| --- | --- | --- |
| `401` / WS `4401` | `CHANNEL_UNAUTHORIZED` / `ADMIN_UNAUTHORIZED` | 缺少或错误的访问令牌 / 未登录 |
| `401` | `INVALID_ACTIVATION_CODE` | 16 位激活码无效 |
| `401` | `TOKEN_EXPIRED` | 内置 MCP Server Key 已过生效期 |
| `403` | `MCP_DISABLED` | 后台「懒人模式」MCP Server 未开启 |
| `403` | `STEP_UP_REQUIRED` | 数据迁移/懒人模式写操作需先完成二次安全验证（未开 MFA 验密码；已开 MFA 验密码 + 动态码） |
| `403` / WS `4403` | `CHANNEL_DISABLED` | 该通道已被管理员停用 |
| `403` / WS `4403` | `CAPABILITY_DISABLED` | 该通道未开通对应能力（SYNC / ASR / TTS） |
| `403` / WS `4403` | `CHANNEL_MODEL_FORBIDDEN` / `CHANNEL_VOICE_FORBIDDEN` | 请求的 ASR 模型或 TTS 音色不在通道白名单内 |
| `403` | `DEVICE_LIMIT_REACHED` | 该通道绑定设备数已达上限 |
| `404` | `CHANNEL_NOT_FOUND` | 通道编号或别名不存在 |
| `429` / WS `4429` | `DAILY_QUOTA_EXCEEDED` / `RATE_LIMITED` | 超出当日 ASR/TTS 配额或激活尝试频率限制 |
| `503` | `TTS_NOT_CONFIGURED` | 管理后台尚未配置对应云厂商的语音 API Key |
