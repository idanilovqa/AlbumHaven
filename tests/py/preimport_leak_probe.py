"""Run alone, in a child process, by test_app_modules_preimported.py; its name keeps it out of collection.

A module that binds a function by name at import (``from x import name``) keeps whatever the name held at that
moment. Imported for the first time while a test has the function replaced, it keeps the replacement after the
test's monkeypatch is undone, and a later test calls it (run 51551783736: a start-up test got a stub's answer).
This file is that sequence, on the binding it happened to.
"""


def test_a_module_first_wanted_under_a_patch_keeps_the_real_function(monkeypatch):
    from music_app.services import relation_projection_postgres as source

    real = source.ensure_relation_projection_ready
    with monkeypatch.context() as patch:
        patch.setattr(source, "ensure_relation_projection_ready", lambda *_args, **_kwargs: {"ready": True})
        from music_app.services import state

    assert state.ensure_relation_projection_ready is real
