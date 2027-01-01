# AI 自动化部署指南（AI Deployment Guide — Ubuntu 26.04 LTS）

> **本文档的目标读者是正在帮人类把 `chat-enhance-server`（简称 CES）部署到服务器上的 AI 助手**。
> 以下步骤以 **Ubuntu 26.04 LTS** 为标准范例编写，命令开箱即用、零交互卡死。
> 部署前请同时阅读安全风险与合规红线：[docs/AI_SECURITY_NOTICE.md](./AI_SECURITY_NOTICE.md)。
> 部署完成后，若需让 AI 代持管理该服务，请继续阅读 [AI代持管理边界指南（docs/AI_DELEGATED_MANAGEMENT_GUIDE.md）](./AI_DELEGATED_MANAGEMENT_GUIDE.md)；若需将第三方客户端接入本服务，请阅读 [docs/AI_CLIENT_INTEGRATION_GUIDE.md](./AI_CLIENT_INTEGRATION_GUIDE.md)。

---

## 1. 部署前快速确认（最多问人类 2 个问题）

动手前先确认以下两件事（若人类没提，全部按默认值直接干）：
1. **访问方式与端口**：
   - **已有备案域名（强烈推荐，生产首选）**：使用 `https://sync.example.com` 形式——本机跑默认 `9090`，前方套 Nginx/Caddy 走 `443` HTTPS（全程 TLS 加密，安全且兼容全部移动端与浏览器环境）。
   - **尚未完成域名备案 / 暂无域名（仅作内网或试用兜底）**：建议把 `.env` 里的 `PORT` 改为高位测试端口 **`"19090"`**（以 `http://<服务器IP>:19090` 直连访问，避开常规端口冲突与扫描）；但必须向人类说明明文 HTTP 存在中间人窃听/劫持风险，由其知情决策，并强烈建议备案与域名就绪后第一时间切换到 `https://sync.example.com` 形态。
2. **数据库**：默认使用内置 **SQLite**（`./data/data.db`，零外部依赖，1 核 1G 服务器也能稳稳跑）；仅当人类明确提供 MySQL 地址时再开启 MySQL（且以后随时可在 Web 后台「数据迁移」页一键 SQLite ↔ MySQL 互迁）。

---

## 2. 方案一：Ubuntu 26.04 LTS 原生 Python + systemd 部署（推荐）

### 2.1 检查系统并安装基础依赖

```bash
lsb_release -a || cat /etc/os-release
sudo apt-get update
sudo apt-get install -y git python3 python3-venv python3-pip curl
python3 --version
```

> 要求 Python >= 3.11（Ubuntu 26.04 LTS 默认自带 Python 3.12+，直接满足）。

### 2.2 创建运行目录与拉取代码

```bash
sudo mkdir -p /opt/apps/chat-enhance-server
sudo chown -R "$USER:$USER" /opt/apps/chat-enhance-server
git clone <REPO_URL> /opt/apps/chat-enhance-server
cd /opt/apps/chat-enhance-server
```

### 2.3 安装 Python 虚拟环境与依赖

```bash
cd /opt/apps/chat-enhance-server
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

### 2.4 准备 `.env`（三文件平级规范）

```bash
cd /opt/apps/chat-enhance-server
cp .env.example .env
```

`.env` 默认内容（所有值均带双引号，代码亦兼容不带引号）：

```dotenv
HOST="0.0.0.0"
PORT="9090"
DATA_DIR="./data"
LOGS_DIR="./logs"
SETTINGS_FILE="./setting.json"

MYSQL_ENABLED="false"
MYSQL_HOST="127.0.0.1"
MYSQL_PORT="3306"
MYSQL_USER="root"
MYSQL_PASSWORD="123456"
MYSQL_DATABASE="chat_enhance_server"

APP_SECRET="auto"
DEFAULT_CHANNEL_TOKEN="auto"
LOG_LEVEL="INFO"
```

> **重要**：
> - 首次启动时，若 `.env` 存在且 `APP_SECRET="auto"`，服务端会自动生成 64 位随机密钥并**原地回写固化到 `.env`**（避免多机/迁机产生 `.app_secret` 割裂）；仅未创建 `.env` 裸跑时才会额外生成同级 `.app_secret`（`0600`）兜底。
> - 若人类尚未完成域名备案、需要以纯 IP 方式先试用，将 `PORT` 改为 `"19090"` 即可（对应防火墙与云安全组放行 `19090/tcp`）。
> - 若采用反代且不想直接暴露后端端口给公网，可将 `HOST` 改为 `"127.0.0.1"`。
> - 其余所有业务配置（密码、MFA、语音厂商密钥、通道、MCP 懒人模式）全部留在 Web 后台配置，**不要往 `.env` 里塞业务密钥**。

### 2.5 配置 systemd 常驻服务

写入 `/etc/systemd/system/chat-enhance-server.service`（把 `<RUN_USER>` 替换为当前非 root 用户名，如 `ubuntu`）：

```bash
RUN_USER="$(whoami)"
sudo tee /etc/systemd/system/chat-enhance-server.service > /dev/null <<EOF
[Unit]
Description=Chat Enhance Server (SYNC + ASR + TTS + MCP)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=/opt/apps/chat-enhance-server
ExecStart=/opt/apps/chat-enhance-server/.venv/bin/python /opt/apps/chat-enhance-server/main.py
Restart=always
RestartSec=3
StandardOutput=journal
StandardError=journal
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now chat-enhance-server
sudo systemctl status chat-enhance-server --no-pager
```

---

## 3. 方案二：Ubuntu 26.04 LTS + Docker Compose 部署

若服务器已装好 Docker Engine 与 Compose 插件：

```bash
cd /opt/apps/chat-enhance-server
cp .env.example .env
docker compose up -d --build
docker compose ps
docker compose logs --tail=50
```

> Docker 镜像默认设置 `SETTINGS_FILE="/app/data/setting.json"`，因此 `setting.json` 与 `.app_secret` 会同级持久化在宿主机的 `./data/` 挂载卷内，重建容器不会丢失配置与密钥。

---

## 4. 防火墙与 HTTPS 反向代理（生产推荐）

### 4.1 未备案/直连测试端口时放行 UFW

```bash
# 未备案试用推荐高位端口 19090（若保持默认 9090 则改为 9090/tcp）
sudo ufw allow 19090/tcp
sudo ufw status
```

> 别忘了提醒人类在云厂商控制台（阿里云 / 腾讯云 / AWS / 火山引擎）安全组中放行对应端口（未备案直连放 `19090` 或 `9090`，走 HTTPS 反代放 `80` 和 `443`）。同时如实告知：纯 IP 的 `http://` 模式为明文链路，存在中间人劫持风险，仅建议内网或试用阶段按需自决。

### 4.2 Nginx 反代范例（含 WebSocket ASR 与大附件支持）

```bash
sudo apt-get install -y nginx certbot python3-certbot-nginx
```

写入 `/etc/nginx/sites-available/chat-enhance-server.conf`（替换 `sync.example.com`）：

```nginx
server {
    listen 80;
    server_name sync.example.com;

    # 匹配 SYNC 附件上传（默认上限 100MB，留出余量）
    client_max_body_size 120m;

    location / {
        proxy_pass http://127.0.0.1:9090;
        proxy_http_version 1.1;

        # 必须透传 WebSocket 升级头（ASR 实时流式识别依赖）
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
```

启用并自动申请 Let's Encrypt 证书：

```bash
sudo ln -sf /etc/nginx/sites-available/chat-enhance-server.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d sync.example.com
```

### 4.3 Caddy 反代范例（自动 HTTPS，配置最短）

```caddyfile
sync.example.com {
    reverse_proxy 127.0.0.1:9090
}
```

> 配置完 HTTPS 域名后，记得引导人类在 Web 后台 **「SYNC增强 → 站点与入口」** 中把 `Public Base URL` 填为 `https://sync.example.com`，这样通道地址和 MCP 接入地址都会自动带上正式域名。

---

## 5. 部署完成后 AI 必须执行的验收清单

在向人类汇报“部署成功”之前，必须逐项执行并确认通过：

```bash
# 1. 健康检查返回 {"ok": true, ...}
curl -fsS http://127.0.0.1:9090/healthz

# 2. 确认 .env（APP_SECRET 已自动固化）与 setting.json / 数据 / 日志已正常生成
ls -la /opt/apps/chat-enhance-server/.env /opt/apps/chat-enhance-server/setting.json
ls -la /opt/apps/chat-enhance-server/data/data.db /opt/apps/chat-enhance-server/logs/server.log

# 3. 确认 Web 管理台首页返回 HTTP 200
curl -fsS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:9090/
```

---

## 6. 交付给人类的话术模板

全部验收通过后，用简洁清单交付给人类：
1. **管理后台访问地址**：`https://<域名>` 或 `http://<IP>:19090`（若为未备案纯 IP 测试端口，顺带提醒明文链路存在被中间人劫持风险，备案完成后建议切 HTTPS）
2. **初始登录凭据**：账号 `admin` / 密码 `123456`
3. **上线后建议立刻在 Web 后台完成的三件事**：
   - 前往 **「MFA绑定 → 管理员密码」** 修改默认密码（公网部署强烈建议顺手开启 TOTP MFA）；
   - 前往 **「ASR增强 / TTS增强」** 按需填入语音厂商 API Key（只用同步可不填）；
   - 前往 **「懒人模式 → 基本设置」** 开启内置 MCP Server 并把生成的指引粘贴给你的 AI，以后一句话就能让 AI 帮管服务。

---

## 7. 升级与完整备份指引

### 备份（务必同时备份以下关键文件/目录）
- `/opt/apps/chat-enhance-server/.env`（**内含已固化的 `APP_SECRET` 与数据库/COS 配置，丢了将无法解密密文**）
- `/opt/apps/chat-enhance-server/setting.json`
- `/opt/apps/chat-enhance-server/.app_secret`（仅当未创建 `.env` 纯裸跑时存在）
- `/opt/apps/chat-enhance-server/data/data.db`（SQLite 模式）或 MySQL dump
- `/opt/apps/chat-enhance-server/data/objects/`（本地附件模式；已迁 COS 则按 COS 策略备份）

### 平滑升级

```bash
cd /opt/apps/chat-enhance-server
git pull --ff-only
.venv/bin/pip install -r requirements.txt
sudo systemctl restart chat-enhance-server
curl -fsS http://127.0.0.1:9090/healthz
```
