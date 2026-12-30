"""Take two-step sign-in off an account, at a terminal on the server.

For an owner who lost both the phone and the recovery codes. The password stays as it is, and the account is signed
out everywhere.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from music_app.services.auth_tokens import normalize_login_identifier  # noqa: E402
from music_app.services.postgres_connections import leased_connection  # noqa: E402
from music_app.services.second_step_reset import reset_second_step  # noqa: E402


def main(*, connect: Callable = leased_connection, ask: Callable[[str], str] = input) -> int:
    if len(sys.argv) > 1:
        print("This command accepts no command-line arguments.", file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print("This command runs only at an interactive terminal.", file=sys.stderr)
        return 2
    database_url = str(os.environ.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not database_url:
        print("ALBUM_HAVEN_APP_DATABASE_URL is not set.", file=sys.stderr)
        return 2
    try:
        username = normalize_login_identifier(ask("Username to reset: "))
        if normalize_login_identifier(ask("The same username again: ")) != username:
            print("The usernames did not match. Nothing was changed.", file=sys.stderr)
            return 2
    except (EOFError, KeyboardInterrupt, TypeError, ValueError):
        print("Nothing was changed.", file=sys.stderr)
        return 2
    try:
        with connect(database_url) as connection, connection.transaction():
            rows = connection.execute(
                "select id from app.accounts where username_normalized = %s for update", (username,)).fetchall()
            was_on = bool(rows) and reset_second_step(
                connection, rows[0]["id"], by="a command on the server", actor_account_id=None,
                request_ref=uuid4().hex, now=datetime.now(timezone.utc))
    except Exception as error:
        print(f"Two-step sign-in was not reset ({type(error).__name__}).", file=sys.stderr)
        return 1
    if not rows:
        print("No account has that username. Nothing was changed.", file=sys.stderr)
        return 1
    print("Two-step sign-in was reset. The password alone signs in now." if was_on
          else "Two-step sign-in was not on. The account was signed out everywhere.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
