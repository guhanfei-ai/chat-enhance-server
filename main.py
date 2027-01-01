"""chat-enhance-server 根目录主入口。

支持两种常见启动方式：
  1. python main.py
  2. uvicorn main:app --host 0.0.0.0 --port 9090
"""
from __future__ import annotations

import uvicorn

from app.config import boot_config
from app.main import app


def main() -> None:
    uvicorn.run(
        "main:app",
        host=boot_config.host,
        port=boot_config.port,
        reload=False,
        log_level=boot_config.log_level.lower(),
    )


__all__ = ["app", "main"]

if __name__ == "__main__":
    main()
