from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from email.message import EmailMessage
from importlib import import_module, util
import ssl
from typing import Any

import pytest
from aiosmtplib.errors import SMTPDataError, SMTPRecipientRefused, SMTPRecipientsRefused, SMTPServerDisconnected

from music_app.services.auth_invitation_models import InvitationDelivery


MODULE = "music_app.services.auth_mail"
TOKEN = "reset +/=?&token value"


def test_auth_mail_contract_is_present():
    try:
        auth_mail = import_module(MODULE)
    except ModuleNotFoundError as exc:
        pytest.fail(f"Phase 7 authentication mail contract is not implemented: {exc}")

    assert callable(auth_mail.compose_welcome_email)
    assert callable(auth_mail.compose_password_reset_email)
    assert callable(auth_mail.compose_invitation_email)
    assert callable(auth_mail.send_auth_email)


@pytest.fixture
def auth_mail():
    if util.find_spec(MODULE) is None:
        pytest.skip("contract presence is covered by the dedicated RED test")
    return import_module(MODULE)


def _config(**overrides: Any) -> dict[str, Any]:
    config = {
        "public_base_url": "https://music.example.test/haven",
        "host": "smtp.example.test",
        "port": 587,
        "security": "starttls",
        "username": " smtp-user ",
        "password": " smtp-secret ",
        "sender_address": "album-haven@example.test",
        "sender_name": "Album Haven",
        "connect_timeout_seconds": 5,
        "command_timeout_seconds": 11,
    }
    config.update(overrides)
    return config


def _body_parts(message: EmailMessage) -> tuple[str, str]:
    text = message.get_body(preferencelist=("plain",))
    html = message.get_body(preferencelist=("html",))
    assert text is not None
    assert html is not None
    return text.get_content(), html.get_content()


def test_welcome_email_has_normal_login_link_and_never_contains_a_password_or_activation(
    auth_mail,
):
    message = auth_mail.compose_welcome_email(
        username="Rendref",
        recipient="rendref+music@example.test",
        config=_config(),
    )

    assert isinstance(message, EmailMessage)
    assert message["To"] == "rendref+music@example.test"
    assert message["From"] == "Album Haven <album-haven@example.test>"
    text, html = _body_parts(message)
    for body in (text, html):
        assert "Rendref" in body
        assert "https://music.example.test/haven/login" in body
        assert "password" not in body.casefold()
        assert "activat" not in body.casefold()


def test_reset_email_uses_a_purpose_bound_url_encoded_token_and_redacts_repr(
    auth_mail,
):
    message = auth_mail.compose_password_reset_email(
        username="Rendref",
        recipient="rendref+music@example.test",
        token=TOKEN,
        config=_config(),
    )

    assert message["To"] == "rendref+music@example.test"
    text, html = _body_parts(message)
    for body in (text, html):
        assert "Rendref" in body
        assert "purpose=password-reset" in body
        assert "token=reset%20%2B%2F%3D%3F%26token%20value" in body
        assert TOKEN not in body
    assert TOKEN not in repr(message)


def test_invitation_email_names_recipient_and_uses_expiring_purpose_bound_acceptance_url(
    auth_mail,
):
    delivery = InvitationDelivery(
        outbox_id=71,
        invitation_token_id=72,
        account_id=41,
        recipient="listener@example.test",
        username="listener.plus",
        raw_token="A" * 43,
        expires_at=datetime(2026, 9, 4, tzinfo=timezone.utc),
    )
    message = auth_mail.compose_invitation_email(
        delivery=delivery,
        config={
            "public_base_url": "https://example.test",
            "sender_address": "no-reply@example.test",
            "sender_name": "Album Haven",
        },
    )

    text, html = _body_parts(message)
    for body in (text, html):
        assert "listener.plus" in body
        assert "purpose=account-invitation" in body
        assert "token=" in body
        assert "2026-09-04" in body
        assert "password" not in body.casefold()
    assert delivery.raw_token not in repr(delivery)
    assert delivery.raw_token not in repr(message)


def test_invitation_composer_rejects_token_crlf_without_echoing_secret(auth_mail):
    secret = "opaque\r\nBcc: victim@example.test"
    delivery = InvitationDelivery(
        outbox_id=71,
        invitation_token_id=72,
        account_id=41,
        recipient="listener@example.test",
        username="listener.plus",
        raw_token=secret,
        expires_at=datetime(2026, 9, 4, tzinfo=timezone.utc),
    )

    with pytest.raises(ValueError) as caught:
        auth_mail.compose_invitation_email(delivery=delivery, config=_config())

    assert secret not in str(caught.value)


@pytest.mark.parametrize(
    ("composer", "kwargs", "secret"),
    [
        ("compose_welcome_email", {"username": "Rendref\r\nBcc: victim@example.test"}, "victim@example.test"),
        ("compose_welcome_email", {"recipient": "rendref@example.test\nBcc: victim@example.test"}, "victim@example.test"),
        ("compose_password_reset_email", {"token": "opaque\r\nBcc: victim@example.test"}, "opaque"),
    ],
)
def test_composers_reject_header_and_url_crlf_without_echoing_sensitive_input(
    auth_mail, composer, kwargs, secret
):
    arguments = {
        "username": "Rendref",
        "recipient": "rendref+music@example.test",
        "config": _config(),
    }
    if composer == "compose_password_reset_email":
        arguments["token"] = TOKEN
    arguments.update(kwargs)

    with pytest.raises(ValueError) as caught:
        getattr(auth_mail, composer)(**arguments)

    assert secret not in str(caught.value)


class FakeSMTP:
    instances: list["FakeSMTP"] = []
    send_error: BaseException | None = None
    send_result: Any = ({}, "ok")
    phase_errors: dict[str, BaseException] = {}

    def __init__(self, **kwargs: Any):
        self.kwargs = kwargs
        self.calls: list[tuple[str, Any]] = []
        type(self).instances.append(self)

    async def connect(self):
        self.calls.append(("connect", None))
        self._raise_for("connect")

    async def starttls(self, **kwargs: Any):
        self.calls.append(("starttls", kwargs))
        self._raise_for("starttls")

    async def login(self, username: str, password: str, **kwargs: Any):
        self.calls.append(("login", (username, password, kwargs)))
        self._raise_for("login")

    async def send_message(self, message: EmailMessage, **kwargs: Any):
        self.calls.append(("send_message", (message, kwargs)))
        self._raise_for("send")
        if self.send_error is not None:
            raise self.send_error
        return self.send_result

    async def quit(self, **kwargs: Any):
        self.calls.append(("quit", kwargs))
        self._raise_for("quit")

    def close(self):
        self.calls.append(("close", None))

    def _raise_for(self, phase: str):
        failure = self.phase_errors.get(phase)
        if failure is not None:
            raise failure


def _reset_fake(*, phase_errors: dict[str, BaseException] | None = None):
    FakeSMTP.instances.clear()
    FakeSMTP.send_error = None
    FakeSMTP.send_result = ({}, "ok")
    FakeSMTP.phase_errors = phase_errors or {}


def test_plaintext_loopback_does_not_auto_upgrade_when_relay_advertises_starttls(auth_mail):
    async def scenario():
        commands = []
        clients = set()

        async def relay(reader, writer):
            task = asyncio.current_task()
            clients.add(task)
            try:
                writer.write(b"220 local.test ESMTP\r\n")
                await writer.drain()
                while line := await reader.readline():
                    command = line.decode("ascii").strip()
                    commands.append(command)
                    if command.startswith("EHLO"):
                        writer.write(b"250-local.test\r\n250 STARTTLS\r\n")
                    elif command == "STARTTLS":
                        writer.write(b"454 TLS unavailable\r\n")
                    elif command == "DATA":
                        writer.write(b"354 End with dot\r\n")
                        await writer.drain()
                        while await reader.readline() not in (b".\r\n", b""):
                            pass
                        writer.write(b"250 queued\r\n")
                    elif command == "QUIT":
                        writer.write(b"221 bye\r\n")
                        await writer.drain()
                        break
                    else:
                        writer.write(b"250 ok\r\n")
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()
                clients.discard(task)

        server = await asyncio.start_server(relay, "127.0.0.1", 0)
        try:
            config = _config(
                security="plaintext", host="127.0.0.1",
                port=server.sockets[0].getsockname()[1],
                username=None, password=None,
                connect_timeout_seconds=1, command_timeout_seconds=1,
            )
            result = await asyncio.wait_for(
                auth_mail.send_auth_email(_welcome(auth_mail, config), config=config), 4,
            )
            assert result.delivered is True
            assert "STARTTLS" not in commands
            assert "DATA" in commands
        finally:
            server.close()
            await server.wait_closed()
            remaining = list(clients)
            for task in remaining:
                task.cancel()
            await asyncio.gather(*remaining, return_exceptions=True)
            assert not clients

    asyncio.run(scenario())


def _welcome(auth_mail, config: dict[str, Any]) -> EmailMessage:
    return auth_mail.compose_welcome_email(
        username="Rendref",
        recipient="rendref+music@example.test",
        config=config,
    )


@pytest.mark.parametrize("security", ["tls", "starttls"])
def test_send_uses_verified_tls_credentials_timeouts_and_clean_quit(auth_mail, security):
    _reset_fake()
    config = _config(security=security, port=465 if security == "tls" else 587)

    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=FakeSMTP
        )
    )

    smtp = FakeSMTP.instances[-1]
    context = smtp.kwargs["tls_context"]
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    expected_kwargs = {
        "hostname": "smtp.example.test",
        "port": config["port"],
        "use_tls": security == "tls",
        "tls_context": context,
        "timeout": 5,
    }
    if security == "starttls":
        expected_kwargs["start_tls"] = False
    assert smtp.kwargs == expected_kwargs
    names = [name for name, _ in smtp.calls]
    assert names == (["connect", "starttls", "login", "send_message", "quit"] if security == "starttls" else ["connect", "login", "send_message", "quit"])
    if security == "starttls":
        assert smtp.calls[1][1]["timeout"] == 11
    login = next(value for name, value in smtp.calls if name == "login")
    assert login == (" smtp-user ", " smtp-secret ", {"timeout": 11})
    sent = next(value for name, value in smtp.calls if name == "send_message")
    assert sent[1] == {"timeout": 11}
    assert result.delivered is True
    assert "smtp-secret" not in repr(result)


@pytest.mark.parametrize(
    ("failure", "reason"),
    [(ConnectionRefusedError("smtp-secret leaked"), "failed"), (TimeoutError("smtp-secret leaked"), "unknown")],
)
def test_send_returns_generic_failure_and_closes_after_refusal_or_timeout(
    auth_mail, failure, reason
):
    _reset_fake()
    FakeSMTP.send_error = failure
    config = _config()

    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=FakeSMTP
        )
    )

    smtp = FakeSMTP.instances[-1]
    names = [name for name, _ in smtp.calls]
    assert names[-2:] == ["quit", "close"]
    assert result.delivered is False
    assert result.reason == reason
    assert "smtp-secret" not in repr(result)
    assert "smtp-secret" not in str(result)


def test_send_classifies_returned_recipient_refusal_without_exposing_details(auth_mail):
    _reset_fake()
    FakeSMTP.send_result = (
        {"rendref+music@example.test": (550, "smtp-secret mailbox rejected")},
        "partial refusal",
    )
    config = _config()

    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=FakeSMTP
        )
    )

    assert result.delivered is False
    assert result.reason == "refused"
    assert "smtp-secret" not in repr(result)
    assert "smtp-secret" not in str(result)


def test_validated_plaintext_loopback_uses_no_tls_or_starttls(auth_mail):
    _reset_fake()
    config = _config(
        host="127.0.0.1",
        port=1025,
        security="plaintext",
        username=None,
        password=None,
    )

    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=FakeSMTP
        )
    )

    smtp = FakeSMTP.instances[-1]
    assert smtp.kwargs == {
        "hostname": "127.0.0.1",
        "port": 1025,
        "use_tls": False,
        "start_tls": False,
        "timeout": 5,
    }
    assert "starttls" not in [name for name, _ in smtp.calls]
    assert "login" not in [name for name, _ in smtp.calls]
    assert result.delivered is True


@pytest.mark.parametrize(
    "config",
    [
        _config(security="smtps-plus"),
        _config(security="plaintext", host="smtp.example.test"),
    ],
)
def test_send_fails_closed_on_invalid_transport_without_constructing_smtp(
    auth_mail, config
):
    calls = []

    def forbidden_factory(**kwargs):
        calls.append(kwargs)
        raise AssertionError("SMTP factory must not be called")

    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=forbidden_factory
        )
    )

    assert result.delivered is False
    assert result.reason == "invalid_config"
    assert calls == []


@pytest.mark.parametrize("phase", ["connect", "starttls", "login"])
def test_pre_send_timeout_is_definite_and_closes(auth_mail, phase):
    _reset_fake(phase_errors={phase: TimeoutError("timed out")})
    config = _config()

    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=FakeSMTP
        )
    )

    assert result == auth_mail.DeliveryResult(delivered=False, reason="timeout")
    assert FakeSMTP.instances[-1].calls[-1][0] == "close"


def test_factory_timeout_is_definite_without_a_connection_to_close(auth_mail):
    def timed_out_factory(**kwargs):
        raise TimeoutError("timed out")

    config = _config()
    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=timed_out_factory
        )
    )

    assert result == auth_mail.DeliveryResult(delivered=False, reason="timeout")


def test_send_timeout_is_ambiguous_and_closes(auth_mail):
    _reset_fake(phase_errors={"send": TimeoutError("timed out")})
    config = _config()

    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=FakeSMTP
        )
    )

    assert result == auth_mail.DeliveryResult(delivered=False, reason="unknown")
    assert FakeSMTP.instances[-1].calls[-1][0] == "close"


@pytest.mark.parametrize(
    "failure",
    [
        SMTPRecipientRefused(550, "mailbox rejected", "rendref@example.test"),
        SMTPRecipientsRefused(
            [SMTPRecipientRefused(550, "mailbox rejected", "rendref@example.test")]
        ),
    ],
)
def test_raised_aiosmtplib_recipient_refusal_is_generic_and_closes(
    auth_mail, failure
):
    _reset_fake(phase_errors={"send": failure})
    config = _config()

    result = asyncio.run(
        auth_mail.send_auth_email(
            _welcome(auth_mail, config), config=config, smtp_factory=FakeSMTP
        )
    )

    assert result == auth_mail.DeliveryResult(delivered=False, reason="refused")
    assert FakeSMTP.instances[-1].calls[-1][0] == "close"


@pytest.mark.parametrize("phase", ["connect", "starttls", "login", "send", "quit"])
def test_cancellation_at_every_async_phase_propagates_and_closes(auth_mail, phase):
    _reset_fake(phase_errors={phase: asyncio.CancelledError()})
    config = _config()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            auth_mail.send_auth_email(
                _welcome(auth_mail, config), config=config, smtp_factory=FakeSMTP
            )
        )

    assert FakeSMTP.instances[-1].calls[-1][0] == "close"


@pytest.mark.parametrize("failure_type", [ConnectionResetError, SMTPServerDisconnected])
@pytest.mark.parametrize("phase", ["connect", "starttls", "login", "send"])
def test_transport_loss_is_ambiguous_only_during_submission(auth_mail, failure_type, phase):
    from music_app.services.auth_mail_outbox_postgres import WelcomeClaim, _final_state

    _reset_fake(phase_errors={phase: failure_type("smtp-secret")})
    result = asyncio.run(auth_mail.send_auth_email(
        _welcome(auth_mail, _config()), config=_config(), smtp_factory=FakeSMTP,
    ))

    assert result == auth_mail.DeliveryResult(False, "unknown" if phase == "send" else "failed")
    assert FakeSMTP.instances[-1].calls[-1][0] == "close"
    assert "smtp-secret" not in repr(result)
    now = datetime(2026, 9, 8, tzinfo=timezone.utc)
    state, _, next_attempt = _final_state(WelcomeClaim(91, 41, "owner", "owner@example.test", 1, now), result, now)
    if phase == "send":
        assert state == "unknown"
        assert next_attempt is None
    else:
        assert state == "failed"
        assert next_attempt is not None


def test_lost_acceptance_after_real_smtp_data_write_is_not_retryable(auth_mail):
    from aiosmtplib.protocol import SMTPProtocol

    _reset_fake()
    written = []

    class SubmittedSMTP(FakeSMTP):
        async def send_message(self, message, **kwargs):
            protocol = SMTPProtocol()
            loop = asyncio.get_running_loop()

            class Transport(asyncio.Transport):
                def get_extra_info(self, name, default=None):
                    return default

                def is_closing(self):
                    return False

                def write(self, payload):
                    written.append(payload)
                    if payload == b"DATA\r\n":
                        loop.call_soon(protocol.data_received, b"354 Send data\r\n")
                    else:
                        loop.call_soon(protocol.connection_lost, None)

            protocol.connection_made(Transport())
            await protocol.execute_data_command(message.as_bytes(), timeout=1)

    result = asyncio.run(auth_mail.send_auth_email(
        _welcome(auth_mail, _config()), config=_config(), smtp_factory=SubmittedSMTP,
    ))

    assert len(written) == 2
    assert written[0] == b"DATA\r\n"
    assert written[1].endswith(b"\r\n.\r\n")
    assert result == auth_mail.DeliveryResult(False, "unknown")
    assert SubmittedSMTP.instances[-1].calls[-1][0] == "close"


def test_explicit_smtp_data_rejection_remains_known_failure(auth_mail):
    _reset_fake(phase_errors={"send": SMTPDataError(554, "smtp-secret rejected")})

    result = asyncio.run(auth_mail.send_auth_email(
        _welcome(auth_mail, _config()), config=_config(), smtp_factory=FakeSMTP,
    ))

    assert result == auth_mail.DeliveryResult(False, "failed")
    assert "smtp-secret" not in repr(result)


@pytest.mark.parametrize(("kind", "detail", "says"), [
    ("new_device", "Android", "Your account was used to sign in on a new device: Android."),
    ("password_changed", "Windows", "The password of your account was changed on this device: Windows."),
    ("administrator_changed", "member.one", "The administrator permissions of member.one were changed."),
])
def test_a_security_notice_says_what_when_and_what_to_do_without_a_link(auth_mail, kind, detail, says):
    from music_app.services.security_notices import SecurityNotice, SecurityNoticeKind

    message = auth_mail.compose_security_notice(
        username="member.one", recipient="member@example.test", config=_config(),
        notice=SecurityNotice(SecurityNoticeKind(kind), detail, datetime(2026, 12, 6, 7, 5, tzinfo=timezone.utc)),
    )

    for body in _body_parts(message):
        assert says in body
        assert "Time: December 6, 2026 at 07:05 UTC." in body
        assert "If you did not, " in body
        assert "http" not in body and "token" not in body
