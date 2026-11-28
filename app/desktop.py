"""Desktop launcher cho CIT Voice Clone (PyWebView hoặc trình duyệt mặc định)."""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from app import paths

paths.setup_hf_home()
paths.fix_web_mime_types()


def _find_free_port(preferred: int = 8002) -> int:
    for port in (preferred, *range(preferred + 1, preferred + 20)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_server(url: str, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


def main() -> None:
    port = int(os.getenv("PORT") or _find_free_port(8002))
    url = f"http://127.0.0.1:{port}"

    from app.server import app

    def run_server():
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")

    threading.Thread(target=run_server, name="uvicorn-server", daemon=True).start()
    _wait_for_server(url)

    try:
        import webview

        webview.create_window(
            "CIT Voice Clone",
            url,
            width=1080,
            height=720,
            min_size=(820, 560),
        )
        webview.start(private_mode=False)
    except Exception:
        print(f"Đang mở CIT Voice Clone tại {url}")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            sys.exit(0)


if __name__ == "__main__":
    main()
