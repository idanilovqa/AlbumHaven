"""A track whose shown artist is a correction gets its credit line from that artist (Album Details)."""
from __future__ import annotations

from music_app.services.library_browse_postgres import _apply_corrected_track_credits, _link_track_credits
from music_app.services.track_rows import build_track_row_payload


def _album(*tracks):
    album = {"album_artist": "Stonewake", "artist": "Stonewake", "tracks": list(tracks)}
    album["track_rows"] = [build_track_row_payload(track, album=album) for track in tracks]
    return album


def _track(number, **fields):
    return {"path": f"{number}.flac", "title": f"Song {number}", "artist": "Stonewake", "album_artist": "Stonewake",
            "track_number": number, **fields}


def test_a_guest_the_correction_adds_shows_as_a_feat_line_though_the_tag_names_the_album_artist_alone():
    album = _album(_track(1), _track(2, display_artist="Stonewake feat. Mira Halden"),
                   _track(3, display_artist="Other Band; Oren Vale"))
    assert [row["secondary_artist"] for row in album["track_rows"]] == [None, None, None], "the tags credit no guest"

    rows = _apply_corrected_track_credits(album)["track_rows"]

    assert [row["secondary_artist"] for row in rows] == [None, "feat. Mira Halden", "Other Band / Oren Vale"]
    assert rows[1]["secondary_credit"] == [{"lead": "feat. ", "name": "Mira Halden", "join": ""}]
    assert [part["name"] for part in rows[2]["secondary_credit"]] == ["Other Band", "Oren Vale"], "a part per name"
    assert [track["artist"] for track in album["tracks"]] == ["Stonewake"] * 3, "the tags stay"


def test_each_name_of_a_corrected_line_links_to_its_gallery_and_one_the_library_has_no_artist_of_to_its_own():
    album = _apply_corrected_track_credits(
        _album(_track(1, display_artist="Mira Halden; Oren Vale")))

    parts = _link_track_credits(album, {"mira halden": "Mira Halden"})["track_rows"][0]["secondary_credit"]

    assert [(part["name"], part["artist"]) for part in parts] == [("Mira Halden", "Mira Halden"), ("Oren Vale", "Oren Vale")]


def test_a_name_only_a_tag_credits_links_only_where_the_library_has_its_gallery():
    album = _apply_corrected_track_credits(_album(_track(1, artist="Mira Halden; Oren Vale")))

    parts = _link_track_credits(album, {"mira halden": "Mira Halden"})["track_rows"][0]["secondary_credit"]

    assert [(part["name"], part["artist"]) for part in parts] == [("Mira Halden", "Mira Halden"), ("Oren Vale", None)]


def test_a_guest_the_release_spells_another_way_opens_the_library_artist_of_the_same_musicbrainz_artist():
    credit = _credit(("Stonewake", " feat. "), ("The Mira Halden", " & "), ("Oren Vale", ""))
    album = _apply_corrected_track_credits(
        _album(_track(1, display_artist="Stonewake feat. The Mira Halden & Oren Vale")), _media(credit))

    row = _link_track_credits(album, {"mbid-1": "Mira Halden", "the mira halden": "Somebody Else"})["track_rows"][0]

    assert [(part["name"], part["artist"]) for part in row["secondary_credit"]] == [
        ("The Mira Halden", "Mira Halden"), ("Oren Vale", "Oren Vale")]
    assert "corrected_credit_mbids" not in row and all("artist_mbid" not in part for part in row["secondary_credit"])


def test_the_gallery_lookup_takes_the_names_of_the_albums_corrected_track_artists_by_its_key():
    from music_app.services.library_browse_postgres import _ALBUM_CREDIT_GALLERIES_COLUMN

    column = " ".join(_ALBUM_CREDIT_GALLERIES_COLUMN.split())
    assert "from library.local_tracks corrected" in column
    assert "where corrected.album_id = album.id and corrected.corrected_artist is not null" in column


def test_a_corrected_artist_replaces_the_tag_line_and_one_that_is_the_album_artist_shows_none():
    album = _album(_track(1, artist="Stonewake feat. Old Guest", display_artist="Stonewake"),
                   _track(2, artist="Other Band", display_artist="Other Band & Mira Halden"))
    assert [row["secondary_artist"] for row in album["track_rows"]] == ["feat. Old Guest", "Other Band"]

    rows = _apply_corrected_track_credits(album)["track_rows"]

    assert (rows[0]["secondary_artist"], rows[0]["secondary_credit"]) == (None, None)
    assert rows[1]["secondary_artist"] != "Other Band" and "Mira Halden" in rows[1]["secondary_artist"]


def _credit(*names_and_joins):
    return [{"name": name, "join_phrase": join, "artist_mbid": f"mbid-{index}"}
            for index, (name, join) in enumerate(names_and_joins)]


def _media(*credits):
    return [{"position": 1, "tracks": [{"position": index, "artist_credit": credit}
                                       for index, credit in enumerate(credits, start=1)]}]


def test_the_matched_release_names_each_guest_of_a_corrected_credit_though_they_are_joined_by_an_ampersand_or_comma():
    two = _credit(("Stonewake", " feat. "), ("Mira Halden", " & "), ("Oren Vale", ""))
    three = _credit(("Stonewake", " feat. "), ("Mira Halden", ", "), ("Oren Vale", " & "), ("Lys Arden", ""))
    album = _album(_track(1, display_artist="Stonewake feat. Mira Halden & Oren Vale"),
                   _track(2, display_artist="Stonewake feat. Mira Halden, Oren Vale & Lys Arden"),
                   _track(3))

    rows = _apply_corrected_track_credits(album, _media(two, three))["track_rows"]

    assert rows[0]["secondary_credit"] == [{"lead": "feat. ", "name": "Mira Halden", "join": " & "},
                                           {"name": "Oren Vale", "join": ""}]
    assert rows[0]["secondary_artist"] == "feat. Mira Halden & Oren Vale"
    assert [part["name"] for part in rows[1]["secondary_credit"]] == ["Mira Halden", "Oren Vale", "Lys Arden"]
    assert rows[1]["secondary_artist"] == "feat. Mira Halden, Oren Vale & Lys Arden"
    assert rows[2]["secondary_artist"] is None, "an uncorrected track keeps its tag's line"
    linked = _link_track_credits(album, {"mira halden": "Mira Halden", "oren vale": "Oren Vale"})["track_rows"][0]
    assert [part["artist"] for part in linked["secondary_credit"]] == ["Mira Halden", "Oren Vale"], "two links"


def test_a_guest_the_title_names_links_to_the_gallery_of_its_name_and_a_tags_name_without_a_gallery_does_not():
    album = _album(_track(1, title="Song (feat. Mira Halden)", artist="Solo Voice"),
                   _track(2, title="Song featuring Oren Vale"))

    rows = _link_track_credits(album, {"oren vale": "Oren Vale Trio"})["track_rows"]

    assert [(part["name"], part["artist"]) for part in rows[0]["secondary_credit"]] == [
        ("Solo Voice", None), ("Mira Halden", "Mira Halden")]
    assert [part["artist"] for part in rows[1]["secondary_credit"]] == ["Oren Vale Trio"], "the library's own first"


def test_a_band_whose_name_holds_an_ampersand_stays_one_name_as_the_release_credits_it():
    credit = _credit(("Stonewake", " feat. "), ("Halden & Vale", ""))
    album = _album(_track(1, display_artist="Stonewake feat. Halden & Vale"))

    row = _apply_corrected_track_credits(album, _media(credit))["track_rows"][0]

    assert row["secondary_credit"] == [{"lead": "feat. ", "name": "Halden & Vale", "join": ""}]


def test_a_credit_without_the_album_artist_names_everyone_and_one_no_release_track_holds_is_split_as_a_tag():
    credit = _credit(("Other Band", " & "), ("Oren Vale", ""))
    album = _album(_track(1, display_artist="Other Band & Oren Vale"),
                   _track(2, display_artist="Stonewake feat. Mira Halden"))

    rows = _apply_corrected_track_credits(album, _media(credit))["track_rows"]

    assert rows[0]["secondary_credit"] == [{"name": "Other Band", "join": " & "}, {"name": "Oren Vale", "join": ""}]
    assert rows[1]["secondary_credit"] == [{"lead": "feat. ", "name": "Mira Halden", "join": ""}], "the tag's splitting"


def test_a_correction_taken_from_a_tracks_recording_names_each_artist_of_the_recordings_credit():
    # A track credited to the release's band but recorded by others is corrected to its recording's credit.
    recording = _credit(("Other Band", " & "), ("Oren Vale", ""))
    band = _credit(("Halden & Vale", ""))
    media = [{"position": 1, "tracks": [
        {"position": 1, "artist_credit": _credit(("Stonewake", "")), "recording_artist_credit": recording},
        {"position": 2, "artist_credit": _credit(("Stonewake", "")), "recording_artist_credit": band}]}]
    album = _album(_track(1, display_artist="Other Band & Oren Vale"), _track(2, display_artist="Halden & Vale"))

    rows = _apply_corrected_track_credits(album, media)["track_rows"]

    assert rows[0]["secondary_credit"] == [{"name": "Other Band", "join": " & "}, {"name": "Oren Vale", "join": ""}]
    assert rows[1]["secondary_credit"] == [{"name": "Halden & Vale", "join": ""}], "a band's own name stays whole"


def test_a_credit_the_release_gives_every_track_is_put_together_once(monkeypatch):
    from music_app.services import musicbrainz_release_identity as identity

    asked, put_together = [], identity.credit_text
    monkeypatch.setattr(identity, "credit_text", lambda credit: asked.append(credit) or put_together(credit))
    both, alone = (("Stonewake", " feat. "), ("Mira Halden", "")), (("Oren Vale", ""),)
    credits = [_credit(*(alone if number == 40 else both)) for number in range(1, 151)]
    tracks = [_track(number, display_artist=put_together(credit)) for number, credit in enumerate(credits, start=1)]

    rows = _link_track_credits(_apply_corrected_track_credits(_album(*tracks), _media(*credits)),
                               {"mbid-1": "Mira Halden"})["track_rows"]

    assert len(asked) == 2, "one for each different credit"
    assert [row["secondary_artist"] for row in rows[38:41]] == ["feat. Mira Halden", "Oren Vale", "feat. Mira Halden"]
    assert rows[0]["secondary_credit"] == rows[1]["secondary_credit"] == [
        {"lead": "feat. ", "name": "Mira Halden", "join": "", "artist": "Mira Halden"}]
    assert rows[0]["secondary_credit"][0] is not rows[1]["secondary_credit"][0], "each row's line is its own"
