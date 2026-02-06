"""简单的本地静态文件服务器，用于向 Computer Agent 提供前端页面。

在主程序中调用 start_static_server()，即可在指定端口共享项目根目录内容，
从而通过 http://127.0.0.1:1516/Frontend/index.html 访问页面。
"""
from __future__ import annotations
import threading
from pathlib import Path
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler

class _QuietHandler(SimpleHTTPRequestHandler):
    # 减少控制台噪音，仅保留错误
    def log_message(self, format: str, *args):  # type: ignore[override]
        return

def start_static_server(port: int = 1516, directory: str | None = None) -> tuple[ThreadingHTTPServer, threading.Thread]:
    root = Path(directory or ".").resolve()
    handler_class = _QuietHandler
    handler_class.directory = str(root)  # type: ignore[attr-defined]

    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler_class)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    print(f"🌐 本地静态服务器已启动: http://127.0.0.1:{port}/ (根目录: {root})")
    return httpd, thread

def stop_static_server(httpd: ThreadingHTTPServer):
    try:
        httpd.shutdown()
        httpd.server_close()
        print("🌐 本地静态服务器已关闭。")
    except Exception as e:
        print(f"⚠️ 关闭本地服务器时出错: {e}")
