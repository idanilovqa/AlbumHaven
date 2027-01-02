"""Replacing the signing secret keeps what the old one signed for open pages usable, until the operator drops it."""

from __future__ import annotations

import importlib

import pytest

from music_app.services.auth_tokens import issue_opaque_token
from music_app.services.playback_references import PlaybackReferenceService

OLD = {"secret": "o" * 32, "key_version": 1}
NEW = {"secret": "n" * 32, "key_version": 2}
BEFORE, DURING, AFTER = {"hmac": OLD}, {"hmac": {**NEW, "previous": OLD}}, {"hmac": NEW}


@pytest.mark.parametrize("name", ["session", "reset", "invitation"])
def test_an_open_page_can_still_send_its_form(name):
    module = importlib.import_module(f"music_app.services.auth_{name}_csrf")
    issue, matches = getattr(module, f"issue_{name}_csrf"), getattr(module, f"matches_{name}_csrf")
    token = issue_opaque_token().raw

    assert matches(token, issue(token, BEFORE), DURING)
    assert matches(token, issue(token, AFTER), DURING)
    assert not matches(token, issue(token, BEFORE), AFTER)
    assert issue(token, DURING) == issue(token, AFTER)


def test_playback_already_open_goes_on():
    before, during, after = (PlaybackReferenceService(config) for config in (BEFORE, DURING, AFTER))
    reference = before._sign("fixture-domain", [1, 1, 5])

    assert during._verified("fixture-domain", reference, 3) == [1, 1, 5]
    assert during._verified("fixture-domain", after._sign("fixture-domain", [1, 2, 5]), 3) == [1, 2, 5]
    with pytest.raises(ValueError):
        after._verified("fixture-domain", reference, 3)
    # The old secret under the new version was never issued.
    with pytest.raises(ValueError):
        during._verified("fixture-domain", before._sign("fixture-domain", [1, 2, 5]), 3)
