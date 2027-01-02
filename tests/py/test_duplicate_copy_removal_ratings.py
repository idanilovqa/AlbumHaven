"""The rating to keep when Delete folder removes a duplicate copy rated differently from the one that stays: asked
before the folder is staged, kept as the album's rating, and put back whenever the folder is restored."""
import os
from pathlib import Path
import re

import pytest

from music_app.services.duplicate_copy_removal import DuplicateCopyRemovalConflict, DuplicateCopyRemovalService
from music_app.services.rating_choice import RatingChoiceRequired, RatingChoiceService, rating_lost_by_deleting
from tests.py.test_duplicate_copy_removal import _Connection, _fixture, _Reservation


def _rated(rows, *ratings):
    """The detail's two copies, one folder each, their files tagged with ``ratings``."""
    folders = {}
    for row in rows:
        folders.setdefault(Path(row["private_path"]).parent, []).append(row["private_path"])
    return [{"tracks": [{"path": path, "album": "Amber Coast", "album_artist": "Harbor Lights",
                         "album_rating": rating} for path in paths]}
            for paths, rating in zip(folders.values(), ratings)]


class _Ratings:
    """AlbumRatingChoice.apply_to_copies over one album rating, with the real rule; ``own`` is an account rating
    the user set (not seeded), which stays and asks nothing."""

    def __init__(self, config, rating=None, own=False):
        self.config, self.rating, self.own = config, rating, own
        self.put_backs = []
        self.deleted_refs = []

    def apply_to_copies(self, *, library_id, account_id, album_key, title, copies, choice, source, deleted_ref=None):
        self.deleted_refs.append(deleted_ref)
        if self.own or (deleted_ref is not None and not rating_lost_by_deleting(copies, deleted_ref)):
            return None
        chosen = RatingChoiceService(self.config).decide(library_id=library_id, album_key=album_key, copies=copies,
                                                         choice=choice)
        if chosen is None:
            return None
        applied = {"rating": chosen, "previous": self.rating, "copies": list(copies)}
        self.rating = chosen
        return applied

    def put_back(self, *, library_id, account_id, applied):
        self.put_backs.append(applied)
        self.rating = applied["previous"]


def _service(tmp_path, ratings_of, publisher=None, own=False):
    config, rows, files, sidecar, copy_ref, confirmation_ref = _fixture(tmp_path)
    for row, kind in zip(rows, ("main_library", "hoard")):
        row["root_kind"] = kind
    ratings = _Ratings(config, rating=ratings_of[0], own=own)
    staged = []

    class Publisher:
        def persist_targeted_inventory_mutation(self, **_values):
            staged.append(not files[0].parent.exists())
            return {"retired_file_count": 1}

    service = DuplicateCopyRemovalService(
        config, connect=lambda _url: _Connection(rows), load_duplicate_sources=lambda _key: _rated(rows, *ratings_of),
        publisher=publisher or Publisher(), reservation_acquirer=lambda _keys: _Reservation(), ratings=ratings)
    return service, ratings, files, {"library_id": 5, "album_key": "album:key", "copy_ref": copy_ref,
                                     "confirmation_ref": confirmation_ref, "account_id": 3}


def _refusal(service, values, choice=None):
    with pytest.raises(RatingChoiceRequired) as raised:
        service.remove(**values, rating_choice=choice)
    return raised.value.payload


def test_differently_rated_copies_are_asked_about_before_the_folder_is_staged(tmp_path):
    service, ratings, files, values = _service(tmp_path, (8, 6))
    payload = _refusal(service, values)

    assert payload["message"] == "These copies have different ratings. Choose the rating to keep."
    # Both folders are named "Release": the root's name and the path below it tell them apart.
    assert [(copy["folder"], copy["tracks"], copy["rating"]) for copy in payload["copies"]] == [
        (os.path.join("Main Library", "Artist", "Release"), 1, 8), (os.path.join("Hoard", "Artist", "Release"), 1, 6)]
    assert str(tmp_path) not in repr(payload) and not re.search(r"[A-Za-z]:[\\/]", repr(payload)), (
        "a local path reached the client")
    assert files[0].exists() and not list(files[0].parent.parent.glob(".albumhaven-delete-*"))
    assert ratings.rating == 8


def test_the_chosen_rating_stays_and_the_copy_is_deleted(tmp_path):
    service, ratings, files, values = _service(tmp_path, (8, 6))
    ref = _refusal(service, values)["ratings_ref"]
    assert ratings.deleted_refs == ["copy-0"], "the delete did not name the copy it removes"
    assert service.remove(**values, rating_choice={"copy_ref": "copy-0", "ratings_ref": ref}) == {
        "retired_file_count": 1}
    assert ratings.rating == 8 and not files[0].parent.exists() and files[1].exists()


@pytest.mark.parametrize("ratings_of", [(8, 8), (8, None), (None, None)], ids=["same", "one-unrated", "none-rated"])
def test_one_rating_or_one_rated_copy_deletes_without_asking(tmp_path, ratings_of):
    service, ratings, files, values = _service(tmp_path, ratings_of)
    service.remove(**values)
    assert not files[0].parent.exists() and ratings.put_backs == []


def test_an_account_rating_the_user_set_stays_and_asks_nothing(tmp_path):
    service, ratings, files, values = _service(tmp_path, (8, 6), own=True)
    service.remove(**values)
    assert not files[0].parent.exists()


def test_a_restored_folder_puts_the_choice_back(tmp_path):
    class Refusing:
        def persist_targeted_inventory_mutation(self, **_values):
            from music_app.services.duplicate_copy_retirement import DuplicateCopyRetirementConflict
            raise DuplicateCopyRetirementConflict("changed")

    service, ratings, files, values = _service(tmp_path, (8, 6), publisher=Refusing())
    ref = _refusal(service, values)["ratings_ref"]
    with pytest.raises(DuplicateCopyRemovalConflict):
        service.remove(**values, rating_choice={"copy_ref": "copy-1", "ratings_ref": ref})
    assert files[0].read_bytes() == b"audio", "the folder was not restored"
    assert len(ratings.put_backs) == 1 and ratings.rating == 8


def test_a_folder_that_could_not_be_restored_keeps_the_choice(tmp_path, monkeypatch):
    from music_app.services.duplicate_copy_removal import DuplicateCopyRemovalRecoveryError

    class Failing:
        def persist_targeted_inventory_mutation(self, **_values):
            raise RuntimeError("synthetic publication failure")

    service, ratings, files, values = _service(tmp_path, (8, 6), publisher=Failing())
    ref = _refusal(service, values)["ratings_ref"]

    def unrestorable(_source, _staged, error):
        raise DuplicateCopyRemovalRecoveryError("could not be restored") from error

    monkeypatch.setattr(DuplicateCopyRemovalService, "_restore", staticmethod(unrestorable))
    with pytest.raises(DuplicateCopyRemovalRecoveryError):
        service.remove(**values, rating_choice={"copy_ref": "copy-1", "ratings_ref": ref})
    assert ratings.put_backs == [] and ratings.rating == 6, "the choice went while the folder stayed away"
