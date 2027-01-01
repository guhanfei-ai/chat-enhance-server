#!/usr/bin/env python3
"""紧急管理员救援脚本：同时忘记管理员密码且丢失 MFA 设备/恢复码时在服务器本地执行。

效果（仅修改 setting.json 中的 auth 节点）：
1. 将管理员（admin）密码强制重置为默认密码 123456；
2. 强制关闭 TOTP MFA 并清空旧密钥与旧恢复码；
3. 递增 session_version 使所有旧登录会话失效；
4. 改动前自动备份原 setting.json（setting.json.bak.<timestamp>）。

零误伤保障：
- 不触碰 .env 与 APP_SECRET；
- 不触碰 SQLite/MySQL 数据库（通道、设备、同步记录全部保留）；
- 不触碰 ./data/objects/ 与 COS 附件；
- 不触碰语音厂商 API Key、默认策略与懒人模式 MCP 配置。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app import config as cfg_mod
from app.crypto_utils import hash_password
from app.settings_store import DEFAULT_ADMIN_PASSWORD, settings_store


def reset_admin_auth(*, base_dir: Path | None = None, dry_run: bool = False) -> dict[str, object]:
    if base_dir is not None:
        cfg_mod.reload_boot_config(base_dir)
        settings_store.reset_cache()

    cfg = cfg_mod.boot_config
    settings_path = cfg.settings_file
    data = settings_store.ensure_loaded()
    auth = data["auth"]

    summary: dict[str, object] = {
        "settings_file": str(settings_path),
        "username": str(auth.get("username") or "admin"),
        "was_mfa_enabled": bool(auth.get("mfa_enabled", False)),
        "was_default_password": bool(auth.get("is_default_password", False)),
        "backup_file": "",
        "dry_run": dry_run,
    }
    if dry_run:
        return summary

    if settings_path.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_path = settings_path.with_name(f"{settings_path.name}.bak.{stamp}")
        shutil.copy2(settings_path, backup_path)
        try:
            os.chmod(backup_path, 0o600)
        except OSError:
            pass
        summary["backup_file"] = str(backup_path)

    auth["password_hash"] = hash_password(DEFAULT_ADMIN_PASSWORD)
    auth["is_default_password"] = True
    auth["session_version"] = int(auth.get("session_version") or 1) + 1
    auth["mfa_enabled"] = False
    auth["mfa_secret_enc"] = ""
    auth["mfa_pending_secret_enc"] = ""
    auth["mfa_recovery_hashes"] = []

    settings_store.save(data)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="紧急重置 chat-enhance-server 管理员密码为 123456 并强制关闭 MFA（不伤及任何其它数据）。"
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="跳过交互式确认，直接执行重置（适用于自动化或容器 exec）。",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预览目标配置文件与当前状态，不写入任何修改。",
    )
    args = parser.parse_args(argv)

    cfg = cfg_mod.boot_config
    print(f"[reset_key] 目标配置文件: {cfg.settings_file}")

    if args.dry_run:
        info = reset_admin_auth(dry_run=True)
        print(
            f"[dry-run] 管理员={info['username']} | 当前 MFA={'开启' if info['was_mfa_enabled'] else '关闭'} | "
            f"当前默认密码={'是' if info['was_default_password'] else '否'}"
        )
        print("[dry-run] 未执行任何写操作。")
        return 0

    if not args.yes:
        print("即将执行：")
        print("  1. 关闭 TOTP MFA 并清除旧 MFA 密钥与恢复码")
        print("  2. 将 admin 管理员密码重置为 123456")
        print("  3. 作废所有已登录旧会话（其它业务配置、语音密钥、数据库与附件不受影响）")
        confirm = input("请输入 RESET 确认继续（直接回车取消）: ").strip()
        if confirm != "RESET":
            print("已取消操作，未做任何修改。")
            return 1

    result = reset_admin_auth(dry_run=False)
    print("[ok] 管理员认证已安全重置：")
    print(f"  - 配置文件: {result['settings_file']}")
    if result["backup_file"]:
        print(f"  - 自动备份: {result['backup_file']}")
    print(f"  - 登录账号: {result['username']}")
    print("  - 登录密码: 123456")
    print("  - MFA 状态: 已关闭")
    print("提示：服务支持自动热感知 setting.json 变更（无需重启）；如使用多进程或需保险，也可重启服务。")
    print("安全提醒：登录后请立即前往「MFA绑定」修改新密码并重新扫码开启 MFA。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
