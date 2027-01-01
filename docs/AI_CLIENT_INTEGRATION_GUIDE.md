# 给第三方客户端开发 AI 的接入指南（Client Integration Guide for AI）

> **本文档的目标读者**：正在帮开发者**构建或改造他们自己的客户端 App**（iOS / Android / macOS / Windows / Web / Electron / Tauri / Flutter / CLI）的 AI 编程助手。
> **本文档只讲一件事**：怎么把一台已经部署好的 `chat-enhance-server`（简称 **CES**）快速、稳妥、无坑地接进你的客户端，让你的 App 立刻获得 **跨端加密同步（SYNC）+ 实时流式语音识别（ASR）+ 多厂商语音朗读（TTS）+ 一键激活绑定** 能力。
>
> - 完整字段级接口表参考：[docs/api.md](./api.md)（[English](./api.en.md)）
> - 必读安全风险告知：[docs/AI_SECURITY_NOTICE.md](./AI_SECURITY_NOTICE.md)
> - 若你需要帮人类部署 CES 服务器：看 [docs/AI_DEPLOY_GUIDE.md](./AI_DEPLOY_GUIDE.md)
> - 若你需要代持管理已部署的 CES 站点：看 [AI代持管理边界指南（docs/AI_DELEGATED_MANAGEMENT_GUIDE.md）](./AI_DELEGATED_MANAGEMENT_GUIDE.md)

---

## 1. 先对齐接入蓝图（按需裁剪，不强制全接）

你的客户端不需要自己写同步冲突引擎，也不需要自己分别对接阿里云 / 火山引擎 / MiniMax 三套鉴权与流式协议。CES 对客户端只暴露统一标准的 HTTP + WebSocket 接口：

| 模块 | 给你的 App 带来什么能力 | 可否单独接入 |
|---|---|---|
| **激活与清单（Activate / Manifest）** | 用户输入「服务器地址 + 16 位激活码」一步绑定，自动拿到通道地址、Token 与能力开关 | 强烈推荐（体验最好） |
| **BYO SYNC v1** | 分组、会话、消息增量同步（LWW + 软删除）+ 端到端加密 Vault（同步 API Key/偏好）+ 附件对象上传下载 | 可单独接入 |
| **实时流式 ASR** | 16kHz PCM WebSocket 推流，实时拿 `partial` 增量字和 `finished` 定稿 | 可单独接入 |
| **多厂商 TTS** | 传入文本/音色/语速直接拿 MP3/WAV 音频流播放 | 可单独接入 |

---

## 2. 第一步：在你的 App 里实现「连接配置与一键激活」

### 2.1 客户端设置页该放什么（极简 UX 推荐）

不要一开始就让终端用户填一堆复杂参数。推荐在客户端设置页提供两种连接模式：

1. **标准激活模式（默认展示，2 个输入框）**：
   - 服务器地址（支持正式域名如 `https://sync.example.com`，**也必须兼容纯 IP + 端口模式**如 `http://192.168.1.100:19090`）
   - 16 位激活码（例如 `U475-Q47B-9NB3-QZMC`）
   - 点击「激活并连接」→ 调用 `POST {server_url}/api/channel/activate`
2. **高级手动模式（折叠项，2 个输入框）**：
   - 通道基地址（例如 `https://sync.example.com/api/channel/001` 或 `http://192.168.1.100:19090/api/channel/default`）
   - 访问 Token（Bearer Token）
   - 点击「测试连接」→ 调用 `GET {channel_base}/manifest`

> **HTTPS 优先原则与纯 IP 明文兼容说明（客户端必须实现）**：
> - **强烈推荐首选 `https://sync.example.com`（正式域名 + HTTPS）**：默认占位符、使用引导与最佳实践提示应始终优先推荐用户配置 HTTPS 域名，确保传输链路全程 TLS 加密，零中间人劫持风险。
> - **同时兼容纯 IP 明文模式**：很多自托管用户在局域网或尚未完成域名备案阶段，会临时使用 `http://192.168.1.100:19090` 或 `http://<公网IP>:19090` 接入；客户端**不要一刀切禁止 `http://`**（iOS 需注意 ATS 策略，Android 需评估明文流量策略，且协议自动映射 `http:// → ws://`、`https:// → wss://`）。
> - **明文风险必须显式告知，由用户自行决策**：当用户输入 `http://` 地址时，客户端界面必须弹出或展示明确的安全提示——说明「当前使用非加密 HTTP 纯 IP 连接，传输过程中的访问令牌、普通同步内容与语音数据存在被中间人窃听或劫持的风险（仅 E2EE Vault 保持端到端加密），强烈建议使用 `https://sync.example.com` 这类 HTTPS 域名；如你知情并自行承担风险，可继续使用」，把最终决策权交还给用户本人。

### 2.2 一键激活请求与本地持久化

```http
POST {server_url}/api/channel/activate
Content-Type: application/json

{
  "activation_code": "U475-Q47B-9NB3-QZMC",
  "device_id": "客户端生成的稳定设备UUID",
  "device_model": "iPhone 16 Pro",
  "os_name": "iOS",
  "os_version": "18.2",
  "app_name": "YourAppName",
  "app_version": "1.0.0"
}
```

成功返回 `200`（关键字段）：
- `channel_id`：3 位固定数字编号（如 `"000"`、`"001"`）
- `alias`：当前别名（如 `"default"`、`"family"`，可随时被管理员修改）
- `token`：持久化 Bearer 访问令牌（**存入 Keychain / Android Keystore / 安全存储**）
- `endpoints.base`：通道基地址（用于拼装 `/sync/*`、`/asr/*`、`/tts/*`）
- `capabilities`：`{ "sync": true, "asr": true, "tts": true }`

> **重要避坑（防别名变更断连）**：
> 管理员可以在后台随时修改通道别名（包括把 `000` 的 `default` 改成别的名字），改完后旧别名会立即 `404`，但**数字编号 `channel_id` 永久不变**。
> 因此建议客户端在激活成功后，把内部请求基地址存为 **`{server_url}/api/channel/{channel_id}`**，界面展示名用 `name` / `alias`，彻底杜绝管理员改别名导致客户端失联！

### 2.3 每次请求必带请求头

后续所有 HTTP 请求统一携带：

```http
Authorization: Bearer <token>
X-Device-Id: <稳定设备UUID>
X-Device-Model: <设备型号，可选>
X-OS-Name: <系统名，可选>
X-App-Version: <应用版本号，可选>
```

> 携带 `X-Device-*` 请求头后，管理员就能在 CES 后台清晰看到每台已连接设备的型号、系统与最近活跃时间，便于排障和按设备解绑。

### 2.4 启动时能力对齐：`GET {channel_base}/manifest`

App 启动或从后台恢复时调用一次 `GET {channel_base}/manifest`，根据返回的 `capabilities` 动态显隐 UI：
- `capabilities.sync === false` → 隐藏同步按钮、停止自动同步任务
- `capabilities.asr === false` → 隐藏麦克风语音输入按钮
- `capabilities.tts === false` → 隐藏消息朗读按钮

---

## 3. 第二步：把跨端加密同步（BYO SYNC v1）接进你的 App

### 3.1 客户端本地数据库需要具备的最小字段

如果你要同步聊天记录，让本地实体具备以下字段即可无缝对接：
- 每条实体（`groups` / `conversations` / `messages`）均有客户端生成的全局唯一字符串 `id`（推荐 UUID/ULID）
- 毫秒级时间戳 `created_at`、`updated_at`（整数 ms）
- 软删除标记 `deleted: boolean`（删除数据时不要直接物理删除后不留痕迹，先标 `deleted: true` 并刷新 `updated_at` 推给服务端，再隐藏展示）
- 客户端本地持久化一个全局整型游标 **`last_sync_seq`**（初始 `0`）

### 3.2 标准同步状态机（直接按此逻辑编写同步器）

```text
1. 握手（首次连接或切回前台时）：
   GET {channel_base}/sync/handshake
   -> 读取 max_batch_items（默认 200）、max_object_bytes（默认 100MB）、latest_seq

2. 推送本地脏数据（Push，按 max_batch_items 分批）：
   POST {channel_base}/sync/changes
   Body: {
     "client_device_id": "<device_id>",
     "groups": [...],
     "conversations": [...],
     "messages": [...],
     "vault": [...]
   }
   处理返回结果（每条实体独立返回状态，不互相阻塞）：
   - status == "accepted"      -> 清除该条本地脏标记
   - status == "skipped_stale" -> 服务端版本更新！用响应附带的 server_record 覆盖本地并清脏标记（绝不当成报错）
   - status == "conflict"      -> 仅 Vault 会出现，见 3.4 节乐观锁合并

3. 拉取远端增量（Pull，循环翻页直到 has_more == false）：
   GET {channel_base}/sync/changes?after_seq={last_sync_seq}&limit=200
   - 合并返回的 groups -> conversations -> messages -> vault 到本地数据库
   - 若某条记录 deleted == true，在本地标记软删除/移除展示
   - 持久化保存 last_sync_seq = response.next_seq
```

> **冷启动分层拉取技巧（避免外键顺序冲突）**：
> 当全新设备 `last_sync_seq === 0` 首次拉全量数据时，强烈建议按顺序带 `entity_type` 参数分层冷拉，避免消息比会话先入库导致外键报错：
> `groups` → `conversations` → `messages` → `vault`，最后再记录 `latest_seq` 为游标。

### 3.3 推送实体 JSON 格式参考

```json
{
  "client_device_id": "mac-uuid-001",
  "groups": [
    {
      "id": "grp_01",
      "project_key": "default",
      "name": "工作区",
      "is_default": true,
      "pinned": false,
      "sort_order": 0,
      "created_at": 1767225600000,
      "updated_at": 1767225600000,
      "deleted": false
    }
  ],
  "conversations": [
    {
      "id": "conv_01",
      "project_key": "default",
      "group_id": "grp_01",
      "title": "新对话",
      "last_snippet": "你好",
      "pinned": false,
      "created_at": 1767225600000,
      "updated_at": 1767225600000,
      "deleted": false
    }
  ],
  "messages": [
    {
      "id": "msg_01",
      "conversation_id": "conv_01",
      "role": "user",
      "content": "帮我总结这段文字",
      "thinking_content": null,
      "attachments": [],
      "created_at": 1767225600000,
      "updated_at": 1767225600000,
      "deleted": false
    }
  ]
}
```

### 3.4 端到端加密配置库（E2EE Vault，可选但极实用）

如果你的客户端需要跨设备同步用户的 LLM API Key、自定义 Prompt 等高敏配置，**绝对不要明文传给服务端**，请走 `vault` 通道：

1. 在客户端让用户设一个「同步口令（Passphrase）」，本地用 `PBKDF2-SHA256`（`210000` 次迭代 + 随机 16 字节 `salt_b64`）派生 32 字节对称密钥。
2. 用 `AES-256-GCM`（随机 12 字节 `nonce_b64`）加密整个 JSON 载荷得到 `ciphertext_b64`。
3. 推送时带上 `vault_key`（如 `"providers_v1"`）与本地记住的 `expected_revision`（首次传 `0`）。
4. 若服务端返回 `status: "conflict"`，响应中会直接附带 `latest`（最新密文包与最新 `revision`）：
   - 客户端用本地口令解密 `latest.ciphertext_b64` → 与本地配置做字段合并 → 重新加密并用 `expected_revision = latest.revision` 重推一次即可。

### 3.5 图片与文件附件同步（Objects）

1. **先上传附件**：`POST {channel_base}/sync/objects`（`multipart/form-data`，字段 `file` + 可选 `device_id`），返回 `201`：
   ```json
   {
     "object_key": "channel_001_sync/2027/01/xxxx.png",
     "mime_type": "image/png",
     "size_bytes": 124560,
     "sha256": "..."
   }
   ```
2. 把 `object_key` 写进消息的 `attachments` 数组，再随 `POST /sync/changes` 推送出去。
3. **另一端按需懒下载**：`GET {channel_base}/sync/objects?key={url_encoded_object_key}`（返回二进制流与原始 `Content-Type`，建议客户端按 `object_key` 或 `sha256` 做本地磁盘永久缓存，因为服务端返回了 `Cache-Control: immutable`）。

---

## 4. 第三步：把实时流式语音识别（ASR）接进你的 App

### 4.1 渲染模型选择器（严格尊重服务端白名单）

1. 调用 `GET {channel_base}/asr/settings`，拿到：
   - `model`：当前生效的模型 ID
   - `options`：当前通道被允许使用的模型列表（每项含 `id`、`name`、`provider_name`）
   - `locked`：`true` 表示管理员只给该通道锁死了 1 个模型，**客户端应隐藏切换下拉框或置为只读**！
2. 当 `locked === false` 且用户切换模型时，调用 `PATCH {channel_base}/asr/settings`，Body `{"model": "<id>"}`。

### 4.2 WebSocket 实时推流协议（核心）

- **连接 URL**：按服务器协议自动映射为 `wss://<host>/api/channel/{channel_id}/asr/stream?sample_rate=16000` 或明文模式 `ws://192.168.1.100:19090/api/channel/{channel_id}/asr/stream?sample_rate=16000`
  - 可选参数：`&model=<模型ID>`（不传则使用通道当前默认模型）
  - 鉴权方式（三选一，兼容 Web 浏览器不支持自定义 WS Header 的场景）：
    1. Header `Authorization: Bearer <token>`（原生 iOS/Android/macOS/Desktop 首选）
    2. Header `X-Access-Token: <token>`
    3. Query `?token=<token>`（Web 浏览器 `new WebSocket(...)` 首选）
- **客户端录音与发送规范**：
  1. 连上后等待服务端发来 `{"event": "ready", "model": "..."}`（或直接开始缓冲音频，收到 `ready` 后发流）。
  2. 将麦克风采集为 **16kHz / 16-bit signed little-endian / 单声道（mono）PCM**，每 `100ms ~ 200ms`（约 `3200 ~ 6400` 字节）发送一帧 **Binary 帧**。
  3. 用户松开说话按钮时，发送一帧 **Text JSON**：`{"action": "finish"}`，**不要立刻主动 close 连接**，等待服务端推送 `finished` 帧后再关闭！
  4. 用户上滑取消录音时，发送 `{"action": "cancel"}` 并直接关闭连接。
- **服务端下行事件（Text JSON）**：
  - `{"event": "ready", "model": "fun-asr-realtime"}` — 识别引擎已就绪
  - `{"event": "partial", "text": "帮我查一下", "sentence_end": false}` — 实时增量字幕，直接刷新输入框预览
  - `{"event": "finished", "text": "帮我查一下明天天气。"}` — 最终定稿文本，写入输入框并关闭连接
  - `{"event": "error", "message": "..."}` — 出错提示

> **WS 关闭码处理**：`4401` Token 无效、`4403` 未开通 ASR 或模型越权、`4408` 达到单次录音时长上限（默认 60 秒）、`4429` 今日 ASR 次数用完。

---

## 5. 第四步：把多厂商语音朗读（TTS）接进你的 App

### 5.1 读取与修改音色设置

- `GET {channel_base}/tts/settings` → 返回 `voice`、`rate`（`0.5 ~ 2.0`）、`locked`、`options[]`。
- `locked === true` 时锁定音色选择器（语速仍可调整）；否则用户选音色/语速后调 `PATCH {channel_base}/tts/settings` 保存。

### 5.2 合成并播放音频

```http
POST {channel_base}/tts/synthesize
Authorization: Bearer <token>
Content-Type: application/json

{
  "text": "你好，这是需要朗读的正文（单次最长 4000 字）。",
  "voice": "qwen31:longanqian_v3.1",
  "rate": 1.0
}
```

- 成功返回 `200` 与二进制音频流（`Content-Type: audio/mpeg` 或 `audio/wav`）。
- **务必检查响应头 `X-TTS-Server-Rate`**：
  - `"1"`：服务端厂商已经按 `rate` 做好变速，客户端播放器按 `1.0x` 原速播放即可；
  - `"0"`：该音色不支持服务端变速，客户端播放器需自行设置 `playbackRate = rate`！
- **长文本客户端分段建议**：如果 AI 回复超过 500 字，客户端按自然段/句号切成 150~300 字小段顺序预取合成、队列无缝连播，首字延迟体验最好。

---

## 6. 全链路错误码与客户端 UI 交互规范

服务端所有 JSON 错误响应均遵循统一结构：

```json
{
  "detail": {
    "error": {
      "code": "DAILY_QUOTA_EXCEEDED",
      "message": "人类可直接阅读的中文提示"
    }
  }
}
```

客户端应按状态码做差异化引导，而不是直接甩给用户“网络错误”：

| HTTP / WS 状态 | 错误码 | 客户端应该怎么处理 |
|---|---|---|
| `401` / `4401` | `CHANNEL_UNAUTHORIZED` / `INVALID_ACTIVATION_CODE` | 标记连接失效，弹窗引导用户重新输入 16 位激活码或检查 Token |
| `403` / `4403` | `DEVICE_LIMIT_REACHED` | 明确提示“已达通道设备上限，请联系管理员解绑旧设备” |
| `403` / `4403` | `CAPABILITY_DISABLED` | 重新拉一次 `/manifest` 刷新本地能力开关并隐藏对应入口 |
| `403` / `4403` | `CHANNEL_MODEL_FORBIDDEN` / `CHANNEL_VOICE_FORBIDDEN` | 重新拉一次 `/asr/settings` 或 `/tts/settings` 重置为允许的默认项 |
| `404` | `CHANNEL_NOT_FOUND` | 提示通道地址已失效（可能管理员修改了别名），引导重新激活 |
| `429` / `4429` | `DAILY_QUOTA_EXCEEDED` | 友好提示今日语音额度已用完（次日自动重置），不影响 SYNC |
| `503` | `*_NOT_CONFIGURED` | 提示服务端管理后台尚未填入对应语音厂商 API Key |

---

## 7. 客户端开发完成后的自检清单

把 CES 接进你的 App 后，按顺序验证这 6 项即算交付闭环：
1. **激活与重启持久化**：输入服务器地址 + 16 位激活码激活成功，重启 App 后无需重输，且内部使用数字编号通道地址。
2. **能力开关联动**：管理员在后台关闭某通道的 TTS 后，客户端拉取 `/manifest` 能自动隐藏朗读按钮。
3. **双端同步闭环**：A 设备发消息 + 删消息，B 设备 Pull 后一致；弱网乱序推送旧时间戳时 `skipped_stale` 不报错。
4. **附件隔离与缓存**：上传图片后 B 设备可正常展示，重复打开走本地缓存不重复下载。
5. **ASR 完整生命周期**：按住说话实时上屏 `partial`，松手收到 `finished` 定稿，取消说话正常发 `cancel` 不断链泄漏。
6. **TTS 变速与长文**：根据 `X-TTS-Server-Rate` 正确处理倍速，不出现“双重加速”鬼畜声。
