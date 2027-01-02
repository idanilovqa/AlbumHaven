"""Existing Last.fm credential rows remain account-owned for request access."""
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


def test_a_session_key_is_encrypted_in_the_database_and_older_ones_are_encrypted_once(ledger):
    own, other = ledger["own"]["account_id"], ledger["other"]["account_id"]
    keyed = LastfmPostgresAdapter({**ledger["config"], "ALBUM_HAVEN_SECRETS_KEY": "k" * 32})
    older = {"username": "older-user", "session_key": "older-fixture-token"}
    LastfmPostgresAdapter(ledger["config"]).save_settings(older, account_id=own)
    assert keyed.load_settings(account_id=own)["session_key"] == "older-fixture-token"
    keyed.save_settings({"username": "newer-user", "session_key": "newer-fixture-token"}, account_id=other)

    assert (keyed.seal_saved_session_keys(), keyed.seal_saved_session_keys()) == (1, 0)

    with keyed._connect_to_database() as connection:
        stored = [row["session_key_encrypted"] for row in connection.execute(
            "select session_key_encrypted from integration.lastfm_sessions where account_id = any(%s)", ([own, other],))]
    assert len(stored) == 2 and all(value.startswith("sealed1:") for value in stored)
    assert keyed.load_settings(account_id=own)["session_key"] == "older-fixture-token"
    assert keyed.load_settings(account_id=other)["session_key"] == "newer-fixture-token"
    # Without the key the account is simply not connected, and can connect again.
    assert "session_key" not in LastfmPostgresAdapter(ledger["config"]).load_settings(account_id=own)
