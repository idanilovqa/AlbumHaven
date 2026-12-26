"""Move the files the app has replaced to this Windows account's Recycle Bin, each within seconds of its change.

    python scripts/recycle_bin_helper.py --server http://127.0.0.1:5000 --key-file <data directory>/recycle-bin/helper.key

Run in the desktop session of the account the app's server runs under: another session's bin is one nobody sees. It
asks the app for the files that wait, moves each exact file, looks that the bin holds it, and tells the app
(music_app/services/recycle_bin.py makes every check, recycle_bin_pass the rounds). Then it waits for the next one,
until the session ends; ``--once`` ends after the files that wait now. A server that itself runs in this session moves
the files without it. It needs no database and no password; it reads no setting of the app. It never says a file's
folder or the key.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import types
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path

HEADER = "X-Album-Haven-Recycle-Bin-Key"
_REPOSITORY = Path(__file__).resolve().parents[1]
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
_TIMEOUT_SECONDS = 60


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_options):
        return None  # The key goes to the named server only.


def _load():
    """The app's Recycle Bin modules without the app: its package's start-up code, which reads the server's settings,
    does not run here."""
    for name, folder in (("music_app", "music_app"), ("music_app.services", "music_app/services")):
        if name not in sys.modules:
            package = types.ModuleType(name)
            package.__path__ = [str(_REPOSITORY / folder)]
            sys.modules[name] = package
    from music_app.services import recycle_bin, recycle_bin_pass

    return recycle_bin, recycle_bin_pass


recycle_bin, recycle_bin_pass = _load()


class HelperFailed(recycle_bin_pass.PassStopped):
    """Why the helper stopped, in words that name no file, folder or key."""


class Server:
    """The app on this computer, asked with the helper's key."""

    def __init__(self, address: str, key: str) -> None:
        parts = urllib.parse.urlsplit(address)
        if parts.scheme not in ("http", "https") or parts.hostname not in _LOOPBACK or parts.path.strip("/") \
                or parts.query or parts.username:
            raise HelperFailed("the server's address must be this computer's own, such as http://127.0.0.1:5000")
        self._address, self._key = f"{parts.scheme}://{parts.netloc}", key
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def files(self, after: int, *, again: bool, wait: bool) -> dict[str, object]:
        return self._ask(f"/api/recycle-bin/files?after={int(after)}&again={str(again).lower()}"
                         f"&wait={str(wait).lower()}")

    def report(self, file: Mapping[str, object], state: str, reason: str | None) -> bool:
        """Whether the app recorded it; False when it does not agree with what it sees."""
        return self._ask("/api/recycle-bin/results", {"step_id": file["step_id"], "path": file["path"],
                                                      "state": state, "reason": reason}, refused=True) is not None

    def _ask(self, path: str, body: Mapping[str, object] | None = None, *, refused: bool = False):
        request = urllib.request.Request(
            self._address + path, data=None if body is None else json.dumps(body).encode(),
            headers={HEADER: self._key, "Accept": "application/json", "Content-Type": "application/json"})
        try:
            with self._opener.open(request, timeout=_TIMEOUT_SECONDS) as answer:
                return json.load(answer)
        except urllib.error.HTTPError as error:
            if refused and error.code == 409:
                return None
            raise HelperFailed("the app does not take this key" if error.code == 401
                               else f"the app answered {error.code}") from None
        except (OSError, ValueError):
            raise HelperFailed("the app did not answer") from None


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Move the files the app replaces to the Recycle Bin.")
    parser.add_argument("--server", required=True, help="the app's address on this computer")
    parser.add_argument("--key-file", required=True, type=Path, help="the helper's key, made by the app's server")
    parser.add_argument("--once", action="store_true", help="end after the files that wait now")
    options = parser.parse_args(arguments)
    if sys.platform != "win32":
        print("The Recycle Bin helper runs on Windows only.", file=sys.stderr)
        return 2

    def connect() -> Server:
        """With the key as its file holds it now: the app makes a new one when the old one is lost."""
        try:
            key = options.key_file.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError):
            raise HelperFailed("its key file cannot be read") from None
        return Server(options.server, key)

    if not options.once:
        try:
            recycle_bin_pass.keep_running(
                connect, recycle_bin.take, threading.Event(),
                say=lambda why: print(f"The Recycle Bin helper waits: {why}.", file=sys.stderr, flush=True))
        except KeyboardInterrupt:
            pass
        return 0
    try:
        counted = recycle_bin_pass.run(connect(), recycle_bin.take)
    except Exception as failed:
        print(f"The Recycle Bin helper stopped: {recycle_bin_pass.words(failed)}.", file=sys.stderr)
        return 1
    print("Old files: " + (", ".join(f"{count} {state.replace('_', ' ')}" for state, count in sorted(counted.items()))
                           or "none waiting") + ".")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
