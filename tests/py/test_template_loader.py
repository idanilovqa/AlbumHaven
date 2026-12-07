"""The app and the component test fixture server render through one Jinja environment."""

from markupsafe import Markup

from music_app.template_loader import template_environment


def test_the_app_renders_through_the_shared_template_environment():
    from music_app import create_asgi_app

    environment = create_asgi_app().state.templates.env
    assert environment.autoescape is True
    assert "url_for" in environment.globals
    assert environment.get_template("inline-js/app-copy-offline-line.js").filename.endswith("app-copy-offline-line.js")
    assert environment.get_template("partials/button.html").filename == template_environment().get_template("partials/button.html").filename


def test_the_shared_environment_escapes_macro_arguments():
    button = template_environment().get_template("partials/button.html").module.ui_button
    html = button(label='<img src=x onerror="bad">')
    assert isinstance(html, Markup)
    assert "<img" not in html and "&lt;img" in html
