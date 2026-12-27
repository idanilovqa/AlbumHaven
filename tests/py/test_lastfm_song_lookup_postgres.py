"""Songs no list of their artist's Last.fm pages holds: asked for by the page's read, looked up one by one, and stored."""
from __future__ import annotations

import pytest

from music_app.services import lastfm_catalogue_refresh as refresh
from music_app.services import lastfm_catalogue_store as store
from music_app.services import lastfm_song_lookup as lookup
from music_app.services.lastfm import LastfmError
from music_app.services.lastfm_catalogue import ArtistTotals, PageItem
from music_app.services.lastfm_song_search import RemoteSong
from tests.py.test_lastfm_catalogue_postgres import (  # noqa: F401 (live fixtures)
    _context, _ids, _page_id, _popularity, _read, _schedule, catalogue, connect, library, runtime_url,
)
from tests.py.test_lastfm_history_import_postgres import _add_album


@pytest.fixture
def songs(catalogue, monkeypatch):  # noqa: F811
    catalogue.held, catalogue.asked = {}, []

    def get_song(_config, artist, title):
        catalogue.asked.append((artist, title))
        if catalogue.pages.down:
            raise LastfmError("Last.fm is unavailable.", retryable=True)
        plays = catalogue.held.get((artist, title))
        return None if plays is None else RemoteSong(artist, title, plays, 2)

    monkeypatch.setattr(lookup.lastfm, "get_song", get_song)
    monkeypatch.setattr(lookup.lastfm, "search_songs", lambda _config, _words, _artist: [])
    catalogue.band = catalogue.named("Band")
    catalogue.tracks = _add_album(catalogue, catalogue.band, "First", ["Harbour", "Tide", "Deep Cut"])
    catalogue.pages.totals[catalogue.band] = ArtistTotals(catalogue.band, "", 1000, 100)
    catalogue.pages.tracks[catalogue.band] = [PageItem("Harbour", 600), PageItem("Tide", 300)]
    _schedule(catalogue)
    _read(catalogue, catalogue.band)
    return catalogue


def _look_up(library) -> None:  # noqa: F811
    lookup.run_song_lookup_job(_context(library))


def _make_due(library, track_id: int) -> None:  # noqa: F811
    with library.owner_connect() as connection:
        connection.execute("update integration.lastfm_song_lookups set due_at = now() where track_id = %s", (track_id,))
        connection.commit()


def _due(library) -> list[int]:  # noqa: F811
    with library.connect() as connection:
        return [row["track_id"] for row in store.due_songs(connection, 1000) if row["track_id"] in library.tracks]


def test_a_song_below_the_lists_end_gets_its_own_number(songs):
    harbour, tide, deep = songs.tracks
    assert _popularity(songs, "track", songs.tracks) == {harbour: (600, False), tide: (300, False)}
    assert _due(songs) == [deep]
    # The schedule sees to it.
    _schedule(songs)
    assert refresh.SONG_JOB_KIND in [kind for kind, _options in songs.queued]

    songs.held[songs.band, "Deep Cut"] = 7
    _look_up(songs)
    assert _popularity(songs, "track", [deep]) == {deep: (7, False)} and _due(songs) == []
    # Asked for again later under the names it was found by: one request, and its new number replaces the old.
    songs.held[songs.band, "Deep Cut"] = 5
    _make_due(songs, deep)
    del songs.asked[:]
    _look_up(songs)
    assert songs.asked == [(songs.band, "Deep Cut")]
    assert _popularity(songs, "track", [deep]) == {deep: (5, False)}


def test_a_song_last_fm_does_not_have_has_no_plays_and_a_failure_says_nothing(songs):
    deep = songs.tracks[2]
    songs.pages.down = True
    _look_up(songs)
    assert _popularity(songs, "track", [deep]) == {} and _due(songs) == []
    songs.pages.down = False
    _make_due(songs, deep)
    _look_up(songs)
    assert _popularity(songs, "track", [deep]) == {deep: (0, False)}


def test_a_song_the_list_holds_by_now_is_looked_up_no_more(songs):
    deep = songs.tracks[2]
    _look_up(songs)
    songs.pages.tracks[songs.band].append(PageItem("Deep Cut", 9))
    _read(songs, songs.band)
    assert _popularity(songs, "track", [deep]) == {deep: (9, False)}
    with songs.connect() as connection:
        assert connection.execute("select count(*) as n from integration.lastfm_song_lookups where track_id = %s",
                                  (deep,)).fetchone()["n"] == 0


def test_an_artist_last_fm_has_no_page_of_counts_its_songs(songs):
    pair = songs.named("Band & Guest")
    [track_id] = _add_album(songs, pair, "Together", ["Lantern"])
    songs.held[pair, "Lantern"] = 11
    _schedule(songs)
    _read(songs, pair)
    _look_up(songs)
    assert _popularity(songs, "track", [track_id]) == {track_id: (11, False)}
    assert _popularity(songs, "artist", [_ids(songs, "local_artists", "name", pair)]) == {
        _ids(songs, "local_artists", "name", pair): (11, True)}


def test_the_most_heard_artists_are_read_though_the_library_lacks_them(songs, monkeypatch):
    monkeypatch.setattr(refresh, "POPULAR_LISTENERS", 8 * 10**15)
    star, small = songs.named("Star"), songs.named("Small")
    with songs.connect() as connection:
        pages = store.page_ids(connection, [star, small])
        store.save_totals(connection, pages[star], ArtistTotals(star, "", 9 * 10**15, 9 * 10**15))
        store.save_totals(connection, pages[small], ArtistTotals(small, "", 5, 1))
        connection.execute("delete from integration.lastfm_refresh_lists where reason = 'popular'")
        connection.commit()
    _schedule(songs)
    with songs.connect() as connection:
        assert store.page_reasons(connection, pages[star])["similar_count"] == refresh.REASONS["popular"][0]
        assert store.page_reasons(connection, pages[small]) is None
    # Read once, it waits its 30 days and leaves its place to the next ones.
    songs.pages.totals[star] = ArtistTotals(star, "", 9 * 10**15, 9 * 10**15)
    _read(songs, star)
    with songs.connect() as connection:
        assert star not in store.most_heard_names(connection, 8 * 10**15, refresh.REASONS["popular"][1], 10)


def test_an_album_opened_brings_its_artists_and_its_songs_up_to_date(songs, monkeypatch):
    from music_app.services import lastfm_visits

    band = songs.named("Band")
    _schedule(songs)
    queued = []
    monkeypatch.setattr("music_app.worker.enqueue", lambda _config, kind, **options: queued.append((kind, options)))
    page_id = _page_id(songs, band)
    with songs.owner_connect() as connection:
        album_id = connection.execute("select album_id from library.local_tracks where id = %s",
                                      (songs.tracks[0],)).fetchone()["album_id"]
        connection.execute("update integration.lastfm_artist_pages set full_fetched_at = now() - interval '2 hours'"
                           " where id = %s", (page_id,))
        connection.execute("update library.local_artists set artist_key = lower(name) where library_id = %s",
                           (songs.library_id,))
        connection.commit()

    assert lastfm_visits.note_visit(songs.config, songs.library_id, album_id=album_id) == 1
    assert (queued[0][0], queued[0][1]["dedupe_key"], queued[0][1]["priority"]) == (
        refresh.REFRESH_JOB_KIND, str(page_id), refresh.PLAYED_PRIORITY)
    assert lastfm_visits.note_visit(songs.config, songs.library_id, artist=band) == 1

    # Read within the hour, a visit asks for nothing; nor does one in another library or of an unknown artist.
    songs.pages.totals[band] = ArtistTotals(band, "", 100, 10)
    _read(songs, band)
    queued.clear()
    assert lastfm_visits.note_visit(songs.config, songs.library_id, artist=band) == 0
    assert lastfm_visits.note_visit(songs.config, songs.library_id + 10**6, album_id=album_id) == 0
    assert lastfm_visits.note_visit(songs.config, songs.library_id, artist=songs.named("Nobody")) == 0
    assert [kind for kind, _options in queued if kind == refresh.REFRESH_JOB_KIND] == []


def test_two_local_spellings_of_one_artist_both_show_all_its_plays(songs):
    names = [songs.named("Hollis & The Current"), songs.named("Hollis And The Current")]
    for number, name in enumerate(names):
        _add_album(songs, name, f"Album {number}", ["Tide"])
        songs.pages.totals[name] = ArtistTotals(name, "", 5000 + number, 40)
    _schedule(songs)
    for name in names:
        _read(songs, name)
    ids = [_ids(songs, "local_artists", "name", name) for name in names]
    assert _popularity(songs, "artist", ids) == {artist_id: (10001, False) for artist_id in ids}


def test_a_name_in_other_capitals_is_the_same_page_and_counts_once(songs):
    name = songs.named("Hollis & The Current")
    _add_album(songs, name, "Album", ["Tide"])
    _add_album(songs, name.upper(), "Other", ["Harbour"])
    songs.pages.totals.update({name: ArtistTotals(name, "", 5000, 40), name.upper(): ArtistTotals(name, "", 5002, 40)})
    _schedule(songs)
    for spelling in (name, name.upper()):
        _read(songs, spelling)
    ids = [_ids(songs, "local_artists", "name", spelling) for spelling in (name, name.upper())]
    assert _popularity(songs, "artist", ids) == {artist_id: (5002, False) for artist_id in ids}


def test_a_page_of_which_only_the_totals_were_read_never_stands_for_the_one_with_the_songs(songs):
    name = songs.named("Hollis & The Current")
    tide = _add_album(songs, name, "Album", ["Tide"])
    songs.pages.totals[name] = ArtistTotals(name, "", 5000, 40)
    songs.pages.tracks[name] = [PageItem("Tide", 700)]
    _schedule(songs)
    with songs.owner_connect() as connection:
        other = store.page_ids(connection, [name.upper()])[name.upper()]
        connection.commit()
    _read(songs, name)
    with songs.owner_connect() as connection:
        store.save_totals(connection, other, ArtistTotals(name, "", 5002, 40))
        connection.commit()
    _read(songs, name)
    assert _popularity(songs, "artist", [_ids(songs, "local_artists", "name", name)]).popitem()[1] == (5000, False)
    assert _popularity(songs, "track", tide) == {tide[0]: (700, False)}


def test_an_artist_loses_the_plays_of_a_name_that_is_another_artist_after_all(songs):
    name, other = songs.named("Hollis & The Current"), songs.named("Hollis And The Current")
    _add_album(songs, name, "Album", ["Tide"])
    artist = _ids(songs, "local_artists", "name", name)
    songs.pages.totals.update({name: ArtistTotals(name, "", 5000, 40), other: ArtistTotals(other, "", 300, 4)})
    _schedule(songs)
    with songs.owner_connect() as connection:
        store.page_ids(connection, [other])
        connection.commit()
    for spelling in (name, other):
        _read(songs, spelling)
    assert _popularity(songs, "artist", [artist]) == {artist: (5300, False)}
    songs.pages.totals.update({name: ArtistTotals(name, "a", 5000, 40), other: ArtistTotals(other, "b", 300, 4)})
    for spelling in (name, other):
        _read(songs, spelling)
    assert _popularity(songs, "artist", [artist]) == {artist: (5000, False)}


def test_a_song_whose_plays_all_belong_to_another_artists_album_is_not_looked_up(songs):
    singer, band = songs.named("Owen Example"), songs.named("Owen Example") + " & The Others"
    own = _add_album(songs, singer, "Alone", ["Harbour"])
    _add_album(songs, band, "Night Ferry", ["Harbour", "Lanterns"])
    songs.pages.totals.update({singer: ArtistTotals(singer, "", 9000, 90), band: ArtistTotals(band, "", 100, 9)})
    songs.pages.albums[singer] = [PageItem("Night Ferry", 4000)]
    songs.pages.tracks[singer] = [PageItem("Harbour", 800), PageItem("Lanterns", 1500)]
    _schedule(songs)
    for name in (singer, band):
        _read(songs, name)
    assert _popularity(songs, "track", own) == {own[0]: (0, False)}
    assert own[0] not in _due(songs)


def test_a_song_on_two_moved_albums_counts_once(songs):
    singer, band = songs.named("Owen Example"), songs.named("Owen Example") + " & The Others"
    own = _add_album(songs, singer, "Alone", ["Rivers"])
    ferry = _add_album(songs, band, "Night Ferry", ["Harbour", "Lanterns"])
    best = _add_album(songs, band, "Best Of The Others", ["Harbour", "Salt Road"], lengths_of="Night Ferry")
    songs.pages.totals.update({singer: ArtistTotals(singer, "", 9000, 90), band: ArtistTotals(band, "", 100, 9)})
    songs.pages.albums[singer] = [PageItem("Night Ferry", 2000), PageItem("Best Of The Others", 1000)]
    songs.pages.tracks[singer] = [PageItem("Harbour", 800), PageItem("Lanterns", 700), PageItem("Salt Road", 200),
                                  PageItem("Rivers", 60)]
    _schedule(songs)
    for name in (singer, band):
        _read(songs, name)
    assert _popularity(songs, "track", own) == {own[0]: (60, False)}
    numbers = _popularity(songs, "track", [*ferry, *best])
    harbour = {numbers[ferry[0]][0], numbers[best[0]][0]}
    assert harbour == {800} or sum(harbour) == 800
    assert numbers[ferry[1]][0] == 700 and numbers[best[1]][0] == 200


def test_a_page_last_fm_no_longer_has_counts_no_more(songs):
    name, other = songs.named("Hollis & The Current"), songs.named("Hollis And The Current")
    _add_album(songs, name, "Album", ["Tide"])
    artist = _ids(songs, "local_artists", "name", name)
    songs.pages.totals.update({name: ArtistTotals(name, "", 5000, 40), other: ArtistTotals(other, "", 300, 4)})
    _schedule(songs)
    with songs.owner_connect() as connection:
        store.page_ids(connection, [other])
        connection.commit()
    for spelling in (name, other):
        _read(songs, spelling)
    del songs.pages.totals[other]
    songs.pages.totals[name] = ArtistTotals(name, "", 5300, 44)
    for spelling in (other, name):
        _read(songs, spelling)
    assert _popularity(songs, "artist", [artist]) == {artist: (5300, False)}


def test_one_artist_that_cannot_be_counted_does_not_cost_the_others_their_answers(songs, monkeypatch):
    other = songs.named("Quiet Lamp")
    second = _add_album(songs, other, "Album", ["Deep Water"])
    songs.pages.totals[other] = ArtistTotals(other, "", 70, 7)
    _schedule(songs)
    _read(songs, other)
    for track_id in (songs.tracks[2], second[0]):
        _make_due(songs, track_id)
    monkeypatch.setattr(lookup, "find_song", lambda *_arguments: lookup.RemoteSong("Somebody", "Song", 44, 4))
    count, band = lookup.recalculate_artist, _ids(songs, "local_artists", "name", songs.band)

    def counted(connection, artist_id):
        if artist_id == band:
            connection.execute("select 1 / 0")
        count(connection, artist_id)

    monkeypatch.setattr(lookup, "recalculate_artist", counted)
    _look_up(songs)
    assert _popularity(songs, "track", second) == {second[0]: (44, False)}


def test_an_artist_under_two_names_is_one_and_another_of_the_name_is_not(songs):
    from music_app.services.lastfm_catalogue import PageItem

    first, namesake = songs.named("Ada Hollis"), songs.named("Ida Hollis")
    with songs.owner_connect() as connection:
        pages = store.page_ids(connection, [first, f"The {first}", namesake])
        for name, mbid, listeners in ((first, "a", 90000), (f"The {first}", "", 40),
                                      (namesake, "b", 5000)):
            store.save_totals(connection, pages[name], ArtistTotals(name, mbid, listeners * 9, listeners))
        store.replace_items(connection, pages[first], "track", [PageItem("Tide", 9, 3)], {"Tide": "tide"})
        for page_id in pages.values():
            store.join_same_artists(connection, page_id)
        joined = {row["name"]: row["same_as_id"] for row in connection.execute(
            "select name, same_as_id from integration.lastfm_artist_pages where id = any(%s)",
            (list(pages.values()),)).fetchall()}
        assert joined == {first: None, f"The {first}": pages[first], namesake: None}
        # Another MusicBrainz artist after all: it stands alone again.
        connection.execute("update integration.lastfm_artist_pages set mbid = 'c' where id = %s", (pages[f"The {first}"],))
        store.join_same_artists(connection, pages[first])
        assert connection.execute("select same_as_id from integration.lastfm_artist_pages where id = %s",
                                  (pages[f"The {first}"],)).fetchone()["same_as_id"] is None
        connection.rollback()
