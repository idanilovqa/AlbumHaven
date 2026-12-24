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
from itertools import groupby
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from jinja2 import ChainableUndefined, ChoiceLoader, FunctionLoader, PrefixLoader
from markupsafe import Markup

SDK_ROOT = Path(__file__).resolve().parent
APP_ROOT = SDK_ROOT.parents[2] / "music_app"
STATIC_ROOT = APP_ROOT / "static"
FILE_ROOTS = {"/static/": STATIC_ROOT, "/__component-sdk/fonts/": SDK_ROOT / "fonts"}
PAGE_PREFIX = "/__component/"
# A solid picture of a named color, for a component that shows covers.
ART_PREFIX = "/__component-sdk/art/"
# The app's own picture addresses: a cover by its reference (here a color name) and a remote image.
APP_COVERS = "/cover/"
APP_REMOTE_IMAGE = "/utilities/cover-lookup/remote-image"
ASSET_VERSION = "component-sdk"
BUNDLE_PATH = "/__component-sdk/bundle.js"
# The modules the app serves as one runtime bundle, in its order.
RUNTIME_BUNDLE = json.loads((STATIC_ROOT / "js/component-manifest.json").read_text(encoding="utf-8"))["bundle"]["modules"]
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


def lenient_environment():
    """Renders a whole page with whatever data it lacks left empty."""
    environment = ENVIRONMENT.overlay(undefined=ChainableUndefined)
    environment.policies = {**environment.policies, "json.dumps_kwargs": {"default": lambda _value: None}}
    return environment


class ElementSource(HTMLParser):
    """The markup of the one element a CSS id or class names, as it stands in a page."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self, html, selector):
        super().__init__()
        self._html = html
        self._selector = selector
        self._lines = [0]
        for line in html.splitlines(keepends=True):
            self._lines.append(self._lines[-1] + len(line))
        self._tag = None
        self._depth = 0
        self._start = 0
        self.found = []
        self.feed(html)

    def _offset(self):
        line, column = self.getpos()
        return self._lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if self._tag:
            self._depth += tag == self._tag
            return
        attributes = dict(attrs)
        names = {f"#{attributes.get('id')}", *(f".{name}" for name in (attributes.get("class") or "").split())}
        if self._selector in names and tag not in self.VOID:
            self._tag, self._depth, self._start = tag, 1, self._offset()

    def handle_endtag(self, tag):
        if tag != self._tag:
            return
        self._depth -= 1
        if not self._depth:
            self.found.append(self._html[self._start:self._html.index(">", self._offset()) + 1])
            self._tag = None


@lru_cache(maxsize=None)
def page_element(page, selector):
    """For fixtures: an element a page draws inline, with no partial of its own to include."""
    html = lenient_environment().get_template(page).render(**base_context())
    found = ElementSource(html, selector).found
    if len(found) != 1:
        raise ValueError(f"{page} has {len(found)} elements for {selector}, not one")
    return Markup(found[0])


@lru_cache(maxsize=None)
def page_head(page):
    """What a production page's head loads for its components: its stylesheets in order, with each head partial in its
    place, and the scripts those partials load."""
    # The head alone, so no mount pays for compiling a whole page.
    environment = lenient_environment()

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


def script_urls(modules, bundled):
    """The modules' scripts in order, those of the app's runtime bundle together in one file as the app serves them."""
    urls = []
    for in_bundle, group in groupby(modules, lambda module: bundled and module in RUNTIME_BUNDLE):
        files = [f"/static/{module}" for module in group]
        urls.extend([f"{BUNDLE_PATH}?{urlencode({'files': ','.join(files)})}"] if in_bundle else files)
    return urls


@lru_cache(maxsize=None)
def runtime_bundle(files):
    return b"\n".join(read_file(STATIC_ROOT, file.removeprefix("/static/")) for file in files.split(","))


def render_component(component, spec):
    head, loaded = page_head(spec["page"])
    modules = [module for module in spec["modules"] if f"/static/{module}" not in loaded]
    return ENVIRONMENT.get_template("component-sdk/host.html").render(**{
        **base_context(spec["allowedActions"]),
        **spec["context"],
        "component": component,
        "page_element": page_element,
        "head": head,
        "modules": modules,
        "scripts": script_urls(modules, spec["bundled"]),
        "fixture_template": f"component-sdk/fixtures/{spec['template']}" if spec["template"] else None,
        # The two colors a saved appearance always has; the template defaults the rest.
        "appearance_preferences": {"main_surface_color": None, "panel_background_color": None, **spec["appearance"]},
        "client_layout_preferences": spec["clientLayout"],
        "font_families": FONT_FAMILIES,
    })


def with_regression(entry, read):
    """The files of one recorded regression (regressions.json) with its bug back in, in their own line endings.

    An edit that no longer matches exactly once fails, so a regression whose code has moved is recorded again
    instead of replaying nothing.
    """
    files = {}
    for edit in entry["edits"]:
        text = files[edit["file"]] if edit["file"] in files else read(edit["file"])
        eol = "\r\n" if "\r\n" in text else "\n"
        find = edit["find"].replace("\n", eol)
        if text.count(find) != 1:
            raise ValueError(f"{entry['id']}: expected one match in {edit['file']}, found {text.count(find)}. Record the regression again.")
        files[edit["file"]] = text.replace(find, edit["replace"].replace("\n", eol))
    return files


# What a replay serves in place of the files on disk, which it never changes.
REGRESSED = {}


def serve_regression(regression):
    entry = next(entry for entry in json.loads((SDK_ROOT / "regressions.json").read_text(encoding="utf-8")) if entry["id"] == regression)
    for name, text in with_regression(entry, lambda name: (APP_ROOT.parent / name).read_bytes().decode("utf-8")).items():
        file = (APP_ROOT.parent / name).resolve()
        if STATIC_ROOT not in file.parents:
            raise ValueError(f"{regression}: {name} is not a static file, so a mount never loads it")
        REGRESSED[file] = text.encode("utf-8")


@lru_cache(maxsize=None)
def read_file(root, name):
    file = (root / name).resolve()
    if root not in file.parents or not file.is_file():
        return None
    body = REGRESSED.get(file) or file.read_bytes()
    return body.replace(b"system-ui", b'"system-ui"') if file.suffix == ".css" else body


def picture_color(path):
    """The color of the picture at an address: the one it names, gray for a remote image, none for anything else."""
    if path == APP_REMOTE_IMAGE:
        return "gray"
    name = next((path[len(prefix):] for prefix in (ART_PREFIX, APP_COVERS) if path.startswith(prefix)), "")
    return name if name.isalpha() else ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        url = urlsplit(self.path)
        try:
            if url.path.startswith(PAGE_PREFIX):
                spec = json.loads(parse_qs(url.query)["spec"][0])
                body = render_component(url.path[len(PAGE_PREFIX):], spec).encode("utf-8")
                return self.answer(200, body, "text/html; charset=utf-8")
            if url.path == BUNDLE_PATH:
                return self.answer(200, runtime_bundle(parse_qs(url.query)["files"][0]), "text/javascript")
            color = picture_color(url.path)
            if color:
                art = f'<svg xmlns="http://www.w3.org/2000/svg" width="480" height="480"><rect width="480" height="480" fill="{color}"/></svg>'
                return self.answer(200, art.encode("utf-8"), "image/svg+xml")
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
    if len(sys.argv) > 1:
        serve_regression(sys.argv[1])
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(json.dumps({"port": server.server_port}), flush=True)
    sys.stdin.read()  # the worker that started this server holds its input open: end with it
    os._exit(0)


if __name__ == "__main__":
    main()
