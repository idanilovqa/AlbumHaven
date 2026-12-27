import base64
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from music_app.services import authenticator_codes as codes

KEY = base64.b32encode(b"12345678901234567890").decode("ascii")


@pytest.mark.parametrize(("seconds", "expected"), [
    (59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
    (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130"),
])
def test_codes_match_the_standard(seconds, expected):
    """RFC 6238, appendix B, the last six of its eight digits."""
    assert codes.code_at(KEY, seconds // codes.STEP_SECONDS) == expected


def test_a_code_works_in_its_own_half_minute_and_the_one_on_either_side_and_never_twice():
    now = datetime(2026, 12, 27, 12, 0, 10, tzinfo=timezone.utc)
    step = int(now.timestamp()) // 30
    code = codes.code_at(KEY, step)

    accepted = {seconds: codes.accepted_step(KEY, code, now + timedelta(seconds=seconds), after=0)
                for seconds in (-60, -30, 0, 30, 60)}

    assert accepted == {-60: None, -30: step, 0: step, 30: step, 60: None}
    assert codes.accepted_step(KEY, code, now, after=step) is None
    assert codes.accepted_step(KEY, "000000" if code != "000000" else "111111", now, after=0) is None


@pytest.mark.parametrize("typed", ["481 920", " 481920 ", "481-920"])
def test_a_code_may_be_typed_the_way_apps_show_it(typed):
    assert codes.typed_code(typed) == "481920"


@pytest.mark.parametrize("typed", [None, 481920, "\u0664\u0668\u0661\u0669\u0662\u0660", "1" * 65, ["481920"]])
def test_anything_else_is_no_code(typed):
    assert not codes.is_app_code(codes.typed_code(typed))


def test_the_app_lists_the_account_as_album_haven_with_the_username():
    address = urlsplit(codes.setup_address(KEY, "Anna & Bo"))

    assert (address.scheme, address.netloc, address.path) == ("otpauth", "totp", "/Album%20Haven%3AAnna%20%26%20Bo")
    assert parse_qs(address.query) == {"secret": [KEY], "issuer": ["Album Haven"]}


def test_every_set_of_recovery_codes_is_new_and_easy_to_read():
    first, second = codes.new_recovery_codes(), codes.new_recovery_codes()

    assert len(set(first)) == codes.RECOVERY_CODES and not set(first) & set(second)
    assert all(len(code) == 9 and code[4] == "-" and not set(code) & set("IO01") for code in first)
    assert len(base64.b32decode(codes.new_key())) == 20 and codes.new_key() != codes.new_key()
