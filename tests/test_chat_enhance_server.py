"""chat-enhance-server 端到端自动化测试。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config as cfg_mod
from app.crypto_utils import compute_totp
from app.db import adapt_sql_for_engine
from app.main import create_app
from app.settings_store import settings_store


@pytest.fixture()
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.delenv("MYSQL_ENABLED", raising=False)
    monkeypatch.delenv("MYSQL_HOST", raising=False)
    monkeypatch.delenv("MYSQL_USER", raising=False)
    monkeypatch.delenv("MYSQL_DATABASE", raising=False)
    monkeypatch.delenv("COS_ENABLED", raising=False)
    monkeypatch.delenv("COS_BUCKET", raising=False)
    monkeypatch.delenv("COS_SECRET_ID", raising=False)
    monkeypatch.delenv("COS_SECRET_KEY", raising=False)
    monkeypatch.setenv("APP_SECRET", "auto")
    monkeypatch.setenv("DEFAULT_CHANNEL_TOKEN", "auto")
    monkeypatch.delenv("SETTINGS_FILE", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOGS_DIR", str(tmp_path / "logs"))

    cfg_mod.reload_boot_config(tmp_path)
    settings_store.reset_cache()

    app = create_app()
    with TestClient(app) as client:
        yield client, tmp_path


def test_default_boot_config_listens_on_0000_9090_and_sqlite(isolated_client):
    client, tmp_path = isolated_client
    import main as root_main

    assert root_main.app is not None
    assert cfg_mod.boot_config.host == "0.0.0.0"
    assert cfg_mod.boot_config.port == 9090
    assert cfg_mod.boot_config.db_engine == "sqlite"
    assert (tmp_path / "setting.json").is_file()
    assert (tmp_path / ".app_secret").is_file()
    assert (tmp_path / "data" / "data.db").is_file()
    assert (tmp_path / "logs" / "server.log").is_file()

    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["db_engine"] == "sqlite"
    assert body["listen"] == "0.0.0.0:9090"

    # Web 后台首页可用（普通网页非 PWA）
    idx = client.get("/")
    assert idx.status_code == 200
    assert "Chat Enhance Server" in idx.text


def test_mysql_toggle_and_sql_adaptation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MYSQL_ENABLED", "true")
    monkeypatch.setenv("MYSQL_HOST", "db.example.com")
    monkeypatch.setenv("MYSQL_USER", "chat_user")
    monkeypatch.setenv("MYSQL_DATABASE", "chat_enhance_server")
    cfg = cfg_mod.load_boot_config(tmp_path)
    assert cfg.use_mysql is True
    assert cfg.db_engine == "mysql"

    # 未填全地址时安全回退 SQLite
    monkeypatch.setenv("MYSQL_HOST", "")
    cfg2 = cfg_mod.load_boot_config(tmp_path)
    assert cfg2.use_mysql is False
    assert cfg2.db_engine == "sqlite"

    assert adapt_sql_for_engine("SELECT * FROM t WHERE id = %s FOR UPDATE", "sqlite") == "SELECT * FROM t WHERE id = ?"
    assert adapt_sql_for_engine("SELECT * FROM t WHERE id = %s FOR UPDATE", "mysql") == "SELECT * FROM t WHERE id = %s FOR UPDATE"


def test_admin_login_password_change_mfa_and_setting_json(isolated_client):
    client, tmp_path = isolated_client

    # 默认 admin / 123456 登录
    r = client.post("/api/admin/auth/login", json={"username": "admin", "password": "wrong"})
    assert r.status_code == 401

    r = client.post("/api/admin/auth/login", json={"username": "admin", "password": "123456"})
    assert r.status_code == 200
    assert r.json()["mfa_required"] is False
    assert r.json()["is_default_password"] is True

    # 热保存 setting.json（加密云厂商密钥）
    secret_key = "sk-demo-secret-key-987654"
    patch_res = client.patch(
        "/api/admin/settings",
        json={
            "site": {"server_name": "My Demo Server", "public_base_url": "https://sync.example.com"},
            "providers": {"aliyun": {"api_key": secret_key}},
            "voice": {"default_tts_rate": 1.15},
        },
    )
    assert patch_res.status_code == 200
    pview = patch_res.json()["settings"]
    assert pview["site"]["server_name"] == "My Demo Server"
    assert pview["providers"]["aliyun"]["configured"] is True
    assert pview["providers"]["aliyun"]["api_key_masked"].endswith("7654")

    # 确认同级 setting.json 不含明文密钥
    raw_json_text = (tmp_path / "setting.json").read_text(encoding="utf-8")
    assert secret_key not in raw_json_text
    assert "enc:v1:" in raw_json_text

    # 修改密码
    pwd_res = client.post(
        "/api/admin/auth/password",
        json={"current_password": "123456", "new_password": "new-strong-password"},
    )
    assert pwd_res.status_code == 200
    status = client.get("/api/admin/auth/status").json()
    assert status["is_default_password"] is False

    # 开启 TOTP MFA
    setup = client.post("/api/admin/auth/mfa/setup").json()
    totp_secret = setup["secret"]
    assert setup["otpauth_uri"].startswith("otpauth://totp/")
    assert setup["qr_svg_data_uri"].startswith("data:image/svg+xml")

    bad_enable = client.post("/api/admin/auth/mfa/enable", json={"code": "000000"})
    assert bad_enable.status_code == 400

    valid_code = compute_totp(totp_secret)
    enabled = client.post("/api/admin/auth/mfa/enable", json={"code": valid_code})
    assert enabled.status_code == 200
    recovery_codes = enabled.json()["recovery_codes"]
    assert len(recovery_codes) == 8

    # 登出后重新登录，需二次验证
    client.post("/api/admin/auth/logout")
    login2 = client.post("/api/admin/auth/login", json={"username": "admin", "password": "new-strong-password"})
    assert login2.status_code == 200
    assert login2.json()["mfa_required"] is True
    challenge = login2.json()["challenge_token"]

    # 使用一次性恢复码通过验证
    mfa_ok = client.post("/api/admin/auth/mfa/verify", json={"challenge_token": challenge, "code": recovery_codes[0]})
    assert mfa_ok.status_code == 200

    # 切换验证频率为 daily_first 前必须通过高敏二次确认（已绑 MFA 需密码 + 动态码/恢复码）
    pol_blocked = client.patch("/api/admin/auth/mfa/policy", json={"mfa_policy": "daily_first"})
    assert pol_blocked.status_code == 403
    assert pol_blocked.json()["detail"]["error"]["code"] == "STEP_UP_REQUIRED"
    assert pol_blocked.json()["detail"]["error"]["mfa_enabled"] is True
    assert client.post(
        "/api/admin/auth/step-up",
        json={"password": "new-strong-password", "code": compute_totp(totp_secret)},
    ).status_code == 200

    # 切换验证频率为 daily_first 后，当日退出重登自动免二次验证
    pol = client.patch("/api/admin/auth/mfa/policy", json={"mfa_policy": "daily_first"})
    assert pol.status_code == 200
    assert pol.json()["mfa_policy"] == "daily_first"
    client.post("/api/admin/auth/logout")
    login_daily = client.post("/api/admin/auth/login", json={"username": "admin", "password": "new-strong-password"})
    assert login_daily.status_code == 200
    assert login_daily.json()["mfa_required"] is False

    # 使用 APP_SECRET 强制重置并直接签发新二维码
    bad_reset = client.post("/api/admin/auth/mfa/reset", json={"app_secret": "wrong-secret"})
    assert bad_reset.status_code == 401
    reset_ok = client.post("/api/admin/auth/mfa/reset", json={"app_secret": cfg_mod.boot_config.app_secret})
    assert reset_ok.status_code == 200
    assert reset_ok.json()["qr_svg_data_uri"].startswith("data:image/svg+xml")
    # 重新开启再用 APP_SECRET 强制关闭
    new_code = compute_totp(reset_ok.json()["secret"])
    assert client.post("/api/admin/auth/mfa/enable", json={"code": new_code}).status_code == 200
    dis = client.post("/api/admin/auth/mfa/disable", json={"app_secret": cfg_mod.boot_config.app_secret})
    assert dis.status_code == 200
    assert dis.json()["mfa_enabled"] is False


def test_channels_aliases_sync_isolation_and_voice_whitelist(isolated_client):
    client, _ = isolated_client
    assert client.post("/api/admin/auth/login", json={"username": "admin", "password": "123456"}).status_code == 200

    # 000 默认主通道编号固定且不可删除，初始别名为 default，且支持随时动态修改并自动映射
    channels = client.get("/api/admin/channels").json()["items"]
    assert len(channels) == 1
    owner_ch = channels[0]
    assert owner_ch["channel_id"] == "000"
    assert owner_ch["alias"] == "default"
    owner_tok = owner_ch["token"]

    assert client.delete("/api/admin/channels/000").status_code == 403

    # 动态修改 000 的别名：数字编号 000 始终有效，新别名立即映射，旧别名立即失效
    renamed0 = client.patch("/api/admin/channels/000", json={"alias": "main-home"})
    assert renamed0.status_code == 200
    assert renamed0.json()["item"]["alias"] == "main-home"
    h_owner_tmp = {"Authorization": f"Bearer {owner_tok}"}
    assert client.get("/api/channel/main-home/sync/handshake", headers=h_owner_tmp).status_code == 200
    assert client.get("/api/channel/000/sync/handshake", headers=h_owner_tmp).status_code == 200
    assert client.get("/api/channel/default/sync/handshake", headers=h_owner_tmp).status_code == 404
    # 改回 default 同样即时生效
    assert client.patch("/api/admin/channels/000", json={"alias": "default"}).status_code == 200
    assert client.get("/api/channel/default/sync/handshake", headers=h_owner_tmp).status_code == 200

    # 创建 001 通道 + 别名 family（限制 1 台设备 & 锁死单一 ASR 模型与单一 TTS 音色）
    c1 = client.post(
        "/api/admin/channels",
        json={
            "alias": "family",
            "name": "Family Space",
            "max_devices": 1,
            "asr_allowed_models": ["fun-asr-realtime"],
            "asr_model": "fun-asr-realtime",
            "tts_allowed_voices": ["qwen31:longanqian_v3.1"],
            "tts_voice": "qwen31:longanqian_v3.1",
        },
    )
    assert c1.status_code == 201
    ch1 = c1.json()["item"]
    assert ch1["channel_id"] == "001"
    assert ch1["alias"] == "family"
    ch1_tok = ch1["token"]
    ch1_code = ch1["activation_code"]

    # 重复别名被拒
    dup = client.post("/api/admin/channels", json={"alias": "family", "name": "Dup"})
    assert dup.status_code == 400

    # 激活码换票 + 设备上限测试
    act1 = client.post("/api/channel/activate", json={"activation_code": ch1_code, "device_id": "dev-a"})
    assert act1.status_code == 200
    assert act1.json()["channel_id"] == "001"
    assert act1.json()["alias"] == "family"
    assert act1.json()["token"] == ch1_tok

    act2 = client.post("/api/channel/activate", json={"activation_code": ch1_code, "device_id": "dev-b"})
    assert act2.status_code == 403

    # 通过编号 001 与别名 family 等价访问 SYNC + 跨通道隔离
    h_ch1 = {"Authorization": f"Bearer {ch1_tok}"}
    h_owner = {"Authorization": f"Bearer {owner_tok}"}

    assert client.get("/api/channel/001/sync/handshake", headers=h_ch1).status_code == 200
    assert client.get("/api/channel/family/sync/handshake", headers=h_ch1).status_code == 200
    # 主人令牌访问 001 必须 401，001 令牌访问 default 必须 401
    assert client.get("/api/channel/family/sync/handshake", headers=h_owner).status_code == 401
    assert client.get("/api/channel/default/sync/handshake", headers=h_ch1).status_code == 401

    # 默认主通道同时支持 /api/channel/default/*、/api/sync/*、以及 Studio 路由 /api/v1/studio/sync/*
    assert client.get("/api/channel/default/sync/handshake", headers=h_owner).status_code == 200
    assert client.get("/api/sync/handshake", headers=h_owner).status_code == 200
    assert client.get("/api/v1/studio/sync/handshake", headers=h_owner).status_code == 200

    # Push + Pull + LWW + Vault 乐观锁
    push_res = client.post(
        "/api/channel/family/sync/changes",
        headers=h_ch1,
        json={
            "client_device_id": "dev-a",
            "groups": [{"id": "g1", "name": "Default", "is_default": True, "created_at": 1000, "updated_at": 2000}],
            "conversations": [{"id": "c1", "group_id": "g1", "title": "Hello", "created_at": 1000, "updated_at": 2000}],
            "messages": [{"id": "m1", "conversation_id": "c1", "role": "user", "content": "Hi sync!", "created_at": 1000, "updated_at": 2000}],
            "vault": [{
                "vault_key": "providers_v1",
                "expected_revision": 0,
                "salt_b64": "c2FsdA==",
                "nonce_b64": "bm9uY2U=",
                "ciphertext_b64": "Y2lwaGVy",
                "updated_at": 2000,
            }],
        },
    )
    assert push_res.status_code == 200
    pdata = push_res.json()
    assert pdata["groups"][0]["status"] == "accepted"
    assert pdata["vault"][0]["status"] == "accepted"
    assert pdata["vault"][0]["revision"] == 1

    # 陈旧时间戳推送返回 skipped_stale；错误 revision 返回 conflict
    stale_res = client.post(
        "/api/channel/001/sync/changes",
        headers=h_ch1,
        json={
            "client_device_id": "dev-a",
            "groups": [{"id": "g1", "name": "Old", "created_at": 1000, "updated_at": 1500}],
            "vault": [{
                "vault_key": "providers_v1",
                "expected_revision": 0,
                "salt_b64": "c2FsdDI=",
                "nonce_b64": "bm9uY2Uy",
                "ciphertext_b64": "Y2lwaGVyMg==",
                "updated_at": 2500,
            }],
        },
    ).json()
    assert stale_res["groups"][0]["status"] == "skipped_stale"
    assert stale_res["vault"][0]["status"] == "conflict"

    # 拉取验证（且 000 主通道中应为空，证明彻底隔离）
    pull_ch1 = client.get("/api/channel/family/sync/changes?after_seq=0", headers=h_ch1).json()
    assert len(pull_ch1["messages"]) == 1
    assert pull_ch1["messages"][0]["content"] == "Hi sync!"

    # 动态修改 001 的别名：底层数据绑在数字 001 上，改名后新别名直接读到同一份数据且旧别名失效
    assert client.patch("/api/admin/channels/001", json={"alias": "vip-room"}).status_code == 200
    assert client.get("/api/channel/family/sync/changes?after_seq=0", headers=h_ch1).status_code == 404
    pull_renamed = client.get("/api/channel/vip-room/sync/changes?after_seq=0", headers=h_ch1).json()
    assert len(pull_renamed["messages"]) == 1
    assert pull_renamed["messages"][0]["content"] == "Hi sync!"
    # 改回 family 供后续测试使用
    assert client.patch("/api/admin/channels/001", json={"alias": "family"}).status_code == 200

    pull_owner = client.get("/api/sync/changes?after_seq=0", headers=h_owner).json()
    assert len(pull_owner["messages"]) == 0

    # 附件上传与跨通道下载隔离
    up = client.post(
        "/api/channel/family/sync/objects",
        headers=h_ch1,
        files={"file": ("hello.txt", b"hello-world", "text/plain")},
        data={"device_id": "dev-a"},
    )
    assert up.status_code == 201
    obj_key = up.json()["object_key"]
    assert client.get(f"/api/channel/001/sync/objects?key={obj_key}", headers=h_ch1).content == b"hello-world"
    assert client.get(f"/api/channel/default/sync/objects?key={obj_key}", headers=h_owner).status_code == 403

    # ASR / TTS 白名单越权拦截
    assert client.patch("/api/channel/family/asr/settings", headers=h_ch1, json={"model": "minimax:asr-1.0"}).status_code == 403
    assert client.patch("/api/channel/family/tts/settings", headers=h_ch1, json={"voice": "qwen3:Cherry"}).status_code == 403
    assert client.get("/api/v1/studio/asr/settings", headers=h_owner).status_code == 200
    assert client.get("/api/v1/studio/tts/settings", headers=h_owner).status_code == 200


def test_migration_status_backup_and_env_upsert(isolated_client, monkeypatch):
    import asyncio
    from app.services import migration_service as mig_svc

    client, tmp_path = isolated_client
    assert client.post("/api/admin/auth/login", json={"username": "admin", "password": "123456"}).status_code == 200

    # 状态接口返回当前引擎与本地 SQLite 统计
    st = client.get("/api/admin/migration/status")
    assert st.status_code == 200
    sdata = st.json()
    assert sdata["active_engine"] == "sqlite"
    assert sdata["sqlite"]["exists"] is True
    assert sdata["sqlite"]["counts"]["channels"] >= 1

    # 模拟从 MySQL 回迁到本地 SQLite（用当前 SQLite 全量导出模拟源 MySQL 数据）
    dump = asyncio.run(mig_svc._read_sqlite_all_rows(tmp_path / "data" / "data.db"))

    class _DummyConn:
        def close(self):
            pass

    async def _fake_connect(_cfg):
        return _DummyConn()

    async def _fake_read_mysql(_conn):
        return dump

    monkeypatch.setattr(mig_svc, "_connect_mysql", _fake_connect)
    monkeypatch.setattr(mig_svc, "_read_mysql_all_rows", _fake_read_mysql)

    mig_body = {
        "host": "127.0.0.1",
        "port": 3306,
        "user": "root",
        "password": "secret",
        "database": "chat_enhance_server",
        "backup_existing_sqlite": True,
        "auto_update_env": True,
    }
    # 未通过高敏二次确认前必须拦截返回 403 STEP_UP_REQUIRED
    blocked = client.post("/api/admin/migration/to-sqlite", json=mig_body)
    assert blocked.status_code == 403
    assert blocked.json()["detail"]["error"]["code"] == "STEP_UP_REQUIRED"
    assert blocked.json()["detail"]["error"]["mfa_enabled"] is False

    # 未开 MFA 时，仅验证管理员密码即可提权放行
    assert client.post("/api/admin/auth/step-up", json={"password": "123456"}).status_code == 200

    res = client.post("/api/admin/migration/to-sqlite", json=mig_body)
    assert res.status_code == 200
    rdata = res.json()
    assert rdata["ok"] is True
    assert rdata["direction"] == "mysql_to_sqlite"
    assert rdata["table_counts"]["channels"] >= 1
    assert rdata["backup_path"] and (tmp_path / "data" / "backups").is_dir()
    assert rdata["env_updated"] is True
    assert 'MYSQL_ENABLED="false"' in (tmp_path / ".env").read_text(encoding="utf-8")


def test_lazy_mode_builtin_mcp_server(isolated_client):
    client, _ = isolated_client
    assert client.post("/api/admin/auth/login", json={"username": "admin", "password": "123456"}).status_code == 200

    # 默认关闭：调用 /mcp 必须被 403 拒绝
    closed = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert closed.status_code == 403

    # 未提权前开启懒人模式必须被 403 STEP_UP_REQUIRED 拦截
    pre_on = client.patch("/api/admin/mcp", json={"enabled": True})
    assert pre_on.status_code == 403
    assert pre_on.json()["detail"]["error"]["code"] == "STEP_UP_REQUIRED"

    # 验证管理员密码提权后开启成功
    assert client.post("/api/admin/auth/step-up", json={"password": "123456"}).status_code == 200

    # 后台开启懒人模式：自动签发 Token 并生成 AI 接入指引
    on_res = client.patch("/api/admin/mcp", json={"enabled": True})
    assert on_res.status_code == 200
    on_data = on_res.json()
    assert on_data["mcp"]["enabled"] is True
    tok = on_data["mcp"]["token"]
    assert tok.startswith("ces_mcp_")
    assert tok in on_data["snippets"]["with_token"]["ai_prompt"]
    assert "<YOUR_CES_MCP_TOKEN>" in on_data["snippets"]["without_token"]["ai_prompt"]

    headers = {"Authorization": f"Bearer {tok}"}

    # 1. initialize
    init_res = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_res.status_code == 200
    assert init_res.json()["result"]["serverInfo"]["name"] == "chat-enhance-server"

    # 2. tools/list 默认不含高危删除通道工具
    list_res = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_res.status_code == 200
    tool_names = [t["name"] for t in list_res.json()["result"]["tools"]]
    assert "ces_observe_overview" in tool_names
    assert "ces_create_channel" in tool_names
    assert "ces_delete_channel" not in tool_names

    # 3. tools/call 执行观测与创建通道
    call_obs = client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "ces_observe_overview", "arguments": {}}},
    )
    assert call_obs.status_code == 200
    assert call_obs.json()["result"]["isError"] is False
    assert "channels_total" in call_obs.json()["result"]["content"][0]["text"]

    # 4. 关闭指定工具后，tools/list 立即隐藏且 tools/call 拒绝
    client.patch("/api/admin/mcp", json={"enabled_tools": ["ces_observe_overview"]})
    list_res2 = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
    assert [t["name"] for t in list_res2.json()["result"]["tools"]] == ["ces_observe_overview"]
    blocked_call = client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "ces_list_channels", "arguments": {}}},
    )
    assert blocked_call.status_code == 200
    assert "error" in blocked_call.json()

    # 5. 重置 Key 自动归档旧 Key 到历史列表，且支持清空历史
    rot_res = client.post("/api/admin/mcp/token/rotate", json={"token_ttl_days": 30})
    assert rot_res.status_code == 200
    rot_data = rot_res.json()["mcp"]
    assert len(rot_data["token_history"]) == 1
    assert rot_data["token_history"][0]["preview"] == on_data["mcp"]["token_preview"]
    rot_tok = rot_data["token"]
    assert client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 6, "method": "ping"}).status_code == 401
    assert client.post("/mcp", headers={"Authorization": f"Bearer {rot_tok}"}, json={"jsonrpc": "2.0", "id": 7, "method": "ping"}).status_code == 200
    clr_res = client.delete("/api/admin/mcp/token/history")
    assert clr_res.status_code == 200
    assert clr_res.json()["mcp"]["token_history"] == []

    # 6. 设置已过期时间后被 401 TOKEN_EXPIRED 拦截
    exp_res = client.patch("/api/admin/mcp", json={"token_expires_at": "2020-01-01T00:00:00Z"})
    assert exp_res.status_code == 200
    assert exp_res.json()["mcp"]["token_expired"] is True
    expired_call = client.post("/mcp", headers={"Authorization": f"Bearer {rot_tok}"}, json={"jsonrpc": "2.0", "id": 8, "method": "ping"})
    assert expired_call.status_code == 401
    assert expired_call.json()["detail"]["error"]["code"] == "TOKEN_EXPIRED"

    # 7. 开启 MFA 后，旧的仅密码提权立刻失效，高敏操作必须同时验证 管理员密码 + MFA 动态码
    mfa_setup = client.post("/api/admin/auth/mfa/setup").json()
    mfa_secret = mfa_setup["secret"]
    assert client.post("/api/admin/auth/mfa/enable", json={"code": compute_totp(mfa_secret)}).status_code == 200
    need_mfa = client.patch("/api/admin/mcp", json={"enabled": False})
    assert need_mfa.status_code == 403
    assert need_mfa.json()["detail"]["error"]["code"] == "STEP_UP_REQUIRED"
    assert need_mfa.json()["detail"]["error"]["mfa_enabled"] is True
    # 仅传密码不传 MFA 码必须拒绝
    assert client.post("/api/admin/auth/step-up", json={"password": "123456"}).status_code == 400
    # 密码 + 合法 TOTP 码通过后放行
    assert client.post("/api/admin/auth/step-up", json={"password": "123456", "code": compute_totp(mfa_secret)}).status_code == 200
    assert client.patch("/api/admin/mcp", json={"enabled": False}).status_code == 200


def test_cos_storage_and_bidirectional_migration(isolated_client, monkeypatch):
    from app import storage as storage_mod

    client, tmp_path = isolated_client
    assert client.post("/api/admin/auth/login", json={"username": "admin", "password": "123456"}).status_code == 200
    assert client.post("/api/admin/auth/step-up", json={"password": "123456"}).status_code == 200

    # 验证默认关闭 COS，落盘在 ./data/objects
    assert cfg_mod.boot_config.cos_enabled is False
    assert cfg_mod.boot_config.storage_engine == "local"

    # 先放一个本地附件
    sample_file = tmp_path / "data" / "objects" / "channel_000_sync" / "202701" / "demo.txt"
    sample_file.parent.mkdir(parents=True, exist_ok=True)
    sample_file.write_bytes(b"hello-cos-migration")

    # 内存模拟 COS 桶
    fake_bucket: dict[str, bytes] = {}

    async def _fake_head(_client, key, _cfg):
        if key in fake_bucket:
            return True, len(fake_bucket[key])
        return False, None

    async def _fake_put(_client, key, data, _cfg, **_kw):
        fake_bucket[key] = data

    async def _fake_get(_client, key, _cfg):
        if key in fake_bucket:
            return fake_bucket[key], "text/plain"
        return None

    async def _fake_list(_client, _cfg, **_kw):
        return [{"object_key": k, "size_bytes": len(v)} for k, v in fake_bucket.items()]

    monkeypatch.setattr(storage_mod, "cos_head_object", _fake_head)
    monkeypatch.setattr(storage_mod, "cos_put_object", _fake_put)
    monkeypatch.setattr(storage_mod, "cos_get_object", _fake_get)
    monkeypatch.setattr(storage_mod, "cos_list_objects", _fake_list)

    cos_payload = {
        "bucket": "demo-1250000000",
        "region": "ap-shanghai",
        "secret_id": "AKID_DEMO",
        "secret_key": "SECRET_DEMO",
        "prefix": "/objects",
        "auto_update_env": True,
    }

    # 1. 本地 -> COS
    up_res = client.post("/api/admin/migration/to-cos", json=cos_payload)
    assert up_res.status_code == 200
    udata = up_res.json()
    assert udata["ok"] is True
    assert udata["uploaded"] == 1
    assert 'COS_ENABLED="true"' in (tmp_path / ".env").read_text(encoding="utf-8")

    # 再次迁移应 100% 幂等跳过
    up_res2 = client.post("/api/admin/migration/to-cos", json=cos_payload)
    assert up_res2.json()["skipped"] == 1
    assert up_res2.json()["uploaded"] == 0

    # 2. 删掉本地文件后从 COS 回迁到本地
    sample_file.unlink()
    assert not sample_file.exists()

    down_res = client.post("/api/admin/migration/from-cos", json=cos_payload)
    assert down_res.status_code == 200
    ddata = down_res.json()
    assert ddata["ok"] is True
    assert ddata["downloaded"] == 1
    assert sample_file.read_bytes() == b"hello-cos-migration"
    assert 'COS_ENABLED="false"' in (tmp_path / ".env").read_text(encoding="utf-8")


def test_app_secret_auto_persists_into_env_and_migrates_legacy_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("APP_SECRET", raising=False)
    monkeypatch.delenv("SETTINGS_FILE", raising=False)
    monkeypatch.delenv("DATA_DIR", raising=False)
    monkeypatch.delenv("LOGS_DIR", raising=False)

    # 1. 有 .env 且 APP_SECRET="auto" 时，首次启动自动生成并原地写回 .env，不留多余 .app_secret
    env_p = tmp_path / ".env"
    env_p.write_text('# keep comment\nHOST="0.0.0.0"\nAPP_SECRET="auto"\n', encoding="utf-8")
    cfg1 = cfg_mod.load_boot_config(tmp_path)
    assert len(cfg1.app_secret) == 64
    assert not (tmp_path / ".app_secret").exists()
    env_txt = env_p.read_text(encoding="utf-8")
    assert "# keep comment" in env_txt
    assert f'APP_SECRET="{cfg1.app_secret}"' in env_txt

    # 2. 已有旧 .app_secret + 新建 .env(APP_SECRET="auto") 时，原样无损归并进 .env 并清理 .app_secret
    d2 = tmp_path / "migrate_case"
    d2.mkdir()
    legacy_secret = "a" * 64
    (d2 / ".app_secret").write_text(legacy_secret, encoding="utf-8")
    (d2 / ".env").write_text('APP_SECRET="auto"\n', encoding="utf-8")
    monkeypatch.delenv("APP_SECRET", raising=False)
    cfg2 = cfg_mod.load_boot_config(d2)
    assert cfg2.app_secret == legacy_secret
    assert not (d2 / ".app_secret").exists()
    assert f'APP_SECRET="{legacy_secret}"' in (d2 / ".env").read_text(encoding="utf-8")


def test_reset_key_script_resets_auth_only_and_hot_reloads(isolated_client):
    import reset_key

    client, tmp_path = isolated_client
    assert client.post("/api/admin/auth/login", json={"username": "admin", "password": "123456"}).status_code == 200
    assert client.post("/api/admin/auth/step-up", json={"password": "123456"}).status_code == 200

    # 先写入语音厂商密钥、修改密码并开启 MFA、创建隔离通道
    assert client.patch(
        "/api/admin/settings",
        json={"providers": {"aliyun": {"api_key": "sk-keep-me-intact-12345"}}},
    ).status_code == 200
    assert client.post(
        "/api/admin/auth/password",
        json={"current_password": "123456", "new_password": "lost-password-999"},
    ).status_code == 200
    setup = client.post("/api/admin/auth/mfa/setup").json()
    assert client.post("/api/admin/auth/mfa/enable", json={"code": compute_totp(setup["secret"])}).status_code == 200
    assert client.post("/api/admin/channels", json={"alias": "keepme", "name": "Keep Channel"}).status_code == 201

    # 登出后执行 reset_key.reset_admin_auth（不重启服务，直接改磁盘 setting.json）
    client.post("/api/admin/auth/logout")
    res = reset_key.reset_admin_auth(dry_run=False)
    assert res["was_mfa_enabled"] is True
    assert res["backup_file"] and Path(res["backup_file"]).is_file()

    # 无需重启进程：settings_store 通过 mtime_ns 自动热重载，立刻可用 admin / 123456 免 MFA 登录
    login_ok = client.post("/api/admin/auth/login", json={"username": "admin", "password": "123456"})
    assert login_ok.status_code == 200
    assert login_ok.json()["mfa_required"] is False

    # 验证语音厂商密钥与隔离通道 100% 完好无损
    st = client.get("/api/admin/settings").json()["settings"]
    assert st["auth"]["mfa_enabled"] is False
    assert st["auth"]["is_default_password"] is True
    assert st["providers"]["aliyun"]["configured"] is True
    chs = client.get("/api/admin/channels").json()["items"]
    assert any(c["alias"] == "keepme" for c in chs)


def test_channel_lock_blocks_disable_and_delete_until_verified_unlock(isolated_client):
    client, _ = isolated_client
    assert client.post("/api/admin/auth/login", json={"username": "admin", "password": "123456"}).status_code == 200

    # 主通道 000 天然永久锁定，不可解锁
    chs0 = client.get("/api/admin/channels").json()["items"]
    ch000 = next(c for c in chs0 if c["channel_id"] == "000")
    assert ch000["is_locked"] is True
    assert client.post("/api/admin/channels/000/unlock", json={"password": "123456"}).status_code == 403

    # 创建外部通道 001 并锁定
    ch = client.post("/api/admin/channels", json={"alias": "vip", "name": "VIP 通道"}).json()["item"]
    assert ch["is_locked"] is False
    lock_res = client.post("/api/admin/channels/001/lock")
    assert lock_res.status_code == 200
    assert lock_res.json()["item"]["is_locked"] is True

    # 锁定期间禁止停用、禁止删除，但允许修改常规备注
    assert client.patch("/api/admin/channels/001", json={"is_active": False}).status_code == 403
    assert client.delete("/api/admin/channels/001").status_code == 403
    assert client.patch("/api/admin/channels/001", json={"note": "locked note ok"}).status_code == 200

    # 未给凭证解锁返回 403 STEP_UP_REQUIRED；错误密码返回 401
    un_no_auth = client.post("/api/admin/channels/001/unlock")
    assert un_no_auth.status_code == 403
    assert un_no_auth.json()["detail"]["error"]["code"] == "STEP_UP_REQUIRED"
    assert client.post("/api/admin/channels/001/unlock", json={"password": "wrong"}).status_code == 401

    # 未开 MFA 时：仅凭管理员密码即可解锁
    un_ok = client.post("/api/admin/channels/001/unlock", json={"password": "123456"})
    assert un_ok.status_code == 200
    assert un_ok.json()["item"]["is_locked"] is False

    # 开启 MFA 后重新锁定：仅密码必须拒绝，密码 + MFA 才放行
    setup = client.post("/api/admin/auth/mfa/setup").json()
    totp_secret = setup["secret"]
    assert client.post("/api/admin/auth/mfa/enable", json={"code": compute_totp(totp_secret)}).status_code == 200
    assert client.post("/api/admin/channels/001/lock").status_code == 200

    assert client.post("/api/admin/channels/001/unlock", json={"password": "123456"}).status_code == 400
    un_mfa = client.post(
        "/api/admin/channels/001/unlock",
        json={"password": "123456", "code": compute_totp(totp_secret)},
    )
    assert un_mfa.status_code == 200
    assert un_mfa.json()["item"]["is_locked"] is False

    # 解锁后可正常停用和删除
    assert client.patch("/api/admin/channels/001", json={"is_active": False}).status_code == 200
    assert client.delete("/api/admin/channels/001").status_code == 200
