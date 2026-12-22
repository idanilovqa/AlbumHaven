"""Rows 7–8: the save's answer to "This edit no longer matches MusicBrainz"."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.routes import api_wave_a_asgi_routes as routes
from music_app.services.musicbrainz_tag_edit_choice import _whole_album_values


def _request():
    return SimpleNamespace(state=SimpleNamespace(current_actor=SimpleNamespace(account_id=7)))


@pytest.mark.parametrize("allowed", [True, False])
def test_unlink_takes_the_right_to_review_matches_and_continue_does_not(monkeypatch, allowed):
    asked = []

    def allowed_actions(request, actions):
        asked.append(tuple(actions))
        return SimpleNamespace(allows=lambda action: allowed)

    monkeypatch.setattr(routes, "allowed_actions_for_request", allowed_actions)

    assert routes._tag_edit_match_choice(_request(), "continue") == (("continue", 7), None)
    assert routes._tag_edit_match_choice(_request(), None) == (None, None)
    choice, error = routes._tag_edit_match_choice(_request(), "unlink")
    assert asked == [("library.metadata_matches.review",)]
    assert (choice, error) == ((("unlink", 7), None) if allowed else (None, (
        {"ok": False, "error": "You can't remove this album's MusicBrainz match."}, 403)))


@pytest.mark.parametrize("value", ["remove", 1, ["continue"]])
def test_an_answer_the_page_cannot_send_is_refused(value):
    assert routes._tag_edit_match_choice(_request(), value) == (None, ({"ok": False, "error": "Invalid MusicBrainz choice."}, 400))


def test_only_a_field_set_to_one_value_on_every_edited_file_is_the_album_s():
    def change(**values):
        return {"requested_values": values}

    assert _whole_album_values([change(album="A", album_artist="X"), change(album="A")]) == {"album": "A"}
    assert _whole_album_values([change(album="A"), change(album="B")]) == {}
    assert _whole_album_values([change(title="T")]) == {}
