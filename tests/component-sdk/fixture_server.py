"""Test-only page server for component mounts: real Jinja templates and real static files, no app.

One server runs per Playwright worker (see `server.js`). It needs only Jinja: the template
environment comes from `music_app/template_loader.py`, loaded by path so the app package and its
dependencies are never imported. It prints `{"port": N}` once listening and exits when stdin closes.

POST /mounts takes a mount (theme, stylesheets, scripts, and a template macro call or literal HTML)
and answers with the path of its host page; mounts live only in this process's memory.
"""
from __future__ import annotations

import importlib.util
import json
import mimetypes
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from markupsafe import Markup, escape

REPOSITORY = Path(__file__).resolve().parents[2]
ROOTS = {
    "static": REPOSITORY / "music_app" / "static",
    "sdk": Path(__file__).resolve().parent / "assets",
}


def _template_environment():
    spec = importlib.util.spec_from_file_location("template_loader", REPOSITORY / "music_app" / "template_loader.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    environment = module.template_environment()
    # The app's `url_for('static', ...)`, which templates use only for static files.
    environment.globals["url_for"] = lambda _name, **params: f"/static/{params.get('filename') or params['path']}"
    return environment


ENVIRONMENT = _template_environment()
PAGES: dict[str, str] = {}
CONTENT_TYPES = {".js": "text/javascript", ".css": "text/css", ".ttf": "font/ttf", ".svg": "image/svg+xml"}


def _render(render: dict) -> str:
    if "html" in render:
        return render["html"]
    template = ENVIRONMENT.get_template(render["template"])
    if "macro" in render:
        return str(getattr(template.module, render["macro"])(*render.get("args", []), **render.get("kwargs", {})))
    return template.render(render.get("context", {}))


def _asset_file(name: str) -> Path | None:
    """`static/<path>` or `sdk/<path>` as a file inside its root, or None."""
    root, _, rest = name.partition("/")
    file = (ROOTS[root] / rest).resolve() if root in ROOTS else None
    return file if file and file.is_relative_to(ROOTS[root]) and file.is_file() else None


def _asset_url(name: str) -> str:
    if not _asset_file(name):
        raise ValueError(f"Not a static or SDK asset: {name}")
    return escape(f"/{name}")


def _host_page(mount: dict) -> str:
    root_attributes = {"data-appearance-mode": mount["theme"], "data-appearance-palette": mount.get("palette")}
    attributes = "".join(f' {name}="{escape(value)}"' for name, value in root_attributes.items() if value)
    links = "".join(f'<link rel="stylesheet" href="{_asset_url(sheet)}">' for sheet in [*mount["stylesheets"], "sdk/host.css"])
    scripts = "".join(f'<script src="{_asset_url(script)}"></script>' for script in mount["scripts"])
    return (
        f'<!doctype html><html lang="en"{attributes}><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
        f'<title>Component mount</title>{links}<script src="/sdk/page-helpers.js"></script></head>'
        f'<body><main id="sdk-mount">{Markup(_render(mount["render"]))}</main>{scripts}</body></html>'
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # Keep-alive: a mount page loads about thirty stylesheets.

    def log_message(self, *_args):
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if urlsplit(self.path).path != "/mounts":
            return self._send(404, b"", "text/plain")
        mount_id = uuid.uuid4().hex
        try:
            PAGES[mount_id] = _host_page(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        except Exception as error:  # A template or mount error goes back to the test that asked.
            return self._send(400, f"{type(error).__name__}: {error}".encode(), "text/plain; charset=utf-8")
        self._send(200, json.dumps({"path": f"/mounts/{mount_id}"}).encode(), "application/json")

    def do_GET(self):
        name = urlsplit(self.path).path.lstrip("/")
        root, _, rest = name.partition("/")
        if root == "mounts" and rest in PAGES:
            return self._send(200, PAGES[rest].encode(), "text/html; charset=utf-8")
        file = _asset_file(name)
        if not file:
            return self._send(404, b"", "text/plain")
        self._send(200, file.read_bytes(), CONTENT_TYPES.get(file.suffix) or mimetypes.guess_type(file.name)[0] or "application/octet-stream")


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=lambda: (sys.stdin.read(), server.shutdown()), daemon=True).start()
    print(json.dumps({"port": server.server_address[1]}), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
