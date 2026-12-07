"""The one Jinja environment for app pages; the component test fixture server renders through it too.

Imports only Jinja, so a test server can load this file without the app's dependencies.
"""
from __future__ import annotations

from pathlib import Path

from jinja2 import ChoiceLoader, Environment, FileSystemLoader, PrefixLoader

PACKAGE_ROOT = Path(__file__).resolve().parent


def template_environment() -> Environment:
    """Templates, then scripts a page carries inline so they run without a download (`inline-js/<name>.js`)."""
    return Environment(
        loader=ChoiceLoader([
            FileSystemLoader(str(PACKAGE_ROOT / "templates")),
            PrefixLoader({"inline-js": FileSystemLoader(str(PACKAGE_ROOT / "static" / "js" / "inline"))}),
        ]),
        autoescape=True,
    )
