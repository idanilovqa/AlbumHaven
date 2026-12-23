"""The one Jinja environment for the app's templates.

The app, the Python template tests and the component test SDK's fixture server all render
through it, so a test renders what production renders. It imports nothing from the app:
the fixture server loads this file alone, without the application package.
"""

from pathlib import Path

from jinja2 import BaseLoader, ChoiceLoader, Environment, FileSystemLoader, PrefixLoader

_PACKAGE_ROOT = Path(__file__).resolve().parent


def template_loader() -> BaseLoader:
    """The templates, then the scripts a page carries inline, so they run without a download
    (`inline-js/<name>.js`)."""
    return ChoiceLoader([
        FileSystemLoader(str(_PACKAGE_ROOT / "templates")),
        PrefixLoader({"inline-js": FileSystemLoader(str(_PACKAGE_ROOT / "static" / "js" / "inline"))}),
    ])


def create_template_environment() -> Environment:
    """A new environment on every call: Starlette and tests add their own globals and loaders to it."""
    return Environment(loader=template_loader(), autoescape=True)
