"""Which waiting corrections the app shows, on real Postgres: an album's own title, edition, artist and year show the tags
until approved, and so does every song value on a match that is not certain. The Edits Queue lists them all."""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services.library_browse_postgres import _album_musicbrainz_detail, _album_musicbrainz_release
from music_app.services.musicbrainz_correction_display import apply_correction_display, project_correction_display
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_edition_corrections_postgres import TITLE, _titled
from tests.py.test_musicbrainz_corrections_postgres import (
    NOW, RELEASE, _corrections, _listened, _own_fields, _propose, _rows, _search,
    _track_id, decide_album)

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / \
    "0764_show_an_albums_own_values_until_approved.sql"


def _shown(setup_url, album_key, *, artist="Amberline", title="Harbor Field"):
    """The album as its card, its details (by both of their reads) and a listen to its first song name it."""
    card = {"key": album_key, "name": title, "album_artist": artist, "year": "1994"}
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, {"albums": [card]},
                               connect=lambda _url: isolatedPostgres._connect(setup_url))
    seen = []
    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute("select id from library.local_albums where album_key = %s",
                                      (album_key,)).fetchone()["id"]
        for own_read in (True, False):
            # An artist whose main name is not the tag's: details would name it unless told what to show.
            details = {"name": title, "album_artist": artist, "year": "1994",
                       "musicbrainz_artist": {"canonical_name": "Main Name", "tag_differs": True},
                       "musicbrainz_release": _album_musicbrainz_release(connection, album_id, []),
                       "tracks": [{"disc_number": 1, "track_number": 2, "title": "Song 2", "artist": artist}]}
            shown = None if own_read else _album_musicbrainz_detail(connection, album_id).get("shown") or []
            apply_correction_display(connection, details, album_id=album_id, shown=shown)
            seen.append(details)
    assert seen[0] == seen[1], "both reads of album details agree"
    heard = _listened(setup_url, _track_id(setup_url, f"{album_key}-1"), title="Song 1", artist=artist, album=title,
                      album_artist=artist)
    return card, seen[0], heard


@pytest.mark.parametrize("certain", [False, True])
def test_an_albums_waiting_title_and_year_are_shown_nowhere_until_approved(monkeypatch, certain):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        _propose(connection, "rel-harbor", "year", "1994", "1977", "original_year")
    repository.refresh(observed_at=NOW)
    if certain:  # A waiting title on a certain match, as on an album sent to review whole.
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_album_musicbrainz_releases set certainty_tier = null,"
                               " uncertain_evidence = null where album_key = 'rel-harbor'")
            repository._store_derived(connection, ["rel-harbor"])

    def assert_own_values():
        card, details, heard = _shown(setup_url, "rel-harbor")
        for shown in (card, details):
            assert not {"display_title", "display_year"} & set(shown)
        assert heard["album"] == "Harbor Field"
        assert not _search(setup_url, "Harbour Field"), "nor does search find the title that waits"

    assert_own_values()
    assert _own_fields(repository, "rel-harbor") == {"album": ("review", "pending"), "year": ("review", "pending")}, \
        "the Edits Queue still lists both"

    assert decide_album(service, "approve", "rel-harbor", "review") == 2
    card, details, heard = _shown(setup_url, "rel-harbor")
    assert (card["display_title"], card["display_year"]) == ("Harbour Field", "1977")
    assert (details["display_title"], details["display_year"]) == ("Harbour Field", "1977")
    assert heard["album"] == "Harbour Field"

    assert decide_album(service, "undo", "rel-harbor", "review") == 2
    assert_own_values()


def test_a_waiting_title_and_the_edition_taken_from_it_are_both_shown_only_once_approved(monkeypatch):
    setup_url, _repository, service = _titled(monkeypatch, tier="cautious")

    def named():
        card, details, _heard = _shown(setup_url, "rel-harbor", title=TITLE)
        return [(shown.get("display_title"), shown.get("display_edition")) for shown in (card, details)]

    assert named() == [(None, None)] * 2
    assert decide_album(service, "approve", "rel-harbor", "review") == 2
    assert named() == [("Harbor Field", "Deluxe Edition")] * 2
    assert decide_album(service, "undo", "rel-harbor", "review") == 2
    assert named() == [(None, None)] * 2


def test_0764_marks_an_album_that_shows_a_waiting_edition(monkeypatch):
    setup_url, repository, _service = _titled(monkeypatch, tier="cautious")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set corrected_edition = 'Deluxe Edition'"
                           " where album_key = 'rel-harbor'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
    assert repository.refresh(observed_at=NOW) == 0, "nothing is compared again"
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_edition from library.local_albums where album_key = 'rel-harbor'"
                                  ).fetchone()["corrected_edition"] is None


def _uncertain(connection, album_key):
    connection.execute("update library.local_album_musicbrainz_releases set certainty_tier = 'cautious',"
                       " uncertain_evidence = array['bonus_extras'] where album_key = %s", (album_key,))


def test_a_song_value_that_waits_on_an_uncertain_match_shows_the_tag_and_an_applied_one_stays_shown(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    def songs():
        with isolatedPostgres._connect(setup_url) as connection:
            return {row["track_key"]: (row["corrected_title"], row["corrected_artist"]) for row in connection.execute(
                "select track_key, corrected_title, corrected_artist from library.local_tracks"
                " where track_key in ('rel-cedar-1', 'rel-cedar-2')")}

    repository.refresh(observed_at=NOW)
    assert songs() == {"rel-cedar-1": ("Don’t Wander", None), "rel-cedar-2": (None, "Amberline & Guest Singer")}, \
        "a certain match: the waiting artist is shown at once"

    with isolatedPostgres._connect(setup_url) as connection:
        _uncertain(connection, "rel-cedar")
    repository.refresh(observed_at=NOW)
    assert songs() == {"rel-cedar-1": ("Don’t Wander", None), "rel-cedar-2": (None, None)}
    assert "display_artist" not in _shown(setup_url, "rel-cedar", title="Amber Cedar")[1]["tracks"][0]
    assert [row[-1] for row in _rows(repository, "rel-cedar")] == ["applied", "pending"]

    assert decide_album(service, "approve", "rel-cedar", "review") == 1
    assert songs()["rel-cedar-2"] == (None, "Amberline & Guest Singer")


def test_an_album_artist_that_waits_is_not_shown_as_the_releases_credit_either(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set artist_credit = %s::jsonb where mbid = %s",
                           ('[{"name": "Amberline", "artist_name": "Amberline", "join_phrase": " & "},'
                            ' {"name": "Ben Sol", "artist_name": "Ben Sol", "join_phrase": ""}]', RELEASE))
        _uncertain(connection, "rel-cedar")
    repository.refresh(observed_at=NOW)
    assert _own_fields(repository, "rel-cedar") == {"album_artist": ("review", "pending")}

    def artists():
        card, details, heard = _shown(setup_url, "rel-cedar", title="Amber Cedar")
        return (card.get("display_artist"), "artist_credit_links" in card, details["display_artist"],
                "artist_credit_links" in details, heard["album_artist"])

    own = (None, False, "Amberline", False, "Amberline")
    assert artists() == own
    decide_album(service, "approve", "rel-cedar", "review")
    assert artists() == ("Amberline & Ben Sol", True, "Amberline & Ben Sol", True, "Amberline & Ben Sol")
    decide_album(service, "undo", "rel-cedar", "review")
    assert artists() == own


def test_0764_marks_only_the_albums_that_show_a_waiting_value_and_the_refresh_clears_it(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        # As stored before: rel-harbor shows the title that waits; rel-cedar's certain match keeps its songs.
        connection.execute("update library.local_albums set corrected_title = 'Harbour Field'"
                           " where album_key = 'rel-harbor'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        marked = connection.execute(
            "select albums.album_key, runs.total_albums, runs.completed_at"
            " from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id"
            " join library.musicbrainz_correction_refresh_runs runs on runs.id = marks.run_id").fetchall()
    assert [(row["album_key"], row["total_albums"], row["completed_at"]) for row in marked] == [("rel-harbor", 1, None)]

    assert repository.refresh(observed_at=NOW) == 0, "nothing is compared again"

    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_title from library.local_albums where album_key = 'rel-harbor'"
                                  ).fetchone()["corrected_title"] is None
        assert connection.execute("select corrected_artist from library.local_tracks where track_key = 'rel-cedar-2'"
                                  ).fetchone()["corrected_artist"] == "Amberline & Guest Singer"
        assert connection.execute("select completed_at from library.musicbrainz_correction_refresh_runs"
                                  " order by id desc limit 1").fetchone()["completed_at"] is not None


def test_a_track_whose_length_proves_its_song_on_a_partial_match_shows_the_correction_beside_an_untouched_one(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _uncertain(connection, "rel-cedar")
        # The second track is as long as its song; the first one's length says nothing (no length on MusicBrainz).
        connection.execute("update library.local_tracks set duration_seconds = 200 where track_key = 'rel-cedar-2'")
        connection.execute(
            "update integration.musicbrainz_releases releases set media = jsonb_set(media, '{0,tracks,1,length}', '200000')"
            " from library.local_album_musicbrainz_releases decision"
            " where decision.album_key = 'rel-cedar' and releases.mbid = decision.release_mbid")
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_artist from library.local_tracks where track_key = 'rel-cedar-2'"
                                  ).fetchone()["corrected_artist"] == "Amberline & Guest Singer"
        assert {(row["track_number"], row["pair_proven"]) for row in connection.execute(
            "select track_number, pair_proven from library.local_album_musicbrainz_correction_rows"
            " where album_key = 'rel-cedar'")} == {(1, False), (2, True)}
    assert [row[-1] for row in _rows(repository, "rel-cedar")] == ["applied", "pending"], "it still waits in the queue"
