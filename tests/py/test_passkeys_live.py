"""Passkeys against a real database: what adds, uses, confirms with and removes one."""

from datetime import timedelta

import pytest

from music_app.services.admin_member_mutation_postgres import RecentAuthenticationRequired
from music_app.services.auth_login_postgres import LoginOutcome
from music_app.services.identity_confirmation import IdentityConfirmationRequired
from music_app.services.identity_confirmation_postgres import IdentityConfirmationOutcome
from music_app.services.passkeys_postgres import PasskeySite, PostgresPasskeyService, TooManyPasskeys
from music_app.services.two_step_sign_in_postgres import SecondStepOutcome
from tests.py.software_passkey import SoftwarePasskey, asked, question
from tests.py.test_auth_locking_live import auth_lock_inventory  # noqa: F401
from tests.py.test_two_step_sign_in_live import PASSWORD, account, encoded_password  # noqa: F401

APP_ORIGIN = "android:apk-key-hash:q6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6s"
SITE = PasskeySite("music.example.test", "https://music.example.test", (APP_ORIGIN,))
TOKEN = b"the sign-in page's one-time token"


@pytest.fixture
def person(account):  # noqa: F811
    passkeys = PostgresPasskeyService(
        account.config, session_service=account.sessions, audit_repository=account.confirmation._audit,
        clock=lambda: account.clock[0])

    def add(session, passkey=None):
        passkey = passkey or SoftwarePasskey()
        who = {"account_id": account.id, "session_id": session.session_id, "site": SITE}
        options = passkeys.begin_adding(username="auth.race", **who)
        change = passkeys.finish_adding(
            credential=passkey.create(options), user_agent=None, request_ref="live", **who)
        return passkey, change

    def use(answer, challenge=TOKEN, **more):
        return passkeys.sign_in(answer, challenge=challenge, **{
            "site": SITE, "known_device": lambda _username: True, "trusted_device": None, "user_agent": None,
            "request_ref": "live", **more})

    account.passkeys, account.add, account.use = passkeys, add, use
    return account


def _open_sessions(person):
    return {row["id"] for row in person.execute(
        "select id from app.account_sessions where account_id = %s and revoked_at is null", person.id)}


def _reasons(person):
    return [row["reason_code"] for row in person.execute(
        "select reason_code from app.security_audit_events where target_account_id = %s or actor_account_id = %s order by id",
        person.id, person.id)]


def test_live_the_first_passkey_gives_recovery_codes_and_then_signs_in_alone(person):
    here, elsewhere = person.sign_in().session, person.sign_in().session
    passkey, change = person.add(here)

    assert len(change.recovery_codes) == 10 and _open_sessions(person) == {here.session_id}
    (shown,) = person.two_step.overview(person.id).passkeys
    assert (shown.name, shown.last_used_at) == ("Windows Hello", None)

    signed_in = person.use(passkey.use(asked(TOKEN)))
    assert signed_in.username == "auth.race"
    assert signed_in.session.session_id in _open_sessions(person) and elsewhere.session_id not in _open_sessions(person)
    assert person.two_step.overview(person.id).passkeys[0].last_used_at == person.clock[0]
    assert "passkey_verified" in _reasons(person)

    # The second one leaves the recovery codes as they are.
    _second, change = person.add(signed_in.session)
    assert change.recovery_codes == [] and person.two_step.overview(person.id).recovery_codes_left == 10


def test_live_the_sites_own_android_app_signs_in_with_the_passkey(person):
    passkey, _change = person.add(person.sign_in().session)
    passkey.origin = APP_ORIGIN
    assert person.use(passkey.use(asked(TOKEN))).username == "auth.race"


@pytest.mark.parametrize("wrong", ["question", "address", "origin", "app", "not verified", "signature", "unknown", "shape"])
def test_live_an_answer_that_does_not_fit_signs_nobody_in(person, wrong):
    passkey, _change = person.add(person.sign_in().session)
    before = _open_sessions(person)
    question_asked = asked(b"another page's token" if wrong == "question" else TOKEN)
    if wrong == "address":
        passkey.host = "elsewhere.example.test"
    if wrong == "origin":
        passkey.origin = "https://elsewhere.example.test"
    if wrong == "app":
        passkey.origin = "android:apk-key-hash:" + "A" * 43
    passkey.verifies_person = wrong != "not verified"
    if wrong == "unknown":
        passkey.id = b"never added"
    answer = passkey.use(question_asked)
    if wrong == "signature":
        answer["response"]["signature"] = passkey.use(asked(b"something else"))["response"]["signature"]
    if wrong == "shape":
        answer = {"rawId": answer["rawId"], "response": ["not", "an", "answer"]}

    assert person.use(answer) is None
    assert _open_sessions(person) == before
    assert ("passkey_mismatch" in _reasons(person)) is (wrong != "unknown")


@pytest.mark.parametrize("answer", [None, [], "text", {}, {"rawId": 7}, {"rawId": "!"}, {"rawId": "é"}, {"rawId": "a"}])
def test_live_nonsense_is_refused(person, answer):
    assert person.use(answer) is None


def test_live_an_account_that_may_not_sign_in_cannot_use_its_passkey(person):
    passkey, _change = person.add(person.sign_in().session)
    person.execute("update app.accounts set disabled_at = %s where id = %s", person.clock[0], person.id)
    assert person.use(passkey.use(asked(TOKEN))) is None


def test_live_a_question_is_answered_once_and_only_in_time(person):
    session = person.sign_in().session
    who = {"account_id": person.id, "session_id": session.session_id, "site": SITE}
    finish = lambda answer: person.passkeys.finish_adding(  # noqa: E731
        credential=answer, user_agent=None, request_ref="live", **who)
    passkey = SoftwarePasskey()

    replaced = person.passkeys.begin_adding(username="auth.race", **who)
    current = person.passkeys.begin_adding(username="auth.race", **who)
    assert finish(passkey.create(replaced)) is None
    assert finish(passkey.create(current)) is None  # The wrong answer used it up.

    late = person.passkeys.begin_adding(username="auth.race", **who)
    person.clock[0] += timedelta(minutes=5)
    assert finish(passkey.create(late)) is None

    unverified = SoftwarePasskey()
    unverified.verifies_person = False
    assert finish(unverified.create(person.passkeys.begin_adding(username="auth.race", **who))) is None
    assert person.two_step.overview(person.id).passkeys == ()


def test_live_with_a_passkey_alone_the_password_needs_a_recovery_code(person):
    session = person.sign_in().session
    _passkey, change = person.add(session)

    waiting = person.sign_in()
    assert waiting.outcome is LoginOutcome.CODE_NEEDED
    assert person.two_step.waiting_for(waiting.pending_token) == "passkey"
    assert person.finish(waiting.pending_token, "000000").outcome is not SecondStepOutcome.SUCCESS
    assert person.finish(waiting.pending_token, change.recovery_codes[0]).outcome is SecondStepOutcome.SUCCESS

    # Neither does the password alone confirm that it is them.
    assert person.confirmation.code_needed(person.id) == "recovery"
    confirm = lambda code: person.confirmation.confirm(  # noqa: E731
        account_id=person.id, session_id=session.session_id, password=PASSWORD, request_ref="live", code=code)
    assert confirm(None) is IdentityConfirmationOutcome.CODE_INVALID
    assert confirm(change.recovery_codes[0]) is IdentityConfirmationOutcome.CODE_INVALID
    assert confirm(change.recovery_codes[1]) is IdentityConfirmationOutcome.SUCCESS


def test_live_a_passkey_confirms_it_is_them(person):
    session = person.sign_in().session
    passkey, _change = person.add(session)
    who = {"account_id": person.id, "session_id": session.session_id, "site": SITE}
    confirm = lambda answer: person.passkeys.confirm(credential=answer, request_ref="live", **who)  # noqa: E731
    person.clock[0] += timedelta(minutes=11)
    with pytest.raises(IdentityConfirmationRequired):
        person.add(session)

    begun = person.passkeys.begin_confirming(**who)
    assert confirm(SoftwarePasskey().use(question(begun))) is False
    assert confirm(passkey.use(question(begun))) is False  # That question is over.
    assert confirm(passkey.use(question(person.passkeys.begin_confirming(**who)))) is True
    person.add(session)
    assert {"identity_confirmed", "identity_confirmation_invalid"} <= set(_reasons(person))


def test_live_a_passkey_belongs_to_one_account_and_is_renamed_and_removed_by_its_owner(person):
    session = person.sign_in().session
    passkey, _change = person.add(session)
    _again, change = person.add(session, passkey)
    assert change is None  # The browser offers no second one; an answer that claims so changes nothing.

    (shown,) = person.two_step.overview(person.id).passkeys
    mine = {"account_id": person.id, "session_id": session.session_id}
    person.passkeys.rename(passkey_id=shown.id, name="Kitchen tablet", **mine)
    assert person.two_step.overview(person.id).passkeys[0].name == "Kitchen tablet"

    remove = lambda passkey_id: person.passkeys.remove(  # noqa: E731
        passkey_id=passkey_id, user_agent=None, request_ref="live", **mine)
    assert remove(shown.id + 1) is None
    assert remove(shown.id) is not None
    # Nothing else was left, so the password alone signs in and the recovery codes are gone.
    assert person.use(passkey.use(asked(TOKEN))) is None
    assert person.sign_in().session is not None
    assert person.two_step.overview(person.id).recovery_codes_left == 0


def test_live_an_account_holds_a_limited_number_and_a_signed_out_session_adds_none(person):
    session = person.sign_in().session
    person.execute(
        """insert into app.auth_passkeys (account_id, credential_id, public_key, sign_count, transports, name, created_at)
           select %s, decode(md5(n::text), 'hex'), 'key', 0, '{}', 'Old', %s from generate_series(1, 20) n""",
        person.id, person.clock[0])
    with pytest.raises(TooManyPasskeys):
        person.add(session)
    person.sessions.revoke_current(session.raw_token)
    with pytest.raises(RecentAuthenticationRequired):
        person.add(session)
