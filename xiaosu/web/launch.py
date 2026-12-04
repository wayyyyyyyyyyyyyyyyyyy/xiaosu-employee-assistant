"""Web 服务命令行启动入口（加载 .env 与安全绑定校验）。"""

from __future__ import annotations

import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    load_dotenv(root / ".env")
    host = os.getenv("HOST", "127.0.0.1").strip() or "127.0.0.1"
    demo_public = os.getenv("DEMO_PUBLIC", "").strip().lower() in {"1", "true", "yes"}
    if host not in {"localhost", "127.0.0.1", "::1"} and not demo_public and not os.getenv("ADMIN_PASSWORD", "").strip():
        raise SystemExit("监听非本机地址前，请先在 .env 中设置 ADMIN_PASSWORD。")
    port = int(os.getenv("PORT", "8765"))
    uvicorn.run("xiaosu.web.app:app", host=host, port=port, proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
