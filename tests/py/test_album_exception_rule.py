"""Owner rule (2026-11-29): a non-empty Album tag and an exception never coexist after a save."""

from __future__ import annotations

import pytest

from music_app.services.album_exception_rule import AlbumExceptionConflict, resolve_album_exception
from music_app.services.metadata import normalize_exception_value


def resolve(entry, repairs, app_owned):
    resolve_album_exception(entry, repairs, app_owned, normalize_exception=normalize_exception_value)
    return repairs, app_owned


def test_setting_an_exception_on_a_track_with_an_album_tag_clears_the_album_tag():
    repairs, app_owned = resolve({"album": "Tender Buttons"}, {}, {"exception_type": "Interview"})
    assert repairs == {"album": ""}
    assert app_owned == {"exception_type": "Interview"}


def test_setting_an_album_tag_on_an_exception_track_clears_the_exception():
    repairs, app_owned = resolve({"album": "", "exception_type": "Non-album rarity"}, {"album": "Haha Sound"}, {})
    assert repairs == {"album": "Haha Sound"}
    assert app_owned == {"exception_type": ""}


def test_asking_for_both_in_one_save_is_refused():
    with pytest.raises(AlbumExceptionConflict):
        resolve({"album": ""}, {"album": "Haha Sound"}, {"exception_type": "Interview"})


@pytest.mark.parametrize(
    ("entry", "repairs", "app_owned"),
    [
        ({"album": "Tender Buttons"}, {"title": "Corporeal"}, {}),
        ({"album": "", "exception_type": "Interview"}, {"title": "Talk"}, {}),
        ({"album": "Tender Buttons", "exception_type": "Interview"}, {}, {"exception_type": ""}),
        ({"album": "", "exception_type": "Interview"}, {"album": ""}, {}),
    ],
    ids=["album-only", "exception-only", "clearing-the-exception", "blank-album"],
)
def test_edits_that_leave_no_pair_are_unchanged(entry, repairs, app_owned):
    assert resolve(entry, dict(repairs), dict(app_owned)) == (repairs, app_owned)
