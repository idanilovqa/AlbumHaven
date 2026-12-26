"""Existing Last.fm credential rows remain account-owned for request access."""
import logging

import pytest

from music_app.services import lastfm_account_settings
from music_app.services.credential_encryption import decrypt_credential, primary_key_prefix
from music_app.services.lastfm_account_settings import encrypt_stored_sessions, encrypt_stored_sessions_on_startup
from music_app.services.lastfm_postgres import LastfmPostgresAdapter
from tests.py.test_settings_measured_listen_ledger import ledger


def test_scoped_credential_roundtrip_does_not_read_or_overwrite_another_account(ledger):
    adapter = LastfmPostgresAdapter(ledger["config"])
    own, other = ledger["own"]["account_id"], ledger["other"]["account_id"]
    settings = {"username": "own-test-user", "session_key": "owned-fixture-token", "connected_at": "2026-09-09T12:00:00+00:00", "user_timezone": "UTC"}
    adapter.save_settings(settings, account_id=own)
    assert adapter.load_settings(account_id=own) == settings
    assert adapter.load_settings(account_id=other) == {}
    adapter.save_settings({"user_timezone": "UTC"}, account_id=other)
    assert adapter.load_settings(account_id=own) == settings
    adapter.save_settings({"user_timezone": "UTC"}, account_id=own)
    assert not adapter.load_settings(account_id=own).get("session_key")


def _stored_keys(ledger):
    with ledger["connect"]() as connection:
        return {row["account_id"]: row["session_key_encrypted"] for row in connection.execute(
            "select account_id,session_key_encrypted from integration.lastfm_sessions where account_id=any(%s)",
            ([ledger["own"]["account_id"], ledger["other"]["account_id"]],))}


def _store_plain(ledger, account_id, key, *, is_active=True):
    with ledger["connect"]() as connection:
        connection.execute("insert into integration.lastfm_settings(account_id,provider_username) values(%s,'listener')", (account_id,))
        connection.execute("""insert into integration.lastfm_sessions(account_id,provider_username,session_key_encrypted,is_active)
            values(%s,'listener',%s,%s)""", (account_id, key, is_active))


def test_start_encrypts_plain_sessions_once_and_keeps_them_connected(ledger):
    adapter = LastfmPostgresAdapter(ledger["config"])
    own, other = ledger["own"]["account_id"], ledger["other"]["account_id"]
    _store_plain(ledger, own, "plain-own")
    _store_plain(ledger, other, "plain-other", is_active=False)
    assert adapter.load_settings(account_id=own)["session_key"] == "plain-own"
    encrypt_stored_sessions(adapter)
    stored = _stored_keys(ledger)
    assert all(value.startswith(primary_key_prefix()) for value in stored.values())
    assert decrypt_credential(stored[other]) == "plain-other"
    assert adapter.load_settings(account_id=own)["session_key"] == "plain-own"
    assert "session_key" not in adapter.load_settings(account_id=other)
    assert encrypt_stored_sessions(adapter)[0] == 0
    assert _stored_keys(ledger) == stored


def test_a_new_first_key_re_encrypts_and_a_removed_key_disconnects(ledger, monkeypatch, caplog):
    adapter = LastfmPostgresAdapter(ledger["config"])
    own = ledger["own"]["account_id"]
    old, new = "old-credential-key-" * 2, "new-credential-key-" * 2
    monkeypatch.setenv("ALBUM_HAVEN_CREDENTIAL_KEYS", old)
    adapter.save_settings({"username": "listener", "session_key": "session-secret"}, account_id=own)
    under_old = _stored_keys(ledger)[own]

    monkeypatch.setenv("ALBUM_HAVEN_CREDENTIAL_KEYS", new)
    assert "session_key" not in adapter.load_settings(account_id=own)
    assert "session-secret" not in caplog.text and under_old not in caplog.text
    assert encrypt_stored_sessions(adapter)[1] >= 1
    assert _stored_keys(ledger)[own] == under_old

    monkeypatch.setenv("ALBUM_HAVEN_CREDENTIAL_KEYS", f"{new},{old}")
    assert encrypt_stored_sessions(adapter)[0] >= 1
    monkeypatch.setenv("ALBUM_HAVEN_CREDENTIAL_KEYS", new)
    assert adapter.load_settings(account_id=own)["session_key"] == "session-secret"


def test_a_failed_conversion_does_not_stop_the_start(caplog):
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://pytest@localhost/pytest_unreachable"}

    def fail(_adapter):
        raise RuntimeError("detail that may name a secret")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(lastfm_account_settings, "encrypt_stored_sessions", fail)
        encrypt_stored_sessions_on_startup(config, logging.getLogger("test"))
    assert "RuntimeError" in caplog.text and "may name a secret" not in caplog.text
