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
from music_app.services.lastfm_popularity import read_popularity, recalculate_artist, score
from music_app.services.song_names import artist_key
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
        self.answer: LastfmError | None = None  # what Last.fm answers every request with instead

    def _asked(self, method: str, name: str) -> None:
        if self.down:
            raise LastfmError("Last.fm is unavailable.", retryable=True)
        self.requests.append((method, name))
        if self.answer:
            raise self.answer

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
    library.config.update(LASTFM_API_ENABLED=True, LASTFM_API_KEY="test-key", LASTFM_API_SECRET="test-secret",
                          ALBUM_HAVEN_BACKGROUND_MODE="worker")
    library.pages = pages
    # Names no other test or library uses.
    library.named = lambda name: f"{name} {library.account_id}"
    # A name of its own without a digit, for what takes a name with one for a title.
    letters = "z" + "".join("bghjknqrsw"[int(digit)] for digit in str(library.account_id))
    library.worded = lambda name: f"{name} {letters}"
    yield library
    with library.owner_connect() as connection:
        connection.execute("delete from integration.lastfm_refresh_hold")
        # Also "Name 7 & Friends": a page left behind would give its plays to a later test's album.
        connection.execute("delete from integration.lastfm_artist_pages where name ~ %s or name = any(%s)",
                           (rf"\m({library.account_id}|{letters})\M", ["Various", "V.A.", "Quiet Tide", "Rock"]))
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


def test_a_new_count_replaces_the_old_one_also_when_lower_and_a_song_no_longer_listed_keeps_its_own(catalogue):
    """A song the list dropped keeps its number until its own lookup answers: an edited title never empties it."""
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
    assert _popularity(catalogue, "track", tracks) == {tracks[0]: (800, False), tracks[1]: (50, False)}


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


def test_files_without_an_artist_get_no_page_and_are_looked_up_one_by_one(catalogue):
    songs = _add_album(catalogue, "Unknown Artist", catalogue.named("First"), ["Harbour"])
    _schedule(catalogue)
    artist_id = _ids(catalogue, "local_artists", "name", "Unknown Artist")
    with catalogue.connect() as connection:
        recalculate_artist(connection, artist_id)
        connection.commit()
        assert connection.execute("select 1 from integration.lastfm_artist_page_links where artist_id = %s",
                                  (artist_id,)).fetchone() is None
        assert connection.execute("select 1 from integration.lastfm_song_lookups where track_id = any(%s)",
                                  (list(songs),)).fetchone() is not None
    assert _popularity(catalogue, "track", songs) == _popularity(catalogue, "artist", [artist_id]) == {}


def test_an_album_the_library_credits_to_the_bands_fuller_name_takes_its_plays_there(catalogue):
    singer = catalogue.named("Paul Harbour")
    band = f"{singer} and Friends"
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


def test_an_album_listed_under_part_of_the_bands_name_counts_for_the_band_alone(catalogue):
    singer, band = catalogue.named("Owen Example"), catalogue.named("Owen Example") + " & The Others"
    alone = _add_album(catalogue, singer, "Alone", ["Harbour", "Rivers"])
    first = _add_album(catalogue, band, "Night Ferry (Disc 1)", ["Lanterns", "Harbour"])
    second = _add_album(catalogue, band, "Night Ferry (Disc 2)", ["Salt Road"])
    _schedule(catalogue)
    pages = catalogue.pages
    pages.totals.update({singer: ArtistTotals(singer, "", 5000, 100), band: ArtistTotals(band, "", 400, 40)})
    pages.albums[singer] = [PageItem("Alone", 2000), PageItem("Night Ferry", 900), PageItem("Night Ferry CD2", 300)]
    pages.tracks[singer] = [PageItem("Harbour", 1500), PageItem("Lanterns", 500), PageItem("Salt Road", 400),
                            PageItem("Rivers", 100)]
    pages.albums[band], pages.tracks[band] = [PageItem("Night Ferry", 90)], [PageItem("Lanterns", 50)]
    _read(catalogue, singer)
    _read(catalogue, band)
    artists = [_ids(catalogue, "local_artists", "name", name) for name in (singer, band)]
    # The album has 1,200 plays on the singer's page and its songs 1,300: once, though it has two discs here.
    assert _popularity(catalogue, "artist", artists) == dict(zip(artists, [(3700, False), (1700, False)]))
    albums = [_ids(catalogue, "local_albums", "title", title) for title in ("Night Ferry (Disc 1)", "Night Ferry (Disc 2)")]
    assert _popularity(catalogue, "album", albums) == {album_id: (1290, False) for album_id in albums}
    # Both have a "Harbour": the band's has what one of its album's three songs has on average.
    assert _popularity(catalogue, "track", [*alone, *first, *second]) == {
        alone[0]: (1100, False), alone[1]: (100, False),
        first[0]: (550, False), first[1]: (400, False), second[0]: (400, False)}
    # Read again, nothing is counted twice.
    _read(catalogue, singer)
    _read(catalogue, band)
    assert _popularity(catalogue, "artist", artists) == dict(zip(artists, [(3700, False), (1700, False)]))


def test_of_two_artists_with_the_album_the_one_heard_more_gets_the_plays(catalogue):
    singer = catalogue.named("Paul Harbour")
    less, more = catalogue.named("Harbour Lights"), singer + " & Harbour Lights"
    for name in (less, more):
        _add_album(catalogue, name, "Night Ferry", ["Lanterns", "Salt Road"])
    _add_album(catalogue, singer, "Alone", ["Rivers"])
    _schedule(catalogue)
    pages = catalogue.pages
    for name, plays in ((singer, 5000), (less, 100), (more, 700)):
        pages.totals[name] = ArtistTotals(name, "", plays, 10)
        pages.albums[name] = [PageItem("Night Ferry", plays // 10)]
        pages.tracks[name] = [PageItem("Lanterns", plays // 20), PageItem("Salt Road", plays // 20)]
    for name in (singer, less, more, less):
        _read(catalogue, name)
    artists = [_ids(catalogue, "local_artists", "name", name) for name in (singer, less, more)]
    assert _popularity(catalogue, "artist", artists) == dict(zip(artists, [(4500, False), (100, False), (1200, False)]))


def test_two_unconnected_artists_never_both_get_an_albums_plays_whoever_is_read_last(catalogue):
    other, less, more = catalogue.named("Copper Lane"), catalogue.named("Harbour Lights"), catalogue.named("Salt Choir")
    for name in (less, more):
        _add_album(catalogue, name, "Night Ferry", ["Lanterns", "Salt Road"])
    _add_album(catalogue, other, "Alone", ["Rivers"])
    _schedule(catalogue)
    pages = catalogue.pages
    for name, plays in ((other, 90), (less, 400), (more, 700)):
        pages.totals[name] = ArtistTotals(name, "", plays * 10, 10)
        pages.albums[name] = [PageItem("Night Ferry", plays)]
        pages.tracks[name] = [PageItem("Lanterns", plays), PageItem("Salt Road", plays // 2)]
    artists = [_ids(catalogue, "local_artists", "name", name) for name in (other, less, more)]
    for order in ((other, less, more), (more, less), (less,)):
        for name in order:
            _read(catalogue, name)
        # The 90 plays of one song and 45 of the other left the page they are listed on.
        assert _popularity(catalogue, "artist", artists) == dict(zip(artists, [
            (900 - 135, False), (4000, False), (7000 + 135, False)])), order


def test_an_album_of_the_library_is_found_under_the_name_its_plays_are_counted_with(catalogue):
    band = catalogue.named("Band")
    _add_album(catalogue, band, "TIDE:s", ["Harbour"])
    _schedule(catalogue)
    catalogue.pages.totals[band] = ArtistTotals(band, "", 5000, 100)
    catalogue.pages.albums[band] = [PageItem("Tides", 900), PageItem("TIDE:s", 400), PageItem("Tides CD1", 30)]
    _read(catalogue, band)
    album = _ids(catalogue, "local_albums", "title", "TIDE:s")
    assert _popularity(catalogue, "album", [album]) == {album: (1330, False)}


def _announced(library) -> list[dict]:
    with library.owner_connect() as connection:
        return [row["refs"] for row in connection.execute(
            "select refs from library.change_events where library_id = %s and 'lastfm_numbers' = any(kinds)",
            (library.library_id,)).fetchall()]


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
    assert _announced(catalogue) == []
    assert _schedule(catalogue) == [(_page_id(catalogue, band), refresh.PLAYED_PRIORITY)]
    _read(catalogue, band)
    assert _schedule(catalogue) == []
    # Open pages hear which albums have new numbers; the ordinary reads before told no one.
    with catalogue.connect() as connection:
        key = connection.execute("select album_key from library.local_albums where library_id = %s and title = 'First'",
                                 (catalogue.library_id,)).fetchone()["album_key"]
    assert _announced(catalogue) == [{"album_keys": [key]}]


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
    assert found == {paths[known]: {"listens": 900, "listens_estimated": False, "popularity": score("track", 900)}}


def test_cards_and_headers_read_the_listens_of_this_librarys_albums_and_artists_by_key(catalogue):
    from music_app.services.lastfm_listens import read_gallery_listens

    band = catalogue.named("Band")
    _add_album(catalogue, band, "First", ["Harbour", "Shore"])
    _add_album(catalogue, catalogue.named("Other"), "Unheard", ["Quiet"])
    _schedule(catalogue)
    catalogue.pages.totals[band] = ArtistTotals(band, "", 5000, 400)
    catalogue.pages.albums[band] = [PageItem("First", 1100)]
    _read(catalogue, band)
    first, unheard = (_ids(catalogue, "local_albums", "title", title) for title in ("First", "Unheard"))
    asked = (band.upper(), catalogue.named("Other"), "Nobody")
    with catalogue.owner_connect() as connection:
        connection.execute("update library.local_artists set artist_key = lower(name) where library_id = %s",
                           (catalogue.library_id,))
        connection.commit()

    found = read_gallery_listens(catalogue.config, catalogue.library_id, [first, unheard, first], asked)
    assert found == {"available": True, "albums": {str(first): {"plays": 1100, "estimated": False}},
                     "artists": {band.upper(): {"plays": 5000, "estimated": False, "pages": [band]}}}
    # Another library's keys answer nothing, and a server without a key says so.
    assert read_gallery_listens(catalogue.config, catalogue.library_id + 1, [first], [band]) == {
        "available": True, "albums": {}, "artists": {}}
    catalogue.config["LASTFM_API_KEY"] = ""
    assert read_gallery_listens(catalogue.config, catalogue.library_id, [first], [band])["available"] is False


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


def _hold(library):
    with library.connect() as connection:
        return store.refresh_hold(connection)


def _end_pause(library) -> None:
    with library.owner_connect() as connection:
        connection.execute("update integration.lastfm_refresh_hold set retry_at = now() - interval '1 second'")
        connection.commit()


@pytest.mark.parametrize("answer, kind, seconds", [
    (LastfmError("Pro Required", code=33), "refused", 60 * 60),
    (LastfmError("Rate limit exceeded", code=29, retryable=True, retry_after_seconds=90), "limited", 90),
])
def test_an_answer_about_the_key_stops_every_read_and_each_further_one_doubles_the_pause(catalogue, answer, kind, seconds):
    one, other = catalogue.named("Band"), catalogue.named("Other Band")
    for name in (one, other):
        _add_album(catalogue, name, "First", ["Harbour"])
        catalogue.pages.totals[name] = ArtistTotals(name, "", 100, 10)
    _schedule(catalogue)
    del catalogue.pages.requests[:]
    catalogue.pages.answer = answer
    _read(catalogue, one)
    _read(catalogue, other)
    # One request found out; the page is not marked failed, and nothing more is read or queued.
    assert catalogue.pages.requests == [("totals", one)]
    assert _schedule(catalogue) == []
    assert (refresh.SCHEDULE_JOB_KIND, {"dedupe_key": "all", "delay_seconds": refresh.SCHEDULE_SECONDS}) in catalogue.queued
    hold = _hold(catalogue)
    assert (hold["kind"], hold["error_code"], hold["answers"], hold["waiting"]) == (kind, answer.code, 1, True)
    assert "test-key" not in str(hold) and "test-secret" not in str(hold)
    with catalogue.connect() as connection:
        assert store.load_page(connection, _page_id(catalogue, one))["last_error"] is None
        assert connection.execute(
            "select abs(extract(epoch from retry_at - now()) - %s) < 30 as set from integration.lastfm_refresh_hold",
            (seconds,)).fetchone()["set"]

    # The pause over, one page asks again; the same answer doubles it.
    _end_pause(catalogue)
    assert len(_schedule(catalogue)) == 1
    _read(catalogue, one)
    with catalogue.connect() as connection:
        assert connection.execute(
            "select answers = 2 and abs(extract(epoch from retry_at - now()) - %s) < 30 as set "
            "from integration.lastfm_refresh_hold", (2 * seconds,)).fetchone()["set"]

    # Answered again: the pause is gone and the rest is queued.
    _end_pause(catalogue)
    catalogue.pages.answer = None
    _read(catalogue, one)
    assert _hold(catalogue) is None
    assert _page_id(catalogue, other) in dict(_schedule(catalogue))


def test_a_changed_key_is_tried_at_once(catalogue):
    band = catalogue.named("Band")
    _add_album(catalogue, band, "First", ["Harbour"])
    _schedule(catalogue)
    catalogue.pages.answer = LastfmError("Invalid API key", code=10)
    _read(catalogue, band)
    assert _schedule(catalogue) == []
    catalogue.config["LASTFM_API_KEY"] = "another-key"
    catalogue.pages.answer = None
    catalogue.pages.totals[band] = ArtistTotals(band, "", 100, 10)
    assert len(_schedule(catalogue)) == 1
    _read(catalogue, band)
    assert _hold(catalogue) is None


def test_a_list_the_key_may_not_read_waits_a_day_and_does_not_stop_the_pages_again(catalogue):
    band = catalogue.named("Band")
    _add_album(catalogue, band, "First", ["Harbour"])
    with catalogue.owner_connect() as connection:
        connection.execute("delete from integration.lastfm_refresh_lists")
        connection.commit()
    catalogue.pages.answer = LastfmError("Pro Required", code=33)
    assert _schedule(catalogue) == []
    assert catalogue.pages.requests == [("chart", "")]
    catalogue.pages.answer = None
    catalogue.pages.totals[band] = ArtistTotals(band, "", 100, 10)
    _end_pause(catalogue)
    _schedule(catalogue)
    _read(catalogue, band)
    del catalogue.pages.requests[:]
    _schedule(catalogue)
    assert ("chart", "") not in catalogue.pages.requests and _hold(catalogue) is None


def test_the_web_process_reads_nothing_at_first_then_one_page_at_a_time(catalogue, monkeypatch):
    catalogue.config["ALBUM_HAVEN_BACKGROUND_MODE"] = "inprocess"
    one, other = catalogue.named("Band"), catalogue.named("Other Band")
    for name in (one, other):
        _add_album(catalogue, name, "First", ["Harbour"])
        catalogue.pages.totals[name] = ArtistTotals(name, "", 100, 10)
    monkeypatch.setattr(refresh, "_last_web_page", None)
    monkeypatch.setattr(refresh, "_process_started", refresh.time.monotonic())
    monkeypatch.setattr(refresh.foreground_requests, "idle_seconds", lambda: 60.0)
    assert _schedule(catalogue) == [] and catalogue.pages.requests == []
    assert catalogue.queued == [(refresh.SCHEDULE_JOB_KIND, {"dedupe_key": "all",
                                                             "delay_seconds": refresh.WEB_SCHEDULE_SECONDS})]

    monkeypatch.setattr(refresh, "_process_started", refresh.time.monotonic() - refresh.WEB_START_SECONDS)
    assert len(_schedule(catalogue)) == 1
    del catalogue.pages.requests[:]
    _read(catalogue, one)
    _read(catalogue, other)
    assert {name for method, name in catalogue.pages.requests if method == "totals"} == {one}


def test_the_web_process_reads_nothing_while_it_serves_requests(catalogue, monkeypatch):
    catalogue.config["ALBUM_HAVEN_BACKGROUND_MODE"] = "inprocess"
    band = catalogue.named("Band")
    _add_album(catalogue, band, "First", ["Harbour"])
    monkeypatch.setattr(refresh, "_last_web_page", None)
    monkeypatch.setattr(refresh, "_process_started", refresh.time.monotonic() - refresh.WEB_START_SECONDS)
    monkeypatch.setattr(refresh, "WEB_LONGEST_WAIT_SECONDS", 0)
    monkeypatch.setattr(refresh.foreground_requests, "idle_seconds", lambda: 60.0)
    _schedule(catalogue)
    del catalogue.pages.requests[:]
    monkeypatch.setattr(refresh.foreground_requests, "idle_seconds", lambda: 0.0)
    _read(catalogue, band)
    with catalogue.connect() as connection:
        page = store.load_page(connection, _page_id(catalogue, band))
        due = connection.execute("select %s <= now() as due", (page["next_due_at"],)).fetchone()["due"]
    assert catalogue.pages.requests == [] and due and page["last_error"] is None and _hold(catalogue) is None


def test_spellings_of_one_genre_count_together(catalogue):
    names = [catalogue.named(name) for name in ("One", "Two", "Three")]
    reason = f"test {catalogue.account_id}"
    with catalogue.owner_connect() as connection:
        pages = store.page_ids(connection, names)
        store.set_reason(connection, reason, list(pages.values()), 25, refresh.DAY, replace=False)
        for name, tags in zip(names, ([("hip-hop", 50)], [("Hip Hop", 60)], [("rock", 100)])):
            store.replace_tags(connection, pages[name], tags)
        connection.commit()
        assert store.preferred_tags(connection, reason, 2) == ["Hip Hop", "rock"]


def test_the_pages_of_an_artist_with_a_guest_count_for_its_songs_and_for_those_filed_under_the_guest_too(catalogue):
    band = catalogue.named("Band")
    joint = f"{band} feat. Ada"
    _add_album(catalogue, band, "First", ["Tide", "Ferry (feat. Ada)"])
    _add_album(catalogue, joint, "Second", ["Harbour"])
    pages = catalogue.pages
    other_case = f"{band} FEAT. Ada"
    pages.totals.update({band: ArtistTotals(band, "", 1000, 100), joint: ArtistTotals(joint, "", 90, 9),
                         other_case: ArtistTotals(joint, "", 90, 9)})
    pages.tracks[band] = [PageItem("Tide", 300), PageItem("Ferry", 200), PageItem("Ferry (feat. Ada)", 50),
                          PageItem("Harbour", 40)]
    pages.tracks[joint] = pages.tracks[other_case] = [PageItem("Tide", 5), PageItem("Ferry", 15), PageItem("Harbour", 70)]
    ids = {title: _ids(catalogue, "local_tracks", "title", title) for title in ("Tide", "Ferry (feat. Ada)", "Harbour")}
    artists = {name: _ids(catalogue, "local_artists", "name", name) for name in (band, joint)}
    _schedule(catalogue)
    with catalogue.owner_connect() as connection:
        connection.execute("insert into integration.lastfm_artist_pages (name, name_key) values (%s, %s)",
                           (other_case, artist_key(other_case)))
        connection.commit()
    expected = {"Tide": 305, "Ferry (feat. Ada)": 265, "Harbour": 110}
    # Whichever page is read last, every number holds, and the same page in other capitals counts once.
    for names in ((joint, other_case, band), (band, joint, other_case)):
        for name in names:
            _read(catalogue, name)
        found = _popularity(catalogue, "track", list(ids.values()))
        assert {title: found[track_id][0] for title, track_id in ids.items()} == expected
        assert {name: _popularity(catalogue, "artist", [artist_id])[artist_id][0]
                for name, artist_id in artists.items()} == {band: 1090, joint: 90}
    with catalogue.connect() as connection:
        reasons = connection.execute(
            "select page.name from integration.lastfm_refresh_reasons reason join integration.lastfm_artist_pages page "
            "on page.id = reason.page_id where reason.reason = 'guest' and page.name = any(%s) order by page.name",
            ([joint, other_case],)).fetchall()
        assert {row["name"] for row in reasons} == {joint, other_case}


@pytest.mark.parametrize("own_album_too", [False, True])
def test_an_album_filed_under_the_wrong_artist_gives_its_plays_to_musicbrainzs_one(catalogue, own_album_too):
    singer = catalogue.named("Singer")
    band = f"Friends of {singer}"
    _add_album(catalogue, singer, "Together", ["River"])
    if own_album_too:
        # The library keeps two albums of one name apart by their year.
        with catalogue.owner_connect() as connection:
            connection.execute("update library.local_albums set release_year = 1999 where library_id = %s "
                               "and title = 'Together'", (catalogue.library_id,))
            connection.commit()
        _add_album(catalogue, singer, "Together", ["Another River"])
    _add_album(catalogue, band, "Later", ["Tide"])
    ids = {name: _ids(catalogue, "local_artists", "name", name) for name in (singer, band)}
    mbids = {name: str(uuid.uuid4()) for name in ids}
    with catalogue.owner_connect() as connection:
        for name, artist_id in ids.items():
            connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) "
                               "values (%s, %s, now())", (mbids[name], name))
            connection.execute(
                "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state, "
                "decision_source, evidence_summary) values (%s, %s, %s, 'matched', 'automatic', 'test')",
                (catalogue.library_id, artist_id, mbids[name]))
        album = connection.execute(
            "select id, album_key from library.local_albums where library_id = %s and title = 'Together' order by id "
            "limit 1", (catalogue.library_id,)).fetchone()
        connection.execute(
            "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, tag_differs, "
            "matcher_version) values (%s, %s, %s, true, 4)", (catalogue.library_id, album["album_key"], mbids[band]))
        connection.commit()
    pages = catalogue.pages
    pages.totals.update({singer: ArtistTotals(singer, "", 1000, 100), band: ArtistTotals(band, "", 40, 4)})
    pages.albums[singer], pages.albums[band] = [PageItem("Together", 300)], [PageItem("Together", 25)]
    _schedule(catalogue)
    try:
        _read(catalogue, singer)
        _read(catalogue, band)
        gone = 0 if own_album_too else 300
        assert _popularity(catalogue, "artist", list(ids.values())) == {
            ids[singer]: (1000 - gone, False), ids[band]: (40 + gone, False)}
        assert _popularity(catalogue, "album", [album["id"]]) == {album["id"]: (25 + gone, False)}
    finally:
        with catalogue.owner_connect() as connection:
            connection.execute("delete from library.local_album_artist_identities where library_id = %s",
                               (catalogue.library_id,))
            connection.execute("delete from library.local_artist_musicbrainz_matches where library_id = %s",
                               (catalogue.library_id,))
            connection.execute("delete from integration.musicbrainz_artists where mbid = any(%s::uuid[])",
                               (list(mbids.values()),))
            connection.commit()
