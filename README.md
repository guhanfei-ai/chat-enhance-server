# chat-enhance-server

简体中文 | [English](./README.en.md)

轻量、开源、可一键自托管的多端同步与语音增强服务端，提供 **SYNC（端到端加密跨端同步）+ ASR（多厂商实时流式语音识别）+ TTS（多厂商语音合成）+ 通道隔离管理**。

## 核心特性

- **开箱即用**：默认监听 `0.0.0.0:9090`，不改任何配置即可直接以内置 **SQLite** 启动。
- **SQLite / MySQL 双引擎 + 一键离线互迁**：默认零配置使用 SQLite（固定路径 `./data/data.db`）；在 `.env` 中设置 `MYSQL_ENABLED="true"` 自动切换 MySQL，后台内置「数据迁移」支持 SQLite ↔ MySQL 双向离线全量迁移与自动备份校验。
- **Web 后台热配置**：除启动级基础设施配置留在 `.env` 外，所有业务配置（云语音厂商 API Key、默认模型/音色、语速、热词、同步配额、管理员密码与 MFA）均可在 Web 后台可视化修改并即时写入同级目录 `setting.json`，无需重启进程。
- **懒人模式（内置 MCP Server）**：后台一键开启标准 Streamable HTTP MCP Server（`POST /mcp`），支持 Key 有效期与历史轮换、15 个工具勾选即生效，并自动生成一键粘贴给自己 AI 的挂载指令。
- **内置后台安全与 MFA**：默认管理员账号 `admin`、默认密码 `123456`（登录后提醒修改）；内嵌标准 RFC 6238 TOTP 二次验证（默认关闭，支持 Apple 密码 / 1Password / Google Authenticator 与一次性恢复码）。
- **编号 + 别名通道制（数字不变、别名随时可改）**：
  - `000` 为默认主通道（编号永久不变、不可删除，初始别名 `default`）；可新建 `001~999` 物理隔离通道；
  - 所有底层数据与附件均物理绑定在数字编号上，**包括 `000` 在内的全部通道别名均可随时修改并即刻自动映射**，零数据迁移；
  - 客户端可通过编号或别名等价访问（如 `/api/channel/001/...` 与 `/api/channel/alice/...`），支持 16 位激活码绑定设备、设备上限、每日 ASR/TTS 次数限额与模型/音色白名单。
- **多厂商语音引擎**：支持阿里云百炼（DashScope）、火山云豆包（Volcengine）、MiniMax 三家可插拔语音引擎；不配语音 Key 也能纯跑 SYNC。

---

## 快速启动（任选其一）

### 方式一：本地 Python 直接启动（零外部依赖）

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # 可选：不复制也会以 0.0.0.0:9090 + SQLite + ./data + ./logs 默认启动
python main.py
```

启动后浏览器打开：

```text
http://<你的服务器IP>:9090/
```

默认管理员账号：`admin`，默认密码：`123456`（首次登录后请及时修改）。

### 方式二：Docker Compose 一键拉起

```bash
docker compose up -d --build
```

### 方式三：交给你的 AI 助手一键部署

如果你拥有一台云服务器（阿里云 / 腾讯云 / VPS），可以直接把本仓库地址交给你的 AI 助手，告诉它：
> “阅读这个仓库的 README 和 `.env.example`，在我的服务器上安装并启动 `chat-enhance-server`，开放 9090 端口（或反代到我的域名），默认用 SQLite 即可。”

---

## 配置分工：`.env` 与 `setting.json`

- **`.env`（启动期基础设施，参考 `.env.example`）**：`HOST`（默认 `"0.0.0.0"`）、`PORT`（默认 `"9090"`）、`DATA_DIR`（默认 `"./data"`，SQLite 固定为 `./data/data.db`）、`LOGS_DIR`（默认 `"./logs"`，自动轮转 `server.log`）、`SETTINGS_FILE`（默认 `"./setting.json"`）、`MYSQL_*`、`COS_*`、`APP_SECRET`、`DEFAULT_CHANNEL_TOKEN`、`LOG_LEVEL`。
  - 当 `.env` 存在且 `APP_SECRET="auto"` 时，首次启动会自动生成 64 位随机根密钥并**原地回写进 `.env`**，确保多环境/迁机时只需携带 `.env` 与 `setting.json` 即可零割裂；仅未创建 `.env` 纯裸跑时，才在同级目录生成 `.app_secret`（`0600`）兜底。
- **`setting.json`（与 `.env` 平级，参考 `setting.example.json`，Web 后台热读写）**：站点名称与对外地址、管理员密码哈希与 TOTP MFA、语音厂商加密密钥、默认 ASR/TTS 策略、热词表、SYNC 配额与懒人模式 MCP Server 配置。首次启动若不存在会自动生成。

---

## 文档导航（人类与 AI 专用手册）

| 文档 | 适用对象 | 说明 |
|---|---|---|
| **[docs/api.md](./docs/api.md)**（[EN](./docs/api.en.md)） | 人类 & AI | 全量 HTTP / WebSocket 接口规范与错误码速查表 |
| **[docs/AI_DEPLOY_GUIDE.md](./docs/AI_DEPLOY_GUIDE.md)** | **负责部署的 AI** | Ubuntu 26.04 LTS 一键部署、systemd、Docker、Nginx/Caddy 反代、验收与备份指南 |
| **[docs/AI_CLIENT_INTEGRATION_GUIDE.md](./docs/AI_CLIENT_INTEGRATION_GUIDE.md)** | **接入客户端的开发 AI** | 第三方 App（iOS/Android/桌面/Web）接入 CES 同步、实时 ASR、TTS 与激活换票的完整施工手册 |
| **[docs/AI_DELEGATED_MANAGEMENT_GUIDE.md](./docs/AI_DELEGATED_MANAGEMENT_GUIDE.md)** | **负责代持管理的 AI** | **AI代持管理边界指南**：通过「懒人模式」MCP Server（15 个工具）或 HTTP 代管已部署站点的权限与边界 |
| **[docs/AI_SECURITY_NOTICE.md](./docs/AI_SECURITY_NOTICE.md)** | **所有 AI（必读）** | HTTPS 优先原则、纯 IP 明文劫持风险告知、MCP 兼容性、三文件密钥保护与高危操作红线 |
| **[docs/RECOVERY_GUIDE.md](./docs/RECOVERY_GUIDE.md)** | **站长 & AI（应急）** | 同时忘密码与丢 MFA 时，在服务器执行 `reset_key.py` 无损重置 `admin / 123456` 与关闭 MFA 的救援手册 |

---

## 主要接口一览

完整接口契约、请求/响应示例、WebSocket 流式帧协议与错误码速查表请参阅：**[API 接口文档（docs/api.md）](./docs/api.md)**。

- **健康检查**：`GET /healthz`
- **管理后台**：`GET /`（控制面 API：`/api/admin/*`）
- **通道激活**：`POST /api/channel/activate`
- **通道能力路由（支持编号 `000~999` 或别名 `default` / 自定义别名）**：
  - `GET /api/channel/{id_or_alias}/manifest`
  - `GET /api/channel/{id_or_alias}/sync/handshake`
  - `GET / POST /api/channel/{id_or_alias}/sync/changes`
  - `GET / POST /api/channel/{id_or_alias}/sync/objects`
  - `GET / PATCH /api/channel/{id_or_alias}/asr/settings`
  - `WS /api/channel/{id_or_alias}/asr/stream`
  - `GET / PATCH /api/channel/{id_or_alias}/tts/settings`
  - `POST /api/channel/{id_or_alias}/tts/synthesize`
- **Studio 主通道标准接口（绑定 `000` 主通道令牌）**：
  - `/api/v1/studio/sync/*`、`/api/v1/studio/asr/*`、`/api/v1/studio/tts/*`（同时提供简写 `/api/sync/*`、`/api/asr/*`、`/api/tts/*`）

---

## 运行测试

```bash
pytest -q
```
