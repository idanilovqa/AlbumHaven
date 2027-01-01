"""Where the one rule for suggesting a release (``release_suggestion_rule``) is asked about what is stored: older suggestions and the
pages an answer named. Invented albums."""
import pytest

from music_app.services import musicbrainz_problem_labels as labels
from music_app.services.album_page_fit import page_fit, page_supports, supported_replacements

GROUP, OTHER = (f"{digit * 8}-{digit * 4}-4{digit * 3}-8{digit * 3}-{digit * 12}" for digit in "12")
BOX, REVIEW = "https://pages.example/box", "https://pages.example/review"
SONGS = (("Cedar Lantern", 200), ("Harbour Bell", 245), ("Winter Mile", 187), ("Paper Heron", 312))


def _suggestion(group, agreeing, **changes):
    return {"release_group_mbid": group, "title": "Harbour Lights", "year": 1998, "title_agrees": True, "tracks_agree": agreeing, "track_count": 9, **changes}


def _page_of(songs, lengths=True):
    album = {"tracks": [{"id": number, "title": title, "duration_seconds": seconds} for number, (title, seconds) in enumerate(SONGS)]}
    return page_fit(album, [{"title": title, "length": seconds * 1000 if lengths else None} for title, seconds in songs], None, None)


@pytest.mark.parametrize("songs, lengths, supports", [
    (SONGS, True, True), (SONGS[:3], True, True), (SONGS[:2], True, False),
    ([(title, seconds + 60) for title, seconds in SONGS], True, False),  # The titles with other lengths.
    (SONGS, False, True), ((SONGS[1], SONGS[0], *SONGS[2:]), False, False),  # Titles alone, in place and not.
    ((*SONGS, ("Night Ferry", 222)), False, False), (SONGS[:3], False, False)])
def test_a_page_supports_by_lengths_or_by_titles_at_their_places_in_a_list_as_long(songs, lengths, supports):
    assert page_supports(_page_of(songs, lengths)) is supports


def _fit(same=0, by_title=0, apart_count=0, files=5):
    return {"same": same, "by_title": by_title, "apart_count": apart_count, "files": files}


def test_what_could_replace_an_album_has_its_songs_on_the_page_that_names_it():
    named = [{"title": "Box", "url": BOX}, {"title": "Harbour Lights", "url": REVIEW}]

    assert supported_replacements(named, [{"url": "https://www.pages.example/box/", "fit": _fit(3)}, {"url": REVIEW, "fit": _fit(0, 4, 1)}]) == named[:1]
    assert supported_replacements(named, [{"url": BOX}, {"url": REVIEW, "problem": "It lists no tracks."}]) == []
    assert supported_replacements(named, []) == []


def test_what_an_older_rule_stored_is_left_out_as_the_item_is_read():
    note = {"reason": "Only a review names it.", "pages": [{"url": BOX, "fit": _fit(4)}], "replacements": [{"title": "Box", "url": BOX}, {"title": "Lights", "url": REVIEW}]}
    item = {"key": "musicbrainz-album:k", "problem_reasons": ["Data Correction Needed"], "musicbrainz_research": note,
            "musicbrainz_unlinked": {"album_key": "k", "suggestions": [_suggestion(GROUP, 0), _suggestion(OTHER, 7)]},
            "musicbrainz_rare_suggestions": [_suggestion(GROUP, 0), _suggestion(OTHER, 9)]}

    shown = labels.owner_view(item, True)

    assert shown["musicbrainz_unlinked"] == {"album_key": "k", "suggestions": [_suggestion(OTHER, 7)]}
    assert shown["musicbrainz_rare_suggestions"] == [_suggestion(OTHER, 9)]
    assert shown["musicbrainz_research"] == {**note, "replacements": [{"title": "Box", "url": BOX}]}
    assert len(item["musicbrainz_unlinked"]["suggestions"]) == 2, "the stored item is not changed"

    nothing = labels.owner_view({**item, "musicbrainz_unlinked": {"album_key": "k", "suggestions": [_suggestion(GROUP, 1)]},
                                 "musicbrainz_rare_suggestions": [_suggestion(GROUP, 1)]}, True)
    assert nothing["musicbrainz_unlinked"] == {"album_key": "k", "suggestions": []} and "musicbrainz_rare_suggestions" not in nothing
