"""The rating to keep when Combine makes an edition's differently rated albums one: asked before anything moves,
written on every album before the moves, and put back when the moves fail."""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services.album_folder_combine import AlbumCombineConflict
from music_app.services.rating_choice import RatingChoiceRequired, RatingChoiceService
from tests.py.test_album_edition_combine import _edition_service, _members, _ref

CONFIG = {"hmac": {"secret": "test-only-secret-for-rating-choice-refs", "key_version": 1}}


class _Ratings:
    """AlbumRatingChoice over a dict of this account's album ratings, with the real rule."""

    def __init__(self, ratings):
        self.ratings = dict(ratings)
        self.put_backs = 0

    def apply(self, *, library_id, account_id, album_key, albums, choice):
        copies = [{"ref": album["album_key"], "rating": self.ratings.get(album["album_key"]), **album}
                  for album in albums]
        rating = RatingChoiceService(CONFIG).decide(library_id=library_id, album_key=album_key, copies=copies,
                                                    choice=choice)
        if rating is None:
            return None
        previous = dict(self.ratings)
        self.ratings.update({album["album_key"]: rating for album in albums})
        return {"rating": rating, "previous": previous, "added": [],
                "replaced": [{"album": copy["album"], "artist": "", "rating": copy["rating"]}
                             for copy in copies if copy["rating"] not in (None, rating)]}

    def put_back(self, *, library_id, account_id, applied):
        self.put_backs += 1
        self.ratings = dict(applied["previous"])


def _service(members, calls, ratings, **changes):
    service = _edition_service(members, calls)
    service._ratings = ratings
    for name, value in changes.items():
        setattr(service, name, value)
    return service


def _combine(service, members, choice=None):
    return service.combine_edition(library_id=1, album_key=members[0]["album_key"], keep_ref=_ref(members[0]),
                                   account_id=7, rating_choice=choice)


def _refusal(service, members, choice=None):
    with pytest.raises(RatingChoiceRequired) as raised:
        _combine(service, members, choice)
    return raised.value.payload


def test_differently_rated_albums_are_asked_about_before_anything_moves(tmp_path):
    members = _members(tmp_path)
    keys = [member["album_key"] for member in members]
    ratings = _Ratings({keys[0]: 8, keys[1]: 6})
    calls = {}
    payload = _refusal(_service(members, calls, ratings), members)

    assert payload["message"] == "These copies have different ratings. Choose the rating to keep."
    assert [(copy["album"], copy["tracks"], copy["rating"]) for copy in payload["copies"]] == [
        ("Tidal Atlas (CD 1)", 2, 8), ("Tidal Atlas (CD 2)", 2, 6)]
    assert "relocated" not in calls, "files moved before the rating was chosen"
    assert ratings.ratings == {keys[0]: 8, keys[1]: 6}
    assert calls["reservation"].released


def test_the_chosen_rating_is_on_every_album_before_the_moves_and_reaches_log_history(tmp_path):
    members = _members(tmp_path)
    keys = [member["album_key"] for member in members]
    ratings = _Ratings({keys[0]: 8, keys[1]: 6})
    ref = _refusal(_service(members, {}, ratings), members)["ratings_ref"]
    calls = {}
    seen = []
    service = _service(members, calls, ratings)
    relocate = service._relocate
    service._relocate = lambda **values: seen.append(dict(ratings.ratings)) or relocate(**values)

    result = _combine(service, members, {"copy_ref": keys[1], "ratings_ref": ref})

    assert result["moved"] == 2
    assert seen == [{keys[0]: 6, keys[1]: 6}], "the moves ran before the choice was written"
    [chosen] = [entry for entry in calls["history"] if entry["event_type"] == "album_rating_chosen"]
    assert (chosen["album"], chosen["message"]) == ("Tidal Atlas", "Kept rating 6; replaced Tidal Atlas (CD 1): 8.")


@pytest.mark.parametrize("stored", [{0: 8, 1: 8}, {0: 8}, {}], ids=["same", "one-unrated", "none-rated"])
def test_one_rating_or_one_rated_album_moves_without_asking(tmp_path, stored):
    members = _members(tmp_path)
    keys = [member["album_key"] for member in members]
    ratings = _Ratings({keys[index]: rating for index, rating in stored.items()})
    calls = {}
    assert _combine(_service(members, calls, ratings), members)["moved"] == 2
    assert ratings.ratings == {keys[index]: rating for index, rating in stored.items()}, "a rating changed"
    assert not [entry for entry in calls["history"] if entry["event_type"] == "album_rating_chosen"]


def test_moves_that_fail_put_the_ratings_back_and_move_nothing(tmp_path):
    members = _members(tmp_path)
    keys = [member["album_key"] for member in members]
    ratings = _Ratings({keys[0]: 8, keys[1]: 6})
    ref = _refusal(_service(members, {}, ratings), members)["ratings_ref"]
    calls = {}

    def refuse(**_values):
        raise AlbumCombineConflict("A folder changed on disk. Nothing was moved.")

    service = _service(members, calls, ratings, _relocate=refuse)
    with pytest.raises(AlbumCombineConflict):
        _combine(service, members, {"copy_ref": keys[1], "ratings_ref": ref})

    assert ratings.put_backs == 1 and ratings.ratings == {keys[0]: 8, keys[1]: 6}
    assert all(Path(member["folder_path"]).exists() for member in members)
    assert not [entry for entry in calls.get("history", []) if entry["event_type"] == "album_rating_chosen"]


def test_the_preview_asks_nothing(tmp_path):
    members = _members(tmp_path)
    keys = [member["album_key"] for member in members]
    ratings = _Ratings({keys[0]: 8, keys[1]: 6})
    preview = _service(members, {}, ratings).combine_edition(
        library_id=1, album_key=keys[0], keep_ref=_ref(members[0]), preview=True, account_id=7)
    assert preview["moved"] == 2
