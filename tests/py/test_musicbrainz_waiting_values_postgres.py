"""Which waiting corrections the app shows, on real Postgres: every one on a certain match, the album's own title, edition,
artist and year too; on a match that is not certain all but a name of something else, which waits for approval. The
Edits Queue lists them all."""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services import musicbrainz_rules_refresh as rules
from music_app.services.library_browse_postgres import _album_musicbrainz_detail, _album_musicbrainz_release
from music_app.services.musicbrainz_correction_display import apply_correction_display, project_correction_display
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_presses import KEYS, PRESSES, row_says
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
def test_an_unrelated_waiting_title_is_shown_at_once_on_a_certain_match_alone_and_a_year_on_any(monkeypatch, certain):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        _of_something_else(connection)
        _propose(connection, "rel-harbor", "year", "1994", "1977", "original_year")
        # Search lists only albums with files on disk.
        connection.execute("insert into library.local_track_files (track_id, private_path, metadata)"
                           " select id, 'C:/Music/' || track_key || '.flac', '{}'::jsonb from library.local_tracks")
    repository.refresh(observed_at=NOW)
    if certain:  # A waiting title on a certain match, as on an album sent to review whole.
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_album_musicbrainz_releases set certainty_tier = null,"
                               " uncertain_evidence = null where album_key = 'rel-harbor'")
            repository._store_derived(connection, ["rel-harbor"])

    def assert_new_values():
        card, details, heard = _shown(setup_url, "rel-harbor")
        for shown in (card, details):
            assert (shown["display_title"], shown["display_year"]) == ("Harbour Meadow", "1977")
        assert heard["album"] == "Harbour Meadow"
        assert _search(setup_url, "Harbour Meadow"), "search finds the title the app shows"

    def assert_own_values(*, year=None):
        card, details, heard = _shown(setup_url, "rel-harbor")
        for shown in (card, details):
            assert "display_title" not in shown and shown.get("display_year") == year
        assert heard["album"] == "Harbor Field"
        assert not _search(setup_url, "Harbour Meadow"), "nor does search find the title that waits"

    assert_new_values() if certain else assert_own_values(year="1977")
    assert _own_fields(repository, "rel-harbor") == {"album": ("review", "pending"), "year": ("review", "pending")}, \
        "the Edits Queue still lists both"

    assert decide_album(service, "approve", "rel-harbor", "review") == 2
    assert_new_values()

    assert decide_album(service, "undo", "rel-harbor", "review") == 2
    assert_own_values()


def test_a_waiting_title_and_the_edition_taken_from_it_are_both_shown_until_undone(monkeypatch):
    setup_url, _repository, service = _titled(monkeypatch, tier="cautious")

    def named():
        card, details, _heard = _shown(setup_url, "rel-harbor", title=TITLE)
        return [(shown.get("display_title"), shown.get("display_edition")) for shown in (card, details)]

    assert named() == [("Harbor Field", "Deluxe Edition")] * 2
    assert decide_album(service, "approve", "rel-harbor", "review") == 2
    assert named() == [("Harbor Field", "Deluxe Edition")] * 2
    assert decide_album(service, "undo", "rel-harbor", "review") == 2
    assert named() == [(None, None)] * 2


def test_a_waiting_titles_row_is_read_after_each_press_as_the_page_shows_it_then(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        _of_something_else(connection)
    repository.refresh(observed_at=NOW)

    def listed():
        [(row, album)] = [(row, album) for kind in service.edits_queue(section="review")["kinds"]
                          for album in service.edits_queue_page(section="review", kind=kind["kind"], after=None,
                                                                limit=50)["albums"]
                          for row in album["rows"] if (album["album_key"], row["field"]) == ("rel-harbor", "album")]
        return {**row, "section": "review", "album_key": "rel-harbor", "album_title": album["album_title"]}

    for step in PRESSES["waiting"]:
        if step["press"]:
            row = listed()
            assert service.decide_rows(action=step["press"], section="review", actor_account_id=None,
                                       rows=[{key: row[key] for key in KEYS}]) == 1
        assert row_says(listed(), "album_title") == step["row"], step["press"]


def test_0764_marks_an_album_that_shows_a_waiting_edition(monkeypatch):
    setup_url, repository, _service = _titled(monkeypatch, tier="cautious")
    with isolatedPostgres._connect(setup_url) as connection:
        # An edition stored before, which no change of the album proposes any more.
        connection.execute("update library.local_albums set corrected_edition = 'Limited Edition'"
                           " where album_key = 'rel-harbor'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
    assert repository.refresh(observed_at=NOW) == 0, "nothing is compared again"
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select corrected_edition from library.local_albums where album_key = 'rel-harbor'"
                                  ).fetchone()["corrected_edition"] == "Deluxe Edition", "the edition its title names"


def _of_something_else(connection):
    """rel-harbor's release is one of another name, of its own two songs alone."""
    connection.execute("update integration.musicbrainz_releases releases set title = 'Harbour Meadow',"
                       " media = jsonb_build_array(jsonb_set(media -> 1, '{position}', '1'))"
                       " from library.local_album_musicbrainz_releases decision"
                       " where decision.album_key = 'rel-harbor' and releases.mbid = decision.release_mbid")
    connection.execute("update library.local_album_musicbrainz_releases set disc_position = null"
                       " where album_key = 'rel-harbor'")


def _uncertain(connection, album_key):
    connection.execute("update library.local_album_musicbrainz_releases set certainty_tier = 'cautious',"
                       " uncertain_evidence = array['bonus_extras'] where album_key = %s", (album_key,))


def test_an_uncertain_match_shows_a_songs_like_values_and_the_tag_for_a_name_of_something_else(monkeypatch):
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
        connection.execute("update library.local_tracks set title = 'Night Ferry' where track_key = 'rel-cedar-2'")
    repository.refresh(observed_at=NOW)
    assert songs() == {"rel-cedar-1": ("Don’t Wander", None), "rel-cedar-2": (None, "Amberline & Guest Singer")}, \
        "a guest beside the artist shows, another song's title waits"
    assert _shown(setup_url, "rel-cedar", title="Amber Cedar")[1]["tracks"][0]["display_artist"] == "Amberline & Guest Singer"

    assert decide_album(service, "approve", "rel-cedar", "review") == 2
    assert songs()["rel-cedar-2"] == ("Song 2", "Amberline & Guest Singer")


def test_an_album_artist_that_waits_is_not_shown_as_the_releases_credit_either(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set artist_credit = %s::jsonb where mbid = %s",
                           ('[{"name": "Ben Sol", "artist_name": "Ben Sol", "join_phrase": " & "},'
                            ' {"name": "Dana Reed", "artist_name": "Dana Reed", "join_phrase": ""}]', RELEASE))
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
    assert artists() == ("Ben Sol & Dana Reed", True, "Ben Sol & Dana Reed", True, "Ben Sol & Dana Reed")
    decide_album(service, "undo", "rel-cedar", "review")
    assert artists() == own


def test_0764_marks_only_the_albums_that_show_a_waiting_value_and_the_refresh_clears_it(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _of_something_else(connection)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        # As stored before: rel-harbor shows the title that waits; rel-cedar's certain match keeps its songs.
        connection.execute("update library.local_albums set corrected_title = 'Harbour Meadow'"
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


def _numberless(connection, *tracks):
    connection.execute("update library.local_tracks set track_number = null where track_key = any(%s)", (list(tracks),))


def _stored_songs(connection):
    return {row["track_key"]: row["corrected_artist"] for row in connection.execute(
        "select track_key, corrected_artist from library.local_tracks where track_key in ('rel-cedar-1', 'rel-cedar-2')")}


def _name_the_row(connection, track_key):
    """The waiting artist row of rel-cedar names this track, whatever place it names."""
    connection.execute(
        "update library.local_album_musicbrainz_correction_rows set local_track_id ="
        " (select id from library.local_tracks where track_key = %s)"
        " where album_key = 'rel-cedar' and field = 'artist'", (track_key,))


def test_a_change_that_names_its_track_shows_on_it_though_the_track_has_no_number(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        _name_the_row(connection, "rel-cedar-2")
        _numberless(connection, "rel-cedar-2")
        repository._store_shown(connection, ["rel-cedar"])
        assert _stored_songs(connection) == {"rel-cedar-1": None, "rel-cedar-2": "Amberline & Guest Singer"}


def test_a_change_that_names_its_track_shows_there_over_one_that_names_only_the_place(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        _name_the_row(connection, "rel-cedar-2")
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, mode)"
            " select library_id, album_key, field, disc_number, track_number, 'Someone', 'Zed Another', kind, mode"
            " from library.local_album_musicbrainz_correction_rows where album_key = 'rel-cedar' and field = 'artist'")
        repository._store_shown(connection, ["rel-cedar"])
        assert _stored_songs(connection)["rel-cedar-2"] == "Amberline & Guest Singer"
    track = {"key": "rel-cedar-2", "disc_number": 1, "track_number": 2, "title": "Song 2", "artist": "Amberline"}
    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute("select id from library.local_albums where album_key = 'rel-cedar'").fetchone()["id"]
        apply_correction_display(connection, details := {"name": "Amber Cedar", "album_artist": "Amberline", "year": "1994",
                                                         "tracks": [track]}, album_id=album_id)
    assert details["tracks"][0]["display_artist"] == "Amberline & Guest Singer"


def test_values_stored_before_the_rules_are_compared_once_with_progress(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    runs = "library.musicbrainz_correction_refresh_runs"
    with isolatedPostgres._connect(setup_url) as connection:
        # As stored under older rules: the title of an uncertain match waits, although only its case differs.
        connection.execute("update library.local_albums set title = 'the harbour field' where album_key = 'rel-harbor'")
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_correction_rows set mode = 'review'"
                           " where album_key = 'rel-harbor'")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(f"delete from {runs} where reason = %s", (rules.REASON,))
        decided = connection.execute("select count(*) as n from library.local_album_musicbrainz_correction_decisions"
                                     ).fetchone()["n"]
    assert _own_fields(repository, "rel-harbor") == {"album": ("review", "pending")}

    assert repository.refresh(observed_at=NOW) == 2, "the albums with a waiting change"

    assert _own_fields(repository, "rel-harbor") == {"album": ("auto", "applied")}
    with isolatedPostgres._connect(setup_url) as connection:
        [run] = connection.execute(f"select total_albums, checked_albums, completed_at from {runs} where reason = %s",
                                   (rules.REASON,)).fetchall()
        assert run["completed_at"] is not None and run["checked_albums"] == run["total_albums"] == 2
        assert connection.execute("select count(*) as n from library.local_album_musicbrainz_correction_decisions"
                                  ).fetchone()["n"] == decided
        assert rules.libraries_due(connection) is False
    assert repository.refresh(observed_at=NOW) == 0, "once per library"


def test_stored_changes_of_capitals_that_wait_are_compared_once_and_apply(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = 'the harbour field' where album_key = 'rel-harbor'")
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        # As stored under older rules: the change of capitals waits.
        connection.execute("update library.local_album_musicbrainz_correction_rows set mode = 'review'"
                           " where album_key = 'rel-harbor' and field = 'album'")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = %s",
                           (rules.CAPITALS_REASON,))
    assert _own_fields(repository, "rel-harbor") == {"album": ("review", "pending")}

    assert repository.refresh(observed_at=NOW) == 1, "the album with such a change alone"

    assert _own_fields(repository, "rel-harbor") == {"album": ("auto", "applied")}
    assert repository.refresh(observed_at=NOW) == 0, "once per library"


def test_albums_where_two_new_titles_wait_are_compared_once_and_no_others(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    runs = "library.musicbrainz_correction_refresh_runs"
    with isolatedPostgres._connect(setup_url) as connection:
        # As stored under older rules: titles on each other's songs as renames of their own; one title alone elsewhere.
        connection.execute("delete from library.local_album_musicbrainz_correction_rows where field = 'title'")
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, mode)"
            " select albums.library_id, albums.album_key, 'title', 1, stored.track, stored.held, stored.song, 'track_title',"
            " 'review' from library.local_albums albums join (values ('rel-harbor', 1, 'Ferryman', 'Copper Bay'),"
            " ('rel-harbor', 2, 'Low Water', 'The Ferryman'), ('rel-cedar', 1, 'Ferryman', 'Copper Bay'))"
            " as stored(album_key, track, held, song) on stored.album_key = albums.album_key")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(f"delete from {runs} where reason = %s", (rules.CROSSED_TITLES_REASON,))

    assert repository.refresh(observed_at=NOW) == 1, "the album with two such titles alone"

    titles = {key: [row["current_value"] for row in repository.album_rows(album_key=key) if row["field"] == "title"]
              for key in ("rel-harbor", "rel-cedar")}
    assert "Low Water" not in titles["rel-harbor"] and titles["rel-cedar"] == ["Ferryman"], "one compared again"
    with isolatedPostgres._connect(setup_url) as connection:
        [run] = connection.execute(f"select total_albums, checked_albums, completed_at from {runs} where reason = %s",
                                   (rules.CROSSED_TITLES_REASON,)).fetchall()
        assert run["completed_at"] is not None and run["checked_albums"] == run["total_albums"] == 1
        assert rules.libraries_due(connection) is False
    assert repository.refresh(observed_at=NOW) == 0, "once per library"


def test_changes_stored_with_letters_of_another_script_are_compared_once_and_no_others(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    runs = "library.musicbrainz_correction_refresh_runs"
    with isolatedPostgres._connect(setup_url) as connection:
        # As stored under older rules: the release's title differs from the tag by a Cyrillic letter alone.
        connection.execute("update integration.musicbrainz_releases releases set title = '\u041darbor Field'"
                           " from library.local_album_musicbrainz_releases decision"
                           " where decision.album_key = 'rel-harbor' and releases.mbid = decision.release_mbid")
        connection.execute("delete from library.local_album_musicbrainz_correction_rows where album_key = 'rel-harbor'")
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, mode)"
            " select library_id, album_key, 'album', 0, 0, title, '\u041darbor Field', 'small_edit', 'auto' from library.local_albums where album_key = 'rel-harbor'")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(f"delete from {runs} where reason = %s", (rules.LETTERS_REASON,))
    assert _own_fields(repository, "rel-harbor") == {"album": ("auto", "applied")}

    assert repository.refresh(observed_at=NOW) == 1, "the album with such a change alone"

    assert "album" not in _own_fields(repository, "rel-harbor")
    with isolatedPostgres._connect(setup_url) as connection:
        [run] = connection.execute(f"select total_albums, checked_albums, completed_at from {runs} where reason = %s",
                                   (rules.LETTERS_REASON,)).fetchall()
        assert run["completed_at"] is not None and run["checked_albums"] == run["total_albums"] == 1
        assert rules.libraries_due(connection) is False
    assert repository.refresh(observed_at=NOW) == 0, "once per library"


def test_albums_titled_in_another_script_with_a_latin_release_title_are_compared_once_and_no_others(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    runs = "library.musicbrainz_correction_refresh_runs"
    with isolatedPostgres._connect(setup_url) as connection:
        # As stored under older rules: the tag is in Cyrillic letters, and nothing was proposed for it.
        connection.execute("update library.local_albums set title = '\u0412\u0451\u0441\u043b\u0430'"
                           " where album_key = 'rel-harbor'")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute(f"delete from {runs} where reason = %s", (rules.OTHER_SCRIPT_TITLES_REASON,))

    assert repository.refresh(observed_at=NOW) == 1, "the album tagged so alone"

    # Whatever the match's certainty makes of it, the title is never written by itself.
    assert _own_fields(repository, "rel-harbor").get("album", ("review", "pending"))[0] == "review"
    with isolatedPostgres._connect(setup_url) as connection:
        [run] = connection.execute(f"select total_albums, checked_albums, completed_at from {runs} where reason = %s",
                                   (rules.OTHER_SCRIPT_TITLES_REASON,)).fetchall()
        assert run["completed_at"] is not None and run["checked_albums"] == run["total_albums"] == 1
        assert rules.libraries_due(connection) is False
    assert repository.refresh(observed_at=NOW) == 0, "once per library"


def test_a_spoken_bit_is_shown_on_its_numbered_song_after_one_comparison_and_is_never_to_be_written(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = '[01]' where track_key = 'rel-cedar-1'")
        connection.execute(
            "update integration.musicbrainz_releases releases set media = jsonb_set(media, '{0,tracks,0,title}', '\"[dialogue]\"')"
            " from library.local_album_musicbrainz_releases decision"
            " where decision.album_key = 'rel-cedar' and releases.mbid = decision.release_mbid")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = %s", (rules.LETTERS_REASON,))

    assert repository.refresh(observed_at=NOW) == 1, "the album with such a song alone"

    spoken = [row for row in repository.album_rows(album_key="rel-cedar") if row["proposed_value"] == "[dialogue]"]
    assert [(row["field"], row["current_value"], row["state"]) for row in spoken] == [("title", "[01]", "applied")]
    with isolatedPostgres._connect(setup_url) as connection:
        song = connection.execute("select title, corrected_title from library.local_tracks"
                                  " where track_key = 'rel-cedar-1'").fetchone()
    assert (song["title"], song["corrected_title"]) == ("[01]", "[dialogue]")
    to_write = repository.album_write(album_key="rel-cedar", picked=True)["rows"]
    assert "[dialogue]" not in {row["proposed_value"] for row in to_write}


def test_a_credit_with_letters_of_another_script_is_shown_as_the_tag_writes_it():
    from music_app.services.musicbrainz_correction_display import _apply_credited_artist

    in_own_script = "\u0410\u043c\u0431\u0435\u0440"
    for credited, shown in (("\u0410mberline", "Amberline"), (in_own_script, in_own_script)):
        album = {"album_artist": "Amberline", "musicbrainz_release": {"credited_artist": credited}}
        _apply_credited_artist(album)
        assert album["display_artist"] == shown


def test_a_small_fix_undone_on_an_uncertain_match_stays_undone(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = 'the harbour field' where album_key = 'rel-harbor'")
    repository.refresh(observed_at=NOW)
    assert _own_fields(repository, "rel-harbor") == {"album": ("auto", "applied")}
    assert _shown(setup_url, "rel-harbor", title="the harbour field")[0]["display_title"] == "The Harbour Field"
    assert decide_album(service, "undo", "rel-harbor", "applied") == 1
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
        connection.execute("insert into library.musicbrainz_correction_refresh_marks (album_id)"
                           " select id from library.local_albums where album_key = 'rel-harbor'")
    assert repository.refresh(observed_at=NOW) == 1
    assert _own_fields(repository, "rel-harbor") == {"album": ("auto", "undone")}
    assert "display_title" not in _shown(setup_url, "rel-harbor", title="the harbour field")[0]
