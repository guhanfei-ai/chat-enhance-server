"""FastAPI 主入口：装配双引擎数据库、setting.json、通道制路由、Studio 工作台路由与内嵌 Web 管理后台。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import config as cfg_mod
from .db import db
from .routers import admin_router, channel_router, mcp_router, studio_router
from .services.channel_service import ensure_default_channel
from .settings_store import settings_store

WEB_DIR = Path(__file__).resolve().parent / "web"


def _configure_logging() -> None:
    cfg = cfg_mod.boot_config
    level = getattr(logging, cfg.log_level, logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root_logger.addHandler(sh)

    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = (cfg.logs_dir / "server.log").resolve()
    if not any(isinstance(h, RotatingFileHandler) and Path(getattr(h, "baseFilename", "")).resolve() == log_path for h in root_logger.handlers):
        fh = RotatingFileHandler(str(log_path), maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(fmt)
        root_logger.addHandler(fh)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    _configure_logging()
    settings_store.ensure_loaded()
    await db.init()
    await ensure_default_channel()
    try:
        yield
    finally:
        await db.close()


def create_app() -> FastAPI:
    app = FastAPI(
        title="chat-enhance-server",
        version="0.1.0",
        description="Lightweight open-source SYNC + ASR + TTS companion server for AI chat clients.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "chat-enhance-server",
            "db_engine": db.engine,
            "listen": f"{cfg_mod.boot_config.host}:{cfg_mod.boot_config.port}",
        }

    app.include_router(admin_router.router)
    app.include_router(channel_router.router)
    app.include_router(studio_router.router)
    app.include_router(mcp_router.router)

    if WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @app.get("/", include_in_schema=False)
        async def web_index() -> FileResponse:
            return FileResponse(
                WEB_DIR / "index.html",
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )

    return app


app = create_app()
