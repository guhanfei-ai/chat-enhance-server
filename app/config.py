"""启动级环境变量配置（.env）。

铁律：仅承载必须随进程启动确定的基础设施参数（监听地址、存储/数据库底座、根密钥）。
所有业务配置与云厂商凭据统一由同级目录的 setting.json 管理并在 Web 后台热更新。
"""
from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


def _clean_env(raw: str | None, default: str = "") -> str:
    if raw is None:
        return default
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
        val = val[1:-1]
    return val


def _as_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None:
        return default
    return _clean_env(raw).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(raw: str | None, default: int) -> int:
    cleaned = _clean_env(raw).strip()
    if not cleaned:
        return default
    try:
        return int(cleaned)
    except ValueError:
        return default


@dataclass
class BootConfig:
    base_dir: Path
    env_file: Path
    settings_file: Path
    host: str
    port: int
    data_dir: Path
    logs_dir: Path
    mysql_enabled: bool
    mysql_host: str
    mysql_port: int
    mysql_user: str
    mysql_password: str
    mysql_database: str
    cos_enabled: bool
    cos_region: str
    cos_bucket: str
    cos_secret_id: str
    cos_secret_key: str
    cos_endpoint: str
    cos_prefix: str
    app_secret: str
    default_channel_token: str
    log_level: str

    @property
    def use_mysql(self) -> bool:
        return bool(
            self.mysql_enabled
            and self.mysql_host.strip()
            and self.mysql_user.strip()
            and self.mysql_database.strip()
        )

    @property
    def use_cos(self) -> bool:
        return bool(
            self.cos_enabled
            and self.cos_secret_id.strip()
            and self.cos_secret_key.strip()
            and (self.cos_bucket.strip() or self.cos_endpoint.strip())
        )

    @property
    def db_engine(self) -> str:
        return "mysql" if self.use_mysql else "sqlite"

    @property
    def storage_engine(self) -> str:
        return "cos" if self.use_cos else "local"

    @property
    def sqlite_path(self) -> Path:
        return self.data_dir / "data.db"

    @property
    def objects_dir(self) -> Path:
        return self.data_dir / "objects"


def _persist_app_secret_to_env(env_file: Path, secret_value: str) -> bool:
    """将自动生成的 APP_SECRET 原地固化到已存在的 .env 中，保留全部注释与其它配置。"""
    try:
        lines = env_file.read_text(encoding="utf-8").splitlines()
        key_re = re.compile(r"^\s*APP_SECRET\s*=")
        replaced = False
        new_lines: list[str] = []
        for line in lines:
            if not replaced and key_re.match(line):
                new_lines.append(f'APP_SECRET="{secret_value}"')
                replaced = True
            else:
                new_lines.append(line)
        if not replaced:
            new_lines.append(f'APP_SECRET="{secret_value}"')
        tmp = env_file.with_suffix(".env.secret.tmp")
        tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, env_file)
        return True
    except OSError:
        return False


def _resolve_app_secret(raw_env: str, env_file: Path, secret_dir: Path) -> str:
    cleaned = raw_env.strip()
    if cleaned and cleaned.lower() != "auto":
        return cleaned

    secret_file = secret_dir / ".app_secret"
    existing = ""
    if secret_file.is_file():
        existing = secret_file.read_text(encoding="utf-8").strip()

    resolved = existing or secrets.token_hex(32)

    # 若 .env 存在，直接将生成的密钥原地固化到 .env（消除多机/迁移时的 .app_secret 割裂）
    if env_file.is_file() and _persist_app_secret_to_env(env_file, resolved):
        os.environ["APP_SECRET"] = resolved
        if existing and secret_file.is_file():
            try:
                secret_file.unlink()
            except OSError:
                pass
        return resolved

    # 纯零配置裸跑（无 .env 文件）时，写同级 .app_secret 兜底持久化
    secret_dir.mkdir(parents=True, exist_ok=True)
    if not existing:
        secret_file.write_text(resolved, encoding="utf-8")
        try:
            os.chmod(secret_file, 0o600)
        except OSError:
            pass
    return resolved


def load_boot_config(base_dir: Path | None = None) -> BootConfig:
    root = (base_dir or BASE_DIR).resolve()
    env_file = root / ".env"
    if env_file.is_file():
        load_dotenv(env_file, override=False)

    raw_data_dir = _clean_env(os.environ.get("DATA_DIR"), "./data").strip() or "./data"
    data_dir = Path(raw_data_dir)
    if not data_dir.is_absolute():
        data_dir = (root / data_dir).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "objects").mkdir(parents=True, exist_ok=True)

    raw_logs_dir = _clean_env(os.environ.get("LOGS_DIR"), "./logs").strip() or "./logs"
    logs_dir = Path(raw_logs_dir)
    if not logs_dir.is_absolute():
        logs_dir = (root / logs_dir).resolve()
    logs_dir.mkdir(parents=True, exist_ok=True)

    raw_settings_file = _clean_env(os.environ.get("SETTINGS_FILE"), "").strip()
    if raw_settings_file:
        settings_file = Path(raw_settings_file)
        if not settings_file.is_absolute():
            settings_file = (root / settings_file).resolve()
    else:
        settings_file = root / "setting.json"

    app_secret = _resolve_app_secret(
        _clean_env(os.environ.get("APP_SECRET"), ""),
        env_file,
        settings_file.parent,
    )

    raw_default_tok = _clean_env(os.environ.get("DEFAULT_CHANNEL_TOKEN"), "auto").strip()
    default_channel_token = "" if raw_default_tok.lower() == "auto" else raw_default_tok

    return BootConfig(
        base_dir=root,
        env_file=env_file,
        settings_file=settings_file,
        host=(_clean_env(os.environ.get("HOST"), "0.0.0.0").strip() or "0.0.0.0"),
        port=_as_int(os.environ.get("PORT"), 9090),
        data_dir=data_dir,
        logs_dir=logs_dir,
        mysql_enabled=_as_bool(os.environ.get("MYSQL_ENABLED"), False),
        mysql_host=_clean_env(os.environ.get("MYSQL_HOST"), "").strip(),
        mysql_port=_as_int(os.environ.get("MYSQL_PORT"), 3306),
        mysql_user=_clean_env(os.environ.get("MYSQL_USER"), "").strip(),
        mysql_password=_clean_env(os.environ.get("MYSQL_PASSWORD"), ""),
        mysql_database=_clean_env(os.environ.get("MYSQL_DATABASE"), "").strip(),
        cos_enabled=_as_bool(os.environ.get("COS_ENABLED"), False),
        cos_region=_clean_env(os.environ.get("COS_REGION"), "ap-shanghai").strip() or "ap-shanghai",
        cos_bucket=_clean_env(os.environ.get("COS_BUCKET"), "").strip(),
        cos_secret_id=_clean_env(os.environ.get("COS_SECRET_ID"), "").strip(),
        cos_secret_key=_clean_env(os.environ.get("COS_SECRET_KEY"), "").strip(),
        cos_endpoint=_clean_env(os.environ.get("COS_ENDPOINT"), "").strip().rstrip("/"),
        cos_prefix=_clean_env(os.environ.get("COS_PREFIX"), "/objects").strip(),
        app_secret=app_secret,
        default_channel_token=default_channel_token,
        log_level=(_clean_env(os.environ.get("LOG_LEVEL"), "INFO").strip() or "INFO").upper(),
    )


boot_config: BootConfig = load_boot_config()


def reload_boot_config(base_dir: Path | None = None) -> BootConfig:
    global boot_config
    boot_config = load_boot_config(base_dir)
    return boot_config
