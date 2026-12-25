"""What cards and Album Details show from MusicBrainz, display only: a remaster or remix year
in parentheses after the original year, "1976 (2001)"; and the files' own track order while a
new order waits to be written."""
from __future__ import annotations

from music_app.services import musicbrainz_correction_display
from music_app.services.musicbrainz_correction_display import apply_correction_display, project_correction_display

URL = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _Connection:
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params):
        return _Cursor(self.rows)


def _row(key, *, corrected=None, original=None, edition=None):
    return {"album_key": key, "corrected_title": None, "corrected_album_artist": None,
            "corrected_release_year": corrected, "original_year": original, "edition_year": edition}


def _card(key, year):
    return {"key": key, "name": "Album", "album_artist": "Band", "year": year, "display_year": str(year)}


def _cards(rows, albums):
    payload = {"albums": albums}
    project_correction_display(URL, payload, connect=lambda _url: _Connection(rows))
    return payload["albums"]


def test_a_card_shows_the_remaster_year_beside_the_original_year_its_tags_already_have():
    [album] = _cards([_row("a", original=1976, edition=2001)], [_card("a", 1976)])
    assert (album["display_year"], album["display_edition_year"]) == ("1976", "2001")
    assert album["year"] == 1976, "the tag year stays"


def test_a_card_shows_the_remaster_year_beside_a_corrected_original_year():
    [album] = _cards([_row("a", corrected=1977, original=1977, edition=2011)], [_card("a", 2011)])
    assert (album["display_year"], album["display_edition_year"]) == ("1977", "2011")


def test_a_card_whose_shown_year_is_not_the_original_shows_no_second_year():
    # The year correction was undone: the tag year shows, and a second year beside it would be wrong.
    [album] = _cards([_row("a", original=1977, edition=2011)], [_card("a", 2011)])
    assert "display_edition_year" not in album


def test_a_card_without_a_second_year_carries_none():
    [album] = _cards([_row("a", corrected=1970, original=1970)], [_card("a", 1991)])
    assert album["display_year"] == "1970" and "display_edition_year" not in album


def _details(monkeypatch, album, shown=()):
    monkeypatch.setattr(musicbrainz_correction_display, "album_display_rows", lambda _connection, album_id: list(shown))
    apply_correction_display(object(), album, album_id=1)
    return album


def test_album_details_show_the_remaster_year_beside_the_original_year(monkeypatch):
    album = _details(monkeypatch, {"name": "Album", "album_artist": "Band", "year": "1976", "tracks": [],
                                   "musicbrainz_release": {"original_year": 1976, "edition_year": 2001}})
    assert album["display_edition_year"] == "2001" and "display_year" not in album


def test_album_details_show_the_remaster_year_beside_a_corrected_original_year(monkeypatch):
    album = _details(monkeypatch, {"name": "Album", "album_artist": "Band", "year": "2011", "tracks": [],
                                   "musicbrainz_release": {"original_year": 1977, "edition_year": 2011}},
                     [{"field": "year", "disc_number": 0, "track_number": 0, "proposed_value": "1977"}])
    assert (album["display_year"], album["display_edition_year"]) == ("1977", "2011")


def test_album_details_without_the_original_year_shown_show_no_second_year(monkeypatch):
    album = _details(monkeypatch, {"name": "Album", "album_artist": "Band", "year": "2011", "tracks": [],
                                   "musicbrainz_release": {"original_year": 1977, "edition_year": 2011}})
    assert "display_edition_year" not in album


def test_album_details_show_the_editions_track_order_at_once_beside_the_tags(monkeypatch):
    # The matched edition's order (and a renumbered extra) shows at once: each moved track gets the number and
    # disc it is shown at; its tags are unchanged until written. A track the order leaves in place gets none.
    tracks = [{"disc_number": 1, "track_number": 1, "title": "Opening"},
              {"disc_number": 1, "track_number": 2, "title": "Closing"},
              {"disc_number": 1, "track_number": 3, "title": "Middle"},
              {"disc_number": 1, "track_number": 12, "title": "Extra Song"}]
    album = _details(monkeypatch, {"name": "Album", "album_artist": "Band", "year": "1976",
                                   "tracks": [dict(track) for track in tracks]},
                     [{"field": "track_number", "disc_number": 1, "track_number": 2, "proposed_value": "3"},
                      {"field": "track_number", "disc_number": 1, "track_number": 3, "proposed_value": "2"},
                      {"field": "disc_number", "disc_number": 1, "track_number": 2, "proposed_value": "2"},
                      {"field": "track_number", "disc_number": 1, "track_number": 12, "proposed_value": "8"}])
    shown = [(track.get("display_disc_number"), track.get("display_track_number")) for track in album["tracks"]]
    assert shown == [(None, None), (2, 3), (None, 2), (None, 8)]
    assert [{key: track[key] for key in ("disc_number", "track_number", "title")} for track in album["tracks"]] == tracks


def test_album_details_list_a_broken_file_proposed_for_deletion_as_local_only(monkeypatch):
    # Until its file is removed, the track stays listed, apart from the album's own songs.
    tracks = [{"disc_number": 1, "track_number": 1, "title": "Opening"},
              {"disc_number": 1, "track_number": 2, "title": "Prelude Fragment"}]
    album = _details(monkeypatch, {"name": "Album", "album_artist": "Band", "year": "1976",
                                   "tracks": [dict(track) for track in tracks]},
                     [{"field": "file", "disc_number": 1, "track_number": 2, "proposed_value": "delete"}])
    assert [track.get("display_local_only") for track in album["tracks"]] == [None, True]


def test_album_details_show_a_change_naming_its_track_on_that_track_alone(monkeypatch):
    # Two songs at one place: the title row names the first, the renumbering row the second. Each shows on its own
    # track; a row naming no track shows at its place as before.
    tracks = [{"key": "first", "disc_number": 1, "track_number": 1, "title": "dawn"},
              {"key": "second", "disc_number": 1, "track_number": 1, "title": "Night One"},
              {"key": "third", "disc_number": 1, "track_number": 2, "title": "noon"}]
    album = _details(monkeypatch, {"name": "Album", "album_artist": "Band", "year": "1976",
                                   "tracks": [dict(track) for track in tracks]},
                     [{"field": "title", "disc_number": 1, "track_number": 1, "proposed_value": "Dawn",
                       "track_key": "first"},
                      {"field": "track_number", "disc_number": 1, "track_number": 1, "proposed_value": "3",
                       "track_key": "second"},
                      {"field": "title", "disc_number": 1, "track_number": 2, "proposed_value": "Noon",
                       "track_key": None}])
    shown = [(track.get("display_title"), track.get("display_track_number")) for track in album["tracks"]]
    assert shown == [("Dawn", None), (None, 3), ("Noon", None)]


def _title_row(key, title, edition):
    return {**_row(key), "corrected_title": title, "corrected_edition": edition}


def test_a_title_that_loses_its_edition_reaches_cards_and_details_with_that_edition_beside_it():
    # Two editions of one album keep apart: the shown title is the same, the edition beside it is not.
    names = {"a": ("Quiet Harbour (Deluxe Edition)", "Deluxe Edition"), "b": ("Quiet Harbour [2011 Remaster]", "2011 Remaster")}
    cards = _cards([_title_row(key, "Quiet Harbour", edition) for key, (_name, edition) in names.items()],
                   [{**_card(key, 1994), "name": name} for key, (name, _edition) in names.items()])
    assert [(card["display_title"], card["display_edition"]) for card in cards] == [
        ("Quiet Harbour", "Deluxe Edition"), ("Quiet Harbour", "2011 Remaster")]
    for name, edition in names.values():
        details = {"name": name, "edition": ""}
        apply_correction_display(None, details, album_id=1, shown=[
            {"field": "album", "proposed_value": "Quiet Harbour"}, {"field": "edition", "proposed_value": edition}])
        assert (details["display_title"], details["display_edition"]) == ("Quiet Harbour", edition)


def test_a_card_names_its_edition_only_where_the_library_holds_another_one():
    held, alone = _cards([{**_row("a"), "card_edition": "Deluxe Edition"},
                          {**_row("b"), "corrected_edition": "2011 Remaster", "edition_placement": "after"}],
                         [_card("a", 1994), _card("b", 1994)])
    assert held["card_edition"] == "Deluxe Edition" and "edition_on_tracks" not in held
    assert "card_edition" not in alone and alone["edition_on_tracks"] is True


def test_an_edition_the_tags_already_hold_is_not_sent_twice():
    [card] = _cards([_title_row("a", "Quiet Harbour", "Deluxe Edition")],
                    [{**_card("a", 1994), "name": "Quiet Harbour", "edition": "Deluxe Edition"}])
    assert "display_title" not in card and "display_edition" not in card
    details = {"name": "Quiet Harbour", "edition": "Deluxe Edition"}
    apply_correction_display(None, details, album_id=1, shown=[
        {"field": "album", "proposed_value": "Quiet Harbour"}, {"field": "edition", "proposed_value": "Deluxe Edition"}])
    assert "display_title" not in details and "display_edition" not in details
