from __future__ import annotations

import argparse
from email import policy
from email.parser import BytesParser
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import select
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import uuid
from typing import Any, Callable
from time import monotonic

import psycopg

from isolatedLibraryApp import (
    configure_isolated_environment,
    hibp_range_fixture_body,
    ProviderFixtureService,
)
from fixtureSnapshot import DatabaseSnapshot, FileSnapshot, ResetReport, SnapshotMismatch
from isolatedPostgres import (
    IsolatedDatabaseOwnershipLock,
    prepare_app_to_serve,
    prepare_isolated_database,
    reset_application_tables,
    resolve_isolated_database_urls,
    seed_bootstrap_owner_and_library,
)
from phase7PlaybackFixture import (
    persist_settings_playback_inventory,
    prepare_android_handover_media,
    prepare_settings_playback_media,
    prepare_settings_cover_specs,
)


OWNER_PASSWORD = "Phase Seven Owner Passphrase 2026!"
CAPTURE_HANDLER_DRAIN_TIMEOUT_SECONDS = 10
# With --two-step the server also has a listener, and the breach list the app asks holds one password.
LISTENER_USERNAME = "flow.listener"
LISTENER_PASSWORD = "Quiet Harbour Listener Passphrase 2026!"
LEAKED_PASSWORD = "Everyone Knows This Passphrase 2026!"


class CaptureState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._messages: list[bytes] = []
        self.delivery_gate = threading.Event()
        self.delivery_gate.set()
        self.reset_fixture: Callable[[], None] | None = None
        self.database_action: Callable[[str], None] | None = None
        self.database_state: Callable[[], dict[str, object]] | None = None
        # Resets run one at a time: a test that times out leaves its reset running when its retry asks for one.
        self.reset_lock = threading.Lock()
        # Set while no app has to be serving: during a reset, and after a failed one until the next succeeds.
        self.reset_in_progress = threading.Event()

    def add(self, payload: bytes) -> None:
        if not self.delivery_gate.wait(timeout=30):
            raise TimeoutError("Fake SMTP delivery remained paused.")
        with self._lock:
            self._messages.append(payload)

    def clear(self) -> None:
        with self._lock:
            self._messages.clear()

    def payload(self) -> list[dict[str, object]]:
        with self._lock:
            messages = list(self._messages)
        result = []
        for raw in messages:
            message = BytesParser(policy=policy.default).parsebytes(raw)
            bodies = []
            if message.is_multipart():
                for part in message.walk():
                    if part.get_content_type() in {"text/plain", "text/html"}:
                        bodies.append(str(part.get_content()))
            else:
                bodies.append(str(message.get_content()))
            result.append(
                {
                    "to": str(message.get("To") or ""),
                    "subject": str(message.get("Subject") or ""),
                    "body": "\n".join(bodies),
                }
            )
        return result


class _SMTPHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self._write("220 Album Haven E2E SMTP")
        while True:
            raw = self.rfile.readline(65_537)
            if not raw:
                return
            command = raw.decode("ascii", errors="replace").rstrip("\r\n")
            verb = command.split(" ", 1)[0].upper()
            if verb in {"EHLO", "HELO"}:
                self._write("250-localhost")
                self._write("250 SIZE 65536")
            elif verb in {"MAIL", "RCPT", "RSET", "NOOP"}:
                self._write("250 OK")
            elif verb == "DATA":
                self._write("354 End data with <CR><LF>.<CR><LF>")
                lines: list[bytes] = []
                while True:
                    line = self.rfile.readline(65_537)
                    if not line or line in {b".\r\n", b".\n"}:
                        break
                    lines.append(line[1:] if line.startswith(b"..") else line)
                self.server.capture_state.add(b"".join(lines))
                self._write("250 Captured")
            elif verb == "QUIT":
                self._write("221 Bye")
                return
            else:
                self._write("502 Command not implemented")

    def _write(self, value: str) -> None:
        self.wfile.write(value.encode("ascii") + b"\r\n")
        self.wfile.flush()


class _CaptureRequestDrain:
    """Count accepted work before scheduling, including daemon request threads."""

    def __init__(self, *args, **kwargs):
        self._requests = threading.Condition()
        self._pending_requests = 0
        self._closing = False
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        with self._requests:
            admitted = not self._closing
            if admitted:
                self._pending_requests += 1
        if not admitted:
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._finish_request()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._finish_request()

    def _finish_request(self):
        with self._requests:
            self._pending_requests -= 1
            self._requests.notify_all()

    def begin_shutdown(self):
        with self._requests:
            self._closing = True

    def drain_requests(self, timeout):
        with self._requests:
            return self._requests.wait_for(lambda: self._pending_requests == 0, timeout=max(0, timeout))


class _SMTPServer(_CaptureRequestDrain, socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], state: CaptureState):
        self.capture_state = state
        super().__init__(address, _SMTPHandler)


class _ControlHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/range/"):
            body = hibp_range_fixture_body()
            leaked = hashlib.sha1(LEAKED_PASSWORD.encode("utf-8")).hexdigest().upper()
            if self.path == f"/range/{leaked[:5]}":
                body += f"\r\n{leaked[5:]}:7".encode("ascii")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/messages":
            self._json(200, {"messages": self.server.capture_state.payload()})
            return
        if self.path == "/state" and self.server.capture_state.database_state is not None:
            self._json(200, self.server.capture_state.database_state())
            return
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        state = self.server.capture_state
        try:
            if self.path == "/reset":
                state.delivery_gate.set()
                with state.reset_lock:
                    if self._client_gone():
                        self.close_connection = True
                        return
                    state.clear()
                    if state.reset_fixture is None:
                        raise RuntimeError("Fixture reset is unavailable.")
                    state.reset_fixture()
            elif self.path == "/smtp/hold":
                state.delivery_gate.clear()
            elif self.path == "/smtp/release":
                state.delivery_gate.set()
            elif self.path.startswith("/database/"):
                if state.database_action is None:
                    raise RuntimeError("Database controls are unavailable.")
                state.database_action(self.path.removeprefix("/database/"))
            elif self.path.startswith("/server-command/"):
                _run_server_command(self.path.removeprefix("/server-command/"))
            else:
                self.send_error(404)
                return
        except Exception as exc:
            self._json(500, {"detail": str(exc)})
            return
        self._json(200, {"ok": True})

    def _client_gone(self) -> bool:
        """Whether the client closed its connection while its request waited, so nobody wants the answer."""
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
            return bool(readable) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def _json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        return


class _ControlServer(_CaptureRequestDrain, ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], state: CaptureState):
        self.capture_state = state
        super().__init__(address, _ControlHandler)


def _configure_environment(
    temp_root: Path,
    runtime_database_url: str,
    *,
    app_port: int,
    smtp_port: int,
    control_port: int,
    provider_port: int | None = None,
    two_step: bool = False,
) -> None:
    configure_isolated_environment(temp_root, runtime_database_url, provider_port or app_port + 4)
    # Importing config may load repository-local .env credentials. Do it before
    # scrubbing SMTP authentication so the fake server remains fully isolated.
    import config  # noqa: F401

    for inherited_credential in (
        "ALBUM_HAVEN_SMTP_USERNAME",
        "ALBUM_HAVEN_SMTP_PASSWORD",
    ):
        os.environ.pop(inherited_credential, None)
    os.environ.update(
        {
            "ALBUM_HAVEN_BOOTSTRAP_USERNAME": "Rendref",
            "ALBUM_HAVEN_BOOTSTRAP_EMAIL": "rendref@example.test",
            "ALBUM_HAVEN_PUBLIC_BASE_URL": f"https://127.0.0.1:{app_port}",
            "ALBUM_HAVEN_AUTH_HMAC_SECRET": "phase7-e2e-hmac-secret-0123456789abcdef0123456789abcdef",
            "ALBUM_HAVEN_AUTH_HMAC_KEY_VERSION": "1",
            "ALBUM_HAVEN_INVITATION_TOKEN_SECONDS": "259200",
            "ALBUM_HAVEN_WELCOME_EMAIL_ENABLED": "true",
            "ALBUM_HAVEN_PASSWORD_RESET_EMAIL_ENABLED": "true",
            "ALBUM_HAVEN_INVITATION_EMAIL_ENABLED": "true",
            "ALBUM_HAVEN_SMTP_HOST": "127.0.0.1",
            "ALBUM_HAVEN_SMTP_PORT": str(smtp_port),
            "ALBUM_HAVEN_SMTP_SECURITY": "plaintext",
            "ALBUM_HAVEN_SMTP_ALLOW_PLAINTEXT_LOOPBACK": "true",
            "ALBUM_HAVEN_SMTP_FROM_ADDRESS": "album-haven@example.test",
            "ALBUM_HAVEN_SMTP_FROM_NAME": "Album Haven E2E",
            "ALBUM_HAVEN_HIBP_RANGE_URL_TEMPLATE": (
                f"http://127.0.0.1:{control_port}/range/{{}}"
            ),
        }
    )
    if two_step:
        os.environ["ALBUM_HAVEN_SECRETS_KEY"] = "phase7-e2e-secrets-key-0123456789abcdef0123456789abcdef"
    else:
        os.environ.pop("ALBUM_HAVEN_SECRETS_KEY", None)


def _run_server_command(name: str) -> None:
    """Runs a command an owner types at the server's own keyboard, with these answers in place of the keyboard."""
    answers = {
        "reset-two-step": ("reset_two_step_sign_in", "ask=lambda _question: 'Rendref'"),
        "emergency-password": (
            "break_glass_auth_owner", "argv=[], getpass_fn=lambda _question, **_: 'Emergency Lighthouse Passphrase 2026!'"),
    }
    if name not in answers:
        raise ValueError("Unknown server command.")
    script, arguments = answers[name]
    code = (
        "import sys, types; sys.argv = ['command']; sys.stdin = types.SimpleNamespace(isatty=lambda: True); "
        f"from scripts import {script} as command; raise SystemExit(command.main({arguments}))"
    )
    finished = subprocess.run(
        [sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[3], env=os.environ.copy(),
        capture_output=True, text=True, timeout=60,
    )
    if finished.returncode:
        raise RuntimeError(f"The server command {name} failed: {finished.stderr.strip()}")


def _seed_listener(setup_database_url: str) -> None:
    """A person without administrator rights, in the owner's library."""
    from config import build_auth_config
    from music_app.services.auth_passwords import hash_password
    from music_app.services.capability_assignments import build_assignment, store_assignment

    config = build_auth_config()
    email = f"{LISTENER_USERNAME}@example.test"
    encoded_hash = hash_password(
        LISTENER_PASSWORD, username=LISTENER_USERNAME, email=email, breached_checker=lambda _password: False,
        argon2=config["argon2"], policy_version=config["argon2_policy_version"],
    ).encoded_hash
    assignment = build_assignment(["listener"], [])
    with psycopg.connect(setup_database_url) as connection:
        library_id = connection.execute(
            """
            select library.id from library.libraries library
            join app.bootstrap_owners owner on owner.account_id = library.owner_account_id
            """
        ).fetchone()[0]
        account_id = connection.execute(
            """
            insert into app.accounts (display_name, account_kind, username_display, username_normalized,
                                      contact_email, contact_email_normalized, is_active)
            values (%s, 'managed_user', %s, %s, %s, %s, true) returning id
            """,
            (LISTENER_USERNAME, LISTENER_USERNAME, LISTENER_USERNAME, email, email),
        ).fetchone()[0]
        connection.execute(
            "insert into library.library_memberships (library_id, account_id, membership_role) values (%s, %s, 'member')",
            (library_id, account_id))
        for key in assignment.effective_keys:
            connection.execute(
                "insert into app.capabilities (account_id, capability_key, scope_kind, scope_id)"
                " values (%s, %s, 'library', %s)", (account_id, key, library_id))
        store_assignment(connection, account_id=account_id, library_id=library_id, assignment=assignment)
        connection.execute(
            """
            insert into app.account_credentials (account_id, encoded_hash, hash_algorithm, hash_policy_version,
                                                 credential_version, administrator_set)
            values (%s, %s, 'argon2id', %s, 1, false)
            """, (account_id, encoded_hash, config["argon2_policy_version"]))


def _bootstrap_owner(runtime_database_url: str) -> None:
    from config import build_auth_config
    from music_app.services.auth_bootstrap_postgres import PostgresAuthBootstrapService
    from music_app.services.auth_passwords import hash_password

    config = build_auth_config()
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_database_url
    credential = hash_password(
        OWNER_PASSWORD,
        username="Rendref",
        email="rendref@example.test",
        breached_checker=lambda _password: False,
        argon2=config["argon2"],
        policy_version=config["argon2_policy_version"],
    )
    PostgresAuthBootstrapService(config).reconcile_owner(
        encoded_hash=credential.encoded_hash,
        hash_policy_version=credential.policy_version,
    )


def _database_action(setup_database_url: str, action: str) -> None:
    statements = {
        "age-owner-authentication": """
            update app.account_sessions set authenticated_at = now() - interval '1 day'
            where account_id = (select id from app.accounts where username_normalized = 'rendref')
              and revoked_at is null
        """,
        "disable-owner": """
            update app.accounts set is_active = false, disabled_at = now(),
              disabled_reason = 'e2e_control' where username_normalized = 'rendref'
        """,
        "revoke-owner-sessions": """
            update app.account_sessions set revoked_at = now(),
              revocation_reason = 'e2e_control'
            where account_id = (select id from app.accounts where username_normalized = 'rendref')
              and revoked_at is null
        """,
        "expire-login-tokens": """
            update app.auth_preflight_tokens set created_at = now() - interval '11 minutes',
              expires_at = now() - interval '1 minute'
            where purpose = 'login' and consumed_at is null
        """,
        "expire-owner-sessions": """
            update app.account_sessions set idle_expires_at = now() - interval '1 second'
            where account_id = (select id from app.accounts where username_normalized = 'rendref')
              and revoked_at is null
        """,
        "age-authentication": """
            update app.account_sessions set authenticated_at = now() - interval '11 minutes' where revoked_at is null
        """,
        "end-sessions-by-age": """
            update app.account_sessions set idle_expires_at = now() - interval '1 second',
              absolute_expires_at = now() - interval '1 second' where revoked_at is null
        """,
        # An app code works once, and a new one takes 30 seconds: this lets the current one be typed again.
        "allow-used-app-codes": "update app.auth_totp_factors set last_accepted_step = 0",
        "expire-code-pages": """
            update app.auth_pending_sign_ins set created_at = now() - interval '6 minutes',
              expires_at = now() - interval '1 minute'
        """,
        "expire-remembered-browsers": """
            update app.auth_trusted_devices set expires_at = now() - interval '1 second'
        """,
        "expire-app-set-up": """
            update app.auth_totp_factors set created_at = now() - interval '16 minutes' where state = 'pending'
        """,
        "expire-passkey-questions": """
            update app.auth_passkey_challenges set expires_at = now() - interval '1 second'
        """,
        "pass-the-second-step-date": """
            update app.sign_in_policy set administrators_need_second_step_from = now() - interval '1 day'
        """,
        "expire-reset-links": """
            update app.password_reset_tokens set created_at = now() - interval '31 minutes',
              expires_at = now() - interval '1 minute' where consumed_at is null
        """,
        "expire-invitations": """
            update app.account_invitation_tokens set created_at = now() - interval '4 days',
              expires_at = now() - interval '1 day' where consumed_at is null
        """,
    }
    statement = statements.get(action)
    if statement is None:
        raise ValueError("Unknown database control action.")
    with psycopg.connect(setup_database_url) as connection:
        connection.execute(statement)


def _database_state(setup_database_url: str) -> dict[str, object]:
    from psycopg.rows import dict_row

    with psycopg.connect(setup_database_url, row_factory=dict_row) as connection:
        owner = connection.execute(
            """
            select account.id, account.is_active, library.id as library_id,
                   library.owner_account_id,
                   count(session.id) filter (where session.revoked_at is null
                     and session.idle_expires_at > now()
                     and session.absolute_expires_at > now()) as active_sessions
            from app.accounts account
            join app.bootstrap_owners owner on owner.account_id = account.id
            join library.libraries library on library.owner_account_id = account.id
            left join app.account_sessions session on session.account_id = account.id
            where owner.owner_key = 'local-bootstrap-owner'
            group by account.id, library.id
            """
        ).fetchone()
        owner_scope = (
            (owner or {}).get("id"),
            (owner or {}).get("library_id"),
        )
        owner_membership = connection.execute(
            """
            select membership_role
            from library.library_memberships
            where account_id = %s and library_id = %s
            """,
            owner_scope,
        ).fetchone()
        owner_capabilities = connection.execute(
            """
            select id, capability_key, revoked_at is not null as revoked
            from app.capabilities
            where account_id = %s and scope_kind = 'library' and scope_id = %s
            order by id
            """,
            owner_scope,
        ).fetchall()
        accounts = connection.execute(
            """
            select id, username_display, contact_email, is_active
            from app.accounts order by id
            """
        ).fetchall()
        throttles = connection.execute(
            """
            select bucket_kind, failure_count, blocked_until is not null as blocked
            from app.auth_throttles order by bucket_kind
            """
        ).fetchall()
        preauth = connection.execute(
            """
            select purpose, consumed_at is not null as consumed
            from app.auth_preflight_tokens order by id
            """
        ).fetchall()
        reset_tokens = connection.execute(
            """
            select purpose, consumed_at is not null as consumed,
                   revoked_at is not null as revoked
            from app.password_reset_tokens order by id
            """
        ).fetchall()
        invitation_tokens = connection.execute(
            """
            select id, account_id, purpose, expires_at::text as expires_at,
                   consumed_at is not null as consumed,
                   revoked_at is not null as revoked
            from app.account_invitation_tokens order by id
            """
        ).fetchall()
        invitation_transactions = connection.execute(
            """
            select id, invitation_token_id, expires_at::text as expires_at,
                   consumed_at is not null as consumed
            from app.account_invitation_transactions order by id
            """
        ).fetchall()
        credentials = connection.execute(
            """
            select account_id, hash_algorithm, hash_policy_version,
                   credential_version, administrator_set,
                   password_set_at::text as password_set_at
            from app.account_credentials order by account_id
            """
        ).fetchall()
        outbox = connection.execute(
            """
            select account_id, reset_token_id, invitation_token_id,
                   message_category, notice_kind, delivery_status, attempt_count
            from app.mail_outbox order by id
            """
        ).fetchall()
    return {
        "owner": dict(owner or {}),
        "owner_membership_role": (
            owner_membership["membership_role"] if owner_membership else None
        ),
        "owner_capabilities": [dict(row) for row in owner_capabilities],
        "accounts": [dict(row) for row in accounts],
        "throttles": [dict(row) for row in throttles],
        "preauth": [dict(row) for row in preauth],
        "reset_tokens": [dict(row) for row in reset_tokens],
        "invitation_tokens": [dict(row) for row in invitation_tokens],
        "invitation_transactions": [dict(row) for row in invitation_transactions],
        "credentials": [dict(row) for row in credentials],
        "outbox": [dict(row) for row in outbox],
    }


def _start_thread(server: Any, name: str) -> threading.Thread:
    thread = threading.Thread(target=server.serve_forever, name=name, daemon=True)
    thread.start()
    return thread


class _ServedApp:
    """One production app in its own process, so a fixture reset can stop it, rewrite the tables while
    nothing serves or warms up, and start a fresh process on the same port, as a deploy does. A process,
    not a thread: an app's shutdown ends its process-wide executors for good, and no state in a stopped
    process's memory can reach the next test.

    ``preload`` starts the next process early: it only imports the app's code, then waits for ``start`` to
    build the app, so a reset spends the import time on stopping the old process and restoring the fixture."""

    def __init__(self, port: int, name: str, *, prepare: bool, tls: tuple[str, str] | None = None) -> None:
        self.port = port
        self.name = name
        self.prepare = prepare
        self.tls = tls
        self.process: subprocess.Popen | None = None
        self.preloaded: subprocess.Popen | None = None

    def preload(self) -> None:
        command = [sys.executable, str(Path(__file__).resolve()), "--serve-app", str(self.port)]
        self.preloaded = subprocess.Popen(
            command + (["--prepare"] if self.prepare else [])
            + (["--tls-cert", self.tls[0], "--tls-key", self.tls[1]] if self.tls else []),
            env=os.environ.copy(),
            stdin=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )

    def discard_preloaded(self) -> None:
        """Ends a preloaded process that was never told to serve: a closed input is its signal to exit."""
        process, self.preloaded = self.preloaded, None
        if process is not None:
            process.stdin.close()
            try:
                process.wait(timeout=60)
            except subprocess.TimeoutExpired:
                process.kill()

    def start(self) -> None:
        if self.preloaded is None:
            self.preload()
        process, self.preloaded = self.preloaded, None
        self.process = process
        # The app itself says it serves, by creating this file. Probing its port instead costs a second per
        # early probe on Windows, which retries a refused loopback connection before reporting it. The file
        # goes with the harness's temporary folder: the app can still hold it open when it is first seen.
        ready = Path(tempfile.gettempdir()) / f"album-haven-phase7-serving-{uuid.uuid4().hex}"
        with process.stdin:
            process.stdin.write(f"{ready}\n".encode("utf-8"))
        deadline = monotonic() + 180
        while not ready.exists():
            if process.poll() is not None:
                raise RuntimeError(f"{self.name} exited with {process.returncode} before it started serving.")
            if monotonic() > deadline:
                raise TimeoutError(f"{self.name} did not start serving within 180 s.")
            threading.Event().wait(0.02)

    def serving(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self) -> bool:
        process = self.process
        if process is None or process.poll() is not None:
            self.process = None
            return True
        process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        try:
            process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            return False
        self.process = None
        return True


def _reset_served_fixture(
    served_apps: list[_ServedApp], restore_fixture: Callable[[], str], in_progress: threading.Event,
) -> None:
    # A reset rewrites product tables: no app may serve or run its startup rebuilds meanwhile, and the
    # next app starts from the restored rows exactly as a deploy would (rule 68).
    in_progress.set()
    clock = [monotonic()]
    try:
        for served in served_apps:
            served.preload()
        for served in reversed(served_apps):
            if not served.stop():
                raise RuntimeError(f"{served.name} did not stop before the fixture reset.")
        clock.append(monotonic())
        outcome = restore_fixture()
        clock.append(monotonic())
        for served in served_apps:
            served.start()
        clock.append(monotonic())
    finally:
        for served in served_apps:
            served.discard_preloaded()
    in_progress.clear()
    stop, fixture, start = (round((end - begin) * 1000) for begin, end in zip(clock, clock[1:]))
    print(f"Fixture reset: stop_ms={stop} fixture_ms={fixture} start_ms={start} "
          f"total_ms={stop + fixture + start}; {outcome}", flush=True)


def _serve_app(
    port: int, *, prepare: bool, tls_cert: str | None = None, tls_key: str | None = None, ready: Path | None = None,
) -> None:
    import asyncio
    import uvicorn
    from music_app import create_asgi_app

    class Server(uvicorn.Server):
        async def startup(self, sockets=None) -> None:
            await super().startup(sockets=sockets)
            if self.started and ready is not None:
                ready.touch()

    app = create_asgi_app()
    if prepare:
        prepare_app_to_serve(app)
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning",
        ssl_certfile=tls_cert, ssl_keyfile=tls_key, loop="none",
    )
    server = Server(config)
    # The Selector loop, as deployments serve (music_app/services/child_process.py): the Proactor loop's accept
    # loop stops for good when a client resets mid-accept (WinError 64), and the app then never answers again.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        runner.run(server.serve())
    if not server.started:
        sys.exit(3)  # As uvicorn.run: _ServedApp.start reports a start that never served.


def main() -> None:
    if sys.argv[1:2] == ["--serve-app"]:
        serve_args = argparse.ArgumentParser()
        serve_args.add_argument("--prepare", action="store_true")
        serve_args.add_argument("--tls-cert")
        serve_args.add_argument("--tls-key")
        options = serve_args.parse_args(sys.argv[3:])
        import music_app  # noqa: F401  The import a preloaded process does before it is told to serve.

        ready = sys.stdin.buffer.readline().decode("utf-8").strip()
        if ready:
            _serve_app(
                int(sys.argv[2]), prepare=options.prepare, tls_cert=options.tls_cert, tls_key=options.tls_key,
                ready=Path(ready),
            )
        return
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--smtp-port", type=int, required=True)
    parser.add_argument("--control-port", type=int, required=True)
    parser.add_argument("--worker-port", type=int)
    parser.add_argument("--playback-media", action="store_true")
    parser.add_argument("--mobile-layout-media", action="store_true")
    parser.add_argument("--extended-mobile-media", action="store_true")
    parser.add_argument("--android-handover-media", action="store_true")
    # HTTPS, as the public base URL says: a client that keeps Secure cookies only from a secure
    # origin (Android's WebView) can then sign in. The certificate is the caller's throwaway one.
    parser.add_argument("--tls-cert")
    parser.add_argument("--tls-key")
    parser.add_argument("--provider-port", type=int)
    # Two-step sign-in is on offer, as on a server that has its secrets key, and a listener has an account.
    parser.add_argument("--two-step", action="store_true")
    args = parser.parse_args()

    setup_database_url, runtime_database_url = resolve_isolated_database_urls()
    temp_root = Path(tempfile.mkdtemp(prefix="album-haven-phase7-e2e-"))
    database_lock = IsolatedDatabaseOwnershipLock(database_url=setup_database_url)
    state = CaptureState()
    database_owned = False
    created_servers: list[Any] = []
    started_servers: list[Any] = []
    served_apps: list[_ServedApp] = []
    original_failure: BaseException | None = None
    provider_service = None
    try:
        database_lock.acquire()
        database_owned = True
        smtp_server = _SMTPServer(("127.0.0.1", args.smtp_port), state)
        created_servers.append(smtp_server)
        control_server = _ControlServer(("127.0.0.1", args.control_port), state)
        created_servers.append(control_server)
        _configure_environment(
            temp_root,
            runtime_database_url,
            app_port=args.port,
            smtp_port=args.smtp_port,
            control_port=args.control_port,
            provider_port=args.provider_port,
            two_step=args.two_step,
        )
        (temp_root / "media").mkdir(parents=True, exist_ok=True)
        if args.mobile_layout_media or args.playback_media or args.android_handover_media:
            # These inventories seed tags their generated files don't carry, as the preloaded fixtures'
            # do (isolatedLibraryApp): a startup catch-up that re-reads the whole root would replace them.
            os.environ.setdefault("ALBUM_HAVEN_LIBRARY_CHANGE_CATCH_UP", "off")
        # Every suite owns its current normal Postgres root and inventory, even
        # when the auth-only suite intentionally has no playable media.
        playback_inventory = {}
        if args.mobile_layout_media:
            from mobileLayoutFixture import prepare_mobile_layout_media, seed_mobile_recent_history, seed_mobile_demo_loops, seed_mobile_demo_ratings
            playback_inventory = prepare_mobile_layout_media(temp_root / "media", extended=args.extended_mobile_media)
        elif args.playback_media:
            playback_inventory = prepare_settings_playback_media(temp_root / "media")
        elif args.android_handover_media:
            playback_inventory = prepare_android_handover_media(temp_root / "media")
        database_snapshot = DatabaseSnapshot(setup_database_url)
        file_snapshots = [
            FileSnapshot(temp_root / name, temp_root / "fixture-snapshot" / name) for name in ("media", "app-data")
        ]

        reset_report = ResetReport()

        def seed_fixture() -> None:
            """Seeds the emptied, migrated database and captures the rows every reset restores."""
            _bootstrap_owner(runtime_database_url)
            if args.two_step:
                _seed_listener(setup_database_url)
            persist_settings_playback_inventory(
                setup_database_url, temp_root / "media", playback_inventory,
                rebuild_relations=args.extended_mobile_media,
                include_missing_inventory=args.playback_media and not args.mobile_layout_media,
            )
            if args.mobile_layout_media:
                seed_mobile_demo_ratings(setup_database_url)
                if args.extended_mobile_media:
                    seed_mobile_demo_loops(runtime_database_url, playback_inventory, temp_root / "app-data")
            database_snapshot.capture()
            seed_current_history()

        def seed_current_history() -> None:
            # Played minutes ago: written at every reset, never restored from the capture.
            if args.mobile_layout_media:
                seed_mobile_recent_history(setup_database_url)

        def restore_fixture() -> str:
            files = sum(snapshot.restore() for snapshot in file_snapshots)
            try:
                tables = database_snapshot.restore()
            except SnapshotMismatch as error:
                reset_report.reseeded(str(error))
                reset_application_tables(setup_database_url)
                seed_bootstrap_owner_and_library(setup_database_url)
                seed_fixture()
                return f"{files} files restored, database seeded from scratch"
            reset_report.restored()
            seed_current_history()
            return f"{files} files and {tables} tables restored"

        prepare_isolated_database(setup_database_url, runtime_database_url)
        seed_fixture()
        for files in file_snapshots:
            files.capture()
        state.reset_fixture = lambda: _reset_served_fixture(served_apps, restore_fixture, state.reset_in_progress)
        state.database_action = lambda action: _database_action(
            setup_database_url, action
        )
        state.database_state = lambda: _database_state(setup_database_url)
        _start_thread(smtp_server, "album-haven-phase7-smtp")
        started_servers.append(smtp_server)

        if args.provider_port is not None:
            provider_service = ProviderFixtureService(
                args.provider_port or args.port + 4,
                prepare_settings_cover_specs(temp_root),
                cover_cache_database_url=setup_database_url,
                derivative_root=temp_root / "provider-artwork",
            )
            provider_service.start()

        # HTTPS when given the caller's throwaway certificate (Android's WebView keeps Secure cookies only then).
        tls = {"tls": (args.tls_cert, args.tls_key)} if args.tls_cert else {}
        served_apps.append(_ServedApp(args.port, "album-haven-phase7-app", prepare=True, **tls))
        if args.worker_port is not None:
            served_apps.append(_ServedApp(
                args.worker_port, "album-haven-phase7-secondary-worker", prepare=False, **tls,
            ))
        for served in served_apps:
            served.start()
        # Only now: Playwright begins once the first app answers, and a reset would stop the second while it starts.
        _start_thread(control_server, "album-haven-phase7-control")
        started_servers.append(control_server)
        print(
            f"Phase 7 production E2E app listening on http://127.0.0.1:{args.port}; "
            f"SMTP capture control on http://127.0.0.1:{args.control_port}"
            + (
                f"; secondary worker on http://127.0.0.1:{args.worker_port}"
                if args.worker_port is not None
                else ""
            ),
            flush=True,
        )
        try:
            while True:
                threading.Event().wait(0.5)
                serving = all(served.serving() for served in served_apps)
                if not serving and not state.reset_in_progress.is_set():
                    raise RuntimeError("The E2E app stopped serving.")
        except KeyboardInterrupt:
            pass
    except BaseException as exc:
        original_failure = exc
        raise
    finally:
        application_shutdown_proven = True
        capture_cleanup_failures: list[Exception] = []
        if provider_service is not None:
            try:
                provider_service.stop()
            except Exception as exc:
                capture_cleanup_failures.append(exc)
        capture_deadline = monotonic() + CAPTURE_HANDLER_DRAIN_TIMEOUT_SECONDS
        for server in created_servers:
            try:
                server.begin_shutdown()
            except Exception as exc:
                capture_cleanup_failures.append(exc)
        for served in reversed(served_apps):
            if not served.stop():
                application_shutdown_proven = False
        for server in reversed(created_servers):
            if server in started_servers:
                try:
                    server.shutdown()
                except Exception as exc:
                    capture_cleanup_failures.append(exc)
            try:
                server.server_close()
            except Exception as exc:
                capture_cleanup_failures.append(exc)
        for server in created_servers:
            try:
                if not server.drain_requests(capture_deadline - monotonic()):
                    raise TimeoutError("Capture request handlers did not stop within the shutdown budget.")
            except Exception as exc:
                capture_cleanup_failures.append(exc)
        if capture_cleanup_failures:
            application_shutdown_proven = False
        if not application_shutdown_proven:
            message = "Application or capture-server shutdown is unproven; database, fixture, and ownership retained."
            if capture_cleanup_failures:
                message += " " + "; ".join(repr(failure) for failure in capture_cleanup_failures)
            if original_failure is not None:
                original_failure.cleanup_failures = tuple(capture_cleanup_failures)
                print(message, file=sys.stderr, flush=True)
            else:
                cleanup_failure = RuntimeError(message)
                cleanup_failure.cleanup_failures = tuple(capture_cleanup_failures)
                raise cleanup_failure
        try:
            if database_owned and application_shutdown_proven:
                reset_application_tables(setup_database_url)
        finally:
            if application_shutdown_proven:
                if database_owned:
                    database_lock.release()
                shutil.rmtree(temp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
