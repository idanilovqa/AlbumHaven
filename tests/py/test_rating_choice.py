import pytest

from music_app.services.rating_choice import RatingChoiceRequired, RatingChoiceService

CONFIG = {"hmac": {"secret": "test-only-secret-for-rating-choice-refs", "key_version": 1}}


def _copies(*ratings):
    return [{"ref": f"copy-{index}", "rating": rating, "album": "Amber Coast", "artist": "Harbor Lights",
             "folder": f"C:\\fixture\\Amber Coast ({index})", "tracks": 7} for index, rating in enumerate(ratings)]


def _required(copies, choice=None):
    with pytest.raises(RatingChoiceRequired) as raised:
        RatingChoiceService(CONFIG).decide(library_id=1, album_key="harbor lights::amber coast",
                                           copies=copies, choice=choice)
    return raised.value


def _decide(copies, choice):
    return RatingChoiceService(CONFIG).decide(library_id=1, album_key="harbor lights::amber coast",
                                              copies=copies, choice=choice)


def test_copies_with_one_rating_or_one_rated_copy_need_no_choice():
    assert _decide(_copies(8, 8), None) is None
    assert _decide(_copies(8, None), None) is None
    assert _decide(_copies(None, None), None) is None


def test_different_ratings_without_a_choice_are_refused_naming_the_copies_and_their_ref():
    refusal = _required(_copies(8, 6))
    assert refusal.payload["error"] == "rating_choice_required"
    assert refusal.payload["message"] == "These copies have different ratings. Choose the rating to keep."
    assert [copy["rating"] for copy in refusal.payload["copies"]] == [8, 6]
    assert refusal.payload["ratings_ref"].startswith("rc1.1.")


def test_a_choice_keeps_the_chosen_copys_rating():
    ref = _required(_copies(8, 6)).payload["ratings_ref"]
    assert _decide(_copies(8, 6), {"copy_ref": "copy-1", "ratings_ref": ref}) == 6


def test_one_answer_among_several_keeps_the_rating_of_the_join_it_was_made_for():
    ref = _required(_copies(8, 6)).payload["ratings_ref"]
    other = {"copy_ref": "copy-0", "ratings_ref": "rc1.1.another-join"}
    assert _decide(_copies(8, 6), [other, {"copy_ref": "copy-1", "ratings_ref": ref}]) == 6
    assert _required(_copies(8, 6), [other]).payload["ratings_ref"] == ref


def test_ratings_that_changed_since_the_dialog_ask_again_with_the_current_ones():
    ref = _required(_copies(8, 6)).payload["ratings_ref"]
    refusal = _required(_copies(8, 5), {"copy_ref": "copy-1", "ratings_ref": ref})
    assert [copy["rating"] for copy in refusal.payload["copies"]] == [8, 5]
    assert refusal.payload["ratings_ref"] != ref


def test_a_choice_naming_no_listed_or_rated_copy_is_refused():
    copies = _copies(8, 6, None)
    ref = _required(copies).payload["ratings_ref"]
    _required(copies, {"copy_ref": "copy-9", "ratings_ref": ref})
    _required(copies, {"copy_ref": "copy-2", "ratings_ref": ref})
    _required(copies, {"copy_ref": "copy-1", "ratings_ref": "rc1.1.forged"})
    _required(copies, "copy-1")


def test_the_ref_is_bound_to_its_album():
    ref = _required(_copies(8, 6)).payload["ratings_ref"]
    with pytest.raises(RatingChoiceRequired):
        RatingChoiceService(CONFIG).decide(library_id=1, album_key="another::album", copies=_copies(8, 6),
                                           choice={"copy_ref": "copy-1", "ratings_ref": ref})


# Deleting a copy loses its rating only when no remaining copy carries it.

@pytest.mark.parametrize(("ratings", "deleted", "lost"), [
    ((8, 8, 6), 0, False), ((8, 8, 6), 2, True), ((8, 6), 0, True), ((8, None), 0, True), ((None, 8), 0, False),
    ((8, 6, 7), 0, True)], ids=["an-8-of-8-8-6", "the-6-of-8-8-6", "one-of-two", "the-rated-one", "the-unrated-one",
                                 "one-of-three-ratings"])
def test_a_deleted_copy_loses_a_rating_only_when_no_remaining_copy_carries_it(ratings, deleted, lost):
    from music_app.services.rating_choice import rating_lost_by_deleting

    copies = [{"ref": f"copy-{index}", "rating": rating} for index, rating in enumerate(ratings)]
    assert rating_lost_by_deleting(copies, f"copy-{deleted}") is lost
