"""本地只读进度服务。

只做三件事：现算快照、渲染页面、按路径返回。没有写接口，没有缓存，没有账号体系。
"""

from __future__ import annotations

import argparse
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from engine.core import context
from engine.ui import progress, render

PROJECT: Optional[Path] = None


class ProjectServer(ThreadingHTTPServer):
    """把项目根绑在服务实例上。

    不能用模块级全局存项目根：同一进程里起第二个服务（测试、或同时看两个项目）会把
    第一个服务的根覆盖掉，请求会静默落到错误的项目上。
    """

    def __init__(self, address: Tuple[str, int], root: Optional[Path] = None) -> None:
        self.project_root = Path(root).resolve() if root is not None else None
        super().__init__(address, Handler)


def _snapshot(server: Any = None) -> Dict[str, Any]:
    bound = getattr(server, "project_root", None)
    root = bound or PROJECT or context.require_project_root()
    return progress.collect_snapshot(root)


class Handler(BaseHTTPRequestHandler):
    server_version = "ddp-ui/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - 保持标准库签名
        # 默认实现往 stderr 打访问日志，本地页面不需要。
        return

    def _send(self, code: int, body: str, content_type: str = "text/html; charset=utf-8") -> None:
        payload = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - 标准库要求的名字
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        origin = (query.get("origin") or [""])[0]

        try:
            snapshot = _snapshot(self.server)
        except Exception as exc:  # noqa: BLE001 - 服务不能因为一个坏工单整个挂掉
            self._send(500, f"<h1>快照失败</h1><pre>{exc}</pre>")
            return

        if path == "/":
            self._send(200, render.render_overview(snapshot))
            return
        if path == "/snapshot.json":
            self._send(200, render.snapshot_json(snapshot), "application/json; charset=utf-8")
            return
        if path.startswith("/ticket/"):
            rest = path[len("/ticket/") :].split("/")
            ticket_id = rest[0]
            for ticket in snapshot.get("tickets") or []:
                if ticket.get("id") != ticket_id:
                    continue
                if len(rest) >= 3 and rest[1] == "issue":
                    try:
                        index = int(rest[2])
                    except ValueError:
                        break
                    page = render.render_issue(snapshot, ticket, index)
                    if page is None:
                        break
                    self._send(200, page)
                    return
                self._send(200, render.render_ticket(snapshot, ticket, origin))
                return
            self._send(404, render.render_not_found(snapshot, ticket_id))
            return
        self._send(404, "<h1>404</h1>")


def serve(root: Optional[Path] = None, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """起服务但不阻塞，返回 server，便于测试与后台运行。

    项目根绑在返回的 server 上（`server.project_root`），不用模块级全局。
    """
    return ProjectServer((host, port), root)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine.ui", description="数据开发任务进度页面（只读）")
    parser.add_argument("--project", default=None, help="项目根目录，默认自动向上查找")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    parser.add_argument("--json", action="store_true", help="打印一次快照 JSON 后退出")
    parser.add_argument("--md", action="store_true", help="打印一次 Markdown 快照后退出")
    args = parser.parse_args(argv)

    root = Path(args.project) if args.project else progress.resolve_root()
    if args.json:
        print(render.snapshot_json(progress.collect_snapshot(root)))
        return 0
    if args.md:
        print(progress.format_markdown(progress.collect_snapshot(root)))
        return 0

    httpd = serve(root, args.host, args.port)
    url = f"http://{args.host}:{httpd.server_port}/"
    print(f"进度页面：{url}")
    print("只读：不回写 _state.json，Ctrl+C 停止。")
    if args.open:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
