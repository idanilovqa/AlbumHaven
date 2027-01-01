"""The library owner's MusicBrainz labels as the Problematic Files index stores them in its items (0393)."""
from __future__ import annotations

import pytest

from music_app.services import musicbrainz_problem_labels as labels

NO_INFO, EXTRA, CORRECTION = "MBID: Album not found", "MBID: Extra local tracks", "Data Correction Needed"


def _album(album_id, *flags, needs_correction=False, has_files=True):
    return {"album_id": album_id, "album_key": f"key-{album_id}", "album_title": f"Album {album_id}",
            "artist_name": "Band", "year": 1999, "cover_path": None, "local_artist_id": 4, "labels": list(flags),
            "needs_correction": needs_correction, "has_files": has_files, "correction_count": 3, "auto_count": 1,
            "review_count": 2, "review_whole": False}


def test_a_listed_album_gains_its_labels_after_its_own_problems_and_a_flagged_one_is_listed_alone():
    items = [(1, {"key": "key-1", "problem_reasons": ["Missing cover art"]}),
             (None, {"key": "loose:1", "entity_kind": "loose_tracks", "problem_reasons": ["Loose"]})]
    albums = {1: _album(1, NO_INFO, needs_correction=True), 2: _album(2, NO_INFO, EXTRA),
              3: _album(3, needs_correction=True), 4: _album(4, NO_INFO, has_files=False)}

    result = dict((item["key"], item) for _album_id, item in labels.labelled_items(items, albums))

    assert result["key-1"]["problem_reasons"] == ["Missing cover art", NO_INFO, CORRECTION]
    assert result["key-1"]["musicbrainz_album_key"] == "key-1"
    assert result["key-1"]["musicbrainz_correction"] == {"album_key": "key-1", "correction_count": 3, "auto_count": 1,
                                                         "review_count": 2, "review_whole": False}
    assert result["loose:1"]["problem_reasons"] == ["Loose"], "only album items carry labels"
    assert result["musicbrainz-album:key-2"]["problem_reasons"] == [NO_INFO, EXTRA]
    assert result["musicbrainz-album:key-2"]["entity_kind"] == "musicbrainz_album"
    assert set(result) == {"key-1", "loose:1", "musicbrainz-album:key-2"}, \
        "a correction alone lists no album, nor does a flag on an album without files"


def test_only_the_owner_sees_the_labels_and_the_opened_detail_keeps_its_rows():
    [(_id, item)] = labels.labelled_items([(1, {"key": "key-1", "problem_reasons": ["Missing cover art"]})],
                                          {1: _album(1, NO_INFO, needs_correction=True)})

    assert labels.owner_view(item, True) is item
    assert labels.owner_view(item, False) == {"key": "key-1", "problem_reasons": ["Missing cover art"]}
    assert labels.owner_reasons(["Missing cover art", NO_INFO, CORRECTION], False) == ["Missing cover art"]
    detail = labels.carry_labels(item, {"key": "key-1", "problem_reasons": ["Missing cover art"], "tracks": []})
    assert detail["problem_reasons"] == ["Missing cover art", NO_INFO, CORRECTION]
    assert detail["musicbrainz_correction"]["review_count"] == 2 and detail["tracks"] == []


def test_tracks_with_an_unclear_recording_list_the_album_with_each_track_and_why_for_the_owner_only():
    label = labels.UNCLEAR_RECORDINGS_LABEL
    tracks = [{"track_id": 31, "disc": 1, "position": 2, "title": "Paper Boats", "reason": "length_conflict"}]
    release = "11111111-1111-4111-8111-111111111111"
    [(_id, item)] = labels.labelled_items([], {1: {**_album(1, label), "unclear_tracks": tracks,
                                                   "unclear_release_mbid": release}})

    assert label in labels.LABELS and item["problem_reasons"] == [label]
    assert item["musicbrainz_unclear_recordings"] == {
        "album_key": "key-1", "release_mbid": release, "musicbrainz_url": f"https://musicbrainz.org/release/{release}",
        "tracks": tracks, "finding": None}
    assert "musicbrainz_unclear_recordings" not in labels.owner_view(
        {"key": "key-1", "problem_reasons": ["Missing cover art", label], **item}, False)
    # Only a real doubt lists an album: an undecided album or a file of several songs is another label's matter.
    assert set(labels.UNCLEAR_RECORDING_REASONS) == {
        "title_conflict", "length_conflict", "credit_conflict", "position_unclear", "recording_missing",
        "provider_exhausted"}
    assert labels.LABEL_PARAMETERS["unclear"] == label and "%(unclear)s" in labels._ALBUM_LABELS_ROW_SQL


def test_missing_track_lengths_list_the_album_with_its_rows_for_the_owner_only():
    remote = labels.REMOTE_INFO_LABEL
    rows = [{"disc_number": 1, "track_number": 2, "title_here": "Two", "length_here": 120, "title_musicbrainz": "II"}]
    album = {**_album(5, remote), "remote_length_rows": rows, "remote_length_total": 3}

    [(_id, item)] = labels.labelled_items([], {5: album})

    assert item["problem_reasons"] == [remote]
    assert item["musicbrainz_remote_lengths"] == {"field": "track length", "missing": 1, "total": 3, "rows": rows}
    assert labels.owner_view(item, False)["problem_reasons"] == []
    assert "musicbrainz_remote_lengths" not in labels.owner_view(item, False)
    detail = labels.carry_labels(item, {"key": item["key"], "problem_reasons": []})
    assert detail["musicbrainz_remote_lengths"]["rows"] == rows


def test_an_album_without_a_matching_edition_is_listed_with_its_label_for_the_owner_only():
    edition = labels.EDITION_MISSING_LABEL
    [(_id, item)] = labels.labelled_items([], {6: _album(6, edition)})

    assert item["problem_reasons"] == [edition]
    assert labels.owner_view(item, False)["problem_reasons"] == []


def test_a_partial_album_is_listed_with_missing_tracks_in_the_summary_and_its_detail_for_the_owner_only():
    partial = labels.MISSING_TRACKS_LABEL
    assert labels.LABEL_PARAMETERS["missing_tracks"] == partial
    assert "MBID: Local album holds fewer tracks than every MusicBrainz edition" not in labels.LABELS
    [(_id, item)] = labels.labelled_items([], {7: _album(7, partial)})

    assert item["problem_reasons"] == [partial]
    assert labels.owner_view(item, False)["problem_reasons"] == []
    detail = labels.carry_labels(item, {"key": item["key"], "problem_reasons": []})
    assert detail["problem_reasons"] == [partial]


def test_only_the_release_matcher_writes_the_partial_album_reason():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "music_app"
    writers = sorted(str(path.relative_to(root)).replace("\\", "/") for path in root.rglob("*.py")
                     if "'musicbrainz_incomplete'" in path.read_text(encoding="utf-8"))
    # musicbrainz_album_info_postgres only deletes it, when a person chooses the album's release.
    assert writers == ["services/musicbrainz_album_info_postgres.py", "services/musicbrainz_problem_labels.py",
                       "services/musicbrainz_release_identity_postgres.py"]


def test_an_album_not_on_discogs_carries_what_was_asked_and_the_closest_releases_with_links_for_the_owner_only():
    absent = labels.LACKS_ALBUM_LABEL
    assert absent == "Discogs: Missing the album" and absent in labels.LABELS
    seen = [{"id": 700, "title": "Tidewater", "artist": "Someone Else", "year": "2004", "why": "By another artist",
             "songs": {"agreeing": 3, "files": 4}, "fits": ["3 of your 4 tracks"]}]
    album = {**_album(8, absent), "discogs_missing": "album",
             "discogs_searched": {"asked": ["“Tidewater” by Band"], "seen": seen, "compared": 0, "closest": None}}

    [(_id, item)] = labels.labelled_items([], {8: album})

    assert item["problem_reasons"] == [absent]
    assert item["discogs_lacks"] == {
        "album_key": "key-8", "missing": "album", "compared": 0, "closest": None, "proposed": False, "asked": ["“Tidewater” by Band"],
        "seen": [{**seen[0], "discogs_url": "https://www.discogs.com/release/700"}]}
    assert "discogs_lacks" not in labels.owner_view(item, False)
    assert labels.carry_labels(item, {"key": item["key"], "problem_reasons": []})["discogs_lacks"]


def test_an_edition_not_on_discogs_carries_the_closest_one_with_what_differs():
    absent = labels.LACKS_EDITION_LABEL
    assert absent == "Discogs: Missing the edition" and absent in labels.LABELS
    closest = {"id": 600, "title": "Tidewater", "artist": "Band", "year": "1998",
               "songs": {"agreeing": 4, "files": 4}, "differs": ["It has 2 discs, your album 1"]}
    album = {**_album(8, absent), "discogs_missing": "edition",
             "discogs_searched": {"asked": [], "seen": [], "compared": 14, "closest": closest}}

    [(_id, item)] = labels.labelled_items([], {8: album})

    assert item["discogs_lacks"] == {
        "album_key": "key-8", "missing": "edition", "asked": [], "seen": [], "compared": 14,
        "closest": {**closest, "discogs_url": "https://www.discogs.com/release/600"}, "proposed": False}
    # An edition that holds part of the files is proposed.
    [(_id, item)] = labels.labelled_items([], {8: {**album, "discogs_proposed": True}})
    assert item["discogs_lacks"]["proposed"] is True and item["discogs_lacks"]["closest"]["id"] == 600


def test_a_release_whose_songs_do_not_support_it_is_not_suggested_and_the_label_stays():
    def detail(missing, *, proposed=False, **searched):
        album = {**_album(8, labels.LACKS_ALBUM_LABEL), "discogs_missing": missing, "discogs_proposed": proposed,
                 "discogs_searched": {"asked": [], "seen": [], "compared": 3, "closest": None, **searched}}
        [(_id, item)] = labels.labelled_items([], {8: album})
        return item["discogs_lacks"]

    old = {"id": 700, "title": "Harbor Lights", "fits": ["Same artist"]}
    few = {"id": 701, "title": "Tidewater", "fits": ["Same artist"], "songs": {"agreeing": 1, "files": 9}}
    assert detail("album", seen=[old, few])["seen"] == []
    assert [detail("edition", closest=closest)["closest"] for closest in (old, few)] == [None, None]
    # A closest edition stored without its counts is measured by its reasons; none proposes without a release.
    held = [{"key": "tracks", "text": "6 of your 9 tracks are on it"}, {"key": "lengths", "agrees": True, "text": "Track lengths agree"}]
    assert detail("edition", proposed=True, closest=old, reasons=held)["closest"]["songs"] == {"agreeing": 6, "files": 9}
    gone = detail("edition", proposed=True, closest=old, reasons=[{**held[0], "text": "2 of your 9 tracks are on it"}, held[1]])
    assert (gone["closest"], gone["proposed"], gone["missing"], gone["compared"]) == (None, False, "edition", 3)


def test_an_item_stored_with_releases_that_may_no_longer_be_suggested_is_read_without_them():
    lacks = {"album_key": "k", "missing": "album", "asked": [], "compared": 0, "closest": None, "proposed": False, "seen": [
        {"id": 700, "fits": ["Same artist"]}, {"id": 701, "songs": {"agreeing": 3, "files": 4}}]}
    stored = {"key": "k", "problem_reasons": [labels.LACKS_ALBUM_LABEL], "discogs_lacks": lacks}
    read = labels.current_names(stored)
    assert [seen["id"] for seen in read["discogs_lacks"]["seen"]] == [701]
    assert read["problem_reasons"] == [labels.LACKS_ALBUM_LABEL] and len(lacks["seen"]) == 2


def test_an_album_says_how_it_stands_with_the_page_its_owner_gives_and_is_not_listed_for_that_alone():
    waiting = {"state": "failed", "url": "https://shop.example/amber", "message": "No list.", "fit": None, "connected_url": None}
    connected = {"state": None, "url": None, "message": None, "fit": None, "connected_url": "https://amberline.bandcamp.com/album/amber"}
    items = [(1, {"key": "key-1", "problem_reasons": ["Missing cover art"]})]
    result = dict((item["key"], item) for _id, item in labels.labelled_items(items, {
        1: {**_album(1), "link": waiting}, 2: {**_album(2, NO_INFO), "link": connected}, 3: {**_album(3), "link": waiting}, 4: _album(4, NO_INFO)}))

    assert set(result) == {"key-1", "musicbrainz-album:key-2", "musicbrainz-album:key-4"}
    first = result["key-1"]
    assert (first["musicbrainz_album_key"], first["problem_reasons"]) == ("key-1", ["Missing cover art"])
    assert first["musicbrainz_link"] == {"state": "failed", "url": "https://shop.example/amber", "site": "shop.example", "message": "No list.",
                                         "fit": None, "pasted": False, "connected": None}
    assert result["musicbrainz-album:key-2"]["musicbrainz_link"]["connected"]["site"] == "Bandcamp"
    assert "musicbrainz_link" not in result["musicbrainz-album:key-4"]
    assert "musicbrainz_link" not in labels.owner_view(first, False) and "musicbrainz_album_key" not in labels.owner_view(first, False)


def test_the_index_is_filled_again_without_the_retired_discogs_label():
    from music_app.services import problematic_index

    assert not any(label.startswith("Discogs: Remote") for label in labels.LABELS)
    assert int(problematic_index.BUILDER_VERSION) >= 19, "stored items still name the retired label"


def test_no_matching_edition_and_an_edition_musicbrainz_lacks_are_one_label():
    """Either reason, or both, lists "MBID: Edition missing on MusicBrainz"; the old name is no label."""
    assert labels.LABEL_PARAMETERS["edition_missing"] == "MBID: Edition missing on MusicBrainz"
    assert "edition" not in labels.LABEL_PARAMETERS
    assert "MBID: No matching edition" not in labels.LABELS
    assert not hasattr(labels, "NO_MATCHING_EDITION_LABEL")


def test_lengths_that_differ_slightly_are_a_label_of_the_albums_decided_release():
    slightly = labels.LENGTHS_DIFFER_LABEL
    assert slightly == "MBID: Lengths differ slightly" and slightly in labels.LABELS
    assert labels.LABEL_PARAMETERS["lengths_differ"] == slightly
    assert labels.LENGTHS_DIFFER_SIGNALS == ("speed_shifted", "length_offset")
    # Read from the album's own decision row, and only when it names a release; the backfill lists such albums too.
    read = " ".join(labels._LENGTHS_DIFFER_SQL.split())
    assert "decided.library_id = albums.library_id and decided.album_key = albums.album_key" in read
    assert "decided.state = 'release'" in read
    assert "decided.signals && array['speed_shifted', 'length_offset']::text[]" in read
    assert labels._LENGTHS_DIFFER_SQL in labels._ALBUM_LABELS_ROW_SQL
    assert labels._LENGTHS_DIFFER_SQL in labels.LABELLED_ALBUM_IDS_SQL
    [(_id, item)] = labels.labelled_items([], {8: _album(8, slightly)})
    assert item["problem_reasons"] == [slightly]
    assert labels.owner_view(item, False)["problem_reasons"] == []


def test_the_old_label_name_filters_as_the_one_label():
    from music_app.services.library_browse_postgres import _problematic_filter_reason

    assert _problematic_filter_reason("MBID: No matching edition") == "MBID: Edition missing on MusicBrainz"
    assert _problematic_filter_reason("MBID: Edition missing on MusicBrainz") == "MBID: Edition missing on MusicBrainz"


def test_the_names_the_short_tags_replaced_still_filter_as_them():
    from music_app.services.library_browse_postgres import _problematic_filter_reason

    assert _problematic_filter_reason("MusicBrainz has no info") == NO_INFO
    assert _problematic_filter_reason("MusicBrainz: artist undecided") == "MBID: Artist undecided"
    assert not set(labels.RETIRED_LABELS) & labels.LABELS
    assert labels.stored_names([NO_INFO, "Missing year"]) == [NO_INFO, "Missing year", "MusicBrainz has no info"]
    # The "is this item labelled" read of an item stored under an old name (the detail's label gate).
    assert set(labels.RETIRED_LABELS) <= set(labels.ITEM_LABELLED_PARAMETERS["musicbrainz_labels"])


def test_an_item_stored_under_the_old_names_reads_as_one_tag_and_shows_no_one_else():
    stored = {"key": "k", "problem_reasons": ["Missing year", "MusicBrainz has no info",
                                              "MBID: Edition missing on MusicBrainz"]}
    named = labels.current_names(stored)
    assert named["problem_reasons"] == ["Missing year", NO_INFO]
    assert labels.owner_view(named, False)["problem_reasons"] == ["Missing year"]
    assert stored["problem_reasons"][1] == "MusicBrainz has no info", "the stored item itself is not changed"
    current = {"key": "k", "problem_reasons": ["Missing year"]}
    assert labels.current_names(current) is current


def test_an_album_whose_files_are_gone_has_no_musicbrainz_tag():
    gone = {"key": "key-1", "inventory_status": "missing", "problem_reasons": [labels.FILES_MISSING_REASON]}
    result = labels.labelled_items([(1, gone)], {1: _album(1, NO_INFO, needs_correction=True, has_files=False),
                                                 2: _album(2, EXTRA, has_files=False)})
    assert result == [(1, gone)], "none beside its own tag, and none lists a kept album"

    stored = {"key": "key-1", "musicbrainz_album_key": "key-1", "musicbrainz_edition_gaps": {},
              "problem_reasons": ["Album not found", "MBID: Missing CD", "MusicBrainz has no info"]}
    assert labels.current_names(stored) == {"key": "key-1", "problem_reasons": ["Files missing"]}


def test_the_old_name_of_files_missing_still_filters():
    from music_app.services.library_browse_postgres import _problematic_filter_reason

    assert _problematic_filter_reason("Album not found") == "Files missing"
    assert labels.stored_names(["Files missing"]) == ["Files missing", "Album not found"]
    assert labels.owner_reasons(["Files missing"], False) == ["Files missing"], "it is no MusicBrainz label"


def test_the_index_is_filled_again_for_the_one_label():
    from music_app.services import problematic_index

    assert int(problematic_index.BUILDER_VERSION) >= 16, "stored items still name the old label"


def _unclear(position, title, seconds, release_title, release_seconds, fits):
    return {"track_id": position, "disc": 1, "position": position, "title": title, "reason": "title_conflict",
            "seconds": seconds, "release_title": release_title, "release_seconds": release_seconds, "fits": fits}


def test_lengths_that_agree_in_place_propose_the_releases_titles_and_never_a_new_order():
    finding, tracks = labels.unclear_recordings_finding([
        _unclear(1, "Paper Boats", 200, "Low Tide", 201.4, [1]),
        _unclear(2, "Low Tide", 300, "Paper Boats", 299, [2]),
        _unclear(3, "night  ferry", 250, "Night Ferry", 250, [3])])

    assert finding == "rename"
    assert [track.get("proposed") for track in tracks] == [
        {"field": "title", "old": "Paper Boats", "new": "Low Tide"},
        {"field": "title", "old": "Low Tide", "new": "Paper Boats"}, None]


def test_lengths_that_fit_only_exchanged_places_propose_those_places_and_never_a_title():
    finding, tracks = labels.unclear_recordings_finding([
        _unclear(1, "Paper Boats", 300, "Paper Boats", 200, [2]),
        _unclear(2, "Low Tide", 200, "Low Tide", 300, [1])])

    assert finding == "reorder"
    assert [track["proposed"] for track in tracks] == [
        {"field": "position", "old": 1, "new": 2}, {"field": "position", "old": 2, "new": 1}]


@pytest.mark.parametrize("tracks", [
    # One agrees in place and one does not: the two cases are never mixed.
    [_unclear(1, "Paper Boats", 200, "Low Tide", 200, [1]), _unclear(2, "Low Tide", 300, "Paper Boats", 200, [1])],
    # A length that fits two other places names no place.
    [_unclear(1, "Paper Boats", 300, "Paper Boats", 200, [2, 3]), _unclear(2, "Low Tide", 200, "Low Tide", 300, [1])],
    # Both would go to the same place.
    [_unclear(1, "Paper Boats", 300, "Paper Boats", 200, [3]), _unclear(2, "Low Tide", 300, "Low Tide", 200, [3])],
    # Nothing is known of the release at the place, or the titles already agree.
    [_unclear(1, "Paper Boats", 300, None, None, [])],
    [_unclear(1, "Paper Boats", 300, "paper boats", 300, [1])],
])
def test_anything_else_proposes_nothing(tracks):
    finding, shown = labels.unclear_recordings_finding(tracks)

    assert finding is None and not any("proposed" in track for track in shown)


def test_an_album_whose_cover_looks_wrong_names_the_suggested_cover_for_the_owner_only():
    wrong = labels.WRONG_COVER_LABEL
    suggestion = {"checked_at": "2031-03-04T12:00:00+00:00", "places": ["the web"],
                  "cover": {"id": "release:x", "url": "https://images.example/a.jpg", "width": 1400, "height": 1400}}
    [(_id, item)] = labels.labelled_items([], {9: {**_album(9, wrong), "cover_doubt": "It names another album.",
                                                   "cover_suggestion": suggestion}})

    assert (item["cover_doubt"], item["cover_suggestion"]) == ("It names another album.", suggestion)
    assert "cover_suggestion" not in labels.owner_view(item, False)
    assert labels.carry_labels(item, {"key": item["key"], "problem_reasons": []})["cover_suggestion"] == suggestion
    assert "cover_suggestion" not in dict(labels.labelled_items([], {9: _album(9, wrong)}))[9]
