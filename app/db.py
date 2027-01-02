"""双引擎异步数据库层：默认 SQLite（零配置即起），.env 开启且配置有效时自动切换 MySQL。

所有 SQL 统一使用标准 `%s` 占位符书写；当运行在 SQLite 引擎时自动转换为 `?`。
所有表均遵循全软删除（is_delete + deleted_at），零数据库专有触发器或级联删除。
"""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import aiosqlite

from . import config as cfg_mod

log = logging.getLogger("chat_enhance_server.db")

_SQLITE_DDL: list[str] = [
    """CREATE TABLE IF NOT EXISTS channels (
        id                          INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id                  TEXT    NOT NULL UNIQUE,
        alias                       TEXT    NULL UNIQUE,
        name                        TEXT    NOT NULL,
        note                        TEXT    NOT NULL DEFAULT '',
        token_hash                  TEXT    NOT NULL,
        token_preview               TEXT    NOT NULL DEFAULT '',
        token_ciphertext            TEXT    NULL,
        activation_code_hash        TEXT    NULL,
        activation_code_ciphertext  TEXT    NULL,
        is_owner                    INTEGER NOT NULL DEFAULT 0,
        is_active                   INTEGER NOT NULL DEFAULT 1,
        is_locked                   INTEGER NOT NULL DEFAULT 0,
        sync_enabled                INTEGER NOT NULL DEFAULT 1,
        asr_enabled                 INTEGER NOT NULL DEFAULT 1,
        tts_enabled                 INTEGER NOT NULL DEFAULT 1,
        asr_allowed_models_json     TEXT    NOT NULL DEFAULT '["fun-asr-realtime"]',
        asr_model                   TEXT    NOT NULL DEFAULT 'fun-asr-realtime',
        tts_allowed_voices_json     TEXT    NOT NULL DEFAULT '["qwen31:longanqian_v3.1"]',
        tts_voice                   TEXT    NOT NULL DEFAULT 'qwen31:longanqian_v3.1',
        tts_rate                    REAL    NOT NULL DEFAULT 1.0,
        max_devices                 INTEGER NOT NULL DEFAULT 2,
        daily_asr_limit             INTEGER NOT NULL DEFAULT 120,
        daily_tts_limit             INTEGER NOT NULL DEFAULT 120,
        is_delete                   INTEGER NOT NULL DEFAULT 0,
        deleted_at                  TEXT    NULL,
        created_at                  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        updated_at                  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    )""",
    """CREATE TABLE IF NOT EXISTS channel_devices (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id      TEXT    NOT NULL,
        device_key      TEXT    NOT NULL,
        device_id       TEXT    NOT NULL DEFAULT '',
        device_model    TEXT    NOT NULL DEFAULT '',
        os_name         TEXT    NOT NULL DEFAULT '',
        os_version      TEXT    NOT NULL DEFAULT '',
        app_name        TEXT    NOT NULL DEFAULT '',
        app_version     TEXT    NOT NULL DEFAULT '',
        last_ip         TEXT    NOT NULL DEFAULT '',
        last_endpoint   TEXT    NOT NULL DEFAULT '',
        last_asr_model  TEXT    NOT NULL DEFAULT '',
        last_tts_voice  TEXT    NOT NULL DEFAULT '',
        activated_at    TEXT    NULL,
        last_seen_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        is_delete       INTEGER NOT NULL DEFAULT 0,
        deleted_at      TEXT    NULL,
        UNIQUE(channel_id, device_key)
    )""",
    """CREATE TABLE IF NOT EXISTS channel_daily_usage (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id      TEXT    NOT NULL,
        usage_date      TEXT    NOT NULL,
        asr_count       INTEGER NOT NULL DEFAULT 0,
        tts_count       INTEGER NOT NULL DEFAULT 0,
        tts_chars       INTEGER NOT NULL DEFAULT 0,
        updated_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        UNIQUE(channel_id, usage_date)
    )""",
    """CREATE TABLE IF NOT EXISTS sync_seq (
        seq             INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id      TEXT    NOT NULL,
        entity_type     TEXT    NOT NULL,
        entity_key      TEXT    NOT NULL,
        device_id       TEXT    NOT NULL DEFAULT '',
        created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    )""",
    "CREATE INDEX IF NOT EXISTS idx_sync_seq_channel ON sync_seq (channel_id, seq)",
    """CREATE TABLE IF NOT EXISTS sync_groups (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id      TEXT    NOT NULL,
        entity_id       TEXT    NOT NULL,
        project_key     TEXT    NOT NULL DEFAULT 'default',
        name            TEXT    NOT NULL DEFAULT '',
        is_default      INTEGER NOT NULL DEFAULT 0,
        pinned          INTEGER NOT NULL DEFAULT 0,
        sort_order      INTEGER NOT NULL DEFAULT 0,
        created_at_ms   INTEGER NOT NULL DEFAULT 0,
        updated_at_ms   INTEGER NOT NULL DEFAULT 0,
        sync_seq        INTEGER NOT NULL DEFAULT 0,
        last_device_id  TEXT    NOT NULL DEFAULT '',
        is_delete       INTEGER NOT NULL DEFAULT 0,
        deleted_at      TEXT    NULL,
        UNIQUE(channel_id, entity_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_sync_groups_seq ON sync_groups (channel_id, sync_seq)",
    """CREATE TABLE IF NOT EXISTS sync_conversations (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id      TEXT    NOT NULL,
        entity_id       TEXT    NOT NULL,
        project_key     TEXT    NOT NULL DEFAULT 'default',
        group_id        TEXT    NOT NULL,
        title           TEXT    NOT NULL DEFAULT '',
        last_snippet    TEXT    NULL,
        pinned          INTEGER NOT NULL DEFAULT 0,
        created_at_ms   INTEGER NOT NULL DEFAULT 0,
        updated_at_ms   INTEGER NOT NULL DEFAULT 0,
        sync_seq        INTEGER NOT NULL DEFAULT 0,
        last_device_id  TEXT    NOT NULL DEFAULT '',
        is_delete       INTEGER NOT NULL DEFAULT 0,
        deleted_at      TEXT    NULL,
        UNIQUE(channel_id, entity_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_sync_conversations_seq ON sync_conversations (channel_id, sync_seq)",
    """CREATE TABLE IF NOT EXISTS sync_messages (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id          TEXT    NOT NULL,
        entity_id           TEXT    NOT NULL,
        conversation_id     TEXT    NOT NULL,
        role                TEXT    NOT NULL DEFAULT 'user',
        content             TEXT    NOT NULL DEFAULT '',
        thinking_content    TEXT    NULL,
        continuation_json   TEXT    NULL,
        error_text          TEXT    NULL,
        attachments_json    TEXT    NULL,
        created_at_ms       INTEGER NOT NULL DEFAULT 0,
        updated_at_ms       INTEGER NOT NULL DEFAULT 0,
        sync_seq            INTEGER NOT NULL DEFAULT 0,
        last_device_id      TEXT    NOT NULL DEFAULT '',
        is_delete           INTEGER NOT NULL DEFAULT 0,
        deleted_at          TEXT    NULL,
        UNIQUE(channel_id, entity_id)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_sync_messages_seq ON sync_messages (channel_id, sync_seq)",
    """CREATE TABLE IF NOT EXISTS sync_vault (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id      TEXT    NOT NULL,
        vault_key       TEXT    NOT NULL,
        revision        INTEGER NOT NULL DEFAULT 1,
        cipher_alg      TEXT    NOT NULL DEFAULT 'AES-256-GCM',
        kdf             TEXT    NOT NULL DEFAULT 'PBKDF2-SHA256',
        kdf_iterations  INTEGER NOT NULL DEFAULT 210000,
        salt_b64        TEXT    NOT NULL,
        nonce_b64       TEXT    NOT NULL,
        ciphertext_b64  TEXT    NOT NULL,
        updated_at_ms   INTEGER NOT NULL DEFAULT 0,
        sync_seq        INTEGER NOT NULL DEFAULT 0,
        last_device_id  TEXT    NOT NULL DEFAULT '',
        is_delete       INTEGER NOT NULL DEFAULT 0,
        deleted_at      TEXT    NULL,
        UNIQUE(channel_id, vault_key)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_sync_vault_seq ON sync_vault (channel_id, sync_seq)",
    """CREATE TABLE IF NOT EXISTS sync_objects (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        channel_id      TEXT    NOT NULL,
        object_key      TEXT    NOT NULL UNIQUE,
        original_name   TEXT    NOT NULL DEFAULT '',
        mime_type       TEXT    NOT NULL DEFAULT 'application/octet-stream',
        size_bytes      INTEGER NOT NULL DEFAULT 0,
        sha256          TEXT    NOT NULL DEFAULT '',
        device_id       TEXT    NOT NULL DEFAULT '',
        created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        is_delete       INTEGER NOT NULL DEFAULT 0,
        deleted_at      TEXT    NULL
    )""",
]

_MYSQL_DDL: list[str] = [
    """CREATE TABLE IF NOT EXISTS channels (
        id                          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id                  VARCHAR(16)     NOT NULL,
        alias                       VARCHAR(64)     NULL,
        name                        VARCHAR(64)     NOT NULL,
        note                        VARCHAR(300)    NOT NULL DEFAULT '',
        token_hash                  VARCHAR(128)    NOT NULL,
        token_preview               VARCHAR(64)     NOT NULL DEFAULT '',
        token_ciphertext            TEXT            NULL,
        activation_code_hash        VARCHAR(128)    NULL,
        activation_code_ciphertext  TEXT            NULL,
        is_owner                    TINYINT(1)      NOT NULL DEFAULT 0,
        is_active                   TINYINT(1)      NOT NULL DEFAULT 1,
        is_locked                   TINYINT(1)      NOT NULL DEFAULT 0,
        sync_enabled                TINYINT(1)      NOT NULL DEFAULT 1,
        asr_enabled                 TINYINT(1)      NOT NULL DEFAULT 1,
        tts_enabled                 TINYINT(1)      NOT NULL DEFAULT 1,
        asr_allowed_models_json     TEXT            NOT NULL,
        asr_model                   VARCHAR(128)    NOT NULL DEFAULT 'fun-asr-realtime',
        tts_allowed_voices_json     TEXT            NOT NULL,
        tts_voice                   VARCHAR(128)    NOT NULL DEFAULT 'qwen31:longanqian_v3.1',
        tts_rate                    DOUBLE          NOT NULL DEFAULT 1.0,
        max_devices                 INT             NOT NULL DEFAULT 2,
        daily_asr_limit             INT             NOT NULL DEFAULT 120,
        daily_tts_limit             INT             NOT NULL DEFAULT 120,
        is_delete                   TINYINT(1)      NOT NULL DEFAULT 0,
        deleted_at                  VARCHAR(40)     NULL,
        created_at                  VARCHAR(40)     NOT NULL,
        updated_at                  VARCHAR(40)     NOT NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_channels_channel_id (channel_id),
        UNIQUE KEY uk_channels_alias (alias)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS channel_devices (
        id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id      VARCHAR(16)     NOT NULL,
        device_key      VARCHAR(128)    NOT NULL,
        device_id       VARCHAR(128)    NOT NULL DEFAULT '',
        device_model    VARCHAR(128)    NOT NULL DEFAULT '',
        os_name         VARCHAR(64)     NOT NULL DEFAULT '',
        os_version      VARCHAR(64)     NOT NULL DEFAULT '',
        app_name        VARCHAR(64)     NOT NULL DEFAULT '',
        app_version     VARCHAR(64)     NOT NULL DEFAULT '',
        last_ip         VARCHAR(64)     NOT NULL DEFAULT '',
        last_endpoint   VARCHAR(160)    NOT NULL DEFAULT '',
        last_asr_model  VARCHAR(128)    NOT NULL DEFAULT '',
        last_tts_voice  VARCHAR(128)    NOT NULL DEFAULT '',
        activated_at    VARCHAR(40)     NULL,
        last_seen_at    VARCHAR(40)     NOT NULL,
        is_delete       TINYINT(1)      NOT NULL DEFAULT 0,
        deleted_at      VARCHAR(40)     NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_channel_devices_key (channel_id, device_key)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS channel_daily_usage (
        id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id      VARCHAR(16)     NOT NULL,
        usage_date      VARCHAR(16)     NOT NULL,
        asr_count       INT             NOT NULL DEFAULT 0,
        tts_count       INT             NOT NULL DEFAULT 0,
        tts_chars       INT             NOT NULL DEFAULT 0,
        updated_at      VARCHAR(40)     NOT NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_channel_usage_date (channel_id, usage_date)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS sync_seq (
        seq             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id      VARCHAR(16)     NOT NULL,
        entity_type     VARCHAR(24)     NOT NULL,
        entity_key      VARCHAR(128)    NOT NULL,
        device_id       VARCHAR(128)    NOT NULL DEFAULT '',
        created_at      VARCHAR(40)     NOT NULL,
        PRIMARY KEY (seq),
        KEY idx_sync_seq_channel (channel_id, seq)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS sync_groups (
        id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id      VARCHAR(16)     NOT NULL,
        entity_id       VARCHAR(64)     NOT NULL,
        project_key     VARCHAR(128)    NOT NULL DEFAULT 'default',
        name            VARCHAR(255)    NOT NULL DEFAULT '',
        is_default      TINYINT(1)      NOT NULL DEFAULT 0,
        pinned          TINYINT(1)      NOT NULL DEFAULT 0,
        sort_order      INT             NOT NULL DEFAULT 0,
        created_at_ms   BIGINT          NOT NULL DEFAULT 0,
        updated_at_ms   BIGINT          NOT NULL DEFAULT 0,
        sync_seq        BIGINT UNSIGNED NOT NULL DEFAULT 0,
        last_device_id  VARCHAR(128)    NOT NULL DEFAULT '',
        is_delete       TINYINT(1)      NOT NULL DEFAULT 0,
        deleted_at      VARCHAR(40)     NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_sync_groups_entity (channel_id, entity_id),
        KEY idx_sync_groups_seq (channel_id, sync_seq)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS sync_conversations (
        id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id      VARCHAR(16)     NOT NULL,
        entity_id       VARCHAR(64)     NOT NULL,
        project_key     VARCHAR(128)    NOT NULL DEFAULT 'default',
        group_id        VARCHAR(64)     NOT NULL,
        title           VARCHAR(500)    NOT NULL DEFAULT '',
        last_snippet    TEXT            NULL,
        pinned          TINYINT(1)      NOT NULL DEFAULT 0,
        created_at_ms   BIGINT          NOT NULL DEFAULT 0,
        updated_at_ms   BIGINT          NOT NULL DEFAULT 0,
        sync_seq        BIGINT UNSIGNED NOT NULL DEFAULT 0,
        last_device_id  VARCHAR(128)    NOT NULL DEFAULT '',
        is_delete       TINYINT(1)      NOT NULL DEFAULT 0,
        deleted_at      VARCHAR(40)     NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_sync_conversations_entity (channel_id, entity_id),
        KEY idx_sync_conversations_seq (channel_id, sync_seq)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS sync_messages (
        id                  BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id          VARCHAR(16)     NOT NULL,
        entity_id           VARCHAR(64)     NOT NULL,
        conversation_id     VARCHAR(64)     NOT NULL,
        role                VARCHAR(24)     NOT NULL DEFAULT 'user',
        content             MEDIUMTEXT      NOT NULL,
        thinking_content    MEDIUMTEXT      NULL,
        continuation_json   MEDIUMTEXT      NULL,
        error_text          TEXT            NULL,
        attachments_json    MEDIUMTEXT      NULL,
        created_at_ms       BIGINT          NOT NULL DEFAULT 0,
        updated_at_ms       BIGINT          NOT NULL DEFAULT 0,
        sync_seq            BIGINT UNSIGNED NOT NULL DEFAULT 0,
        last_device_id      VARCHAR(128)    NOT NULL DEFAULT '',
        is_delete           TINYINT(1)      NOT NULL DEFAULT 0,
        deleted_at          VARCHAR(40)     NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_sync_messages_entity (channel_id, entity_id),
        KEY idx_sync_messages_seq (channel_id, sync_seq)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS sync_vault (
        id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id      VARCHAR(16)     NOT NULL,
        vault_key       VARCHAR(64)     NOT NULL,
        revision        INT UNSIGNED    NOT NULL DEFAULT 1,
        cipher_alg      VARCHAR(32)     NOT NULL DEFAULT 'AES-256-GCM',
        kdf             VARCHAR(32)     NOT NULL DEFAULT 'PBKDF2-SHA256',
        kdf_iterations  INT UNSIGNED    NOT NULL DEFAULT 210000,
        salt_b64        VARCHAR(255)    NOT NULL,
        nonce_b64       VARCHAR(255)    NOT NULL,
        ciphertext_b64  MEDIUMTEXT      NOT NULL,
        updated_at_ms   BIGINT          NOT NULL DEFAULT 0,
        sync_seq        BIGINT UNSIGNED NOT NULL DEFAULT 0,
        last_device_id  VARCHAR(128)    NOT NULL DEFAULT '',
        is_delete       TINYINT(1)      NOT NULL DEFAULT 0,
        deleted_at      VARCHAR(40)     NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_sync_vault_key (channel_id, vault_key),
        KEY idx_sync_vault_seq (channel_id, sync_seq)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS sync_objects (
        id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
        channel_id      VARCHAR(16)     NOT NULL,
        object_key      VARCHAR(255)    NOT NULL,
        original_name   VARCHAR(255)    NOT NULL DEFAULT '',
        mime_type       VARCHAR(128)    NOT NULL DEFAULT 'application/octet-stream',
        size_bytes      BIGINT UNSIGNED NOT NULL DEFAULT 0,
        sha256          VARCHAR(64)     NOT NULL DEFAULT '',
        device_id       VARCHAR(128)    NOT NULL DEFAULT '',
        created_at      VARCHAR(40)     NOT NULL,
        is_delete       TINYINT(1)      NOT NULL DEFAULT 0,
        deleted_at      VARCHAR(40)     NULL,
        PRIMARY KEY (id),
        UNIQUE KEY uk_sync_objects_key (object_key)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
]


def adapt_sql_for_engine(sql: str, engine: str) -> str:
    """将通用 `%s` 占位符与轻微方言差异适配为目标引擎语句。"""
    if engine == "sqlite":
        adapted = sql.replace("%s", "?")
        adapted = re.sub(r"\s+FOR\s+UPDATE\b", "", adapted, flags=re.IGNORECASE)
        return adapted
    return sql


class UnifiedCursor:
    def __init__(self, raw_cursor: Any, engine: str) -> None:
        self._cur = raw_cursor
        self._engine = engine
        self.lastrowid: int = 0

    async def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> None:
        final_sql = adapt_sql_for_engine(sql, self._engine)
        await self._cur.execute(final_sql, tuple(params))
        self.lastrowid = int(getattr(self._cur, "lastrowid", 0) or 0)

    async def fetchone(self) -> dict[str, Any] | None:
        row = await self._cur.fetchone()
        if row is None:
            return None
        if isinstance(row, dict):
            return dict(row)
        return dict(row)

    async def fetchall(self) -> list[dict[str, Any]]:
        rows = await self._cur.fetchall()
        if not rows:
            return []
        return [dict(r) for r in rows]


class DatabaseManager:
    def __init__(self) -> None:
        self._engine: str = "sqlite"
        self._mysql_pool: Any = None
        self._sqlite_conn: aiosqlite.Connection | None = None
        self._sqlite_lock = asyncio.Lock()
        self._initialized = False

    @property
    def engine(self) -> str:
        return self._engine

    async def init(self) -> None:
        cfg = cfg_mod.boot_config
        await self.close()
        self._engine = cfg.db_engine

        if self._engine == "mysql":
            import aiomysql

            self._mysql_pool = await aiomysql.create_pool(
                host=cfg.mysql_host,
                port=cfg.mysql_port,
                user=cfg.mysql_user,
                password=cfg.mysql_password,
                db=cfg.mysql_database,
                charset="utf8mb4",
                autocommit=False,
                connect_timeout=10,
                minsize=1,
                maxsize=10,
            )
            async with self._mysql_pool.acquire() as conn:
                await conn.begin()
                try:
                    async with conn.cursor(aiomysql.DictCursor) as raw_cur:
                        cur = UnifiedCursor(raw_cur, "mysql")
                        for stmt in _MYSQL_DDL:
                            await cur.execute(stmt)
                        # 平滑增量列补齐：兼容已建旧表
                        await cur.execute("SHOW COLUMNS FROM channels LIKE 'is_locked'")
                        if not await cur.fetchone():
                            await cur.execute(
                                "ALTER TABLE channels ADD COLUMN is_locked TINYINT(1) NOT NULL DEFAULT 0 AFTER is_active"
                            )
                    await conn.commit()
                except Exception:
                    await conn.rollback()
                    raise
            log.info("Database initialized: MySQL (%s:%s/%s)", cfg.mysql_host, cfg.mysql_port, cfg.mysql_database)
        else:
            cfg.data_dir.mkdir(parents=True, exist_ok=True)
            conn = await aiosqlite.connect(str(cfg.sqlite_path), isolation_level=None)
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("PRAGMA synchronous=NORMAL;")
            await conn.execute("PRAGMA busy_timeout=5000;")
            for stmt in _SQLITE_DDL:
                await conn.execute(stmt)
            # 平滑增量列补齐：兼容已建旧库
            info_cur = await conn.execute("PRAGMA table_info(channels)")
            ch_cols = {row[1] for row in await info_cur.fetchall()}
            if "is_locked" not in ch_cols:
                await conn.execute("ALTER TABLE channels ADD COLUMN is_locked INTEGER NOT NULL DEFAULT 0")
            self._sqlite_conn = conn
            log.info("Database initialized: SQLite (%s)", cfg.sqlite_path)

        self._initialized = True

    async def close(self) -> None:
        if self._mysql_pool is not None:
            self._mysql_pool.close()
            await self._mysql_pool.wait_closed()
            self._mysql_pool = None
        if self._sqlite_conn is not None:
            await self._sqlite_conn.close()
            self._sqlite_conn = None
        self._initialized = False

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[UnifiedCursor]:
        if not self._initialized:
            await self.init()

        if self._engine == "mysql":
            import aiomysql

            assert self._mysql_pool is not None
            async with self._mysql_pool.acquire() as conn:
                await conn.begin()
                try:
                    async with conn.cursor(aiomysql.DictCursor) as raw_cur:
                        yield UnifiedCursor(raw_cur, "mysql")
                    await conn.commit()
                except Exception:
                    await conn.rollback()
                    raise
        else:
            assert self._sqlite_conn is not None
            async with self._sqlite_lock:
                await self._sqlite_conn.execute("BEGIN IMMEDIATE")
                try:
                    async with self._sqlite_conn.cursor() as raw_cur:
                        yield UnifiedCursor(raw_cur, "sqlite")
                    await self._sqlite_conn.execute("COMMIT")
                except Exception:
                    await self._sqlite_conn.execute("ROLLBACK")
                    raise

    async def fetch_one(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> dict[str, Any] | None:
        if not self._initialized:
            await self.init()
        if self._engine == "mysql":
            import aiomysql

            assert self._mysql_pool is not None
            async with self._mysql_pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as raw_cur:
                    cur = UnifiedCursor(raw_cur, "mysql")
                    await cur.execute(sql, params)
                    return await cur.fetchone()
        else:
            assert self._sqlite_conn is not None
            async with self._sqlite_lock:
                async with self._sqlite_conn.cursor() as raw_cur:
                    cur = UnifiedCursor(raw_cur, "sqlite")
                    await cur.execute(sql, params)
                    return await cur.fetchone()

    async def fetch_all(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> list[dict[str, Any]]:
        if not self._initialized:
            await self.init()
        if self._engine == "mysql":
            import aiomysql

            assert self._mysql_pool is not None
            async with self._mysql_pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as raw_cur:
                    cur = UnifiedCursor(raw_cur, "mysql")
                    await cur.execute(sql, params)
                    return await cur.fetchall()
        else:
            assert self._sqlite_conn is not None
            async with self._sqlite_lock:
                async with self._sqlite_conn.cursor() as raw_cur:
                    cur = UnifiedCursor(raw_cur, "sqlite")
                    await cur.execute(sql, params)
                    return await cur.fetchall()

    async def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> int:
        async with self.transaction() as cur:
            await cur.execute(sql, params)
            return cur.lastrowid


db = DatabaseManager()
