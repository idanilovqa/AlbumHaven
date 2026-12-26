"""Provider credentials are stored encrypted, under a key that can be replaced."""
import pytest

from music_app.services import credential_encryption
from music_app.services.credential_encryption import (
    CredentialEncryptionError,
    decrypt_credential,
    encrypt_credential,
    primary_key_prefix,
)

AUTH_SECRET = "auth-secret-" * 4
OLD_KEY = "old-credential-key-" * 2
NEW_KEY = "new-credential-key-" * 2


@pytest.fixture
def keys(monkeypatch):
    def use(*, dedicated=None, auth=None):
        for name, value in (("ALBUM_HAVEN_CREDENTIAL_KEYS", dedicated), ("ALBUM_HAVEN_AUTH_HMAC_SECRET", auth)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)
    return use


def test_a_stored_credential_hides_its_value_and_reads_back(keys):
    keys(auth=AUTH_SECRET)
    stored = encrypt_credential("provider-token")
    assert "provider-token" not in stored
    assert stored.startswith(primary_key_prefix())
    assert stored != encrypt_credential("provider-token")
    assert decrypt_credential(stored) == "provider-token"


def test_a_dedicated_key_takes_over_and_older_values_stay_readable(keys):
    keys(auth=AUTH_SECRET)
    from_auth = encrypt_credential("first")
    keys(auth=AUTH_SECRET, dedicated=OLD_KEY)
    from_old = encrypt_credential("second")
    assert decrypt_credential(from_auth) == "first"
    keys(auth=AUTH_SECRET, dedicated=f"{NEW_KEY}, {OLD_KEY}")
    assert decrypt_credential(from_old) == "second"
    assert encrypt_credential("third").startswith(primary_key_prefix())
    assert not from_old.startswith(primary_key_prefix())


def test_a_dedicated_key_survives_a_change_of_the_sign_in_secret(keys):
    keys(auth=AUTH_SECRET, dedicated=NEW_KEY)
    stored = encrypt_credential("provider-token")
    keys(auth="another-secret-" * 4, dedicated=NEW_KEY)
    assert decrypt_credential(stored) == "provider-token"


def test_a_value_from_before_encryption_reads_as_it_is(keys):
    keys(auth=AUTH_SECRET)
    assert decrypt_credential("legacy-session-key") == "legacy-session-key"


def test_an_unknown_key_or_changed_value_is_an_error_without_the_value(keys):
    keys(auth=AUTH_SECRET)
    stored = encrypt_credential("provider-token")
    changed = stored[:-6] + ("AAAAAA" if stored[-6:] != "AAAAAA" else "BBBBBB")
    with pytest.raises(CredentialEncryptionError) as error:
        decrypt_credential(changed)
    assert changed not in str(error.value)
    keys(auth="another-secret-" * 4)
    with pytest.raises(CredentialEncryptionError) as error:
        decrypt_credential(stored)
    assert stored not in str(error.value)


def test_nothing_is_encrypted_without_a_key(keys):
    keys()
    with pytest.raises(CredentialEncryptionError):
        encrypt_credential("provider-token")


@pytest.mark.parametrize("dedicated", ["too-short", f"{NEW_KEY},", f"{NEW_KEY},too-short"])
def test_a_weak_or_empty_dedicated_key_is_refused(keys, dedicated):
    keys(auth=AUTH_SECRET, dedicated=dedicated)
    with pytest.raises(CredentialEncryptionError, match="ALBUM_HAVEN_CREDENTIAL_KEYS"):
        encrypt_credential("provider-token")


def test_keys_are_derived_once(keys, monkeypatch):
    keys(auth=AUTH_SECRET, dedicated=NEW_KEY)
    credential_encryption._keyring.cache_clear()
    for _ in range(50):
        decrypt_credential(encrypt_credential("provider-token"))
    assert credential_encryption._keyring.cache_info().misses == 1
