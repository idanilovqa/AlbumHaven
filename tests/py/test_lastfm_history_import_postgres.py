"""The Last.fm history import against real Postgres (migration 0731): pages are stored once and the read continues
after a stop, every play is matched and each song's plays are stored, and a later run matches only the artists it
touched. Each test owns its account and library, and asserts only on their rows."""
from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace

import pytest
from psycopg.types.json import Jsonb

from music_app.services import lastfm_history_import as history
from music_app.services.lastfm import LastfmError, LastfmScrobble, LastfmSession
from tests.e2e.support import isolatedPostgres
from tests.py.test_background_jobs_postgres import connect, runtime_url  # noqa: F401 (live fixtures)
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

DAY = 86400
START = 1_700_000_000


class _Lastfm:
    """Last.fm's answers: plays newest first and loves, both in pages of two."""

    def __init__(self):
        self.plays: list[LastfmScrobble] = []
        self.loves: list[LastfmScrobble] = []
        self.fail_after_pages: int | None = None
        self.refused = False
        self.requests: list[tuple[int, int]] = []

    def scrobbles_between(self, _config, *, session, after, before, page=1):
        if self.refused:
            raise LastfmError("Invalid session key.", reauthentication_required=True)
        if self.fail_after_pages is not None:
            if self.fail_after_pages == 0:
                raise LastfmError("Last.fm is unavailable.", retryable=True)
            self.fail_after_pages -= 1
        self.requests.append((after, before))
        listed = sorted((play for play in self.plays if after < play.timestamp < before),
                        key=lambda play: -play.timestamp)
        return listed[(page - 1) * 2:page * 2], max(1, -(-len(listed) // 2))

    def loved_tracks(self, _config, *, username, page=1):
        return self.loves[(page - 1) * 2:page * 2], max(1, -(-len(self.loves) // 2))


@pytest.fixture
def library(connect, runtime_url, monkeypatch):
    lastfm = _Lastfm()
    name = f"history-{uuid.uuid4().hex[:10]}"
    # The app's own role may not create libraries, so the test's rows are made and removed by the setup role.
    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    owner_connect = lambda: isolatedPostgres._connect(setup_url)  # noqa: E731
    with owner_connect() as connection:
        account_id = connection.execute(
            "insert into app.accounts (display_name, account_kind, username_display, username_normalized, "
            "contact_email, contact_email_normalized) values (%s, 'managed_user', %s, %s, %s, %s) returning id",
            (name, name, name, f"{name}@example.test", f"{name}@example.test")).fetchone()["id"]
        library_id = connection.execute(
            "insert into library.libraries (owner_account_id, name) values (%s, %s) returning id", (account_id, name)
        ).fetchone()["id"]
        connection.commit()
    queued = []
    monkeypatch.setattr(history, "get_lastfm_scrobbles_between", lastfm.scrobbles_between)
    monkeypatch.setattr(history, "get_lastfm_loved_tracks", lastfm.loved_tracks)
    monkeypatch.setattr(history, "get_lastfm_total_scrobbles", lambda _config, *, session: len(lastfm.plays))
    monkeypatch.setattr(history, "load_saved_lastfm_sessions",
                        lambda _config, _connection, _ids: {account_id: LastfmSession("listener", "key", "")})
    monkeypatch.setattr(history, "PAGE_PAUSE_SECONDS", 0)
    monkeypatch.setattr("music_app.worker.enqueue", lambda _config, kind, **options: queued.append((kind, options)))
    yield SimpleNamespace(account_id=account_id, library_id=library_id, lastfm=lastfm, queued=queued,
                          config={"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=connect,
                          owner_connect=owner_connect)
    with owner_connect() as connection:
        for table in ("local_tracks", "local_albums", "local_artists"):
            connection.execute(f"delete from library.{table} where library_id = %s", (library_id,))
        connection.execute("delete from library.libraries where id = %s", (library_id,))
        connection.execute("delete from app.accounts where id = %s", (account_id,))
        connection.execute("delete from integration.lastfm_changed_artists where library_id = %s", (library_id,))
        connection.commit()


def _add_album(library, artist: str, album: str, titles: list[str], song_artists: list[str] | None = None, *,
               lengths_of: str | None = None) -> list[int]:
    """Songs of one album; each album has its own lengths, so a title two albums share is two recordings,
    unless the album takes another's lengths (`lengths_of`) as a compilation does."""
    with library.owner_connect() as connection:
        key = uuid.uuid4().hex

        def artist_id_of(name: str) -> int:
            return (connection.execute(
                "select id from library.local_artists where library_id = %s and name = %s", (library.library_id, name)
            ).fetchone() or connection.execute(
                "insert into library.local_artists (library_id, artist_key, name) values (%s, %s, %s) returning id",
                (library.library_id, uuid.uuid4().hex, name)).fetchone())["id"]

        artist_id = artist_id_of(artist)
        album_id = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title) values (%s, %s, %s, %s) "
            "returning id", (library.library_id, artist_id, key, album)).fetchone()["id"]
        track_ids = [connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number, "
            "duration_seconds) values (%s, %s, %s, %s, %s, %s, %s) returning id",
            (library.library_id, album_id, artist_id_of((song_artists or [artist] * number)[number - 1]),
             f"{key}-{number}", title, number, 200 + number + 20 * (sum(map(ord, lengths_of or album)) % 9))
        ).fetchone()["id"] for number, title in enumerate(titles, 1)]
        connection.commit()
    return track_ids


def _run(library) -> None:
    history.run_import_job(SimpleNamespace(
        payload={"account_id": library.account_id}, config=library.config,
        checkpoint=lambda: None, progress=lambda **_fields: None, wait=lambda _seconds: False,
        logger=logging.getLogger(__name__)))


def _start(library) -> None:
    history.request_history_import(library.config, library.account_id, library.library_id, "listener")


def _rows(library, query: str) -> list[dict]:
    with library.connect() as connection:
        return connection.execute(query, (library.account_id,)).fetchall()


def _track_plays(library) -> dict[int, tuple[int, int]]:
    return {row["track_id"]: (row["plays"], row["estimated"]) for row in _rows(
        library, "select track_id, plays, estimated from integration.lastfm_track_plays where account_id = %s")}


def _play(day: int, artist: str, title: str, album: str = "") -> LastfmScrobble:
    return LastfmScrobble(timestamp=START + day * DAY, artist=artist, track=title, album=album)


def test_the_first_run_stores_the_whole_history_and_every_songs_plays(library):
    first, second = _add_album(library, "Northern Lights", "Dawn", ["Arrival", "Harbour"])
    library.lastfm.plays = [_play(day, "Northern Lights", title, "Dawn")
                            for day, title in enumerate(["Arrival", "Harbour", "Arrival", "Arrival", "Unknown Song"])]
    _start(library)

    _run(library)

    assert _track_plays(library) == {first: (3, 0), second: (1, 0)}
    assert [row["names"] for row in _rows(
        library, "select count(*) as names from integration.lastfm_play_names where account_id = %s")] == [3]
    assert {row["evidence"] for row in _rows(
        library, "select evidence from integration.lastfm_plays where account_id = %s")} == {"album", "not_in_library"}
    [state] = _rows(library, "select * from integration.lastfm_import_state where account_id = %s")
    assert state["history_complete"] and state["matched_at"] is not None and state["last_error"] is None
    assert state["newest_played_at"] == START + 4 * DAY
    [(kind, options)] = library.queued[1:]
    assert kind == history.IMPORT_JOB_KIND and options["delay_seconds"] == history.REFRESH_SECONDS


def test_a_read_that_fails_continues_from_the_page_it_reached(library):
    [song] = _add_album(library, "Northern Lights", "Dawn", ["Arrival"])
    library.lastfm.plays = [_play(day, "Northern Lights", "Arrival", "Dawn") for day in range(6)]
    library.lastfm.fail_after_pages = 2
    _start(library)

    _run(library)

    [state] = _rows(library, "select * from integration.lastfm_import_state where account_id = %s")
    assert state["last_error"] == "Last.fm is unavailable." and not state["history_complete"]
    # The failed run asks for the next one sooner than a finished run does.
    assert [options["delay_seconds"] for _kind, options in library.queued[-1:]] == [history.RETRY_SECONDS]
    # A page starts at the oldest second already read, so two pages of two reached the fourth newest play.
    assert state["history_before"] == START + 3 * DAY + 1
    library.lastfm.fail_after_pages = None
    library.lastfm.requests.clear()

    _run(library)

    assert library.lastfm.requests[0] == (0, START + 3 * DAY + 1)
    assert _track_plays(library) == {song: (6, 0)}


def test_a_later_run_reads_only_new_plays_and_matches_only_their_artist(library, monkeypatch):
    [arrival] = _add_album(library, "Northern Lights", "Dawn", ["Arrival"])
    [tide] = _add_album(library, "Southern Cross", "Dusk", ["Tide"])
    library.lastfm.plays = [_play(0, "Northern Lights", "Arrival", "Dawn"), _play(1, "Southern Cross", "Tide", "Dusk")]
    _start(library)
    _run(library)
    library.lastfm.plays.append(_play(2, "Southern Cross", "Tide", "Dusk"))
    library.lastfm.requests.clear()
    matched = []
    read_songs = history.store.read_songs
    monkeypatch.setattr(history.store, "read_songs", lambda *args: matched.append(read_songs(*args)) or matched[-1])

    _run(library)

    [(after, _before)] = library.lastfm.requests
    assert after == START + 1 * DAY - history.OVERLAP_SECONDS
    assert [[song.id for song in songs] for songs, _artists in matched] == [[tide]]
    assert _track_plays(library) == {arrival: (1, 0), tide: (2, 0)}


def test_a_play_that_reaches_lastfm_late_with_an_older_time_is_still_counted(library):
    [tide] = _add_album(library, "Southern Cross", "Dusk", ["Tide"])
    library.lastfm.plays = [_play(1, "Southern Cross", "Tide", "Dusk"), _play(3, "Southern Cross", "Tide", "Dusk")]
    _start(library)
    _run(library)
    library.lastfm.plays.append(_play(2, "Southern Cross", "Tide", "Dusk"))
    library.lastfm.requests.clear()

    _run(library)

    assert {after for after, _before in library.lastfm.requests} == {
        START + 3 * DAY - history.OVERLAP_SECONDS, START + 3 * DAY - history.LATE_PLAY_SECONDS}
    assert _track_plays(library) == {tide: (3, 0)}
    library.lastfm.requests.clear()

    _run(library)

    assert len(library.lastfm.requests) == 1


def test_a_compilation_does_not_tie_its_artists_to_each_other(library, monkeypatch):
    [arrival] = _add_album(library, "Northern Lights", "Dawn", ["Arrival"])
    [tide] = _add_album(library, "Southern Cross", "Dusk", ["Tide"])
    north, south = _add_album(library, "Various Artists", "Harbour Nights", ["Lantern", "Quay"],
                              ["Northern Lights", "Southern Cross"])
    library.lastfm.plays = [
        _play(0, "Northern Lights", "Arrival", "Dawn"), _play(1, "Southern Cross", "Tide", "Dusk"),
        _play(2, "Northern Lights", "Lantern", "Harbour Nights"), _play(3, "Southern Cross", "Quay", "Harbour Nights")]
    _start(library)
    _run(library)
    assert _track_plays(library) == {arrival: (1, 0), tide: (1, 0), north: (1, 0), south: (1, 0)}
    library.lastfm.plays.append(_play(4, "Southern Cross", "Quay", "Harbour Nights"))
    matched = []
    read_songs = history.store.read_songs
    monkeypatch.setattr(history.store, "read_songs", lambda *args: matched.append(read_songs(*args)) or matched[-1])

    _run(library)

    # The new play has its own artist's songs matched again, on the compilation too, and nobody else's.
    assert [sorted(song.id for song in songs) for songs, _artists in matched] == [sorted([tide, south])]
    assert _track_plays(library)[south] == (2, 0)


def test_a_long_first_import_is_read_in_parts_that_give_the_lane_back(library, monkeypatch):
    [song] = _add_album(library, "Northern Lights", "Dawn", ["Arrival"])
    library.lastfm.plays = [_play(day, "Northern Lights", "Arrival", "Dawn") for day in range(6)]
    monkeypatch.setattr(history, "PAGES_PER_RUN", 2)
    _start(library)

    _run(library)

    # Two pages of two, then the rest is asked for at once; nothing is matched from a part of the history.
    assert library.queued[-1][1]["delay_seconds"] == 0
    assert history.history_import_status(library.config, library.account_id)["phase"] == "reading"
    assert _track_plays(library) == {}

    runs = 1
    while library.queued[-1][1]["delay_seconds"] == 0:
        _run(library)
        runs += 1

    assert 2 < runs < 8
    assert history.history_import_status(library.config, library.account_id) == {
        "phase": "ready", "plays_stored": 6, "plays_expected": 6, "loves_listed": 0, "error": "",
        # Six plays of a song of 341 s, and nothing played here that was too short to scrobble.
        "listened_seconds": 6.0 * 341, "unscrobbled_seconds": 0.0,
        "unlove_sends": True, "unlove_removed": False}
    assert _track_plays(library) == {song: (6, 0)}


def test_connecting_again_refreshes_only_an_account_that_imported_before(library):
    history.resume_after_connecting(library.config, library.account_id)
    # Love changes that waited for a connection are sent either way.
    assert [kind for kind, _options in library.queued] == ["lastfm.love_send"]

    _start(library)
    library.queued.clear()
    history.resume_after_connecting(library.config, library.account_id)

    assert [(kind, options["dedupe_key"]) for kind, options in library.queued] == [
        ("lastfm.history_import", str(library.account_id)), ("lastfm.love_send", str(library.account_id))]


def test_opening_an_album_reads_plays_and_loves_again_but_not_more_than_twice_a_minute(library):
    history.refresh_for_visit(library.config, library.account_id)
    assert library.queued == []

    _connect_lastfm(library)
    _start(library)
    _run(library)
    library.queued.clear()
    history.refresh_for_visit(library.config, library.account_id)
    _rows(library, """update integration.lastfm_import_state set plays_counted_at = now() - interval '1 minute'
                      where account_id = %s returning account_id""")
    history.refresh_for_visit(library.config, library.account_id)

    assert [(kind, options["dedupe_key"]) for kind, options in library.queued] == [
        ("lastfm.history_import", str(library.account_id))] * 2
    just_read, read_before = [options["delay_seconds"] for _kind, options in library.queued]
    assert 0 < just_read <= history.VISIT_REFRESH_SECONDS and read_before == 0


def test_an_account_last_fm_refuses_stops_until_it_connects_again(library):
    library.lastfm.refused = True
    _start(library)
    library.queued.clear()

    _run(library)

    assert library.queued == []
    assert history.history_import_status(library.config, library.account_id)["error"] == history.IMPORT_FAILED


def test_plays_of_songs_the_library_gains_later_are_matched_then(library):
    _add_album(library, "Northern Lights", "Dawn", ["Arrival"])
    library.lastfm.plays = [_play(0, "Eastern Wind", "Gale", "Storm"), _play(1, "Eastern Wind", "Gale", "Storm")]
    _start(library)
    _run(library)
    assert _track_plays(library) == {}

    [gale] = _add_album(library, "Eastern Wind", "Storm", ["Gale"])
    _run(library)

    assert _track_plays(library) == {gale: (2, 0)}


@pytest.mark.parametrize("held", [("Northern Lights", "Tide"), ("Northern Lights feat. Ada Moss", "Tide"),
                                  ("Northern Lights", "Tide (feat. Ada Moss)")], ids=["no guest", "artist", "title"])
@pytest.mark.parametrize("song_first", [True, False])
def test_a_guest_in_the_artist_in_the_title_or_nowhere_is_one_song(library, held, song_first):
    """Each new play finds the song at once, without a full match, and so does a song the library gains later."""
    _add_album(library, "Other Band", "Dusk", ["Arrival"])
    library.lastfm.plays = [_play(0, "Other Band", "Arrival", "Dusk")]
    _start(library)
    _run(library)
    artist, title = held
    if song_first:
        [tide] = _add_album(library, artist, "Dawn", [title])
        _run(library)
    for day, (sent_artist, sent_title) in enumerate([
            ("Northern Lights ft. Ada Moss", "Tide"), ("Northern Lights", "Tide [feat. Ada Moss]"),
            ("Northern Lights", "Tide"), ("Northern Lights feat. Ada Moss", "Tide")], 1):
        library.lastfm.plays.append(_play(day, sent_artist, sent_title))
        _run(library)
    if not song_first:
        [tide] = _add_album(library, artist, "Dawn", [title])
        _run(library)
    assert _track_plays(library)[tide] == (4, 0)


def test_a_song_credited_to_someone_else_is_found_whichever_comes_first(library):
    """The plays name a singer of the film; the library has the film under its composer."""
    _add_album(library, "Northern Lights", "Dawn", ["Arrival"])
    library.lastfm.plays = [_play(0, "A Singer", "River Song", "The Crossing (Original Motion Picture Soundtrack)")]
    _start(library)
    _run(library)
    assert _track_plays(library) == {}

    river, storm, _credits = _add_album(library, "Composer", "The Crossing", ["River Song", "Storm", "Credits"],
                                        ["Ann Lee", "Bo Ray", "Composer"])
    _run(library)
    assert _track_plays(library) == {river: (1, 0)}

    # A new play under yet another name, of the album the library has by now.
    library.lastfm.plays.append(_play(3, "New Singer", "Storm", "The Crossing OST"))
    _run(library)
    assert _track_plays(library) == {river: (1, 0), storm: (1, 0)}


def test_matching_one_artist_again_keeps_what_the_plays_of_others_between_them_prove(library):
    # Two recordings of one title: only how long it was heard, up to another artist's song, tells which was played.
    [short] = _add_album(library, "Ada Vale", "Rivers", ["Stillwater"])
    [long] = _add_album(library, "Ada Vale", "Winter Light", ["Stillwater"])
    _add_album(library, "Moss Choir", "Fern", ["Bracken"])
    lengths = {row["id"]: int(row["duration_seconds"]) for row in _rows(
        library, "select id, duration_seconds from library.local_tracks where library_id = "
                 "(select id from library.libraries where owner_account_id = %s)")}
    assert abs(lengths[short] - lengths[long]) >= 20
    library.lastfm.plays = [
        LastfmScrobble(START, "Ada Vale", "Stillwater"),
        LastfmScrobble(START + lengths[long], "Moss Choir", "Bracken", "Fern"),
        LastfmScrobble(START + lengths[long] + 210, "Ada Vale", "Stillwater")]
    _start(library)
    _run(library)
    stored = "select played_at, track_id, evidence from integration.lastfm_plays where account_id = %s order by 1"
    first = _rows(library, stored)
    assert (first[0]["track_id"], first[0]["evidence"]) == (long, "length")

    with library.connect() as connection:
        history.rematch_artists(connection, library.account_id, library.library_id, ["ada vale"])
        connection.commit()

    assert _rows(library, stored) == first


def test_songs_are_read_with_the_name_of_the_folder_they_are_in(library):
    [plain, inner] = _add_album(library, "Ada Vale", "Rivers", ["Stillwater", "Bracken"])
    with library.owner_connect() as connection:
        for track_id, path in ((plain, "/music/Rivers/1.flac"), (inner, "D:\\music\\Rivers\\CD2 (instrumental)\\1.flac")):
            connection.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)",
                               (track_id, path))
        connection.commit()
        songs, _artists = history.store.read_songs(connection, library.library_id)
    assert {song.id: song.folder for song in songs} == {plain: "Rivers", inner: "CD2 (instrumental)"}


def test_plays_that_fit_two_songs_are_divided_and_marked_as_estimated(library):
    first_overture, first_other = _add_album(library, "Northern Lights", "Dawn", ["Overture", "Arrival"])
    second_overture, _second_other = _add_album(library, "Northern Lights", "Dusk", ["Overture", "Harbour"])
    library.lastfm.plays = [
        _play(0, "Northern Lights", "Arrival", "Dawn"), _play(1, "Northern Lights", "Arrival", "Dawn"),
        *(_play(day, "Northern Lights", "Overture") for day in range(2, 6))]
    _start(library)

    _run(library)

    plays = _track_plays(library)
    assert plays[first_other] == (2, 0)
    assert plays[first_overture] == (0, 4) and second_overture not in plays


def test_a_songs_shown_plays_add_the_plays_made_here_since_the_import_to_the_imported_ones(library):
    dawn_overture, arrival = _add_album(library, "Northern Lights", "Dawn", ["Overture", "Arrival"])
    _add_album(library, "Northern Lights", "Dusk", ["Overture", "Harbour"])
    overture_path, arrival_path = _add_files(library, [dawn_overture, arrival])
    library.lastfm.plays = [_play(0, "Northern Lights", "Arrival", "Dawn"),
                            *(_play(day, "Northern Lights", "Overture") for day in range(1, 4))]

    def shown() -> dict[str, tuple[int, bool]]:
        return history.imported_track_plays(library.config, library.account_id, library.library_id,
                                            [overture_path, arrival_path, "/not/a/song.flac"])

    def listen(played_at: str, status: str) -> None:
        with library.owner_connect() as connection:
            connection.execute(
                "insert into integration.listen_history (library_id, account_id, track_id, track_key, played_at, "
                f"scrobble_status) values (%s, %s, %s, %s, {played_at}, %s)",
                (library.library_id, library.account_id, arrival, arrival_path, status))
            connection.commit()

    # Before an import the songs keep Album Haven's own count.
    assert shown() == {}
    # Already on Last.fm when the import reads it, so counted there.
    listen("now() - interval '1 hour'", "scrobbled")
    _start(library)
    _run(library)
    assert shown() == {overture_path: (3, True, None), arrival_path: (1, False, None)}

    listen("now() + interval '1 minute'", "scrobbled")
    listen("now() + interval '1 minute'", "pending")
    assert shown()[arrival_path] == (2, False, None)


def test_a_love_marks_every_song_of_its_title_and_a_complete_read_shows_a_removed_one(library):
    first, other = _add_album(library, "Northern Lights", "Dawn", ["Overture", "Arrival"])
    [second] = _add_album(library, "Northern Lights", "Dusk", ["Overture"])
    library.lastfm.loves = [LastfmScrobble(START, "Northern Lights", "Overture"),
                            LastfmScrobble(START, "Northern Lights", "Arrival")]
    _start(library)
    _run(library)

    # Two recordings share the title's love; the other song has its own.
    assert {row["track_id"]: row["shared"] for row in _rows(library, """
        select ties.track_id, ties.shared from integration.lastfm_loves loves
        join integration.lastfm_love_tracks ties on ties.love_id = loves.id
        where loves.account_id = %s""")} == {first: True, second: True, other: False}
    loved = _rows(library, """select ties.track_id from integration.lastfm_loves loves
                              join integration.lastfm_love_tracks ties on ties.love_id = loves.id
                              where loves.account_id = %s and loves.title = 'Overture'""")
    assert {row["track_id"] for row in loved} == {first, second}

    library.lastfm.loves = library.lastfm.loves[:1]
    with library.owner_connect() as connection:
        connection.execute("update integration.lastfm_import_state set loves_read_at = loves_read_at - interval "
                           "'2 days' where account_id = %s", (library.account_id,))
        connection.commit()
    _run(library)

    removed = {row["title"]: row["removed_at"] is not None for row in _rows(
        library, "select title, removed_at from integration.lastfm_loves where account_id = %s")}
    assert removed == {"Overture": False, "Arrival": True}


def _read_all_loves_again(library) -> None:
    with library.owner_connect() as connection:
        connection.execute("update integration.lastfm_import_state set loves_read_at = loves_read_at - interval "
                           "'2 days' where account_id = %s", (library.account_id,))
        connection.commit()
    _run(library)


def _loves_listed(library) -> object:
    return history.history_import_status(library.config, library.account_id)["loves_listed"]


def test_the_import_says_how_many_loved_songs_lastfm_lists_whether_or_not_the_library_has_them(library):
    _connect_lastfm(library)
    library.lastfm.loves = [LastfmScrobble(START + day, "Northern Lights", f"Song {day}") for day in range(5)]
    _start(library)
    assert _loves_listed(library) is None

    _run(library)
    assert _loves_listed(library) == 5  # three pages

    library.lastfm.loves = library.lastfm.loves[:3]
    _read_all_loves_again(library)
    assert _loves_listed(library) == 3


def _love_removed_on(library, path: str) -> object:
    return history.imported_track_plays(library.config, library.account_id, library.library_id, [path])[path][2]


def test_a_love_removed_on_lastfm_stays_here_and_differs_until_it_is_loved_there_again_from_here(library):
    from music_app.services.track_preferences import save_track_preference

    [overture] = _add_album(library, "Northern Lights", "Dawn", ["Overture"])
    [path] = _add_files(library, [overture])
    _connect_lastfm(library)
    library.lastfm.loves = [LastfmScrobble(START, "Northern Lights", "Overture")]
    _start(library)
    _run(library)
    assert _love_removed_on(library, path) is None

    announced = """select refs from library.change_events
                   where account_id = %s and 'track_preferences' = any(kinds) order by revision"""
    before, listed = len(_rows(library, announced)), library.lastfm.loves
    library.lastfm.loves = []
    _read_all_loves_again(library)

    assert _preferences(library) == {path: ("loved", None)}
    assert _love_removed_on(library, path) is not None
    # An open page is told, so its heart turns into half a heart by itself, and whole again when the love returns.
    assert [row["refs"]["track_refs"] for row in _rows(library, announced)[before:]] == [[path]]
    library.lastfm.loves = listed
    _read_all_loves_again(library)
    assert [row["refs"]["track_refs"] for row in _rows(library, announced)[before:]] == [[path]] * 2
    library.lastfm.loves = []
    _read_all_loves_again(library)

    save_track_preference(library.config, path, {"love_tier": "loved", "love_on_lastfm": True},
                          account_id=library.account_id, library_id=library.library_id)

    assert _waiting(library) == [("Northern Lights", "Overture", True)]
    assert _love_removed_on(library, path) is None
    # Until Last.fm has taken the love, a complete read does not call it removed again.
    _read_all_loves_again(library)
    assert _love_removed_on(library, path) is None


def test_an_account_that_chose_so_loses_the_love_removed_on_lastfm_and_gets_it_back_with_it(library):
    loved, obsessed = _add_album(library, "Northern Lights", "Dawn", ["Overture", "Arrival"])
    loved_path, obsessed_path = _add_files(library, [loved, obsessed])
    _connect_lastfm(library)
    library.lastfm.loves = [LastfmScrobble(START, "Northern Lights", "Overture"),
                            LastfmScrobble(START, "Northern Lights", "Arrival")]
    _start(library)
    _run(library)
    _love(library, obsessed_path, "obsessed")
    history.save_love_choices(library.config, library.account_id, {"unlove_removed": True})
    assert history.history_import_status(library.config, library.account_id)["unlove_removed"] is True

    kept, library.lastfm.loves = library.lastfm.loves, []
    _read_all_loves_again(library)

    assert _preferences(library) == {loved_path: ("off", None), obsessed_path: ("obsessed", None)}
    assert _love_removed_on(library, obsessed_path) is not None

    library.lastfm.loves = kept
    _read_all_loves_again(library)

    assert _preferences(library) == {loved_path: ("loved", None), obsessed_path: ("obsessed", None)}
    assert _love_removed_on(library, obsessed_path) is None


def test_love_turned_off_here_stays_on_lastfm_for_an_account_that_chose_so(library):
    songs = _add_album(library, "Northern Lights", "Dawn", ["Overture", "Arrival"])
    kept, sent = _add_files(library, songs)
    _connect_lastfm(library)
    library.lastfm.loves = [LastfmScrobble(START, "Northern Lights", title) for title in ("Overture", "Arrival")]
    _start(library)
    _run(library)
    waiting = "select title, loved from integration.lastfm_love_changes where account_id = %s order by title"

    history.save_love_choices(library.config, library.account_id, {"unlove_sends": False})
    _love(library, kept, "off")
    assert _rows(library, waiting) == []
    # The next read lists it still, and does not turn it on again here.
    _read_all_loves_again(library)
    assert _preferences(library)[kept][0] == "off"

    history.save_love_choices(library.config, library.account_id, {"unlove_sends": True})
    _love(library, sent, "off")
    assert [(row["title"], row["loved"]) for row in _rows(library, waiting)] == [("Arrival", False)]


def test_plays_matched_by_older_rules_are_matched_again_by_the_next_run(library):
    [song] = _add_album(library, "Northern Lights", "Dawn", ["Overture"])
    library.lastfm.plays = [_play(0, "Northern Lights", "Overture", "Dawn")]
    _start(library)
    _run(library)
    with library.owner_connect() as connection:
        connection.execute("delete from integration.lastfm_track_plays where account_id = %s", (library.account_id,))
        connection.execute("update integration.lastfm_import_state set matched_rules = 0 where account_id = %s",
                           (library.account_id,))
        connection.commit()
    _run(library)
    assert [row["track_id"] for row in _rows(
        library, "select track_id from integration.lastfm_track_plays where account_id = %s")] == [song]


def _add_files(library, track_ids: list[int]) -> list[str]:
    """Gives each song a file, the name preferences are kept under."""
    paths = [f"/{uuid.uuid4().hex}/{track_id}.flac" for track_id in track_ids]
    with library.owner_connect() as connection:
        for track_id, path in zip(track_ids, paths):
            connection.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)",
                               (track_id, path))
        connection.commit()
    return paths


def _connect_lastfm(library, **choices) -> None:
    with library.owner_connect() as connection:
        connection.execute("insert into integration.lastfm_settings (account_id, provider_username, settings_payload) "
                           "values (%s, 'listener', %s)", (library.account_id, Jsonb({"settings_payload": choices})))
        connection.execute("insert into integration.lastfm_sessions (account_id, provider_username, "
                           "session_key_encrypted) values (%s, 'listener', 'key')", (library.account_id,))
        connection.commit()


def _love(library, path: str, tier: str) -> None:
    from music_app.services.track_preferences import save_track_preference

    save_track_preference(library.config, path, {"love_tier": tier}, account_id=library.account_id,
                          library_id=library.library_id)


def _preferences(library) -> dict[str, tuple[str, int | None]]:
    return {row["track_key"]: (row["love_tier"], row["rating"]) for row in _rows(
        library, "select track_key, love_tier, rating from app.track_preferences where account_id = %s")}


def _waiting(library) -> list[tuple[str, str, bool]]:
    return [(row["artist"], row["title"], row["loved"]) for row in _rows(
        library, "select artist, title, loved from integration.lastfm_love_changes where account_id = %s")]


def _send(library, monkeypatch) -> list[tuple[str, str, bool]]:
    from music_app.services import lastfm_love_sync

    sent = []
    monkeypatch.setattr(lastfm_love_sync, "set_lastfm_love",
                        lambda _config, *, session, artist, title, loved: sent.append((artist, title, loved)))
    monkeypatch.setattr(lastfm_love_sync, "load_saved_lastfm_sessions",
                        lambda _config, _connection, _ids: {library.account_id: LastfmSession("listener", "key", "")})
    lastfm_love_sync.run_love_send_job(SimpleNamespace(
        payload={"account_id": library.account_id}, config=library.config, checkpoint=lambda: None))
    return sent


def test_an_imported_love_turns_love_on_once_and_one_song_can_leave_it_without_telling_lastfm(library, monkeypatch):
    first, = _add_album(library, "Northern Lights", "Dawn", ["Overture"])
    second, = _add_album(library, "Northern Lights", "Dusk", ["Overture"])
    first_path, second_path = _add_files(library, [first, second])
    _connect_lastfm(library)
    with library.owner_connect() as connection:
        connection.execute("insert into app.track_preferences (account_id, library_id, track_key, rating, love_tier) "
                           "values (%s, %s, %s, 3, 'obsessed')", (library.account_id, library.library_id, second_path))
        connection.commit()
    library.lastfm.loves = [LastfmScrobble(START, "Northern Lights", "Overture")]
    _start(library)

    _run(library)

    # A love gives no stars; a rating and Obsessed stay as they were.
    assert _preferences(library) == {first_path: ("loved", None), second_path: ("obsessed", 3)}

    _love(library, first_path, "off")
    _run(library)

    assert _preferences(library)[first_path] == ("off", None)
    assert _waiting(library) == [] and library.queued[-1][0] == history.IMPORT_JOB_KIND

    _love(library, second_path, "off")

    assert _waiting(library) == [("Northern Lights", "Overture", False)]
    assert _send(library, monkeypatch) == [("Northern Lights", "Overture", False)]
    assert _waiting(library) == []
    assert _rows(library, "select 1 from integration.lastfm_loves where account_id = %s") == []


def test_a_love_set_here_is_sent_once_and_marks_only_its_own_song(library, monkeypatch):
    first, = _add_album(library, "Northern Lights", "Dawn", ["Overture"])
    second, = _add_album(library, "Northern Lights", "Dusk", ["Overture"])
    first_path, second_path = _add_files(library, [first, second])
    _connect_lastfm(library)
    _start(library)
    _run(library)

    _love(library, first_path, "loved")
    _love(library, first_path, "obsessed")
    _love(library, first_path, "off")
    _love(library, first_path, "loved")

    assert library.queued[-1][0] == "lastfm.love_send"
    assert _send(library, monkeypatch) == [("Northern Lights", "Overture", True)]

    # Last.fm lists the love back: the other song of that title stays as it is.
    library.lastfm.loves = [LastfmScrobble(START, "Northern Lights", "Overture")]
    _run(library)

    assert _preferences(library) == {first_path: ("loved", None)}
    assert _waiting(library) == []

    # Nor when Last.fm spells it its own way and a complete read no longer lists the spelling used here.
    library.lastfm.loves = [LastfmScrobble(START, "NORTHERN LIGHTS", "Overture")]
    library.lastfm.plays = [_play(0, "Northern Lights", "A Song The Library Lacks")]
    with library.owner_connect() as connection:
        connection.execute("update integration.lastfm_import_state set loves_read_at = now() - interval '2 days' "
                           "where account_id = %s", (library.account_id,))
        connection.commit()
    _run(library)
    library.lastfm.plays.append(_play(1, "Northern Lights", "Another It Lacks"))
    _run(library)

    assert _preferences(library) == {first_path: ("loved", None)}


@pytest.mark.parametrize("place, names", [
    ("title", ("Northern Lights", "Overture (feat. Ada Moss)")), ("artist", ("Northern Lights feat. Ada Moss", "Overture"))])
def test_a_love_names_the_guest_where_a_scrobble_does(library, place, names):
    song, = _add_album(library, "Northern Lights feat. Ada Moss", "Dawn", ["Overture"])
    path, = _add_files(library, [song])
    _connect_lastfm(library, featured_artists=place)

    _love(library, path, "loved")

    assert _waiting(library) == [(*names, True)]
    # What Last.fm is told to forget is what it was told to love.
    _love(library, path, "off")
    assert _waiting(library) == [(*names, False)]


def test_a_love_that_cannot_be_sent_waits_and_an_unconnected_account_sends_nothing(library, monkeypatch):
    from music_app.services import lastfm_love_sync

    song, = _add_album(library, "Northern Lights", "Dawn", ["Overture"])
    path, = _add_files(library, [song])

    _love(library, path, "loved")
    assert _waiting(library) == []

    _love(library, path, "off")
    _connect_lastfm(library)
    _love(library, path, "loved")
    monkeypatch.setattr(lastfm_love_sync, "load_saved_lastfm_sessions",
                        lambda _config, _connection, _ids: {library.account_id: LastfmSession("listener", "key", "")})

    def refuse(_config, **_love):
        raise LastfmError("Last.fm is unavailable.", retryable=True)

    def send() -> None:
        lastfm_love_sync.run_love_send_job(SimpleNamespace(
            payload={"account_id": library.account_id}, config=library.config, checkpoint=lambda: None,
            logger=logging.getLogger(__name__)))

    monkeypatch.setattr(lastfm_love_sync, "set_lastfm_love", refuse)
    send()

    # It waits and is sent again later on its own.
    assert _waiting(library) == [("Northern Lights", "Overture", True)]
    assert library.queued[-1] == ("lastfm.love_send", {
        "dedupe_key": str(library.account_id), "payload": {"account_id": library.account_id},
        "delay_seconds": lastfm_love_sync.RETRY_SECONDS})

    # One Last.fm refuses outright is dropped, not sent for ever.
    monkeypatch.setattr(lastfm_love_sync, "set_lastfm_love",
                        lambda _config, **_love: (_ for _ in ()).throw(LastfmError("Track not found.")))
    library.queued.clear()
    send()
    assert _waiting(library) == [] and library.queued == []

    # When Last.fm refuses the account itself, the change waits for the next connection.
    _love(library, path, "off")
    monkeypatch.setattr(lastfm_love_sync, "set_lastfm_love", lambda _config, **_love: (_ for _ in ()).throw(
        LastfmError("Invalid session key.", reauthentication_required=True)))
    library.queued.clear()
    send()
    assert _waiting(library) == [("Northern Lights", "Overture", False)] and library.queued == []


def test_a_play_another_source_settled_keeps_its_song_and_leaves_the_estimate(library):
    first_overture, _first_other = _add_album(library, "Northern Lights", "Dawn", ["Overture", "Arrival"])
    second_overture, _second_other = _add_album(library, "Northern Lights", "Dusk", ["Overture", "Harbour"])
    library.lastfm.plays = [
        _play(0, "Northern Lights", "Arrival", "Dawn"),
        *(_play(day, "Northern Lights", "Overture") for day in range(2, 6))]
    _start(library)
    _run(library)
    assert _track_plays(library)[first_overture] == (0, 4)

    with library.owner_connect() as connection:
        connection.execute(
            """update integration.lastfm_plays set track_id = %s, evidence = 'foobar'
               where account_id = %s and evidence = 'ambiguous'
                 and played_at = (select min(played_at) from integration.lastfm_plays
                                  where account_id = %s and evidence = 'ambiguous')""",
            (second_overture, library.account_id, library.account_id))
        history.rematch_artists(connection, library.account_id, library.library_id,
                                [history.store.sent_artist_key("Northern Lights")])
        connection.commit()

    plays = _track_plays(library)
    assert plays[second_overture] == (1, 0) and plays[first_overture] == (0, 3)
    # Matching everything again keeps it.
    _start(library)
    _run(library)
    assert _track_plays(library)[second_overture] == (1, 0)


def test_plays_follow_a_song_whose_title_or_artist_was_edited_and_only_that_artist_is_matched_again(
        library, monkeypatch):
    [gale] = _add_album(library, "Eastern Wind", "Storm", ["Gael"])
    [arrival] = _add_album(library, "Northern Lights", "Dawn", ["Arrival"])
    library.lastfm.plays = [_play(0, "Eastern Wind", "Gale", "Storm"), _play(1, "Eastern Wind", "Gale", "Storm"),
                            _play(2, "Northern Lights", "Arrival", "Dawn")]
    _start(library)
    _run(library)
    assert _track_plays(library) == {arrival: (1, 0)}

    with library.owner_connect() as connection:
        connection.execute("update library.local_tracks set title = 'Gale' where id = %s", (gale,))
        # An update that changes nothing notes nothing.
        connection.execute("update library.local_tracks set title = title where id = %s", (arrival,))
        connection.commit()
    matched = []
    read_songs = history.store.read_songs
    monkeypatch.setattr(history.store, "read_songs", lambda connection, library_id, artist_ids=None: (
        matched.append(artist_ids), read_songs(connection, library_id, artist_ids))[1])
    _run(library)

    assert _track_plays(library) == {arrival: (1, 0), gale: (2, 0)}
    assert [len(artist_ids) for artist_ids in matched] == [1]
    # Nothing changed since: nothing is matched again.
    _run(library)
    assert len(matched) == 1
    # A renamed album and a renamed artist are noted the same way, each for its own artist.
    with library.owner_connect() as connection:
        connection.execute("update library.local_albums set title = 'Tempest' where library_id = %s and title = 'Storm'",
                           (library.library_id,))
        connection.execute("update library.local_artists set name = 'Northern Light' where library_id = %s "
                           "and name = 'Northern Lights'", (library.library_id,))
        connection.commit()
    _run(library)
    assert [len(artist_ids) for artist_ids in matched] == [1, 2]


def test_a_songs_plays_stay_when_its_title_is_edited_to_one_last_fm_never_heard(library):
    [gale] = _add_album(library, "Eastern Wind", "Storm", ["Gale"])
    library.lastfm.plays = [_play(0, "Eastern Wind", "Gale", "Storm"), _play(1, "Eastern Wind", "Gale", "Storm")]
    _start(library)
    _run(library)
    assert _track_plays(library) == {gale: (2, 0)}

    with library.owner_connect() as connection:
        connection.execute("update library.local_tracks set title = 'A Strong Wind' where id = %s", (gale,))
        connection.commit()
    _run(library)

    assert _track_plays(library) == {gale: (2, 0)}


def test_the_listening_time_follows_the_plays_as_later_runs_place_and_move_them(library):
    _add_album(library, "Northern Lights", "Dawn", ["Arrival"])
    library.lastfm.plays = [_play(0, "Northern Lights", "Arrival", "Dawn"), _play(1, "Northern Lights", "Harbour", "Dawn")]
    _start(library)
    _run(library)

    def listened() -> float:
        return history.history_import_status(library.config, library.account_id)["listened_seconds"]

    # What _add_album makes a first song of "Dawn" last.
    length = 341.0
    assert listened() == length
    # A new play of the song adds its length; nothing is added up anew.
    library.lastfm.plays.append(_play(2, "Northern Lights", "Arrival", "Dawn"))
    _run(library)
    assert listened() == 2 * length
