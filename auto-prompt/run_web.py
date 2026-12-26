"""Launch the Auto-Prompt local FastAPI Web workbench."""

from __future__ import annotations

import argparse
import socket
import threading
import time
import webbrowser

import uvicorn

from auto_prompt.config import ConfigStore
from auto_prompt.server import create_app


def _is_port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.6):
            return True
    except OSError:
        return False


def main() -> None:
    cfg = ConfigStore().load()
    parser = argparse.ArgumentParser(description="Auto-Prompt H3 本地 Web 工作台")
    parser.add_argument("--host", default=cfg.server_host, help="监听地址")
    parser.add_argument("--port", type=int, default=cfg.server_port, help="监听端口")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    if _is_port_open(args.host, args.port):
        print(f"[Auto-Prompt] 检测到端口 {args.port} 已运行，直接打开工作台: {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return

    if not args.no_browser:
        def _open_when_ready() -> None:
            for _ in range(30):
                if _is_port_open(args.host, args.port):
                    webbrowser.open(url)
                    return
                time.sleep(0.25)

        threading.Thread(target=_open_when_ready, daemon=True).start()

    print(f"[Auto-Prompt] 启动工作台: {url}")
    app = create_app()
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
