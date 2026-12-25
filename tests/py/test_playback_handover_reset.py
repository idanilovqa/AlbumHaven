"""The E2E harness's playback handover reset (tests/e2e/support/playback_handover_reset.py, P9-CI-031)."""
import asyncio
import ast
import threading
from pathlib import Path

import pytest

from music_app.services.playback_handover import PlaybackHandoverHub
from tests.e2e.support import worker_account_reset
from tests.e2e.support.playback_handover_reset import HandoverBusy, PlaybackHandoverReset

REPO_ROOT = Path(__file__).resolve().parents[2]
ACCOUNT, OTHER, LIBRARY = 7, 8, 1


async def _send(_event):
    return None


class _ServedApp:
    """The reset on a hub served by an event loop in its own thread, as uvicorn serves the harness's app."""

    def __init__(self):
        self.hub = PlaybackHandoverHub()
        self.reset = PlaybackHandoverReset(self.hub)
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

        async def app(_scope, _receive, _send):
            return None

        asyncio.run_coroutine_threadsafe(self.reset.asgi(app)({"type": "http"}, None, None), self.loop).result(5)

    def on_loop(self, call):
        async def run():
            return call()

        return asyncio.run_coroutine_threadsafe(run(), self.loop).result(5)

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(5)


@pytest.fixture
def served():
    app = _ServedApp()
    yield app
    app.close()


def test_reset_forgets_only_the_account_s_released_holders(served):
    served.on_loop(lambda: served.hub.remember_release(ACCOUNT, LIBRARY, "client-a", b"a"))
    served.on_loop(lambda: served.hub.remember_release(OTHER, LIBRARY, "client-b", b"b"))
    assert served.reset.reset(ACCOUNT) == {"released": 1}
    assert served.on_loop(lambda: served.hub.released(ACCOUNT, LIBRARY)) is None
    assert served.on_loop(lambda: served.hub.released(OTHER, LIBRARY)) == ("client-b", b"b")


def test_reset_refuses_while_the_account_still_has_a_socket(served):
    served.on_loop(lambda: served.hub.remember_release(ACCOUNT, LIBRARY, "client-a", b"a"))
    served.on_loop(lambda: served.hub.register(ACCOUNT, "client-a", _send))
    with pytest.raises(HandoverBusy):
        served.reset.reset(ACCOUNT)
    assert served.on_loop(lambda: served.hub.released(ACCOUNT, LIBRARY)) == ("client-a", b"a")
    served.on_loop(lambda: served.hub.unregister(_send))
    assert served.reset.reset(ACCOUNT) == {"released": 1}


def test_reset_waits_for_a_socket_that_closes_after_its_page(served):
    served.on_loop(lambda: served.hub.remember_release(ACCOUNT, LIBRARY, "client-a", b"a"))
    served.on_loop(lambda: served.hub.register(ACCOUNT, "client-a", _send))
    served.loop.call_soon_threadsafe(served.loop.call_later, 0.2, served.hub.unregister, _send)
    assert served.reset.reset(ACCOUNT) == {"released": 1}


def test_reset_before_the_app_serves_holds_nothing():
    assert PlaybackHandoverReset(PlaybackHandoverHub()).reset(ACCOUNT) == {"released": 0}


def test_claims_are_never_restored_without_the_harness_forgetting_the_handover():
    with pytest.raises(RuntimeError, match="control port"):
        worker_account_reset.forget_handover_through_harness(ACCOUNT, env={})


def test_no_music_app_route_or_setting_reaches_the_reset():
    # The reset lives only under tests/e2e/support and is reached only on the harness's fixture port.
    for path in (REPO_ROOT / "music_app").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "playback_handover_reset" not in source, path
        assert "reset-playback-handover" not in source, path
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [n.name for n in node.names]
                assert not any(name.startswith("tests") for name in names), path
    harness = (REPO_ROOT / "tests/e2e/support/isolatedLibraryApp.py").read_text(encoding="utf-8")
    assert harness.count('"reset-playback-handover"') == 1
