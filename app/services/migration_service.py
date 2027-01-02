"""离线全量数据迁移服务：支持本地 SQLite 与 MySQL 双向安全迁移（非实时双写）。

设计原则：
1. 覆盖全部 9 张业务表，完整保留 id / seq 主键与自增序列水位，确保增量同步游标不乱序。
2. 迁移至 MySQL 时，若目标库已有数据默认拒绝覆盖，需显式开启 overwrite_target 才覆盖。
3. 回迁至本地 SQLite 时，先写入临时库并做逐表行数 + PRAGMA integrity_check 校验，
   自动将原 data.db 备份至 DATA_DIR/backups/，再原子替换，杜绝半截损坏。
4. 可选将新数据库配置回写至同级 .env（默认关闭，用户可手动复制 .env 片段后重启生效）。
"""
from __future__ import annotations

import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite
import httpx

from .. import config as cfg_mod
from .. import storage as storage_mod
from ..db import _MYSQL_DDL, _SQLITE_DDL, db

MIGRATION_TABLES: list[tuple[str, str]] = [
    ("channels", "id"),
    ("channel_devices", "id"),
    ("channel_daily_usage", "id"),
    ("sync_seq", "seq"),
    ("sync_groups", "id"),
    ("sync_conversations", "id"),
    ("sync_messages", "id"),
    ("sync_vault", "id"),
    ("sync_objects", "id"),
]


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _resolve_mysql_params(params: dict[str, Any]) -> dict[str, Any]:
    cfg = cfg_mod.boot_config
    use_env = bool(params.get("use_env_mysql", False))
    host = str(params.get("host") or "").strip() or (cfg.mysql_host if use_env else "")
    port_raw = params.get("port")
    port = int(port_raw) if port_raw not in (None, "") else (cfg.mysql_port if use_env else 3306)
    user = str(params.get("user") or "").strip() or (cfg.mysql_user if use_env else "")
    password = str(params.get("password") if params.get("password") is not None else "")
    if not password and (use_env or bool(params.get("fallback_env_password", False))):
        password = cfg.mysql_password
    database = str(params.get("database") or "").strip() or (cfg.mysql_database if use_env else "")

    if not host or not user or not database:
        raise ValueError("请完整填写 MySQL 主机地址、用户名和数据库名称")
    if port < 1 or port > 65535:
        raise ValueError("MySQL 端口必须在 1 ~ 65535 之间")

    return {
        "host": host,
        "port": port,
        "user": user,
        "password": password,
        "database": database,
    }


async def _connect_mysql(conn_cfg: dict[str, Any]) -> Any:
    import aiomysql

    try:
        return await aiomysql.connect(
            host=conn_cfg["host"],
            port=conn_cfg["port"],
            user=conn_cfg["user"],
            password=conn_cfg["password"],
            db=conn_cfg["database"],
            charset="utf8mb4",
            autocommit=False,
            connect_timeout=8,
        )
    except Exception as exc:
        raise ValueError(f"无法连接 MySQL（{conn_cfg['host']}:{conn_cfg['port']}/{conn_cfg['database']}）：{exc}")


async def _read_sqlite_counts(sqlite_path: Path) -> tuple[dict[str, int], int]:
    counts: dict[str, int] = {}
    if not sqlite_path.is_file():
        return counts, 0
    conn = await aiosqlite.connect(str(sqlite_path))
    try:
        existing_cur = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        existing_tables = {row[0] for row in await existing_cur.fetchall()}
        total = 0
        for table, _ in MIGRATION_TABLES:
            if table in existing_tables:
                c = await conn.execute(f"SELECT COUNT(*) FROM `{table}`")
                n = int((await c.fetchone())[0])
            else:
                n = 0
            counts[table] = n
            total += n
        return counts, total
    finally:
        await conn.close()


async def _read_sqlite_all_rows(sqlite_path: Path) -> dict[str, tuple[list[str], list[tuple[Any, ...]]]]:
    if not sqlite_path.is_file():
        raise ValueError(f"本地 SQLite 文件不存在：{sqlite_path}")
    conn = await aiosqlite.connect(str(sqlite_path))
    try:
        existing_cur = await conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        existing_tables = {row[0] for row in await existing_cur.fetchall()}
        dump: dict[str, tuple[list[str], list[tuple[Any, ...]]]] = {}
        for table, pk in MIGRATION_TABLES:
            if table not in existing_tables:
                dump[table] = ([], [])
                continue
            cur = await conn.execute(f"SELECT * FROM `{table}` ORDER BY `{pk}` ASC")
            cols = [d[0] for d in cur.description]
            rows = [tuple(r) for r in await cur.fetchall()]
            dump[table] = (cols, rows)
        return dump
    finally:
        await conn.close()


async def _read_mysql_counts(conn: Any) -> tuple[dict[str, int], int]:
    import aiomysql

    counts: dict[str, int] = {}
    total = 0
    async with conn.cursor(aiomysql.DictCursor) as cur:
        await cur.execute("SHOW TABLES")
        existing = {next(iter(r.values())) for r in await cur.fetchall()}
        for table, _ in MIGRATION_TABLES:
            if table in existing:
                await cur.execute(f"SELECT COUNT(*) AS cnt FROM `{table}`")
                n = int((await cur.fetchone())["cnt"])
            else:
                n = 0
            counts[table] = n
            total += n
    return counts, total


async def _read_mysql_all_rows(conn: Any) -> dict[str, tuple[list[str], list[tuple[Any, ...]]]]:
    async with conn.cursor() as cur:
        await cur.execute("SHOW TABLES")
        existing = {r[0] for r in await cur.fetchall()}
        dump: dict[str, tuple[list[str], list[tuple[Any, ...]]]] = {}
        for table, pk in MIGRATION_TABLES:
            if table not in existing:
                dump[table] = ([], [])
                continue
            await cur.execute(f"SELECT * FROM `{table}` ORDER BY `{pk}` ASC")
            cols = [d[0] for d in cur.description]
            rows = [tuple(r) for r in await cur.fetchall()]
            dump[table] = (cols, rows)
        return dump


def _build_env_snippet(mysql_enabled: bool, mysql_cfg: dict[str, Any] | None = None) -> str:
    if mysql_enabled and mysql_cfg:
        return "\n".join([
            'MYSQL_ENABLED="true"',
            f'MYSQL_HOST="{mysql_cfg["host"]}"',
            f'MYSQL_PORT="{mysql_cfg["port"]}"',
            f'MYSQL_USER="{mysql_cfg["user"]}"',
            f'MYSQL_PASSWORD="{mysql_cfg["password"]}"',
            f'MYSQL_DATABASE="{mysql_cfg["database"]}"',
        ])
    return 'MYSQL_ENABLED="false"'


def _upsert_env_file(updates: dict[str, str]) -> Path:
    cfg = cfg_mod.boot_config
    env_path = cfg.env_file
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()
    else:
        example_path = cfg.base_dir / ".env.example"
        if example_path.is_file():
            lines = example_path.read_text(encoding="utf-8").splitlines()
        else:
            lines = []

    seen: set[str] = set()
    new_lines: list[str] = []
    key_pattern = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")
    for line in lines:
        m = key_pattern.match(line)
        if m and m.group(1) in updates:
            key = m.group(1)
            safe_val = updates[key].replace("\\", "\\\\").replace('"', '\\"')
            new_lines.append(f'{key}="{safe_val}"')
            seen.add(key)
        else:
            new_lines.append(line)

    for key, val in updates.items():
        if key not in seen:
            safe_val = val.replace("\\", "\\\\").replace('"', '\\"')
            new_lines.append(f'{key}="{safe_val}"')

    tmp = env_path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.replace(tmp, env_path)
    return env_path


async def get_migration_status() -> dict[str, Any]:
    cfg = cfg_mod.boot_config
    sqlite_path = cfg.sqlite_path
    sqlite_exists = sqlite_path.is_file()
    sqlite_size = sqlite_path.stat().st_size if sqlite_exists else 0
    sqlite_counts, sqlite_total = await _read_sqlite_counts(sqlite_path)

    active_counts: dict[str, int] = {}
    active_total = 0
    for table, _ in MIGRATION_TABLES:
        row = await db.fetch_one(f"SELECT COUNT(*) AS cnt FROM `{table}`")
        n = int((row or {}).get("cnt") or 0)
        active_counts[table] = n
        active_total += n

    backup_dir = cfg.data_dir / "backups"
    backups: list[dict[str, Any]] = []
    if backup_dir.is_dir():
        for f in sorted(backup_dir.glob("data.db.bak.*"), reverse=True)[:10]:
            st = f.stat()
            backups.append({
                "name": f.name,
                "path": str(f),
                "size_bytes": st.st_size,
            })

    obj_root = cfg.objects_dir
    local_obj_count = 0
    local_obj_bytes = 0
    if obj_root.is_dir():
        for f in obj_root.rglob("*"):
            if f.is_file() and f.name != ".gitkeep":
                local_obj_count += 1
                try:
                    local_obj_bytes += f.stat().st_size
                except OSError:
                    pass

    return {
        "active_engine": db.engine,
        "storage_engine": cfg.storage_engine,
        "active_counts": active_counts,
        "active_total_rows": active_total,
        "sqlite": {
            "path": str(sqlite_path),
            "exists": sqlite_exists,
            "size_bytes": sqlite_size,
            "counts": sqlite_counts,
            "total_rows": sqlite_total,
        },
        "local_objects": {
            "path": str(obj_root),
            "file_count": local_obj_count,
            "total_bytes": local_obj_bytes,
        },
        "env_mysql": {
            "enabled": cfg.mysql_enabled,
            "host": cfg.mysql_host,
            "port": cfg.mysql_port,
            "user": cfg.mysql_user,
            "database": cfg.mysql_database,
            "has_password": bool(cfg.mysql_password),
        },
        "env_cos": {
            "enabled": cfg.cos_enabled,
            "region": cfg.cos_region,
            "bucket": cfg.cos_bucket,
            "endpoint": cfg.cos_endpoint,
            "prefix": cfg.cos_prefix,
            "has_secret_id": bool(cfg.cos_secret_id),
            "has_secret_key": bool(cfg.cos_secret_key),
        },
        "backups": backups,
    }


async def test_mysql_connection(params: dict[str, Any]) -> dict[str, Any]:
    conn_cfg = _resolve_mysql_params(params)
    conn = await _connect_mysql(conn_cfg)
    try:
        async with conn.cursor() as cur:
            await cur.execute("SELECT VERSION()")
            version_row = await cur.fetchone()
            mysql_version = str(version_row[0]) if version_row else ""
        counts, total_rows = await _read_mysql_counts(conn)
        return {
            "ok": True,
            "host": conn_cfg["host"],
            "port": conn_cfg["port"],
            "database": conn_cfg["database"],
            "mysql_version": mysql_version,
            "table_counts": counts,
            "total_rows": total_rows,
        }
    finally:
        conn.close()


async def migrate_sqlite_to_mysql(params: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    cfg = cfg_mod.boot_config
    sqlite_path = cfg.sqlite_path
    if not sqlite_path.is_file():
        raise ValueError(f"未找到本地 SQLite 数据库文件：{sqlite_path}")

    conn_cfg = _resolve_mysql_params(params)
    overwrite_target = bool(params.get("overwrite_target", False))
    auto_update_env = bool(params.get("auto_update_env", False))

    dump = await _read_sqlite_all_rows(sqlite_path)
    source_counts = {t: len(rows) for t, (_, rows) in dump.items()}

    conn = await _connect_mysql(conn_cfg)
    try:
        async with conn.cursor() as cur:
            for ddl in _MYSQL_DDL:
                await cur.execute(ddl)
            await cur.execute("SHOW COLUMNS FROM channels LIKE 'is_locked'")
            if not await cur.fetchone():
                await cur.execute(
                    "ALTER TABLE channels ADD COLUMN is_locked TINYINT(1) NOT NULL DEFAULT 0 AFTER is_active"
                )
        await conn.commit()

        existing_counts, existing_total = await _read_mysql_counts(conn)
        if existing_total > 0 and not overwrite_target:
            raise ValueError(
                f"目标 MySQL 库中已有 {existing_total} 条数据；为防误覆盖已中止迁移。"
                "如确认覆盖目标库，请勾选「覆盖目标 MySQL 已有数据」后重试。"
            )

        await conn.begin()
        try:
            async with conn.cursor() as cur:
                if overwrite_target and existing_total > 0:
                    for table, _ in reversed(MIGRATION_TABLES):
                        await cur.execute(f"DELETE FROM `{table}`")

                for table, pk in MIGRATION_TABLES:
                    cols, rows = dump[table]
                    if not cols or not rows:
                        continue
                    col_sql = ", ".join(f"`{c}`" for c in cols)
                    ph_sql = ", ".join(["%s"] * len(cols))
                    insert_sql = f"INSERT INTO `{table}` ({col_sql}) VALUES ({ph_sql})"
                    batch_size = 200
                    for i in range(0, len(rows), batch_size):
                        await cur.executemany(insert_sql, rows[i : i + batch_size])

                    await cur.execute(f"SELECT COALESCE(MAX(`{pk}`), 0) + 1 FROM `{table}`")
                    next_ai = int((await cur.fetchone())[0])
                    await cur.execute(f"ALTER TABLE `{table}` AUTO_INCREMENT = {next_ai}")

            await conn.commit()
        except Exception:
            await conn.rollback()
            raise

        target_counts, target_total = await _read_mysql_counts(conn)
        for table, _ in MIGRATION_TABLES:
            if target_counts.get(table, 0) != source_counts.get(table, 0):
                raise RuntimeError(
                    f"表 {table} 行数校验不一致（源 {source_counts.get(table, 0)} vs 目标 {target_counts.get(table, 0)}）"
                )
    finally:
        conn.close()

    env_updated = False
    if auto_update_env:
        _upsert_env_file({
            "MYSQL_ENABLED": "true",
            "MYSQL_HOST": conn_cfg["host"],
            "MYSQL_PORT": str(conn_cfg["port"]),
            "MYSQL_USER": conn_cfg["user"],
            "MYSQL_PASSWORD": conn_cfg["password"],
            "MYSQL_DATABASE": conn_cfg["database"],
        })
        env_updated = True

    return {
        "ok": True,
        "direction": "sqlite_to_mysql",
        "source_path": str(sqlite_path),
        "target": f"{conn_cfg['host']}:{conn_cfg['port']}/{conn_cfg['database']}",
        "table_counts": target_counts,
        "total_rows": target_total,
        "duration_ms": int((time.monotonic() - t0) * 1000),
        "env_updated": env_updated,
        "env_snippet": _build_env_snippet(True, conn_cfg),
    }


async def migrate_mysql_to_sqlite(params: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    cfg = cfg_mod.boot_config
    conn_cfg = _resolve_mysql_params(params)
    backup_existing = bool(params.get("backup_existing_sqlite", True))
    auto_update_env = bool(params.get("auto_update_env", False))

    conn = await _connect_mysql(conn_cfg)
    try:
        dump = await _read_mysql_all_rows(conn)
    finally:
        conn.close()

    source_counts = {t: len(rows) for t, (_, rows) in dump.items()}
    source_total = sum(source_counts.values())
    if source_total == 0:
        raise ValueError("源 MySQL 库中未读取到任何业务表数据（总行数为 0），已中止回迁以防覆盖本地库")

    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    stamp = _utc_stamp()
    tmp_sqlite = cfg.data_dir / f"data.db.migrate.{stamp}.tmp"
    if tmp_sqlite.exists():
        tmp_sqlite.unlink()

    try:
        sconn = await aiosqlite.connect(str(tmp_sqlite), isolation_level=None)
        try:
            await sconn.execute("PRAGMA journal_mode=DELETE;")
            await sconn.execute("PRAGMA synchronous=FULL;")
            for stmt in _SQLITE_DDL:
                await sconn.execute(stmt)

            await sconn.execute("BEGIN IMMEDIATE")
            try:
                for table, pk in MIGRATION_TABLES:
                    cols, rows = dump[table]
                    if not cols or not rows:
                        continue
                    col_sql = ", ".join(f"`{c}`" for c in cols)
                    ph_sql = ", ".join(["?"] * len(cols))
                    insert_sql = f"INSERT INTO `{table}` ({col_sql}) VALUES ({ph_sql})"
                    batch_size = 200
                    for i in range(0, len(rows), batch_size):
                        await sconn.executemany(insert_sql, rows[i : i + batch_size])

                    c = await sconn.execute(f"SELECT COALESCE(MAX(`{pk}`), 0) FROM `{table}`")
                    max_pk = int((await c.fetchone())[0])
                    if max_pk > 0:
                        await sconn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (table,))
                        await sconn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, max_pk))
                await sconn.execute("COMMIT")
            except Exception:
                await sconn.execute("ROLLBACK")
                raise

            check_cur = await sconn.execute("PRAGMA integrity_check;")
            integrity = (await check_cur.fetchone())[0]
            if str(integrity).lower() != "ok":
                raise RuntimeError(f"新 SQLite 完整性校验失败：{integrity}")
        finally:
            await sconn.close()

        target_counts, target_total = await _read_sqlite_counts(tmp_sqlite)
        for table, _ in MIGRATION_TABLES:
            if target_counts.get(table, 0) != source_counts.get(table, 0):
                raise RuntimeError(
                    f"表 {table} 行数校验不一致（MySQL {source_counts.get(table, 0)} vs SQLite {target_counts.get(table, 0)}）"
                )

        # 若当前进程正打开 SQLite，先安全关闭后再原子替换并重连
        was_sqlite = db.engine == "sqlite"
        if was_sqlite:
            await db.close()

        backup_path: str | None = None
        target_sqlite = cfg.sqlite_path
        if target_sqlite.is_file() and backup_existing:
            backup_dir = cfg.data_dir / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            bak = backup_dir / f"data.db.bak.{stamp}"
            shutil.copy2(target_sqlite, bak)
            backup_path = str(bak)

        # 清理旧的 WAL/SHM 残余，防止新库被旧 WAL 污染
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{target_sqlite}{suffix}")
            if sidecar.exists():
                sidecar.unlink()

        os.replace(tmp_sqlite, target_sqlite)

        if was_sqlite:
            await db.init()
    except Exception:
        if tmp_sqlite.exists():
            tmp_sqlite.unlink()
        raise

    env_updated = False
    if auto_update_env:
        _upsert_env_file({"MYSQL_ENABLED": "false"})
        env_updated = True

    return {
        "ok": True,
        "direction": "mysql_to_sqlite",
        "source": f"{conn_cfg['host']}:{conn_cfg['port']}/{conn_cfg['database']}",
        "target_path": str(cfg.sqlite_path),
        "backup_path": backup_path,
        "table_counts": target_counts,
        "total_rows": target_total,
        "duration_ms": int((time.monotonic() - t0) * 1000),
        "env_updated": env_updated,
        "env_snippet": _build_env_snippet(False),
    }


# ---------------- 腾讯云 COS 附件对象双向离线迁移 ----------------

def _resolve_cos_params(params: dict[str, Any]) -> dict[str, str]:
    cfg = cfg_mod.boot_config
    fallback_env = bool(params.get("fallback_env_credentials", True))
    region = str(params.get("region") or "").strip() or cfg.cos_region or "ap-shanghai"
    bucket = str(params.get("bucket") or "").strip() or (cfg.cos_bucket if fallback_env else "")
    endpoint = str(params.get("endpoint") or "").strip().rstrip("/")
    if not endpoint and fallback_env and not params.get("bucket"):
        endpoint = cfg.cos_endpoint
    prefix = str(params.get("prefix") if params.get("prefix") is not None else cfg.cos_prefix).strip()
    secret_id = str(params.get("secret_id") or "").strip() or (cfg.cos_secret_id if fallback_env else "")
    secret_key = str(params.get("secret_key") or "").strip() or (cfg.cos_secret_key if fallback_env else "")

    if not secret_id or not secret_key:
        raise ValueError("请填写腾讯云 COS SecretId 与 SecretKey（或先在 .env 中配置）")
    storage_mod.resolve_cos_base_url(bucket, region, endpoint)
    return {
        "region": region,
        "bucket": bucket,
        "endpoint": endpoint,
        "prefix": prefix,
        "secret_id": secret_id,
        "secret_key": secret_key,
    }


def _build_cos_env_snippet(enabled: bool, cos_cfg: dict[str, str] | None = None) -> str:
    if enabled and cos_cfg:
        return "\n".join([
            'COS_ENABLED="true"',
            f'COS_REGION="{cos_cfg["region"]}"',
            f'COS_BUCKET="{cos_cfg["bucket"]}"',
            f'COS_SECRET_ID="{cos_cfg["secret_id"]}"',
            f'COS_SECRET_KEY="{cos_cfg["secret_key"]}"',
            f'COS_ENDPOINT="{cos_cfg["endpoint"]}"',
            f'COS_PREFIX="{cos_cfg["prefix"]}"',
        ])
    return 'COS_ENABLED="false"'


async def test_cos_connection(params: dict[str, Any]) -> dict[str, Any]:
    cos_cfg = _resolve_cos_params(params)
    base_url = storage_mod.resolve_cos_base_url(cos_cfg["bucket"], cos_cfg["region"], cos_cfg["endpoint"])
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            items = await storage_mod.cos_list_objects(client, cos_cfg, max_items=5000)
    except Exception as exc:
        raise ValueError(f"无法连接腾讯云 COS（{base_url}）：{exc}") from exc

    return {
        "ok": True,
        "base_url": base_url,
        "region": cos_cfg["region"],
        "bucket": cos_cfg["bucket"],
        "prefix": cos_cfg["prefix"],
        "object_count": len(items),
        "total_bytes": sum(int(x.get("size_bytes") or 0) for x in items),
    }


async def migrate_local_to_cos(params: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    cfg = cfg_mod.boot_config
    cos_cfg = _resolve_cos_params(params)
    overwrite_existing = bool(params.get("overwrite_existing", False))
    auto_update_env = bool(params.get("auto_update_env", False))

    obj_root = cfg.objects_dir.resolve()
    local_files: list[tuple[str, Path]] = []
    if obj_root.is_dir():
        for p in sorted(obj_root.rglob("*")):
            if p.is_file() and p.name != ".gitkeep":
                rel = p.relative_to(obj_root).as_posix()
                try:
                    clean_key = storage_mod.validate_object_key(rel)
                except ValueError:
                    continue
                local_files.append((clean_key, p))

    uploaded = 0
    skipped = 0
    failed = 0
    total_bytes = 0
    errors: list[str] = []

    import hashlib
    import mimetypes

    async with httpx.AsyncClient(timeout=60.0) as client:
        for object_key, path in local_files:
            try:
                raw = path.read_bytes()
                size = len(raw)
                if not overwrite_existing:
                    exists, remote_size = await storage_mod.cos_head_object(client, object_key, cos_cfg)
                    if exists and (remote_size is None or remote_size == size):
                        skipped += 1
                        total_bytes += size
                        continue
                mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                digest = hashlib.sha256(raw).hexdigest()
                await storage_mod.cos_put_object(
                    client,
                    object_key,
                    raw,
                    cos_cfg,
                    mime_type=mime,
                    sha256_hex=digest,
                )
                uploaded += 1
                total_bytes += size
            except Exception as exc:
                failed += 1
                if len(errors) < 10:
                    errors.append(f"{object_key}: {exc}")

    env_updated = False
    if auto_update_env and failed == 0:
        _upsert_env_file({
            "COS_ENABLED": "true",
            "COS_REGION": cos_cfg["region"],
            "COS_BUCKET": cos_cfg["bucket"],
            "COS_SECRET_ID": cos_cfg["secret_id"],
            "COS_SECRET_KEY": cos_cfg["secret_key"],
            "COS_ENDPOINT": cos_cfg["endpoint"],
            "COS_PREFIX": cos_cfg["prefix"],
        })
        env_updated = True

    return {
        "ok": failed == 0,
        "direction": "local_to_cos",
        "total_files": len(local_files),
        "uploaded": uploaded,
        "skipped": skipped,
        "failed": failed,
        "total_bytes": total_bytes,
        "errors": errors,
        "duration_ms": int((time.monotonic() - t0) * 1000),
        "env_updated": env_updated,
        "env_snippet": _build_cos_env_snippet(True, cos_cfg),
    }


async def migrate_cos_to_local(params: dict[str, Any]) -> dict[str, Any]:
    t0 = time.monotonic()
    cfg = cfg_mod.boot_config
    cos_cfg = _resolve_cos_params(params)
    overwrite_existing = bool(params.get("overwrite_existing", False))
    auto_update_env = bool(params.get("auto_update_env", False))

    obj_root = cfg.objects_dir.resolve()
    obj_root.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    skipped = 0
    failed = 0
    total_bytes = 0
    errors: list[str] = []

    async with httpx.AsyncClient(timeout=60.0) as client:
        remote_items = await storage_mod.cos_list_objects(client, cos_cfg, max_items=10000)
        for item in remote_items:
            raw_key = str(item.get("object_key") or "")
            remote_size = int(item.get("size_bytes") or 0)
            try:
                clean_key = storage_mod.validate_object_key(raw_key)
                target = (obj_root / clean_key).resolve()
                if obj_root not in target.parents:
                    continue
                if not overwrite_existing and target.is_file() and target.stat().st_size == remote_size:
                    skipped += 1
                    total_bytes += remote_size
                    continue
                fetched = await storage_mod.cos_get_object(client, clean_key, cos_cfg)
                if fetched is None:
                    skipped += 1
                    continue
                data, _ = fetched
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(target.suffix + ".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, target)
                downloaded += 1
                total_bytes += len(data)
            except Exception as exc:
                failed += 1
                if len(errors) < 10:
                    errors.append(f"{raw_key}: {exc}")

    env_updated = False
    if auto_update_env and failed == 0:
        _upsert_env_file({"COS_ENABLED": "false"})
        env_updated = True

    return {
        "ok": failed == 0,
        "direction": "cos_to_local",
        "total_files": len(remote_items),
        "downloaded": downloaded,
        "skipped": skipped,
        "failed": failed,
        "total_bytes": total_bytes,
        "errors": errors,
        "duration_ms": int((time.monotonic() - t0) * 1000),
        "env_updated": env_updated,
        "env_snippet": _build_cos_env_snippet(False),
    }
