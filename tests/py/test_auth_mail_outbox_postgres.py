from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from importlib import import_module, util
from threading import Event
from types import SimpleNamespace

import pytest

from music_app.services.auth_invitation_models import (
    INVITATION_DB_PURPOSE,
    INVITATION_MESSAGE_CATEGORY,
    InvitationDelivery,
)
from music_app.services.auth_tokens import hash_opaque_token


MODULE = "music_app.services.auth_mail_outbox_postgres"
NOW = datetime(2026, 8, 31, 12, 0, tzinfo=timezone.utc)


def test_welcome_outbox_contract_is_present():
    assert util.find_spec(MODULE) is not None


@pytest.fixture
def outbox():
    if util.find_spec(MODULE) is None:
        pytest.skip("presence test covers the RED contract")
    return import_module(MODULE)


class Cursor:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def fetchall(self):
        return list(self.rows)


class Transaction:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        self.connection.events.append("transaction:enter")

    def __exit__(self, exc_type, exc, tb):
        self.connection.events.append(
            "transaction:rollback" if exc_type else "transaction:commit"
        )


class Connection:
    def __init__(
        self,
        *,
        claim_rows=(),
        finalize_rows=(),
        stale_rows=(),
        invitation_candidate_rows=None,
        invitation_account_rows=None,
        invitation_token_rows=None,
        invitation_outbox_rows=None,
    ):
        self.claim_rows = list(claim_rows)
        self.finalize_rows = list(finalize_rows)
        self.stale_rows = list(stale_rows)
        self.invitation_candidate_rows = list(
            claim_rows if invitation_candidate_rows is None else invitation_candidate_rows
        )
        self.invitation_account_rows = list(
            claim_rows if invitation_account_rows is None else invitation_account_rows
        )
        self.invitation_token_rows = list(
            claim_rows if invitation_token_rows is None else invitation_token_rows
        )
        self.invitation_outbox_rows = list(
            claim_rows if invitation_outbox_rows is None else invitation_outbox_rows
        )
        self.operations = []
        self.events = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def transaction(self):
        return Transaction(self)

    def execute(self, sql, params=None):
        normalized = " ".join(sql.casefold().split())
        self.operations.append((normalized, params))
        if "set delivery_status = 'unknown'" in normalized:
            return Cursor(self.stale_rows)
        if (
            "from app.mail_outbox outbox" in normalized
            and "join app.account_invitation_tokens invitation" in normalized
            and "for update" not in normalized
        ):
            return Cursor(self.invitation_candidate_rows)
        if "from app.accounts account" in normalized and "for update" in normalized:
            return Cursor(self.invitation_account_rows)
        if (
            "from app.account_invitation_tokens invitation" in normalized
            and "for update" in normalized
        ):
            return Cursor(self.invitation_token_rows)
        if "from app.mail_outbox outbox" in normalized and "for update" in normalized:
            return Cursor(self.invitation_outbox_rows)
        if normalized.startswith("update app.mail_outbox") and "returning id" in normalized:
            return Cursor(({"id": 71},))
        if "from app.mail_outbox" in normalized and "join app.accounts" in normalized:
            return Cursor(self.claim_rows)
        if "from app.mail_outbox" in normalized and "join app.accounts" not in normalized:
            return Cursor(self.finalize_rows)
        return Cursor()


def _service(outbox, connection):
    return outbox.PostgresWelcomeOutboxService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@localhost/db"},
        connect=lambda _url: connection,
        now=lambda: NOW,
    )


def _reset_service(outbox, connection):
    return outbox.PostgresPasswordResetOutboxService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@localhost/db"},
        connect=lambda _url: connection,
        now=lambda: NOW,
    )


def _invitation_service(outbox, connection):
    return outbox.PostgresInvitationOutboxService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app@localhost/db"},
        connect=lambda _url: connection,
        now=lambda: NOW,
    )


def _invitation_delivery(raw_token="A" * 43, **overrides):
    payload = {
        "outbox_id": 71,
        "invitation_token_id": 72,
        "account_id": 41,
        "recipient": "listener@example.test",
        "username": "listener.plus",
        "raw_token": raw_token,
        "expires_at": NOW + timedelta(days=3),
    }
    payload.update(overrides)
    return InvitationDelivery(**payload)


def _invitation_claim_row(**overrides):
    row = {
        "outbox_id": 71,
        "outbox_account_id": 41,
        "invitation_token_id": 72,
        "invitation_account_id": 41,
        "account_id": 41,
        "username_display": "listener.plus",
        "contact_email": "listener@example.test",
        "token_hash": hash_opaque_token("A" * 43),
        "expires_at": NOW + timedelta(days=3),
    }
    row.update(overrides)
    return row


def _claim_row(**overrides):
    row = {
        "id": 91,
        "account_id": 41,
        "username_display": "Rendref",
        "contact_email": "Rendref+owner@example.test",
        "attempt_count": 0,
    }
    row.update(overrides)
    return row


@pytest.mark.parametrize("category", ["welcome", "password_reset", "invitation"])
@pytest.mark.parametrize("blocked_stage", ["claim", "finalize"])
def test_mail_delivery_keeps_event_loop_responsive_during_database_work(
    outbox, category, blocked_stage,
):
    from music_app.services.auth_password_reset_request_postgres import PasswordResetDelivery

    invitation = _invitation_delivery()
    delivery = {
        "welcome": invitation.outbox_id,
        "password_reset": PasswordResetDelivery(
            invitation.outbox_id, invitation.account_id,
            invitation.recipient, invitation.raw_token,
        ),
        "invitation": invitation,
    }[category]
    claim = SimpleNamespace(
        outbox_id=invitation.outbox_id,
        invitation_token_id=invitation.invitation_token_id,
        account_id=invitation.account_id,
        username=invitation.username,
        recipient=invitation.recipient,
        expires_at=invitation.expires_at,
        notice=None,
    )
    sent = outbox.DeliveryResult(True, "delivered")
    calls = []

    async def scenario():
        loop = asyncio.get_running_loop()
        heartbeat = asyncio.Event()
        entered = Event()
        release = Event()
        completed = Event()
        progress_while_blocked = []

        def record_progress():
            progress_while_blocked.append(entered.is_set() and not completed.is_set())
            release.set()
            heartbeat.set()

        def block_database_work():
            entered.set()
            loop.call_soon_threadsafe(record_progress)
            try:
                # Only a deadlock guard; the assertion checks event ordering, not elapsed time.
                release.wait(5.0)
            finally:
                completed.set()

        def claim_delivery(received):
            assert received is delivery
            calls.append("claim")
            if blocked_stage == "claim":
                block_database_work()
            return claim

        def finalize_delivery(received, result):
            assert received is claim
            assert result is sent
            calls.append("finalize")
            if blocked_stage == "finalize":
                block_database_work()

        def composer(**_kwargs):
            calls.append("compose")
            return "message"

        async def sender(message, *, config):
            assert asyncio.get_running_loop() is loop
            assert message == "message"
            calls.append("send")
            return sent

        repository = SimpleNamespace(**{
            f"claim_{category}": claim_delivery,
            f"finalize_{category}": finalize_delivery,
        })
        task = asyncio.create_task(getattr(outbox, f"deliver_{category}")(
            delivery,
            config={"public_base_url": "https://music.example.test"},
            repository=repository,
            composer=composer,
            sender=sender,
        ))
        try:
            await asyncio.wait_for(heartbeat.wait(), timeout=10.0)
            assert await asyncio.wait_for(task, timeout=5.0) is sent
            assert progress_while_blocked == [True]
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5.0)

    asyncio.run(scenario())
    assert calls == ["claim", "compose", "send", "finalize"]


def test_a_security_notice_is_sent_with_its_own_text_and_never_a_day_late(outbox):
    connection = Connection(claim_rows=(_claim_row(
        notice_kind="new_device", notice_detail="Android", created_at=NOW),), finalize_rows=({"id": 91},))
    service = _service(outbox, connection)
    messages = []

    async def sender(message, *, config):
        messages.append(message)
        return outbox.DeliveryResult(True, "delivered")

    asyncio.run(outbox.deliver_welcome(91, config={"sender_address": "album-haven@example.test", "sender_name": "Album Haven"}, repository=service, sender=sender))
    service.list_due_welcome_ids(limit=5)

    assert messages[0]["Subject"] == "New sign-in to Album Haven"
    due, params = connection.operations[-1]
    assert "message_category = 'security_notice' and created_at > %s" in due
    assert params[0] == NOW - timedelta(days=1)


def test_claim_is_short_locked_eligible_and_secret_free(outbox):
    connection = Connection(claim_rows=(_claim_row(),))

    claim = _service(outbox, connection).claim_welcome(91)

    assert claim.outbox_id == 91
    assert claim.account_id == 41
    assert claim.username == "Rendref"
    assert claim.recipient == "Rendref+owner@example.test"
    assert claim.attempt_count == 1
    assert connection.events == ["transaction:enter", "transaction:commit"]
    select = next(sql for sql, _ in connection.operations if "join app.accounts" in sql)
    assert "message_category in ('welcome', 'security_notice')" in select
    assert "delivery_status in ('pending', 'failed')" in select
    assert "attempt_count <" in select
    assert "from app.mail_outbox outbox" in select
    assert "for update of outbox skip locked" in select
    update = next(sql for sql, _ in connection.operations if sql.startswith("update app.mail_outbox"))
    assert "delivery_status = 'sending'" in update
    rendered = repr(claim) + repr(connection.operations)
    for forbidden in ("password", "encoded_hash", "reset_token", "smtp-secret"):
        assert forbidden not in rendered


def test_ineligible_or_concurrently_claimed_welcome_returns_none(outbox):
    connection = Connection(claim_rows=())
    assert _service(outbox, connection).claim_welcome(91) is None
    assert not any(
        "set delivery_status = 'sending'" in sql
        for sql, _ in connection.operations
    )


def test_claim_reconciles_expired_sending_lease_as_unknown_before_selection(outbox):
    connection = Connection(claim_rows=(), stale_rows=({"id": 91},))

    outcome = _service(outbox, connection).claim_welcome(91)

    assert isinstance(outcome, outbox.AmbiguousWelcomeClaim)
    assert outcome.outbox_id == 91

    stale_update = next(
        (sql, params)
        for sql, params in connection.operations
        if sql.startswith("update app.mail_outbox")
    )
    assert "delivery_status = 'unknown'" in stale_update[0]
    assert "delivery_status = 'sending'" in stale_update[0]
    assert "claimed_at <=" in stale_update[0]
    assert stale_update[1][0] == 91


def test_delivery_returns_unknown_when_stale_send_is_reconciled(outbox):
    class Repository:
        def claim_welcome(self, _outbox_id):
            return outbox.AmbiguousWelcomeClaim(outbox_id=91)

        def finalize_welcome(self, _claim, _result):
            raise AssertionError("an ambiguous prior send must not be finalized or retried")

    result = asyncio.run(
        outbox.deliver_welcome(
            91,
            config={"public_base_url": "https://music.example.test"},
            repository=Repository(),
        )
    )

    assert result == outbox.DeliveryResult(delivered=False, reason="unknown")


@pytest.mark.parametrize(
    ("reason", "status", "has_retry"),
    [
        ("delivered", "sent", False),
        ("unknown", "unknown", False),
        ("timeout", "failed", True),
        ("failed", "failed", True),
        ("refused", "failed", False),
        ("invalid_config", "failed", False),
    ],
)
def test_finalize_maps_delivery_outcome_without_retrying_ambiguous_send(
    outbox, reason, status, has_retry
):
    connection = Connection(finalize_rows=({"id": 91},))
    service = _service(outbox, connection)
    claim = outbox.WelcomeClaim(
        outbox_id=91,
        account_id=41,
        username="Rendref",
        recipient="Rendref+owner@example.test",
        attempt_count=1,
        claimed_at=NOW,
    )

    service.finalize_welcome(
        claim,
        SimpleNamespace(delivered=(reason == "delivered"), reason=reason),
    )

    update = [item for item in connection.operations if item[0].startswith("update app.mail_outbox")][-1]
    assert status in update[1]
    next_attempt = update[1][2]
    assert (next_attempt is not None) is has_retry
    assert "smtp-secret" not in repr(connection.operations)


def test_fifth_attempt_is_terminal_even_for_retryable_failure(outbox):
    connection = Connection(finalize_rows=({"id": 91},))
    claim = outbox.WelcomeClaim(91, 41, "Rendref", "owner@example.test", 5, NOW)

    _service(outbox, connection).finalize_welcome(
        claim, SimpleNamespace(delivered=False, reason="timeout")
    )

    update = [item for item in connection.operations if item[0].startswith("update app.mail_outbox")][-1]
    assert update[1][2] is None


def test_delivery_composes_and_sends_only_after_claim_transaction_commits(outbox):
    events = []
    claim = outbox.WelcomeClaim(91, 41, "Rendref", "owner@example.test", 1, NOW)

    class Repository:
        def claim_welcome(self, outbox_id):
            assert outbox_id == 91
            events.extend(("claim", "claim:commit"))
            return claim

        def finalize_welcome(self, received, result):
            assert received is claim
            events.append(("finalize", result.reason))

    def composer(**kwargs):
        events.append(("compose", kwargs["username"], kwargs["recipient"]))
        return "safe-message"

    async def sender(message, *, config):
        assert message == "safe-message"
        events.append("send")
        return outbox.DeliveryResult(delivered=True, reason="delivered")

    result = asyncio.run(
        outbox.deliver_welcome(
            91,
            config={"public_base_url": "https://music.example.test"},
            repository=Repository(),
            composer=composer,
            sender=sender,
        )
    )

    assert result.delivered is True
    assert events == [
        "claim",
        "claim:commit",
        ("compose", "Rendref", "owner@example.test"),
        "send",
        ("finalize", "delivered"),
    ]


def test_delivery_is_non_gating_when_transport_raises(outbox):
    claim = outbox.WelcomeClaim(91, 41, "Rendref", "owner@example.test", 1, NOW)
    finalized = []

    class Repository:
        def claim_welcome(self, _outbox_id):
            return claim

        def finalize_welcome(self, _claim, result):
            finalized.append(result)

    async def broken_sender(_message, *, config):
        raise RuntimeError("smtp-secret")

    result = asyncio.run(
        outbox.deliver_welcome(
            91,
            config={"public_base_url": "https://music.example.test"},
            repository=Repository(),
            composer=lambda **_kwargs: "safe-message",
            sender=broken_sender,
        )
    )

    assert result.delivered is False
    assert result.reason == "failed"
    assert finalized[-1].reason == "failed"
    assert "smtp-secret" not in repr(result)


def test_password_reset_delivery_claims_matching_active_token_and_finalizes_once(outbox):
    from music_app.services.auth_password_reset_request_postgres import (
        PasswordResetDelivery,
    )

    events = []
    delivery = PasswordResetDelivery(81, 41, "member@example.test", "r" * 43)
    claim = outbox.PasswordResetClaim(
        outbox_id=81,
        account_id=41,
        username="member.one",
        recipient="member@example.test",
        attempt_count=1,
        claimed_at=NOW,
    )

    class Repository:
        def claim_password_reset(self, received):
            assert received is delivery
            events.append("claim")
            return claim

        def finalize_password_reset(self, received, result):
            assert received is claim
            events.append(("finalize", result.reason))

    def composer(**kwargs):
        assert kwargs["username"] == "member.one"
        assert kwargs["recipient"] == "member@example.test"
        assert kwargs["token"] == "r" * 43
        events.append("compose")
        return "message"

    async def sender(message, *, config):
        assert message == "message"
        events.append("send")
        return outbox.DeliveryResult(True, "delivered")

    result = asyncio.run(
        outbox.deliver_password_reset(
            delivery,
            config={"public_base_url": "https://music.example.test"},
            repository=Repository(),
            composer=composer,
            sender=sender,
        )
    )

    assert result.delivered is True
    assert events == ["claim", "compose", "send", ("finalize", "delivered")]
    assert "r" * 43 not in repr(claim)


def test_password_reset_repository_claim_requires_matching_active_digest_and_is_not_retryable(outbox):
    from music_app.services.auth_password_reset_request_postgres import (
        PasswordResetDelivery,
    )

    connection = Connection(claim_rows=(_claim_row(id=81, username_display="member.one",
        expires_at=NOW + timedelta(minutes=15)),))
    delivery = PasswordResetDelivery(81, 41, "Rendref+owner@example.test", "s" * 43)

    claim = _reset_service(outbox, connection).claim_password_reset(delivery)

    assert claim.outbox_id == 81
    select, params = next(
        item for item in connection.operations
        if "join app.password_reset_tokens" in item[0]
    )
    assert "message_category = 'password_reset'" in select
    assert "delivery_status = 'pending'" in select
    assert "attempt_count = 0" in select
    assert "credential_version" in select
    assert "consumed_at is null" in select and "revoked_at is null" in select
    assert "token_hash = %s" in select
    assert "s" * 43 not in repr(params)
    assert any("delivery_status = 'sending'" in sql for sql, _ in connection.operations)

    final_connection = Connection(finalize_rows=({"id": 81},))
    _reset_service(outbox, final_connection).finalize_password_reset(
        claim,
        outbox.DeliveryResult(False, "timeout"),
    )
    update_params = [
        params for sql, params in final_connection.operations
        if sql.startswith("update app.mail_outbox")
    ][-1]
    assert update_params[0] == "failed"
    assert not any(value is not None for value in update_params[1:2])


def test_password_reset_claim_locks_account_before_reading_token_eligibility(outbox):
    from music_app.services.auth_password_reset_request_postgres import PasswordResetDelivery
    connection = Connection(claim_rows=(_claim_row(id=81,
        expires_at=NOW + timedelta(minutes=15)),))
    delivery = PasswordResetDelivery(81, 41, "Rendref+owner@example.test", "s" * 43)
    assert _reset_service(outbox, connection).claim_password_reset(delivery) is not None
    statements = [sql for sql, _params in connection.operations]
    account_lock = next(i for i, sql in enumerate(statements)
        if "from app.accounts account" in sql and "for update of account" in sql)
    token_check = next(i for i, sql in enumerate(statements) if "join app.password_reset_tokens" in sql)
    assert account_lock < token_check


def test_password_reset_claim_reconciles_expired_sending_lease_as_unknown(outbox):
    from music_app.services.auth_password_reset_request_postgres import (
        PasswordResetDelivery,
    )

    raw_token = "A" * 43
    delivery = PasswordResetDelivery(81, 41, "member@example.test", raw_token)
    connection = Connection(stale_rows=({"id": 81},))

    outcome = _reset_service(outbox, connection).claim_password_reset(delivery)

    assert type(outcome).__name__ == "AmbiguousPasswordResetClaim"
    assert getattr(outcome, "outbox_id", None) == 81
    stale_sql, stale_params = next(
        (sql, params)
        for sql, params in connection.operations
        if "set delivery_status = 'unknown'" in sql
    )
    assert "message_category = 'password_reset'" in stale_sql
    assert "delivery_status = %s" in stale_sql
    assert "sending" in stale_params
    assert "claimed_at <=" in stale_sql
    assert "next_attempt_at = null" in stale_sql
    assert 81 in stale_params
    assert raw_token not in repr(connection.operations)
    assert raw_token not in repr(outcome)


def test_password_reset_delivery_does_not_retry_reconciled_sending_claim(outbox):
    from music_app.services.auth_password_reset_request_postgres import (
        PasswordResetDelivery,
    )

    raw_token = "A" * 43
    delivery = PasswordResetDelivery(81, 41, "member@example.test", raw_token)
    connection = Connection(stale_rows=({"id": 81},))

    result = asyncio.run(
        outbox.deliver_password_reset(
            delivery,
            config={"public_base_url": "https://music.example.test"},
            repository=_reset_service(outbox, connection),
            composer=lambda **_kwargs: (_ for _ in ()).throw(
                AssertionError("an ambiguous reset send must not be composed again")
            ),
            sender=lambda _message, *, config: (_ for _ in ()).throw(
                AssertionError("an ambiguous reset send must not be retried")
            ),
        )
    )

    assert result == outbox.DeliveryResult(False, "unknown")
    assert raw_token not in repr(connection.operations)


def test_invitation_delivery_claims_matching_active_token_and_finalizes_once(outbox):
    events = []
    delivery = _invitation_delivery()
    claim = outbox.InvitationClaim(
        outbox_id=71,
        invitation_token_id=72,
        account_id=41,
        username="listener.plus",
        recipient="listener@example.test",
        expires_at=NOW + timedelta(days=3),
        attempt_count=1,
        claimed_at=NOW,
    )

    class Repository:
        def claim_invitation(self, received):
            assert received is delivery
            events.append("claim")
            return claim

        def finalize_invitation(self, received, result):
            assert received is claim
            events.append(("finalize", result.reason))

    def composer(**kwargs):
        bound_delivery = kwargs["delivery"]
        assert bound_delivery is not delivery
        assert bound_delivery == InvitationDelivery(
            outbox_id=claim.outbox_id,
            invitation_token_id=claim.invitation_token_id,
            account_id=claim.account_id,
            recipient=claim.recipient,
            username=claim.username,
            raw_token=delivery.raw_token,
            expires_at=claim.expires_at,
        )
        assert kwargs["config"] == {
            "public_base_url": "https://music.example.test"
        }
        events.append("compose")
        return "message"

    async def sender(message, *, config):
        assert message == "message"
        events.append("send")
        return outbox.DeliveryResult(True, "delivered")

    result = asyncio.run(
        outbox.deliver_invitation(
            delivery,
            config={"public_base_url": "https://music.example.test"},
            repository=Repository(),
            composer=composer,
            sender=sender,
        )
    )

    assert result == outbox.DeliveryResult(True, "delivered")
    assert events == ["claim", "compose", "send", ("finalize", "delivered")]
    assert delivery.raw_token not in repr(claim)


def test_invitation_repository_claim_requires_matching_pending_token_and_account(outbox):
    delivery = _invitation_delivery()
    connection = Connection(claim_rows=(_invitation_claim_row(),))

    claim = _invitation_service(outbox, connection).claim_invitation(delivery)

    assert claim.outbox_id == 71
    assert claim.account_id == 41
    assert claim.invitation_token_id == 72
    assert claim.username == "listener.plus"
    assert claim.recipient == "listener@example.test"
    assert claim.expires_at == NOW + timedelta(days=3)
    select, params = next(
        item for item in connection.operations
        if "join app.account_invitation_tokens" in item[0]
    )
    assert "outbox.invitation_token_id" in select
    assert "delivery_status = 'pending'" in select
    assert "left join app.account_credentials" in select
    assert "credential.account_id is null" in select
    assert "invitation.consumed_at is null" in select
    assert "invitation.revoked_at is null" in select
    assert "invitation.expires_at >" in select
    assert "account.is_active is true" in select
    assert "account.disabled_at is null" in select
    assert INVITATION_MESSAGE_CATEGORY in params
    assert INVITATION_DB_PURPOSE in params
    assert delivery.raw_token not in repr(params)
    assert any(
        "delivery_status = 'sending'" in sql
        for sql, _ in connection.operations
    )


def test_invitation_claim_reconciles_expired_sending_lease_as_unknown(outbox):
    raw_token = "A" * 43
    delivery = _invitation_delivery(raw_token=raw_token)
    connection = Connection(stale_rows=({"id": 71},))

    outcome = _invitation_service(outbox, connection).claim_invitation(delivery)

    assert type(outcome).__name__ == "AmbiguousInvitationClaim"
    assert getattr(outcome, "outbox_id", None) == 71
    stale_sql, stale_params = next(
        (sql, params)
        for sql, params in connection.operations
        if "set delivery_status = 'unknown'" in sql
    )
    assert "message_category = %s" in stale_sql
    assert INVITATION_MESSAGE_CATEGORY in stale_params
    assert "delivery_status = %s" in stale_sql
    assert "sending" in stale_params
    assert "claimed_at <=" in stale_sql
    assert "next_attempt_at = null" in stale_sql
    assert 71 in stale_params
    assert raw_token not in repr(connection.operations)
    assert raw_token not in repr(outcome)


def test_invitation_delivery_does_not_retry_reconciled_sending_claim(outbox):
    raw_token = "A" * 43
    delivery = _invitation_delivery(raw_token=raw_token)
    connection = Connection(stale_rows=({"id": 71},))

    result = asyncio.run(
        outbox.deliver_invitation(
            delivery,
            config={"public_base_url": "https://music.example.test"},
            repository=_invitation_service(outbox, connection),
            composer=lambda **_kwargs: (_ for _ in ()).throw(
                AssertionError("an ambiguous invitation send must not be composed again")
            ),
            sender=lambda _message, *, config: (_ for _ in ()).throw(
                AssertionError("an ambiguous invitation send must not be retried")
            ),
        )
    )

    assert result == outbox.DeliveryResult(False, "unknown")
    assert raw_token not in repr(connection.operations)


def test_invitation_claim_locks_account_then_invitation_then_outbox_before_single_update(
    outbox,
):
    row = _invitation_claim_row()
    connection = Connection(
        invitation_candidate_rows=(row,),
        invitation_account_rows=(row,),
        invitation_token_rows=(row,),
        invitation_outbox_rows=(row,),
    )

    claim = _invitation_service(outbox, connection).claim_invitation(
        _invitation_delivery()
    )

    assert claim is not None
    statements = [sql for sql, _params in connection.operations]
    candidate_index = next(
        index
        for index, sql in enumerate(statements)
        if "from app.mail_outbox outbox" in sql
        and "join app.account_invitation_tokens invitation" in sql
        and "for update" not in sql
    )
    account_index = next(
        index
        for index, sql in enumerate(statements)
        if "from app.accounts account" in sql and "for update" in sql
    )
    invitation_index = next(
        index
        for index, sql in enumerate(statements)
        if "from app.account_invitation_tokens invitation" in sql
        and "for update" in sql
    )
    outbox_index = next(
        index
        for index, sql in enumerate(statements)
        if "from app.mail_outbox outbox" in sql
        and "for update" in sql
        and index != candidate_index
    )
    update_indexes = [
        index
        for index, sql in enumerate(statements)
        if sql.startswith("update app.mail_outbox")
        and "delivery_status = 'sending'" in sql
    ]

    assert candidate_index < account_index < invitation_index < outbox_index
    assert outbox_index < update_indexes[0]
    assert len(update_indexes) == 1
    account_phase = " ".join(statements[account_index:invitation_index])
    assert "account.is_active is true" in account_phase
    assert "account.disabled_at is null" in account_phase
    assert "app.account_credentials" in account_phase
    invitation_sql = statements[invitation_index]
    assert "invitation.purpose = %s" in invitation_sql
    assert "invitation.token_hash = %s" in invitation_sql
    assert "invitation.consumed_at is null" in invitation_sql
    assert "invitation.revoked_at is null" in invitation_sql
    assert "invitation.expires_at >" in invitation_sql
    outbox_sql = statements[outbox_index]
    assert "outbox.message_category = %s" in outbox_sql
    assert "outbox.delivery_status = 'pending'" in outbox_sql
    assert "outbox.attempt_count = 0" in outbox_sql
    assert "outbox.account_id = %s" in outbox_sql
    assert "outbox.invitation_token_id = %s" in outbox_sql
    update_sql = statements[update_indexes[0]]
    assert "delivery_status = 'pending'" in update_sql
    assert "attempt_count = 0" in update_sql
    assert "returning id" in update_sql


@pytest.mark.parametrize(
    ("field", "mismatch"),
    (
        ("account_id", 42),
        ("recipient", "other@example.test"),
        ("username", "other.listener"),
        ("expires_at", NOW + timedelta(days=4)),
    ),
)
def test_invitation_repository_rejects_delivery_metadata_not_bound_to_database(
    outbox, field, mismatch
):
    connection = Connection(claim_rows=(_invitation_claim_row(),))
    delivery = _invitation_delivery(**{field: mismatch})

    claim = _invitation_service(outbox, connection).claim_invitation(delivery)

    assert claim is None
    assert not any(
        "delivery_status = 'sending'" in sql
        for sql, _ in connection.operations
    )


def test_invitation_repository_rejects_mismatched_outbox_account_linkage(outbox):
    connection = Connection(
        claim_rows=(_invitation_claim_row(outbox_account_id=42),)
    )

    claim = _invitation_service(outbox, connection).claim_invitation(
        _invitation_delivery()
    )

    assert claim is None
    assert not any(
        "delivery_status = 'sending'" in sql
        for sql, _ in connection.operations
    )


def test_invitation_repository_rejects_mismatched_raw_token_without_claiming(outbox):
    connection = Connection(claim_rows=(_invitation_claim_row(),))
    delivery = _invitation_delivery(raw_token="B" * 43)

    claim = _invitation_service(outbox, connection).claim_invitation(delivery)

    assert claim is None
    assert delivery.raw_token not in repr(connection.operations)
    assert not any(
        "delivery_status = 'sending'" in sql
        for sql, _ in connection.operations
    )


@pytest.mark.parametrize(
    "ineligible_state",
    ["revoked", "consumed", "expired", "disabled", "credential_present"],
)
def test_invitation_repository_returns_none_for_every_ineligible_state(
    outbox, ineligible_state
):
    connection = Connection(claim_rows=())

    assert _invitation_service(outbox, connection).claim_invitation(
        _invitation_delivery()
    ) is None
    select = next(
        sql for sql, _ in connection.operations
        if "join app.account_invitation_tokens" in sql
    )
    required_predicate = {
        "revoked": "invitation.revoked_at is null",
        "consumed": "invitation.consumed_at is null",
        "expired": "invitation.expires_at >",
        "disabled": "account.disabled_at is null",
        "credential_present": "credential.account_id is null",
    }[ineligible_state]
    assert required_predicate in select
    assert not any(
        "delivery_status = 'sending'" in sql
        for sql, _ in connection.operations
    )


@pytest.mark.parametrize(
    ("reason", "status"),
    [
        ("delivered", "sent"),
        ("unknown", "unknown"),
        ("timeout", "failed"),
        ("failed", "failed"),
        ("refused", "failed"),
        ("invalid_config", "failed"),
    ],
)
def test_invitation_finalize_maps_delivery_outcome_without_retry(
    outbox, reason, status
):
    connection = Connection(finalize_rows=({"id": 71},))
    claim = outbox.InvitationClaim(
        outbox_id=71,
        invitation_token_id=72,
        account_id=41,
        username="listener.plus",
        recipient="listener@example.test",
        expires_at=NOW + timedelta(days=3),
        attempt_count=1,
        claimed_at=NOW,
    )

    _invitation_service(outbox, connection).finalize_invitation(
        claim,
        outbox.DeliveryResult(reason == "delivered", reason),
    )

    finalization_select = next(
        (sql, params) for sql, params in connection.operations
        if sql.startswith("select id from app.mail_outbox")
    )
    assert INVITATION_MESSAGE_CATEGORY in finalization_select[1]
    update_sql, update_params = [
        (sql, params) for sql, params in connection.operations
        if sql.startswith("update app.mail_outbox")
    ][-1]
    assert update_params[0] == status
    assert "next_attempt_at = null" in update_sql


@pytest.mark.parametrize("sender_result", [RuntimeError("smtp-secret"), object()])
def test_invitation_delivery_finalizes_exception_and_non_result_as_safe_failure(
    outbox, sender_result
):
    delivery = _invitation_delivery()
    claim = outbox.InvitationClaim(
        outbox_id=71,
        invitation_token_id=72,
        account_id=41,
        username="listener.plus",
        recipient="listener@example.test",
        expires_at=NOW + timedelta(days=3),
        attempt_count=1,
        claimed_at=NOW,
    )
    finalized = []

    class Repository:
        def claim_invitation(self, _delivery):
            return claim

        def finalize_invitation(self, _claim, result):
            finalized.append(result)

    async def sender(_message, *, config):
        if isinstance(sender_result, BaseException):
            raise sender_result
        return sender_result

    result = asyncio.run(
        outbox.deliver_invitation(
            delivery,
            config={"public_base_url": "https://music.example.test"},
            repository=Repository(),
            composer=lambda **_kwargs: "message",
            sender=sender,
        )
    )

    assert result == outbox.DeliveryResult(False, "failed")
    assert finalized == [result]
    assert "smtp-secret" not in repr(result)
    assert delivery.raw_token not in repr(result)
