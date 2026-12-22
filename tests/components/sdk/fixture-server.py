"""Test-only server for the component SDK: renders one component's fixture page and serves the app's static files.

It loads the app's Jinja environment factory by file, so a page renders as the app renders it, with no app object,
database or session. The app never imports it. It keeps no state: a page request carries everything it renders.
"""

import json
import os
import runpy
import sys
import threading
from functools import lru_cache
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from jinja2 import ChainableUndefined, ChoiceLoader, FunctionLoader, PrefixLoader

SDK_ROOT = Path(__file__).resolve().parent
APP_ROOT = SDK_ROOT.parents[2] / "music_app"
STATIC_ROOT = APP_ROOT / "static"
FILE_ROOTS = {"/static/": STATIC_ROOT, "/__component-sdk/fonts/": SDK_ROOT / "fonts"}
PAGE_PREFIX = "/__component/"
ASSET_VERSION = "component-sdk"
# The names the app's stylesheets ask for. The generic `system-ui` keyword cannot be redefined by a font face, so
# stylesheets are served with it quoted, which makes it an ordinary family name.
FONT_FAMILIES = ("system-ui", "Segoe UI", "Inter", "Arial")
# The partials a page's head includes for the shared components: stylesheets, templates and scripts together.
HEAD_PARTIALS = ("partials/navigation-tree-assets.html", "partials/appearance-bootstrap.html")


class Actions:
    """The template-facing side of the app's AllowedActions."""

    def __init__(self, keys=()):
        self._keys = sorted(keys)

    def allows(self, key):
        return key in self._keys

    def as_payload(self):
        return {key: True for key in self._keys}


def create_environment():
    factory = runpy.run_path(str(APP_ROOT / "template_environment.py"))["create_template_environment"]
    environment = factory()
    own_files = FunctionLoader(lambda name: (SDK_ROOT / name).read_text(encoding="utf-8"))
    environment.loader = ChoiceLoader([environment.loader, PrefixLoader({"component-sdk": own_files})])
    return environment


ENVIRONMENT = create_environment()


def base_context(allowed_actions=()):
    actions = Actions(allowed_actions)
    return {
        "app_name": "Album Haven",
        "app_version": "0.0.0",
        "runtime_asset_version": ASSET_VERSION,
        "url_for": lambda _name, filename: f"/static/{filename}",
        "request": {"state": {"capability_ui": None}, "app": {"state": {"runtime_asset_version": ASSET_VERSION}}},
        "allowed_actions": actions,
        "account_allowed_actions": actions,
        "account_menu_allowed_actions": actions,
        "playback_allowed_actions": actions,
        "utility_allowed_actions": actions,
    }


class HeadAssets(HTMLParser):
    """The stylesheets and scripts a head links, in order, without their version query."""

    def __init__(self, html):
        super().__init__()
        self.stylesheets = []
        self.scripts = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "link" and attributes.get("rel") == "stylesheet":
            self.stylesheets.append(attributes["href"].split("?")[0])
        elif tag == "script" and attributes.get("src"):
            self.scripts.append(attributes["src"].split("?")[0])


@lru_cache(maxsize=None)
def page_head(page):
    """What a production page's head loads for its components: its stylesheets in order, with each head partial in its
    place, and the scripts those partials load."""
    # The head alone, so no mount pays for compiling a whole page. Data it lacks is left empty.
    environment = ENVIRONMENT.overlay(undefined=ChainableUndefined)
    environment.policies = {**environment.policies, "json.dumps_kwargs": {"default": lambda _value: None}}

    def render(name):
        source, _filename, _current = environment.loader.get_source(environment, name)
        return HeadAssets(environment.from_string(source.split("<body")[0]).render(**base_context()))

    hrefs = render(page).stylesheets
    if not hrefs:
        raise ValueError(f"{page} links no stylesheet")
    entries, scripts = [], []
    partials = {partial: render(partial) for partial in HEAD_PARTIALS}
    while hrefs:
        partial = next((name for name, assets in partials.items() if hrefs[:len(assets.stylesheets)] == assets.stylesheets), None)
        entries.append({"partial": partial} if partial else {"href": hrefs[0]})
        scripts.extend(partials[partial].scripts if partial else [])
        hrefs = hrefs[len(partials[partial].stylesheets) if partial else 1:]
    return entries, frozenset(scripts)


def render_component(component, spec):
    head, loaded = page_head(spec["page"])
    return ENVIRONMENT.get_template("component-sdk/host.html").render(**{
        **base_context(spec["allowedActions"]),
        **spec["context"],
        "component": component,
        "head": head,
        "modules": [module for module in spec["modules"] if f"/static/{module}" not in loaded],
        "fixture_template": f"component-sdk/fixtures/{spec['template']}" if spec["template"] else None,
        # The two colors a saved appearance always has; the template defaults the rest.
        "appearance_preferences": {"main_surface_color": None, "panel_background_color": None, **spec["appearance"]},
        "client_layout_preferences": spec["clientLayout"],
        "font_families": FONT_FAMILIES,
    })


@lru_cache(maxsize=None)
def read_file(root, name):
    file = (root / name).resolve()
    if root not in file.parents or not file.is_file():
        return None
    body = file.read_bytes()
    return body.replace(b"system-ui", b'"system-ui"') if file.suffix == ".css" else body


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        url = urlsplit(self.path)
        try:
            if url.path.startswith(PAGE_PREFIX):
                spec = json.loads(parse_qs(url.query)["spec"][0])
                body = render_component(url.path[len(PAGE_PREFIX):], spec).encode("utf-8")
                return self.answer(200, body, "text/html; charset=utf-8")
            for prefix, root in FILE_ROOTS.items():
                if url.path.startswith(prefix):
                    name = unquote(url.path[len(prefix):])
                    body = read_file(root, name)
                    if body is not None:
                        return self.answer(200, body, guess_type(name)[0] or "application/octet-stream")
        except Exception as error:  # the mount reports it as the reason it failed
            return self.answer(500, f"{type(error).__name__}: {error}".encode("utf-8"), "text/plain; charset=utf-8")
        return self.answer(404, b"Not found", "text/plain; charset=utf-8")

    def answer(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"port": server.server_port}), flush=True)
    sys.stdin.read()  # the worker that started this server holds its input open: end with it
    os._exit(0)


if __name__ == "__main__":
    main()
