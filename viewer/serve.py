"""The local page: index.html of this folder, the files the service writes, and its status page under /status/. For your own machine only (no TLS, no login).

    python viewer/serve.py PUBLISH_DIR [PORT] [STATUS_DIR]"""
from __future__ import annotations

import base64
import hashlib
import re
import sys
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
NAMES = ("127.0.0.1", "localhost", "[::1]")          # a page of another site cannot read this one under a name of its own (DNS rebinding)
STATUS = {"/status/": "status.html", "/status/status.html": "status.html", "/status/status.json": "status.json"}


def policy(page: str) -> str:
    """Content-Security-Policy: the one script and the styles of our own page, files of this server, nothing else"""
    scripts = " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(x.encode()).digest()).decode()}'" for x in re.findall(r"(?s)<script>(.*?)</script>", page))
    return f"default-src 'none'; script-src {scripts}; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"


class Handler(SimpleHTTPRequestHandler):
    csp = policy((HERE / "index.html").read_text())

    def __init__(self, *a: Any, status: str = "", **k: Any):
        self.status = status
        super().__init__(*a, **k)

    def translate_path(self, path: str) -> str:
        """/ is the page, /status/ the status page, everything else is a file of the publish folder; `directory` keeps the path inside it"""
        bare = path.split("?")[0].split("#")[0]
        if bare in ("/", "/index.html"):
            return str(HERE / "index.html")
        return str(Path(self.status) / STATUS[bare]) if self.status and bare in STATUS else super().translate_path(path)

    def send_head(self) -> Any:
        if re.sub(r":\d+$", "", self.headers.get("Host", "")) not in NAMES:
            self.send_error(HTTPStatus.FORBIDDEN, "Open it as http://127.0.0.1 or http://localhost")
            return None
        return super().send_head()

    def list_directory(self, path: Any) -> None:
        self.send_error(HTTPStatus.NOT_FOUND)

    def end_headers(self) -> None:
        for k, v in (("Cache-Control", "no-cache"), ("Content-Security-Policy", self.csp), ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")):
            self.send_header(k, v)
        super().end_headers()


def server(folder: str, port: int, host: str = "0.0.0.0", status: str = "") -> ThreadingHTTPServer:  # noqa: S104 - in the container; compose.yaml opens it on 127.0.0.1 only
    return ThreadingHTTPServer((host, port), lambda *a: Handler(*a, directory=folder, status=status))


if __name__ == "__main__":
    folder, port, status = [*sys.argv[1:], *("", "8080", "")[len(sys.argv) - 1:]][:3]
    server(folder, int(port), "0.0.0.0" if Path("/.dockerenv").exists() else "127.0.0.1", status).serve_forever()  # noqa: S104
