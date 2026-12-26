"""The Last.fm catalogue against real Postgres (migration 0732): the schedule gives local artists pages and queues
the due ones, a page read stores names and numbers and the local items' popularity, and a failure is recorded
without ending anything. Each test owns its library, artists and pages, and asserts only on their rows."""
from __future__ import annotations

import logging
import uuid
from types import SimpleNamespace

import pytest

from music_app.services import lastfm_catalogue_refresh as refresh
from music_app.services import lastfm_catalogue_store as store
from music_app.services.lastfm import LastfmError
from music_app.services.lastfm_catalogue import ArtistTotals, PageItem, SimilarArtist
from music_app.services.lastfm_popularity import read_popularity, score
from tests.py.test_background_jobs_postgres import connect, runtime_url  # noqa: F401 (live fixtures)
from tests.py.test_lastfm_history_import_postgres import _add_album, library  # noqa: F401 (live fixture)


class _Pages:
    """Last.fm's public pages by exact artist name."""

    def __init__(self):
        self.totals: dict[str, ArtistTotals] = {}
        self.tracks: dict[str, list[PageItem]] = {}
        self.albums: dict[str, list[PageItem]] = {}
        self.similar: dict[str, list[str]] = {}
        self.chart: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.down = False

    def _asked(self, method: str, name: str) -> None:
        if self.down:
            raise LastfmError("Last.fm is unavailable.", retryable=True)
        self.requests.append((method, name))

    def artist_totals(self, _config, name):
        self._asked("totals", name)
        return self.totals.get(name)

    def artist_tracks(self, _config, name, page=1):
        self._asked("tracks", name)
        return self.tracks.get(name, []), 1

    def artist_albums(self, _config, name, page=1):
        self._asked("albums", name)
        return self.albums.get(name, []), 1

    def similar_artists(self, _config, name, limit):
        self._asked("similar", name)
        return [SimilarArtist(other, 0.5) for other in self.similar.get(name, [])][:limit]

    def artist_tags(self, _config, name):
        self._asked("tags", name)
        return [("invented genre", 100)]

    def chart_artists(self, _config, limit):
        self._asked("chart", "")
        return [ArtistTotals(name, "", 10, 5) for name in self.chart]

    def tag_artists(self, _config, tag, limit):
        self._asked("tag", tag)
        return []


@pytest.fixture
def catalogue(library, monkeypatch):
    pages = _Pages()
    for name in ("artist_totals", "artist_tracks", "artist_albums", "similar_artists", "artist_tags", "chart_artists",
                 "tag_artists"):
        monkeypatch.setattr(refresh.lastfm, f"get_{name}", getattr(pages, name))
    monkeypatch.setattr(store, "REQUEST_GAP_SECONDS", 0)
    library.config.update(LASTFM_API_ENABLED=True, LASTFM_API_KEY="test-key")
    library.pages = pages
    # Names no other test or library uses.
    library.named = lambda name: f"{name} {library.account_id}"
    yield library
    with library.owner_connect() as connection:
        connection.execute("delete from integration.lastfm_artist_pages where name like %s",
                           (f"% {library.account_id}",))
        connection.execute("delete from integration.lastfm_popularity where updated_at > now() - interval '1 hour' "
                           "and kind = 'artist' and not exists (select 1 from library.local_artists a where a.id = local_id)")
        connection.commit()


def _context(library, **payload):
    return SimpleNamespace(payload=payload, config=library.config, checkpoint=lambda: None,
                           progress=lambda **_fields: None, wait=lambda _seconds: False,
                           logger=logging.getLogger(__name__))


def _page_id(library, name: str) -> int:
    with library.connect() as connection:
        return connection.execute(
            "select id from integration.lastfm_artist_pages where name = %s", (name,)).fetchone()["id"]


def _schedule(library) -> list[tuple[int, int]]:
    """Runs the schedule; the pages it queued for a read, with their priority."""
    del library.queued[:]
    refresh.run_schedule_job(_context(library))
    return [(options["payload"]["page_id"], options["priority"]) for kind, options in library.queued
            if kind == refresh.REFRESH_JOB_KIND]


def _read(library, name: str) -> None:
    refresh.run_refresh_page_job(_context(library, page_id=_page_id(library, name)))


def _popularity(library, kind: str, ids):
    with library.connect() as connection:
        return {key: (row["plays"], row["estimated"]) for key, row in read_popularity(connection, kind, ids).items()}


def _ids(library, table: str, name_column: str, name: str) -> int:
    with library.connect() as connection:
        return connection.execute(
            f"select id from library.{table} where library_id = %s and {name_column} = %s",
            (library.library_id, name)).fetchone()["id"]


def test_the_schedule_gives_a_new_artist_its_page_and_queues_it_and_itself(catalogue):
    band = catalogue.named("Band")
    _add_album(catalogue, band, "First", ["Harbour"])
    queued = _schedule(catalogue)
    assert (_page_id(catalogue, band), refresh.REFRESH_PRIORITY) in queued
    assert (refresh.SCHEDULE_JOB_KIND, {"dedupe_key": "all", "delay_seconds": refresh.SCHEDULE_SECONDS}) in catalogue.queued
    # Read once, it is not due again until its interval passed.
    catalogue.pages.totals[band] = ArtistTotals(band, "", 100, 10)
    _read(catalogue, band)
    assert _page_id(catalogue, band) not in dict(_schedule(catalogue))


def test_without_a_key_nothing_is_read_or_queued(catalogue):
    _add_album(catalogue, catalogue.named("Band"), "First", ["Harbour"])
    catalogue.config["LASTFM_API_KEY"] = ""
    assert _schedule(catalogue) == [] and catalogue.queued == [] and catalogue.pages.requests == []
    refresh.start_catalogue_schedule(catalogue.config)
    assert catalogue.queued == []


def test_a_page_read_stores_its_numbers_and_the_local_popularity(catalogue):
    band, other = catalogue.named("Band"), catalogue.named("Other Band")
    first = _add_album(catalogue, band, "First", ["Harbour", "Tide"])
    copy = _add_album(catalogue, band, "Collected", ["Harbour"], lengths_of="First")
    unlisted = _add_album(catalogue, band, "Unlisted", ["Shore"])
    _schedule(catalogue)
    pages = catalogue.pages
    pages.totals.update({band: ArtistTotals(band, "", 5000, 400), other: ArtistTotals(other, "", 70, 7)})
    pages.tracks[band] = [PageItem("Harbour", 900, 90), PageItem("Shore", 30, 3), PageItem("Elsewhere", 8, 1)]
    pages.albums[band] = [PageItem("First", 2000), PageItem("Collected (Deluxe Edition)", 300)]
    pages.similar.update({band: [other], other: [catalogue.named("Third Band")]})
    _read(catalogue, band)

    artist_id = _ids(catalogue, "local_artists", "name", band)
    assert _popularity(catalogue, "artist", [artist_id]) == {artist_id: (5000, False)}
    # The same recording on two albums shows the same plays; a song the page does not list stays unknown.
    assert _popularity(catalogue, "track", [*first, *copy, *unlisted]) == {
        first[0]: (900, False), copy[0]: (900, False), unlisted[0]: (30, False)}
    albums = {title: _ids(catalogue, "local_albums", "title", title) for title in ("First", "Collected", "Unlisted")}
    assert _popularity(catalogue, "album", list(albums.values())) == {
        albums["First"]: (2000, False), albums["Collected"]: (300, False), albums["Unlisted"]: (30, True)}
    with catalogue.connect() as connection:
        assert read_popularity(connection, "artist", [artist_id])[artist_id]["score"] == score("artist", 5000)
        # The similar artist has totals only, and its own similar artists were never asked for.
        similar = store.load_page(connection, _page_id(catalogue, other))
        assert (similar["plays"], similar["full_fetched_at"]) == (70, None)
        remote_only = connection.execute(
            "select count(*) as items from integration.lastfm_page_items where page_id = %s and name = 'Elsewhere'",
            (_page_id(catalogue, band),)).fetchone()["items"]
    assert remote_only == 1
    assert ("similar", other) not in pages.requests and ("totals", catalogue.named("Third Band")) not in pages.requests


def test_a_new_count_replaces_the_old_one_also_when_lower_and_an_item_no_longer_listed_goes(catalogue):
    band = catalogue.named("Band")
    tracks = _add_album(catalogue, band, "First", ["Harbour", "Tide"])
    _schedule(catalogue)
    pages = catalogue.pages
    pages.totals[band] = ArtistTotals(band, "", 5000, 400)
    pages.tracks[band] = [PageItem("Harbour", 900), PageItem("Tide", 50)]
    _read(catalogue, band)
    pages.totals[band] = ArtistTotals(band, "", 4000, 390)
    pages.tracks[band] = [PageItem("Harbour", 800)]
    _read(catalogue, band)
    artist_id = _ids(catalogue, "local_artists", "name", band)
    assert _popularity(catalogue, "artist", [artist_id]) == {artist_id: (4000, False)}
    assert _popularity(catalogue, "track", tracks) == {tracks[0]: (800, False)}


def test_a_failed_read_is_recorded_and_tried_later_without_raising(catalogue):
    band = catalogue.named("Band")
    _add_album(catalogue, band, "First", ["Harbour"])
    _schedule(catalogue)
    catalogue.pages.down = True
    del catalogue.queued[:]
    _read(catalogue, band)
    with catalogue.connect() as connection:
        page = store.load_page(connection, _page_id(catalogue, band))
        later = connection.execute("select %s > now() as later", (page["next_due_at"],)).fetchone()["later"]
    assert page["last_error"] == "Last.fm is unavailable." and page["plays"] is None and later
    assert catalogue.queued == []


def test_a_page_last_fm_does_not_have_leaves_the_artist_unknown(catalogue):
    band = catalogue.named("Band")
    _add_album(catalogue, band, "First", ["Harbour"])
    _schedule(catalogue)
    _read(catalogue, band)
    artist_id = _ids(catalogue, "local_artists", "name", band)
    with catalogue.connect() as connection:
        assert store.load_page(connection, _page_id(catalogue, band))["missing"] is True
    assert _popularity(catalogue, "artist", [artist_id]) == {}


def test_an_album_the_library_credits_to_the_bands_fuller_name_takes_its_plays_there(catalogue):
    singer, band = catalogue.named("Singer"), catalogue.named("Singer and Friends")
    _add_album(catalogue, singer, "Alone", ["Harbour"])
    _add_album(catalogue, band, "Together", ["River"], song_artists=[singer])
    _schedule(catalogue)
    pages = catalogue.pages
    pages.totals.update({singer: ArtistTotals(singer, "", 1000, 100), band: ArtistTotals(band, "", 40, 4)})
    pages.albums[singer] = [PageItem("Alone", 600), PageItem("Together", 300)]
    _read(catalogue, singer)
    _read(catalogue, band)
    ids = {name: _ids(catalogue, "local_artists", "name", name) for name in (singer, band)}
    assert _popularity(catalogue, "artist", list(ids.values())) == {ids[singer]: (700, False), ids[band]: (340, False)}
    together = _ids(catalogue, "local_albums", "title", "Together")
    assert _popularity(catalogue, "album", [together]) == {together: (300, False)}


def test_an_artist_just_played_here_goes_first_once(catalogue):
    band = catalogue.named("Band")
    heard, skipped = _add_album(catalogue, band, "First", ["Harbour"]), _add_album(
        catalogue, catalogue.named("Skipped Band"), "Other", ["Tide"])
    _schedule(catalogue)
    for name in (band, catalogue.named("Skipped Band")):
        catalogue.pages.totals[name] = ArtistTotals(name, "", 100, 10)
        _read(catalogue, name)
    with catalogue.owner_connect() as connection:
        for track_id, seconds in ((heard[0], 42), (skipped[0], 3)):
            connection.execute(
                """insert into integration.listen_history (library_id, account_id, track_id, played_at,
                       measurement_version, device_id, session_id, measured_listened_seconds,
                       max_measured_contiguous_seconds, last_sequence, finalized)
                   values (%s, %s, %s, now(), 'rendered-pcm-v1', gen_random_uuid(), gen_random_uuid(), %s, %s, 1, true)""",
                (catalogue.library_id, catalogue.account_id, track_id, seconds, seconds))
            connection.commit()
    with catalogue.owner_connect() as connection:
        # Read more than a day ago: a play asks for a new read; the song skipped after 3 seconds asks for nothing.
        connection.execute(
            "update integration.lastfm_artist_pages set full_fetched_at = now() - interval '25 hours' where name like %s",
            (f"% {catalogue.account_id}",))
        connection.commit()
    assert _schedule(catalogue) == [(_page_id(catalogue, band), refresh.PLAYED_PRIORITY)]
    _read(catalogue, band)
    assert _schedule(catalogue) == []


def test_requests_of_every_process_share_one_pace(catalogue, monkeypatch):
    monkeypatch.setattr(store, "REQUEST_GAP_SECONDS", 30)
    with catalogue.connect() as connection:
        store.take_request_slot(connection)
        waits = [store.take_request_slot(connection) for _ in range(2)]
        connection.execute("update integration.lastfm_request_limit set next_request_at = now()")
        connection.commit()
    assert 25 < waits[0] <= 30 < waits[1] <= 60


def test_a_songs_listens_are_read_by_its_file_and_an_unknown_song_is_left_out(catalogue):
    from music_app.services.lastfm_history_import import track_numbers

    band = catalogue.named("Band")
    known, unknown = _add_album(catalogue, band, "First", ["Harbour", "Shore"])
    paths = {known: f"{band}/First/01.flac", unknown: f"{band}/First/02.flac"}
    with catalogue.owner_connect() as connection:
        for track_id, path in paths.items():
            connection.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)",
                               (track_id, path))
        connection.commit()
    _schedule(catalogue)
    catalogue.pages.totals[band] = ArtistTotals(band, "", 5000, 400)
    catalogue.pages.tracks[band] = [PageItem("Harbour", 900, 90)]
    _read(catalogue, band)

    found = track_numbers(catalogue.config, catalogue.account_id, catalogue.library_id,
                          [*paths.values(), "nowhere.flac"])
    # No history is imported for the account, so the song carries everyone's plays and none of its own.
    assert found == {paths[known]: {"listens": 900, "listens_estimated": False}}


def test_an_albums_listens_ride_on_the_album_page_query_and_an_unknown_album_has_none(catalogue):
    from music_app.services.lastfm_track_numbers import album_numbers_sql, album_popularity

    band = catalogue.named("Band")
    _add_album(catalogue, band, "First", ["Harbour", "Shore"])
    _add_album(catalogue, catalogue.named("Other"), "Unheard", ["Quiet"])
    _schedule(catalogue)
    catalogue.pages.totals[band] = ArtistTotals(band, "", 5000, 400)
    catalogue.pages.tracks[band] = [PageItem("Harbour", 900, 90), PageItem("Shore", 300, 40)]
    _read(catalogue, band)

    with catalogue.owner_connect() as connection:
        rows = connection.execute(
            f"select title, {album_numbers_sql('library.local_albums.id')} as album_lastfm "
            "from library.local_albums where library_id = %s", (catalogue.library_id,)).fetchall()
    shown = {row["title"]: album_popularity(row["album_lastfm"]).get("album_popularity") for row in rows}
    assert shown["Unheard"] is None
    assert (shown["First"]["is_visible"], shown["First"]["scrobble_count"]) == (True, 1200)


def test_a_page_under_another_spelling_joins_the_artist_only_by_its_musicbrainz_id(catalogue):
    band, native, namesake = catalogue.named("Band"), catalogue.named("Группа"), catalogue.named("Bandd")
    mbid, other_mbid = str(uuid.uuid4()), str(uuid.uuid4())
    _add_album(catalogue, band, "First", ["Harbour"])
    artist_id = _ids(catalogue, "local_artists", "name", band)
    with catalogue.owner_connect() as connection:
        connection.execute(
            "insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) values (%s, %s, now())",
            (mbid, band))
        for alias in (native, namesake):
            connection.execute(
                "insert into integration.musicbrainz_artist_aliases (artist_mbid, alias_name, alias_normalized, "
                "alias_kind, provenance, observed_at) values (%s, %s, %s, 'Artist name', 'test', now())",
                (mbid, alias, alias.casefold()))
        connection.execute(
            "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state, "
            "decision_source, evidence_summary) values (%s, %s, %s, 'matched', 'automatic', 'test')",
            (catalogue.library_id, artist_id, mbid))
        connection.commit()
    _schedule(catalogue)
    catalogue.pages.totals[band] = ArtistTotals(band, mbid, 5000, 400)
    # Last.fm has the same artist in its own script, and someone else under the third name.
    catalogue.pages.totals[native] = ArtistTotals(native, mbid, 700, 60)
    catalogue.pages.totals[namesake] = ArtistTotals(namesake, other_mbid, 90000, 800)
    try:
        _read(catalogue, band)
        # The other names got pages of their own, due for a read.
        assert {_page_id(catalogue, native), _page_id(catalogue, namesake)} <= set(dict(_schedule(catalogue)))
        _read(catalogue, native)
        _read(catalogue, namesake)

        assert _popularity(catalogue, "artist", [artist_id])[artist_id][0] == 5700
    finally:
        with catalogue.owner_connect() as connection:
            connection.execute("delete from library.local_artist_musicbrainz_matches where library_id = %s",
                               (catalogue.library_id,))
            connection.execute("delete from integration.musicbrainz_artists where mbid = %s", (mbid,))
            connection.commit()
