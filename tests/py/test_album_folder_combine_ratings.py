"""The rating to keep when Combine joins an album's folders whose files carry different ratings: the folders share
the album's rating, so it is asked before anything moves and kept as the album's; a rolled-back move puts it
back, moved files keep it."""
from __future__ import annotations

import os

import pytest

from music_app.services.album_folder_combine import AlbumCombineConflict
from music_app.services.rating_choice import RatingChoiceRequired
from tests.py.test_album_folder_combine import _library, _ref, _relocate, _service
from tests.py.test_duplicate_copy_removal_ratings import _Ratings

_ROOTS: list = []
CONFIG = {"hmac": {"secret": "test-only-secret-for-rating-choice-refs", "key_version": 1}}


def _rated(tmp_path, *ratings):
    kept, other, sources = _library(tmp_path)
    _ROOTS[:] = [{"path": str(tmp_path / "Music"), "category": "main_library_roots"},
                 {"path": str(tmp_path / "Hoard"), "category": "hoarding_library_roots"}]
    for source, rating in zip(sources, ratings):
        for track in source["tracks"]:
            track.update(album="Album", album_artist="Band", album_rating=rating)
    return kept, other, sources


def _combine(sources, calls, ratings, choice=None, **overrides):
    overrides.setdefault("roots", _ROOTS)
    return _service(sources, calls, ratings=ratings, **overrides).combine(
        library_id=1, album_key="band::album", keep_ref=_ref(sources[0]), account_id=3, rating_choice=choice)


def _refusal(sources, ratings):
    calls = {}
    with pytest.raises(RatingChoiceRequired) as raised:
        _combine(sources, calls, ratings)
    assert "relocated" not in calls, "files moved before the rating was chosen"
    assert calls["reservation"].released
    return raised.value.payload


def test_folders_rated_differently_are_asked_about_before_anything_moves(tmp_path):
    kept, other, sources = _rated(tmp_path, 8, 6)
    payload = _refusal(sources, _Ratings(CONFIG, rating=8))
    assert [(copy["folder"], copy["tracks"], copy["rating"]) for copy in payload["copies"]] == [
        (os.path.join("Main Library", "Band", "Album"), 2, 8), (os.path.join("Hoard", "Album (more)"), 2, 6)]
    assert str(tmp_path) not in repr(payload), "a local path reached the client"
    assert len(list(other.iterdir())) == 2


def test_the_rating_choice_names_the_album_and_artist_of_the_detail_when_the_listed_tracks_name_none(tmp_path):
    """As the detail lists them: tracks with a rating and no album or artist, which the detail itself names."""
    _kept, _other, sources = _rated(tmp_path, 8, 6)
    for source in sources:
        for track in source["tracks"]:
            del track["album"], track["album_artist"]
    asked = {}

    class Asked:
        def apply_to_copies(self, **values):
            asked.update(values)

    _combine(sources, {}, Asked(),
             load_detail=lambda _key: {"name": "Album", "album_artist": "Band", "folder_sources": sources})

    assert asked["title"] == "Album"
    assert [(copy["album"], copy["artist"], copy["rating"]) for copy in asked["copies"]] == [
        ("Album", "Band", 8), ("Album", "Band", 6)]


def test_the_chosen_rating_is_the_albums_and_the_folders_join(tmp_path):
    kept, other, sources = _rated(tmp_path, 8, 6)
    ratings = _Ratings(CONFIG, rating=8)
    ref = _refusal(sources, ratings)["ratings_ref"]
    result = _combine(sources, {}, ratings, {"copy_ref": "copy-1", "ratings_ref": ref})
    assert result["moved"] == 2 and not other.exists() and ratings.rating == 6


@pytest.mark.parametrize("folder_ratings", [(8, 8), (8, None), (None, None)], ids=["same", "one-unrated", "none-rated"])
def test_one_rating_or_one_rated_folder_joins_without_asking(tmp_path, folder_ratings):
    kept, other, sources = _rated(tmp_path, *folder_ratings)
    ratings = _Ratings(CONFIG, rating=folder_ratings[0])
    assert _combine(sources, {}, ratings)["moved"] == 2 and ratings.put_backs == []


def test_a_move_the_file_step_rolled_back_puts_the_choice_back(tmp_path):
    kept, other, sources = _rated(tmp_path, 8, 6)
    ratings = _Ratings(CONFIG, rating=8)
    ref = _refusal(sources, ratings)["ratings_ref"]
    calls = {}
    with pytest.raises(AlbumCombineConflict):
        _combine(sources, calls, ratings, {"copy_ref": "copy-1", "ratings_ref": ref},
                 relocate=_relocate(calls, fail_on="4 four"))
    assert len(list(other.iterdir())) == 2 and len(ratings.put_backs) == 1 and ratings.rating == 8


def test_a_publish_that_fails_after_the_moves_keeps_the_choice(tmp_path):
    kept, other, sources = _rated(tmp_path, 8, 6)
    ratings = _Ratings(CONFIG, rating=8)
    ref = _refusal(sources, ratings)["ratings_ref"]

    def publish(**_values):
        raise RuntimeError("publication failed")

    with pytest.raises(RuntimeError):
        _combine(sources, {}, ratings, {"copy_ref": "copy-1", "ratings_ref": ref}, publish=publish)
    assert not any(other.glob("*.flac")), "the files did not move"
    assert ratings.put_backs == [] and ratings.rating == 6
