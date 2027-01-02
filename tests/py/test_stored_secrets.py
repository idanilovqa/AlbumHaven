from __future__ import annotations

import pytest

from music_app.services.lastfm_postgres import _settings_from_row, lastfm_session_key_box
from music_app.services.stored_secrets import SecretBox, StoredSecretUnavailable

KEYED = {"ALBUM_HAVEN_SECRETS_KEY": "a-fixture-secrets-key-of-32-bytes!"}


def test_a_sealed_value_opens_only_for_its_owner_purpose_and_key():
    box = SecretBox(KEYED, "one")
    sealed = box.seal("fixture-value", owner="ann")

    assert "fixture-value" not in sealed and sealed != box.seal("fixture-value", owner="ann")
    assert box.unseal(sealed, owner="ann") == "fixture-value"
    for other, owner in ((box, "bob"), (SecretBox(KEYED, "two"), "ann"),
                         (SecretBox({"ALBUM_HAVEN_SECRETS_KEY": "b" * 32}, "one"), "ann"), (SecretBox({}, "one"), "ann")):
        with pytest.raises(StoredSecretUnavailable) as error:
            other.unseal(sealed, owner=owner)
        assert "fixture" not in str(error.value)
    with pytest.raises(StoredSecretUnavailable):
        box.unseal(sealed[:-6], owner="ann")


def test_without_a_key_values_stay_as_they_were():
    box = SecretBox({}, "one")
    assert (box.available, box.seal("fixture-value", owner="ann")) == (False, "fixture-value")
    assert SecretBox(KEYED, "one").unseal("fixture-value", owner="ann") == "fixture-value"


def test_an_unreadable_lastfm_key_leaves_the_account_disconnected():
    sealed = lastfm_session_key_box(KEYED).seal("fixture-value", owner="listener")
    row = {"provider_username": "listener", "settings_payload": {}, "session_key_encrypted": sealed}
    assert _settings_from_row(row, lastfm_session_key_box(KEYED))["session_key"] == "fixture-value"
    assert _settings_from_row(row, lastfm_session_key_box({})) == {"username": "listener"}
