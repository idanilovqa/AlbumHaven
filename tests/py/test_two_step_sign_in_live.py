"""Two-step sign-in against a real database: a code works once, and what ends or keeps a browser's trust."""

from datetime import timedelta
from threading import Barrier, Thread
from types import SimpleNamespace

import pytest

from music_app.services.admin_member_mutation_postgres import PostgresAdminMemberMutationService
from music_app.services.auth_audit_postgres import PostgresSecurityAuditRepository
from music_app.services.auth_login_postgres import LoginOutcome, PostgresLoginAuthService
from music_app.services.auth_passwords import PasswordPolicyError, hash_password
from music_app.services.auth_sessions_postgres import PostgresAuthSessionService, SessionRevocationReason
from music_app.services.authenticator_codes import code_at
from music_app.services.identity_confirmation import IdentityConfirmationRequired
from music_app.services.identity_confirmation_postgres import (
    IdentityConfirmationOutcome, PostgresIdentityConfirmationService,
)
from music_app.services.current_actor_postgres import PostgresCurrentActorResolver
from music_app.services.auth_profile_password_postgres import PostgresProfilePasswordService, ProfilePasswordOutcome
from music_app.services.two_step_sign_in_postgres import (
    PostgresTwoStepSignInService, SecondStepOutcome, SecondStepRequired,
)
from tests.e2e.support import isolatedPostgres
from tests.py.test_auth_locking_live import auth_lock_inventory

PASSWORD = "Two steps are better 2026!"
ARGON2 = {"memory_cost": 65536, "time_cost": 3, "parallelism": 1, "hash_len": 32, "salt_len": 16}


@pytest.fixture(scope="module")
def encoded_password():
    return hash_password(
        PASSWORD, username="auth.race", email="auth.race@example.test", breached_checker=lambda _password: False,
        argon2=ARGON2, policy_version=1).encoded_hash


@pytest.fixture
def account(auth_lock_inventory, encoded_password):
    """A person who can sign in, and a clock the test moves so that every code is a new one."""
    fixture = auth_lock_inventory
    clock = [fixture.now]
    config = {
        **fixture.config, "argon2": ARGON2, "ALBUM_HAVEN_SECRETS_KEY": "k" * 40, "hmac": {"secret": "h" * 40, "key_version": 1},
        "verification_semaphore": 2,
        "throttles": {"login_account": {"limit": 8, "window_seconds": 900},
                      "login_source": {"limit": 50, "window_seconds": 900}, "login_cooldown_seconds": 900},
    }
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """insert into app.account_credentials (account_id, encoded_hash, hash_policy_version, credential_version)
               values (%s, %s, 1, 1)""", (fixture.target_id, encoded_password))
    sessions = PostgresAuthSessionService(config, clock=lambda: clock[0])
    audit = PostgresSecurityAuditRepository()
    shared = {"clock": lambda: clock[0], "audit_repository": audit}

    def execute(sql, *params):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            cursor = connection.execute(sql, params)
            return cursor.fetchall() if cursor.description else []

    person = SimpleNamespace(
        fixture=fixture, clock=clock, config=config, sessions=sessions, execute=execute, id=fixture.target_id,
        login=PostgresLoginAuthService(config, session_service=sessions, **shared),
        two_step=PostgresTwoStepSignInService(config, session_service=sessions, **shared),
        confirmation=PostgresIdentityConfirmationService(config, **shared))
    person.sign_in = lambda **more: person.login.authenticate(
        entered_username="auth.race", password=PASSWORD, source_key="198.51.100.8", request_ref="live", **more)
    person.finish = lambda pending, code, **more: person.two_step.finish_sign_in(
        pending, code, **{"remember": False, "known_device": lambda _username: True, "user_agent": None,
                          "request_ref": "live", **more})
    return person


def _code(person, key):
    """The code the app shows in the next half minute."""
    person.clock[0] += timedelta(seconds=30)
    return code_at(key, int(person.clock[0].timestamp()) // 30)


def _turn_on(person):
    session = person.sign_in().session
    mine = {"account_id": person.id, "session_id": session.session_id}
    key = person.two_step.begin_setup(**mine)
    change = person.two_step.finish_setup(**mine, code=_code(person, key), user_agent=None, request_ref="live")
    return key, change, mine


def _live_sessions(person):
    return [row["id"] for row in person.execute(
        "select id from app.account_sessions where account_id = %s and revoked_at is null order by id", person.id)]


def test_live_turning_it_on_keeps_this_session_ends_the_others_and_asks_for_a_code(account):
    earlier = account.sign_in().session
    key, change, mine = _turn_on(account)

    assert len(change.recovery_codes) == 10 and _live_sessions(account) == [mine["session_id"]]
    assert account.sessions.resolve_session(change.session_token) is not None
    assert account.sessions.resolve_session(earlier.raw_token) is None
    stored = str(account.execute("select * from app.auth_totp_factors")) + str(
        account.execute("select * from app.auth_recovery_codes"))
    assert key not in stored and not any(code in stored for code in change.recovery_codes)

    before = _live_sessions(account)
    waiting = account.sign_in()
    assert waiting.outcome is LoginOutcome.CODE_NEEDED and waiting.session is None
    assert _live_sessions(account) == before, "a correct password alone must not start a session"
    done = account.finish(waiting.pending_token, _code(account, key))
    assert done.outcome is SecondStepOutcome.SUCCESS and done.username == "auth.race"
    assert account.sessions.resolve_session(done.session.raw_token) is not None
    assert [row["notice_kind"] for row in account.execute(
        "select notice_kind from app.mail_outbox where account_id = %s order by id", account.id)][-1] == "two_step_on"


def test_live_one_code_starts_one_session_even_when_used_twice_at_once(account):
    key, change, _mine = _turn_on(account)
    for code in (_code(account, key), change.recovery_codes[0]):
        pending = [account.sign_in().pending_token for _ in range(2)]
        barrier, outcomes = Barrier(2), []

        def use(token):
            barrier.wait(5)
            outcomes.append(account.finish(token, code).outcome)

        workers = [Thread(target=use, args=(token,)) for token in pending]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(20)
        assert sorted(outcomes) == [SecondStepOutcome.SUCCESS, SecondStepOutcome.WRONG_CODE]
    assert account.two_step.overview(account.id).recovery_codes_left == 9


def test_live_five_wrong_codes_end_the_sign_in_and_count_like_wrong_passwords(account):
    key, _change, _mine = _turn_on(account)
    waiting = account.sign_in().pending_token

    outcomes = [account.finish(waiting, "WRONG-CODE").outcome for _ in range(5)]
    assert outcomes == [SecondStepOutcome.WRONG_CODE] * 4 + [SecondStepOutcome.ENDED]
    assert account.finish(waiting, _code(account, key)).outcome is SecondStepOutcome.ENDED

    for _ in range(3):
        account.finish(account.sign_in(known_device=None).pending_token, "WRONG-CODE")
    refused = account.sign_in().pending_token
    if refused is not None:
        for _ in range(5):
            account.finish(refused, "WRONG-CODE")
    assert account.execute("select max(failure_count) as wrong from app.auth_throttles")[0]["wrong"] >= 8


def test_live_a_waiting_sign_in_ends_after_five_minutes_and_with_a_password_change(account):
    key, _change, _mine = _turn_on(account)
    waiting = account.sign_in().pending_token
    account.clock[0] += timedelta(minutes=5, seconds=1)
    assert account.finish(waiting, _code(account, key)).outcome is SecondStepOutcome.ENDED

    waiting = account.sign_in().pending_token
    account.execute("update app.account_credentials set credential_version = credential_version + 1 where account_id = %s",
                    account.id)
    assert account.finish(waiting, _code(account, key)).outcome is SecondStepOutcome.ENDED


@pytest.mark.parametrize(("ended_by", "asks_again"), [
    ("nothing", False), ("own_log_out", False), ("session_ran_out", False), ("another_device", True), ("password_change", True),
    ("thirty_days", True), ("turned_off_and_on", True),
])
def test_live_a_remembered_browser_skips_the_code_until_its_trust_ends(account, ended_by, asks_again):
    key, _change, _mine = _turn_on(account)
    first = account.finish(account.sign_in().pending_token, _code(account, key), remember=True)
    # The trust follows the browser to its next session, so ending that one from elsewhere ends it too.
    second = account.sign_in(trusted_device=first.trusted_device)
    assert second.outcome is LoginOutcome.SUCCESS
    if ended_by == "own_log_out":
        account.sessions.revoke_current(second.session.raw_token, reason=SessionRevocationReason.LOGOUT)
    elif ended_by == "session_ran_out":
        account.execute("update app.account_sessions set revoked_at = %s, revocation_reason = 'idle_expired' where id = %s",
                        account.clock[0], second.session.session_id)
    elif ended_by == "another_device":
        account.execute("update app.account_sessions set revoked_at = %s, revocation_reason = 'signed_out_remotely' where id = %s",
                        account.clock[0], second.session.session_id)
    elif ended_by == "password_change":
        account.execute("update app.account_credentials set credential_version = credential_version + 1 where account_id = %s",
                        account.id)
    elif ended_by == "thirty_days":
        account.clock[0] += timedelta(days=30, seconds=1)
    elif ended_by == "turned_off_and_on":
        fresh = second.session.session_id
        account.two_step.turn_off(account_id=account.id, session_id=fresh, user_agent=None, request_ref="live")
        _turn_on(account)

    again = account.sign_in(trusted_device=first.trusted_device).outcome
    assert again is (LoginOutcome.CODE_NEEDED if asks_again else LoginOutcome.SUCCESS)


def test_live_replacing_the_app_keeps_the_old_one_until_the_new_one_is_confirmed(account):
    old, change, mine = _turn_on(account)
    account.execute("update app.account_sessions set authenticated_at = %s where id = %s",
                    account.clock[0], mine["session_id"])
    new = account.two_step.begin_setup(**mine)

    assert account.two_step.finish_setup(**mine, code=_code(account, old), user_agent=None, request_ref="live") is None
    assert account.finish(account.sign_in().pending_token, _code(account, old)).outcome is SecondStepOutcome.SUCCESS
    replaced = account.two_step.finish_setup(**mine, code=_code(account, new), user_agent=None, request_ref="live")

    assert replaced.recovery_codes == [] and account.two_step.overview(account.id).recovery_codes_left == 10
    waiting = account.sign_in().pending_token
    assert account.finish(waiting, _code(account, old)).outcome is SecondStepOutcome.WRONG_CODE
    assert account.finish(waiting, change.recovery_codes[0]).outcome is SecondStepOutcome.SUCCESS
    codes = account.two_step.new_recovery_codes(**mine, user_agent=None, request_ref="live")
    waiting = account.sign_in().pending_token
    assert account.finish(waiting, change.recovery_codes[1]).outcome is SecondStepOutcome.WRONG_CODE
    assert account.finish(waiting, codes[0]).outcome is SecondStepOutcome.SUCCESS


def test_live_changes_need_a_recent_confirmation_that_includes_a_code(account):
    key, _change, mine = _turn_on(account)
    account.clock[0] += timedelta(minutes=11)
    for change in (lambda: account.two_step.begin_setup(**mine),
                   lambda: account.two_step.turn_off(**mine, user_agent=None, request_ref="live"),
                   lambda: account.two_step.new_recovery_codes(**mine, user_agent=None, request_ref="live")):
        with pytest.raises(IdentityConfirmationRequired):
            change()

    def confirm(code):
        return account.confirmation.confirm(**mine, password=PASSWORD, code=code, request_ref="live")

    assert account.confirmation.code_needed(account.id)
    assert confirm(None) is IdentityConfirmationOutcome.CODE_INVALID
    assert confirm(_code(account, key)) is IdentityConfirmationOutcome.SUCCESS
    account.two_step.turn_off(**mine, user_agent=None, request_ref="live")
    assert account.two_step.overview(account.id).added_at is None
    assert account.execute("select 1 from app.auth_recovery_codes") == []
    assert account.sign_in().outcome is LoginOutcome.SUCCESS


def test_live_an_owner_and_the_server_command_can_take_it_off(account, monkeypatch, capsys):
    from scripts import reset_two_step_sign_in

    fixture = account.fixture
    owner = account.sessions.issue_session(fixture.owner_id)
    admin = PostgresAdminMemberMutationService(account.config, clock=lambda: account.clock[0])
    actor = {"actor_account_id": fixture.owner_id, "actor_session_id": owner.session_id, "library_id": fixture.library_id}
    monkeypatch.setattr(reset_two_step_sign_in.sys, "argv", ["reset_two_step_sign_in.py"])
    monkeypatch.setattr(reset_two_step_sign_in.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)

    _turn_on(account)
    admin.reset_two_step(**actor, target_account_id=account.id, request_ref="live")
    assert _live_sessions(account) == [] and account.sign_in().outcome is LoginOutcome.SUCCESS

    _turn_on(account)
    assert reset_two_step_sign_in.main(connect=isolatedPostgres._connect, ask=lambda _question: "auth.race") == 0
    assert "was reset" in capsys.readouterr().out
    assert _live_sessions(account) == [] and account.sign_in().outcome is LoginOutcome.SUCCESS
    answers = iter(["auth.race", "someone.else"])
    assert reset_two_step_sign_in.main(connect=isolatedPostgres._connect, ask=lambda _question: next(answers)) == 2
    assert [row["notice_detail"] for row in account.execute(
        "select notice_detail from app.mail_outbox where notice_kind = 'two_step_reset' order by id")
    ] == ["an administrator", "a command on the server"]


def test_live_the_migration_gives_administrators_fourteen_days(account):
    dates = account.execute("select * from app.sign_in_policy")
    assert len(dates) == 1
    assert dates[0]["administrators_need_second_step_from"] - dates[0]["administrator_sessions_limited_from"] == timedelta(days=14)
    assert timedelta(days=13) < dates[0]["administrators_need_second_step_from"] - account.fixture.now <= timedelta(days=14)


def test_live_an_administrator_needs_a_second_step_and_keeps_the_last_one_after_the_date(account):
    execute, clock = account.execute, account.clock
    due = execute("select administrators_need_second_step_from as due from app.sign_in_policy")[0]["due"]
    resolver = PostgresCurrentActorResolver(account.config, session_service=account.sessions)

    def due_at():
        return resolver.resolve(account.sign_in().session.raw_token).second_step_due_at

    assert due_at() is None, "a member may do without"
    execute("insert into app.capabilities (account_id, capability_key, scope_kind) values (%s, 'capability.admin', 'global')",
            account.id)
    assert due_at() == due

    key, change, mine = _turn_on(account)
    assert resolver.resolve(change.session_token).second_step_due_at is None
    account.two_step.turn_off(**mine, user_agent=None, request_ref="live")  # Before the date it may go again.
    clock[0] = due
    key, change, mine = _turn_on(account)
    with pytest.raises(SecondStepRequired):
        account.two_step.turn_off(**mine, user_agent=None, request_ref="live")
    left = account.two_step.overview(account.id)
    assert left.added_at is not None and left.recovery_codes_left == 10
    assert account.sessions.resolve_session(change.session_token) is not None, "a refusal changes nothing"
    execute("insert into app.auth_passkeys (account_id, credential_id, public_key, sign_count, name, created_at) "
            "values (%s, %s, %s, 0, 'Phone', %s)", account.id, b"id", b"key", clock[0])
    account.two_step.turn_off(**mine, user_agent=None, request_ref="live")
    assert account.two_step.overview(account.id).added_at is None, "another second step is left"


def test_live_a_short_new_password_needs_a_second_step(account):
    profile = PostgresProfilePasswordService(
        account.config, clock=lambda: account.clock[0], breached_checker=lambda _password: False,
        audit_repository=PostgresSecurityAuditRepository())

    def change(session, new):
        return profile.change_password(account_id=account.id, current_session_id=session, current_password=PASSWORD,
                                       new_password=new, request_ref="live")

    with pytest.raises(PasswordPolicyError):
        change(account.sign_in().session.session_id, "fourteen chars")
    _key, _change, mine = _turn_on(account)
    assert change(mine["session_id"], "fourteen chars") is ProfilePasswordOutcome.SUCCESS
