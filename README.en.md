# chat-enhance-server

[简体中文](./README.md) | English

A lightweight, open-source, self-hostable companion server providing **SYNC (end-to-end encrypted multi-device sync) + ASR (multi-provider real-time streaming speech-to-text) + TTS (multi-provider text-to-speech) + isolated multi-channel management**.

## Key Features

- **Zero-Config Startup**: Listens on `0.0.0.0:9090` by default and boots out of the box with embedded **SQLite**—no `.env` editing required.
- **Dual Database Engine (SQLite / MySQL) + Offline Migration**: Defaults to SQLite (`./data/data.db`) automatically; enable `MYSQL_ENABLED="true"` in `.env` to switch to MySQL, and use the built-in Web Data Migration tool to move full data seamlessly between SQLite and MySQL with verification and automatic backups.
- **Live Web Admin & `setting.json`**: Only startup infrastructure lives in `.env`. All runtime settings—voice provider API keys (encrypted at rest), default ASR/TTS models and voices, speech rate, custom hotwords, sync quotas, admin password, and MFA—can be updated live in the built-in Web console and saved atomically to `setting.json` alongside `.env` without restarting.
- **Lazy Mode (Built-in MCP Server)**: One-click Streamable HTTP MCP Server (`POST /mcp`) with Key expiry & rotation history, 15 toggleable tools, and a copy-ready prompt for your AI assistant to self-attach.
- **Built-in Admin Security & TOTP MFA**: Default admin credentials are `admin` / `123456` (prompts to change on first login). Includes standard RFC 6238 TOTP MFA (disabled by default; compatible with Apple Passwords, 1Password, and Google Authenticator, plus one-time recovery codes).
- **Channel ID + Mutable Alias Isolation**:
  - Channel `000` is the default master channel (permanent numeric ID, non-deletable, initial alias `default`), and `001`–`999` are isolated channels.
  - All sync records, devices, and attachment namespaces are physically anchored to the numeric ID; **any channel alias (including `000`) can be renamed at any time with instant auto-mapping** and zero data migration.
  - Clients can access a channel equivalently by ID or alias (e.g., `/api/channel/001/...` or `/api/channel/alice/...`), with 16-character activation codes, device limits, daily ASR/TTS quotas, and model/voice whitelists.
- **Pluggable Voice Providers**: Supports Alibaba Cloud DashScope, Volcengine Doubao, and MiniMax. You can also run SYNC-only without configuring any voice API keys.

---

## Quick Start

### Option 1: Local Python (Zero External Dependencies)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # Optional: starts on 0.0.0.0:9090 with SQLite, ./data & ./logs by default
python main.py
```

Open the Web console in your browser:

```text
http://<YOUR_SERVER_IP>:9090/
```

Default admin login: `admin` / `123456` (please change the password after first login).

### Option 2: Docker Compose

```bash
docker compose up -d --build
```

### Option 3: One-Prompt Deployment via Your AI Assistant

If you have a cloud server (VPS / Alibaba Cloud / Tencent Cloud), point your AI coding assistant to this repository and tell it:

> "Read the README and `.env.example` in this repository, deploy and start `chat-enhance-server` on my server, expose port `9090` (or reverse-proxy it behind my domain), and use the default SQLite setup."

---

## Configuration Boundary: `.env` & `setting.json`

- **`.env` (Startup Infrastructure, see `.env.example`)**: `HOST` (default `"0.0.0.0"`), `PORT` (default `"9090"`), `DATA_DIR` (default `"./data"`, SQLite fixed at `./data/data.db`), `LOGS_DIR` (default `"./logs"`, auto-rotating `server.log`), `SETTINGS_FILE` (default `"./setting.json"`), `MYSQL_*`, `COS_*`, `APP_SECRET`, `DEFAULT_CHANNEL_TOKEN`, `LOG_LEVEL`.
  - When `.env` exists with `APP_SECRET="auto"`, first boot generates a 64-hex master secret and **persists it directly back into `.env`** so moving/syncing `.env` + `setting.json` across hosts never breaks secret decryption. A sibling `.app_secret` (`0600`) file is only created as a fallback when booting with zero `.env`.
- **`setting.json` (Sibling to `.env`, see `setting.example.json`, Live-Editable in Web UI)**: Site name & public base URL, admin password hash & TOTP MFA state, encrypted cloud voice provider keys, default ASR/TTS policy, hotwords, sync/channel quotas, and built-in MCP Server config. Auto-generated on first boot if absent.

---

## Documentation Index (For Humans & AI Agents)

| Document | Audience | Purpose |
|---|---|---|
| **[docs/api.en.md](./docs/api.en.md)** ([中文](./docs/api.md)) | Humans & AI | Full HTTP / WebSocket API contract and error codes |
| **[docs/AI_DEPLOY_GUIDE.md](./docs/AI_DEPLOY_GUIDE.md)** | **Deployment AI** | Ubuntu 26.04 LTS deployment, systemd, Docker, Nginx/Caddy HTTPS, verification & backups |
| **[docs/AI_CLIENT_INTEGRATION_GUIDE.md](./docs/AI_CLIENT_INTEGRATION_GUIDE.md)** | **Client-App Dev AI** | Step-by-step guide for integrating CES (activation, SYNC v1, streaming ASR, TTS) into your own iOS/Android/Desktop/Web app |
| **[docs/AI_DELEGATED_MANAGEMENT_GUIDE.md](./docs/AI_DELEGATED_MANAGEMENT_GUIDE.md)** | **Delegated-Management AI** | Managing a deployed CES instance & permission boundaries via Lazy Mode MCP Server (15 tools) or Admin HTTP API |
| **[docs/AI_SECURITY_NOTICE.md](./docs/AI_SECURITY_NOTICE.md)** | **All AI Agents (Required)** | HTTPS-first policy, plain-IP MITM risk disclosure, MCP client compatibility, secret safety & red lines |
| **[docs/RECOVERY_GUIDE.md](./docs/RECOVERY_GUIDE.md)** | **Owner & AI (Emergency)** | Emergency local recovery via `reset_key.py` if both admin password and MFA are lost (zero collateral data loss) |

---

## API Overview

For full endpoint specifications, JSON examples, WebSocket ASR frame formats, and error codes, see **[API Reference (`docs/api.en.md`)](./docs/api.en.md)**.

- **Health Check**: `GET /healthz`
- **Web Admin Console**: `GET /` (Control-plane API under `/api/admin/*`)
- **Channel Activation**: `POST /api/channel/activate`
- **Channel Endpoints (by ID `000`–`999` or alias `default` / custom alias)**:
  - `GET /api/channel/{id_or_alias}/manifest`
  - `GET /api/channel/{id_or_alias}/sync/handshake`
  - `GET / POST /api/channel/{id_or_alias}/sync/changes`
  - `GET / POST /api/channel/{id_or_alias}/sync/objects`
  - `GET / PATCH /api/channel/{id_or_alias}/asr/settings`
  - `WS /api/channel/{id_or_alias}/asr/stream`
  - `GET / PATCH /api/channel/{id_or_alias}/tts/settings`
  - `POST /api/channel/{id_or_alias}/tts/synthesize`
- **Studio Master Channel API (authenticated with channel `000` token)**:
  - `/api/v1/studio/sync/*`, `/api/v1/studio/asr/*`, `/api/v1/studio/tts/*` (with shorthand aliases `/api/sync/*`, `/api/asr/*`, `/api/tts/*`)

---

## Running Tests

```bash
pytest -q
```
