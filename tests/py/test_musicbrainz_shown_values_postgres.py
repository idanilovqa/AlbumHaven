"""The second year on real Postgres: one keyed read gives cards and Album Details the
remaster or remix year beside the original year, for a release or a release group decision."""
from __future__ import annotations

from music_app.services.library_browse_postgres import _album_musicbrainz_release
from music_app.services.musicbrainz_correction_display import apply_correction_display, project_correction_display
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _corrections


def _years(connection, album_key, original, edition):
    connection.execute("update library.local_album_musicbrainz_releases set original_year = %s, edition_year = %s,"
                       " edition_kind = 'remaster' where album_key = %s", (original, edition, album_key))


def test_cards_and_album_details_show_the_second_year_beside_the_original_year(monkeypatch):
    setup_url, _repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _years(connection, "rel-cedar", 1993, 2001)  # a release decision; the tag year is the original
        _years(connection, "rel-else", 1993, 2004)   # a release group decision
        _years(connection, "rel-harbor", 1977, 2011)  # the shown tag year is not the original
        album_id = connection.execute(
            "select id from library.local_albums where album_key = 'rel-cedar'").fetchone()["id"]
        details = {"name": "Amber Cedar", "album_artist": "Amberline", "year": "1993", "tracks": [],
                   "musicbrainz_release": _album_musicbrainz_release(connection, album_id, [])}
        apply_correction_display(connection, details, album_id=album_id)

    payload = {"albums": [{"key": key, "name": "A", "album_artist": "Amberline", "year": 1993, "display_year": "1993"}
                          for key in ("rel-cedar", "rel-else", "rel-harbor", "rel-none")]}
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, payload,
                               connect=lambda _url: isolatedPostgres._connect(setup_url))

    shown = {album["key"]: album.get("display_edition_year") for album in payload["albums"]}
    assert shown == {"rel-cedar": "2001", "rel-else": "2004", "rel-harbor": None, "rel-none": None}
    assert details["display_edition_year"] == "2001" and "display_year" not in details
