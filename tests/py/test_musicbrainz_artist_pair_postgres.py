"""An album whose album artist and every track's artist change alike is one change of the Edits Queue, listed and
counted under the album artist's kind; as soon as one of them differs, each stands under its own kind."""

from music_app.services import musicbrainz_corrections_search as search
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import (
    GROUP, NOW, RELEASE, _credit, _decide, _medium, _seed, _store_release)

ALBUM, TRACK = "album_artist_renamed", "track_artist_renamed"
ALBUM_ROWS = "library.local_album_musicbrainz_correction_rows"


def _renamed(monkeypatch, *, last_artist="Amberlyne"):
    """rel-cedar matched, each song and length the same, to a release crediting its artist under another spelling:
    its album artist and its tracks' artists change by themselves. ``last_artist`` is the last track's own."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s)", (GROUP, NOW))
        titles = [row["title"] for row in connection.execute(
            "select tracks.title from library.local_tracks tracks join library.local_albums albums"
            " on albums.id = tracks.album_id where albums.album_key = 'rel-cedar' order by tracks.track_number")]
        title = connection.execute("select title from library.local_albums where album_key = 'rel-cedar'").fetchone()["title"]
        connection.execute("update library.local_tracks set duration_seconds = 200 where album_id ="
                           " (select id from library.local_albums where album_key = 'rel-cedar')")
        artists = ["Amberlyne"] * (len(titles) - 1) + [last_artist]
        medium = _medium(1, *zip(titles, artists))
        for track in medium["tracks"]:
            track["length"] = 200_000
        _store_release(connection, RELEASE, title, _credit("Amberlyne"), [medium])
        _decide(connection, "rel-cedar", signals=("artist_differs",))
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    repository.refresh(observed_at=NOW)
    return setup_url, repository, service, len(titles)


def _counted(repository):
    return {kind["kind"]: (kind["albums"], kind["rows"]) for kind in repository.kinds(sections=("applied",))[0]["applied"]}


def _listed(service, kind):
    page = service.edits_queue_page(section="applied", kind=kind, after=None, limit=50)
    return [(row["field"], row["artists_joined"]) for album in page["albums"] for row in album["rows"]]


def _row(setup_url, field, track=0):
    with isolatedPostgres._connect(setup_url) as connection:
        return dict(connection.execute(
            f"select album_key, field, disc_number, track_number, current_value, proposed_value from {ALBUM_ROWS}"
            " where album_key = 'rel-cedar' and field = %s order by track_number limit 1 offset %s",
            (field, track)).fetchone())


def test_every_track_alike_joins_the_album_artist_in_list_counts_and_search(monkeypatch):
    setup_url, repository, service, tracks = _renamed(monkeypatch)

    assert _counted(repository) == {ALBUM: (1, 1 + tracks)}, "nothing of the album is counted as a track artist"
    assert _listed(service, ALBUM) == [("album_artist", True)] + [("artist", True)] * tracks
    assert _listed(service, TRACK) == []
    found = service.edits_queue_sections(query="amberlyne")["sections"]["applied"]
    assert [(kind["kind"], kind["rows"]) for kind in found["kinds"]] == [(ALBUM, 1 + tracks)]


def test_one_track_with_another_name_keeps_both_kinds(monkeypatch):
    _setup_url, repository, service, tracks = _renamed(monkeypatch, last_artist="Someone Else")

    counted = _counted(repository)
    assert counted == {ALBUM: (1, 1), TRACK: (1, tracks)}
    assert sum(rows for _albums, rows in counted.values()) == 1 + tracks, "the sum over the kinds is the same either way"
    assert _listed(service, ALBUM) == [("album_artist", False)]
    assert _listed(service, TRACK) == [("artist", False)] * tracks


def test_undoing_one_track_parts_them_with_both_counts_and_undoing_the_rest_joins_them_again(monkeypatch):
    setup_url, repository, service, tracks = _renamed(monkeypatch)

    assert service.decide_rows(action="undo", section="applied", rows=[_row(setup_url, "artist")], actor_account_id=None) == 1

    assert _counted(repository) == {ALBUM: (1, 1), TRACK: (1, tracks)}
    assert _listed(service, ALBUM) == [("album_artist", False)]
    assert _listed(service, TRACK) == [("artist", False)] * tracks

    service.decide_rows(action="undo", section="applied", actor_account_id=None,
                        rows=[_row(setup_url, "album_artist"), *(_row(setup_url, "artist", at) for at in range(1, tracks))])
    assert _counted(repository) == {ALBUM: (1, 1 + tracks)}


def test_a_new_track_of_another_name_parts_them_when_the_album_is_compared_again(monkeypatch):
    setup_url, repository, service, tracks = _renamed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # The last track now carries another artist tag: its change is from another old name.
        connection.execute(
            "update library.local_tracks set artist_id = (select id from library.local_artists other where other.library_id ="
            " local_tracks.library_id and other.id <> local_tracks.artist_id order by other.id limit 1) where id = (select tracks.id"
            " from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
            " where albums.album_key = 'rel-cedar' order by tracks.track_number desc limit 1)")

    repository.refresh(observed_at=NOW)

    counted = _counted(repository)
    assert counted[ALBUM] == (1, 1) and counted[TRACK] == (1, tracks)


def test_an_album_the_one_time_fill_has_not_reached_is_listed_where_it_is_counted_and_joins_as_it_is_reached(monkeypatch):
    setup_url, repository, service, tracks = _renamed(monkeypatch)
    apart = {ALBUM: (1, 1), TRACK: (1, tracks)}
    with isolatedPostgres._connect(setup_url) as connection:
        # As stored before the search: no texts, and the groups of then.
        connection.execute(f"update {ALBUM_ROWS} set search_text = null, joined_kind = null")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = 'search-text'")
        from music_app.services.musicbrainz_corrections_postgres import recount_albums
        recount_albums(connection, ["rel-cedar"])
    assert _counted(repository) == apart
    assert _listed(service, TRACK) == [("artist", False)] * tracks and _listed(service, ALBUM) == [("album_artist", False)]

    # Undoing every track artist now, as its heading lists them, decides exactly those.
    rows = [_row(setup_url, "artist", at) for at in range(tracks)]
    assert service.decide_rows(action="undo", section="applied", rows=rows, actor_account_id=None) == tracks
    assert _counted(repository) == apart
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_decisions where album_key = 'rel-cedar'")

    repository.refresh(observed_at=NOW)  # Drains the fill.

    assert _counted(repository) == {ALBUM: (1, 1 + tracks)}
    assert _listed(service, TRACK) == [] and len(_listed(service, ALBUM)) == 1 + tracks
    with isolatedPostgres._connect(setup_url) as connection:
        assert search.fill_search_texts(connection) is False
