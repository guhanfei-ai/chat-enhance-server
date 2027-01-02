# API Reference

[简体中文](./api.md) | English

> When the server is running, interactive Swagger UI is available at `GET /docs` and the machine-readable OpenAPI 3.1 schema is served at `GET /openapi.json`.

---

## 1. Conventions & Authentication

### 1.1 Base URL & Listen Port
- Default listen address: `http://0.0.0.0:9090`
- Example Base URL: `https://sync.example.com` (or `http://127.0.0.1:9090` locally)

### 1.2 Channel IDs & Aliases
- **Immutable Numeric IDs**: Master channel is permanently `000` (non-deletable) and isolated channels are `001`–`999`. All sync data, cursors, bound devices, and attachment namespaces are physically anchored to the numeric ID.
- **Mutable Aliases with Instant Auto-Mapping**: Channel `000` starts with initial alias `default`, and `001`–`999` accept any globally unique alias (2–32 lowercase alphanumeric chars or hyphens, starting with a letter, e.g., `family`, `alice`). **All channel aliases (including `000`) can be renamed at any time**; the new alias immediately maps to the same underlying numeric channel without moving any data, while the old alias is invalidated and freed (numeric ID routes always remain valid).
- Any endpoint containing `{id_or_alias}` accepts either the numeric ID or the alias equivalently (e.g., `/api/channel/001/sync/handshake` and `/api/channel/family/sync/handshake` resolve to the same channel).

### 1.3 Authentication
- **Channel Endpoints** (`/api/channel/{id_or_alias}/*`, `/api/sync/*`, `/api/asr/*`, `/api/tts/*`, `/api/v1/studio/*`):
  - Provide either header: `Authorization: Bearer <channel_token>` or `X-Access-Token: <channel_token>`
  - WebSocket endpoints also accept `?token=<channel_token>`
  - Strict physical isolation: a token for Channel A cannot access any sync records, objects, or voice endpoints of Channel B.
- **Admin Endpoints** (`/api/admin/*`):
  - Sign in via `POST /api/admin/auth/login` to receive an `HttpOnly` session cookie (`chat_enhance_admin_session`) or pass `Authorization: Bearer <admin_token>`.

### 1.4 Standard Error Payload
```json
{
  "detail": {
    "error": {
      "code": "CHANNEL_UNAUTHORIZED",
      "message": "Missing or invalid channel access token"
    }
  }
}
```

---

## 2. Endpoint Summary

### 2.1 Health & Activation

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/healthz` | None | Health check returning active DB engine (`sqlite` / `mysql`) and listen address |
| `POST` | `/api/channel/activate` | Activation Code | Exchange a 16-char activation code for channel endpoints and access token |

### 2.2 Channel Endpoints (ID `000`–`999` or Alias `default` / custom)

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/api/channel/{id_or_alias}/manifest` | Channel Token | Fetch channel capabilities, quotas, whitelists, and endpoint URLs |
| `GET` | `/api/channel/{id_or_alias}/sync/handshake` | Channel Token | SYNC protocol handshake (`latest_seq` and batch/object limits) |
| `GET` | `/api/channel/{id_or_alias}/sync/changes` | Channel Token | Incremental pull or cold sync (supports optional `entity_type` pagination) |
| `POST` | `/api/channel/{id_or_alias}/sync/changes` | Channel Token | Batch push with LWW conflict resolution and optimistic Vault locking |
| `POST` | `/api/channel/{id_or_alias}/sync/objects` | Channel Token | Upload an immutable binary attachment object |
| `GET` | `/api/channel/{id_or_alias}/sync/objects` | Channel Token | Download an attachment by `key` (enforces channel namespace isolation) |
| `GET` | `/api/channel/{id_or_alias}/asr/settings` | Channel Token | Read active ASR model and allowed whitelist |
| `PATCH` | `/api/channel/{id_or_alias}/asr/settings` | Channel Token | Switch active ASR model within allowed whitelist |
| `WS` | `/api/channel/{id_or_alias}/asr/stream` | Channel Token | Real-time streaming speech-to-text WebSocket (16kHz 16-bit PCM) |
| `GET` | `/api/channel/{id_or_alias}/tts/settings` | Channel Token | Read active TTS voice, speech rate, and allowed whitelist |
| `PATCH` | `/api/channel/{id_or_alias}/tts/settings` | Channel Token | Switch active TTS voice and speech rate within allowed whitelist |
| `POST` | `/api/channel/{id_or_alias}/tts/synthesize` | Channel Token | Synthesize text into binary audio (`audio/mpeg` or `audio/wav`) |

### 2.3 Studio Master Channel API (Bound to Channel `000` Token)

> The server exposes versioned Studio API endpoints (`/api/v1/studio/*`) as the primary interface for master channel `000`, alongside unversioned shorthand paths (`/api/*`). Both are equivalent.

| Capability | Studio Path | Shorthand Path | Description |
| --- | --- | --- | --- |
| SYNC Handshake | `GET /api/v1/studio/sync/handshake` | `GET /api/sync/handshake` | Channel `000` sync handshake |
| SYNC Pull | `GET /api/v1/studio/sync/changes` | `GET /api/sync/changes` | Channel `000` incremental/cold pull |
| SYNC Push | `POST /api/v1/studio/sync/changes` | `POST /api/sync/changes` | Channel `000` batch push |
| Object Upload | `POST /api/v1/studio/sync/objects` | `POST /api/sync/objects` | Channel `000` object upload |
| Object Download | `GET /api/v1/studio/sync/objects` | `GET /api/sync/objects` | Channel `000` object download |
| ASR Settings | `GET/PATCH /api/v1/studio/asr/settings` | `GET/PATCH /api/asr/settings` | Master default ASR model |
| ASR Stream | `WS /api/v1/studio/asr/stream` | `WS /api/asr/stream` | Master real-time ASR stream |
| TTS Settings | `GET/PATCH /api/v1/studio/tts/settings` | `GET/PATCH /api/tts/settings` | Master default voice, rate & mobile voices |
| TTS Synthesize | `POST /api/v1/studio/tts/synthesize` | `POST /api/tts/synthesize` | Master TTS synthesis |

### 2.4 Admin Control Plane (`/api/admin/*`)

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/api/admin/auth/status` | Optional | Return auth state, MFA state, DB engine, and listen config |
| `POST` | `/api/admin/auth/login` | None | Sign in (default `admin` / `123456`); returns `challenge_token` if MFA is enabled |
| `POST` | `/api/admin/auth/mfa/verify` | Challenge Token | Complete sign-in with 6-digit TOTP code or recovery code |
| `POST` | `/api/admin/auth/logout` | Optional | Sign out and clear session cookie |
| `POST` | `/api/admin/auth/step-up` | Admin | Step-up verification for sensitive actions (password if MFA off; password + TOTP/recovery code if MFA on); issues 5-min sudo cookie |
| `POST` | `/api/admin/auth/password` | Admin (Step-up if MFA on) | Change admin password (invalidates prior sessions) |
| `POST` | `/api/admin/auth/mfa/setup` | Admin | Generate pending TOTP Base32 secret and `otpauth://` URI |
| `POST` | `/api/admin/auth/mfa/enable` | Admin | Verify first 6-digit TOTP code to enable MFA; returns 8 recovery codes |
| `POST` | `/api/admin/auth/mfa/disable` | Admin | Disable MFA (via password + TOTP/recovery code, or break-glass `APP_SECRET` from `.env`) |
| `POST` | `/api/admin/auth/mfa/reset` | Admin | Reset current MFA and immediately issue a fresh TOTP secret & SVG QR code (also supports break-glass `APP_SECRET`) |
| `PATCH` | `/api/admin/auth/mfa/policy` | Admin (Step-up) | Set MFA verification policy (`every_login` or `daily_first`) |
| `GET` | `/api/admin/settings` | Admin | Read masked `setting.json` view and runtime metadata |
| `PATCH` | `/api/admin/settings` | Admin | Live-update `setting.json` (site, encrypted provider keys, voice defaults, quotas) |
| `GET` | `/api/admin/catalog` | Admin | List built-in ASR models and TTS voices |
| `GET` | `/api/admin/channels` | Admin | List all active channels with usage & device stats |
| `POST` | `/api/admin/channels` | Admin | Create an isolated channel (`001`–`999`) with optional unique alias |
| `PATCH` | `/api/admin/channels/{id_or_alias}` | Admin | Update channel metadata, alias, capabilities, whitelists, or quotas |
| `POST` | `/api/admin/channels/{id_or_alias}/rotate-token` | Admin | Rotate channel access token |
| `POST` | `/api/admin/channels/{id_or_alias}/rotate-activation-code` | Admin | Rotate 16-char activation code |
| `GET` | `/api/admin/channels/{id_or_alias}/devices` | Admin | List devices seen/bound on a channel |
| `DELETE` | `/api/admin/channels/{id_or_alias}/devices/{device_row_id}` | Admin | Unbind a device to free a device slot |
| `POST` | `/api/admin/channels/{id_or_alias}/lock` | Admin | Lock an external channel (blocks disabling and deletion) |
| `POST` | `/api/admin/channels/{id_or_alias}/unlock` | Admin (Step-up) | Unlock a locked channel (password if MFA off; password + TOTP/recovery code if MFA on) |
| `DELETE` | `/api/admin/channels/{id_or_alias}` | Admin | Soft-delete an external channel (`000 / default` and locked channels are protected) |
| `GET` | `/api/admin/migration/status` | Admin | Inspect active DB engine, table row counts, `data.db` size, and backup list |
| `POST` | `/api/admin/migration/test-mysql` | Admin | Test MySQL connectivity and inspect existing table row counts |
| `POST` | `/api/admin/migration/to-mysql` | Admin | Offline full migration from local SQLite (`data.db`) to MySQL with verification |
| `POST` | `/api/admin/migration/to-sqlite` | Admin | Offline full migration from MySQL back to local SQLite with automatic backup & integrity check |
| `POST` | `/api/admin/migration/test-cos` | Admin | Test Tencent Cloud COS connectivity and count objects under prefix |
| `POST` | `/api/admin/migration/to-cos` | Admin | Idempotently migrate local `./data/objects/` attachments 1:1 to Tencent Cloud COS |
| `POST` | `/api/admin/migration/from-cos` | Admin | Download and migrate all attachments from Tencent Cloud COS back to `./data/objects/` |
| `GET` | `/api/admin/mcp` | Admin | Read built-in MCP Server state, Key, Key history, tool toggles, and AI setup prompt |
| `PATCH` | `/api/admin/mcp` | Admin | Toggle MCP Server, update enabled tool list, or update Key expiry |
| `POST` | `/api/admin/mcp/token/rotate` | Admin | Rotate random MCP Key (old Key is immediately invalidated and archived to history) |
| `DELETE` | `/api/admin/mcp/token/history` | Admin | Clear archived historical MCP Key records |

### 2.5 Built-in MCP Server (Lazy Mode, `/mcp`)

> Standard Streamable HTTP (JSON-RPC 2.0 over HTTP POST). Authenticate with `Authorization: Bearer <mcp_key>` or `X-CES-MCP-Token: <mcp_key>`. Disabled by default; enable in Web Admin under Lazy Mode.

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/mcp` | MCP Key | Inspect MCP Server metadata and protocol version |
| `POST` | `/mcp` | MCP Key | JSON-RPC 2.0 endpoint (`initialize`, `ping`, `tools/list`, `tools/call`) |

---

## 3. Core Protocol Details

### 3.1 Activation: `POST /api/channel/activate`

Request:
```json
{
  "activation_code": "ABCD-EFGH-JKLM-NPQR",
  "device_id": "device-uuid-001",
  "device_model": "iPhone",
  "os_name": "iOS",
  "os_version": "18.0"
}
```

Response (`200 OK`):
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

### 3.2 BYO SYNC v1 Protocol

1. **Handshake**: `GET .../sync/handshake`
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

2. **Pull Changes**: `GET .../sync/changes?after_seq=0&limit=200&entity_type=groups`
   - `after_seq=0` triggers a full cold pull.
   - `entity_type` may be `groups` | `conversations` | `messages` | `vault` for staged cold sync; omit for mixed ascending `sync_seq` order.

3. **Push Changes**: `POST .../sync/changes`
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
   - Stale entity writes (`updated_at < server updated_at`) return per-item `status: "skipped_stale"` with `server_record` without failing the batch.
   - `vault` uses `expected_revision` optimistic locking: mismatches return `status: "conflict"` with the latest `latest` encrypted blob; the server never stores plaintext client secrets.

4. **Attachments**:
   - Upload: `POST .../sync/objects` (`multipart/form-data`, `file` + optional `device_id`) returning `object_key`, `size_bytes`, and `sha256`.
   - Download: `GET .../sync/objects?key=<object_key>` strictly scoped to `channel_{cid}_sync/` (cross-channel access returns `403`).

### 3.3 Real-Time Streaming ASR WebSocket

- **Endpoint**: `WS /api/channel/{id_or_alias}/asr/stream?sample_rate=16000&model=<optional>`
- **Auth**: `Authorization: Bearer <token>`, `X-Access-Token: <token>`, or `?token=<token>`
- **Client → Server**:
  - `Binary` frames: 16kHz, 16-bit little-endian, mono PCM chunks
  - `Text` frames (JSON):
    - Finish & await final transcript: `{"action": "finish"}`
    - Cancel immediately: `{"action": "cancel"}`
- **Server → Client (Text JSON)**:
  - Ready: `{"event": "ready", "model": "fun-asr-realtime"}`
  - Partial: `{"event": "partial", "text": "Hello", "sentence_end": false}`
  - Final: `{"event": "finished", "text": "Hello world."}`
  - Error: `{"event": "error", "message": "..."}`

### 3.4 Text-to-Speech: `POST .../tts/synthesize`

Request:
```json
{
  "text": "Hello, this is a speech synthesis test.",
  "voice": "qwen31:longanqian_v3.1",
  "rate": 1.0
}
```
- Response body: binary audio (`Content-Type: audio/mpeg` or `audio/wav`).
- Response headers: `X-TTS-Provider`, `X-TTS-Voice`, `X-TTS-Model`, `X-TTS-Server-Rate` (`1` = rate applied server-side, `0` = client should apply playback rate).

---

## 4. Common Error Codes

| HTTP / WS Status | Code | Meaning |
| --- | --- | --- |
| `401` / WS `4401` | `CHANNEL_UNAUTHORIZED` / `ADMIN_UNAUTHORIZED` | Missing or invalid access token / unauthenticated |
| `401` | `INVALID_ACTIVATION_CODE` | Invalid 16-character activation code |
| `401` | `TOKEN_EXPIRED` | Built-in MCP Server Key has expired |
| `403` | `MCP_DISABLED` | Built-in MCP Server (Lazy Mode) is currently disabled |
| `403` | `STEP_UP_REQUIRED` | Sensitive migration/MCP mutation requires step-up verification (password, plus MFA code if enabled) |
| `403` / WS `4403` | `CHANNEL_DISABLED` | Channel has been disabled by the administrator |
| `403` / WS `4403` | `CAPABILITY_DISABLED` | Requested capability (SYNC / ASR / TTS) is disabled on this channel |
| `403` / WS `4403` | `CHANNEL_MODEL_FORBIDDEN` / `CHANNEL_VOICE_FORBIDDEN` | Requested ASR model or TTS voice is outside channel whitelist |
| `403` | `DEVICE_LIMIT_REACHED` | Channel has reached its maximum bound device limit |
| `404` | `CHANNEL_NOT_FOUND` | Channel ID or alias not found |
| `429` / WS `4429` | `DAILY_QUOTA_EXCEEDED` / `RATE_LIMITED` | Daily ASR/TTS quota exhausted or activation rate-limited |
| `503` | `TTS_NOT_CONFIGURED` | Required cloud voice provider API key is not configured in Web Admin |
