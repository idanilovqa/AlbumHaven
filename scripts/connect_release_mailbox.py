"""Sign in with Google once, so the app can read music newsletters from one Gmail mailbox.

Google opens in the browser of the computer this runs on. The access is read only (gmail.readonly). It is saved as
one line in the settings file, which must already hold the client ID and secret of a "Desktop app" OAuth client:

    python scripts/connect_release_mailbox.py --settings <path> --mailbox <address>

Nothing secret is printed.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import secrets
import sys
import time
import urllib.error
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from music_app.services.release_newsletters import GMAIL_API, google_json, google_token  # noqa: E402

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
PREFIX = "ALBUM_HAVEN_RELEASE_MAIL_GOOGLE_"
WAIT_SECONDS = 540


def read_settings(path: Path) -> dict[str, str]:
    pairs = (line.partition("=") for line in path.read_text(encoding="utf-8-sig").splitlines() if not line.lstrip().startswith("#"))
    return {name.strip(): value.strip().strip("\"'") for name, equals, value in pairs if equals}


def save_setting(path: Path, name: str, value: str) -> None:
    """One line replaced or added; every other line stays as it is."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    kept = [line for line in lines if line.partition("=")[0].strip() != name]
    # Written in place, so the file keeps who may open it.
    path.write_text("\n".join([*kept, f"{name}={value}"]) + "\n", encoding="utf-8")


def wait_for_answer(server: HTTPServer, state: str) -> str:
    """Google's one-time code, from the browser's return to this computer."""
    answers: list[dict[str, list[str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            ours = secrets.compare_digest(query.get("state", [""])[0], state)
            if ours:
                answers.append(query)
            self.send_response(200 if ours else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"You can close this page and go back to Album Haven." if ours else b"")

        def log_message(self, *_args):  # the address holds the code
            pass

    server.RequestHandlerClass = Handler
    server.timeout = 5
    deadline = time.monotonic() + WAIT_SECONDS
    while not answers and time.monotonic() < deadline:
        server.handle_request()
    if not answers:
        raise SystemExit("No sign-in arrived in time. Run this again.")
    if "code" not in answers[0]:
        raise SystemExit("Google did not give access: " + answers[0].get("error", ["unknown"])[0])
    return answers[0]["code"][0]


def main() -> None:
    parser = argparse.ArgumentParser(description="Sign in with Google once for the newsletters mailbox.")
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--mailbox", required=True)
    arguments = parser.parse_args()
    settings = read_settings(arguments.settings)
    client_id, client_secret = (settings.get(PREFIX + name, "") for name in ("CLIENT_ID", "CLIENT_SECRET"))
    if not client_id or not client_secret:
        raise SystemExit(f"The settings file needs {PREFIX}CLIENT_ID and {PREFIX}CLIENT_SECRET.")
    server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    address, state, verifier = f"http://127.0.0.1:{server.server_port}", secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    webbrowser.open("https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": address, "response_type": "code", "scope": SCOPE, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent",
        "login_hint": arguments.mailbox,
    }))
    print("Google is open in the browser. Waiting for the sign-in.", flush=True)
    code = wait_for_answer(server, state)
    try:
        answer = google_token(client_id=client_id, client_secret=client_secret, code=code, code_verifier=verifier,
                              redirect_uri=address, grant_type="authorization_code")
    except urllib.error.HTTPError as error:
        raise SystemExit(f"Google refused the client ID or secret (HTTP {error.code}).") from None
    if SCOPE not in str(answer.get("scope")).split() or not answer.get("refresh_token"):
        raise SystemExit("Reading mail was not allowed. Run this again and tick the box about reading mail.")
    try:
        profile = google_json(f"{GMAIL_API}/profile", answer["access_token"])
    except urllib.error.HTTPError as error:
        raise SystemExit(
            f"The sign-in worked, but the Gmail API did not answer (HTTP {error.code}). Is it enabled in this project?"
        ) from None
    if str(profile.get("emailAddress")).lower() != arguments.mailbox.lower():
        raise SystemExit("That is another mailbox. Nothing was saved; run this again and choose the newsletters mailbox.")
    save_setting(arguments.settings, PREFIX + "REFRESH_TOKEN", answer["refresh_token"])
    print(f"The Gmail API is available and the access is saved. Mails in the mailbox: {int(profile.get('messagesTotal') or 0)}")


if __name__ == "__main__":
    main()
