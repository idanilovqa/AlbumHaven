"""The genres a card shows from an album's Discogs release (migration 0966), on real isolated PostgreSQL: which names
show and how they are spelled, where they are stored, and their place between the release group's genres and the
artist's genre."""
from __future__ import annotations

import uuid

import pytest

from music_app.services.library_browse_postgres import _album_genre_sql
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_discogs_fallback_postgres import NOW, _found, _run, _seed

GROUP = str(uuid.uuid5(uuid.NAMESPACE_URL, "discogs-genre-order:group"))
ARTIST = str(uuid.uuid5(uuid.NAMESPACE_URL, "discogs-genre-order:artist"))


def _known_genres(connection):
    """The stored MusicBrainz list knows "progressive rock" (also as "prog rock") and "rock"."""
    for name, alias in (("progressive rock", "prog rock"), ("rock", None)):
        mbid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"discogs-genre-order:genre:{name}"))
        connection.execute(
            "insert into integration.musicbrainz_genres (mbid, name, normal_form, refreshed_at)"
            " select %s, %s, integration.musicbrainz_tag_normal_form(%s), %s where not exists ("
            " select 1 from integration.musicbrainz_genres where normal_form ="
            " integration.musicbrainz_tag_normal_form(%s))", (mbid, name, name, NOW, name))
        if alias:
            connection.execute(
                "insert into integration.musicbrainz_genre_aliases (genre_mbid, alias, normal_form)"
                " select mbid, %s, integration.musicbrainz_tag_normal_form(%s) from integration.musicbrainz_genres"
                " where normal_form = integration.musicbrainz_tag_normal_form(%s) on conflict do nothing",
                (alias, alias, name))


def _stored(monkeypatch, *, genres, styles):
    """An album whose Discogs release the fallback job stored with these genres and styles."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _known_genres(connection)

    def outcome(context):
        found = _found(context, hints=[])
        found["albums"][0].update(genres=genres, styles=styles)
        return found

    _run(monkeypatch, repository, outcome).process_next(worker_id="w")
    return setup_url, ids, albums


def _card_genres(connection, album_id):
    genres = connection.execute(
        f"select {_album_genre_sql('album.id')} from library.local_albums album where album.id = %s",
        (album_id,)).fetchone()["album_genres"]
    return None if genres is None else list(genres)


@pytest.mark.parametrize(("genres", "styles", "names"), [
    # Styles first, in Discogs' order, then the broad genres; the list's own name where it knows one, by name or by
    # alias; any other name lowered, so one card never mixes capitals.
    (["Rock"], ["Prog Rock", "Avantgarde"], ["progressive rock", "avantgarde", "rock"]),
    # A broad genre naming several at once is left out beside styles ...
    (["Folk, World, & Country", "Rock"], ["Avantgarde"], ["avantgarde", "rock"]),
    # ... and shows whole, as one name, when the release has no styles.
    (["Folk, World, & Country"], [], ["folk, world, & country"]),
    (["Folk, World, & Country"], ["  "], ["folk, world, & country"]),
    # Each name once, whatever its capitals and whichever list it came from; blank names never show.
    (["Rock", "rock", " "], ["ROCK", "Prog Rock", "Progressive Rock"], ["rock", "progressive rock"]),
    ([], [], []),
])
def test_the_names_a_card_shows_for_a_discogs_release(monkeypatch, genres, styles, names):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _known_genres(connection)
        shown = connection.execute(
            "select integration.discogs_genre_pill_names(%s::text[], %s::text[]) as names",
            (genres, styles)).fetchone()["names"]
    assert list(shown) == names


def test_no_more_than_twenty_names_show_for_a_discogs_release(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    styles = [f"style number {number}" for number in range(1, 26)]
    with isolatedPostgres._connect(setup_url) as connection:
        shown = connection.execute(
            "select integration.discogs_genre_pill_names(array['Rock'], %s::text[]) as names",
            (styles,)).fetchone()["names"]
    assert list(shown) == styles[:20]


def test_a_stored_discogs_release_keeps_the_names_its_card_shows(monkeypatch):
    """The job that stores the release maps its names once; the card reads them from the release's row."""
    setup_url, _ids, albums = _stored(monkeypatch, genres=["Rock"], styles=["Prog Rock", "Avantgarde"])
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute(
            "select genre_pill_names from integration.discogs_releases where id = 601").fetchone()["genre_pill_names"]
        shown = _card_genres(connection, albums["crows"])
    assert list(stored) == ["progressive rock", "avantgarde", "rock"]
    assert shown == ["progressive rock", "avantgarde", "rock"]


def _artist_genre(connection, artist_id):
    """The album's artist is matched in MusicBrainz and has one genre there."""
    connection.execute(
        "insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) values (%s, 'Avlen', %s)"
        " on conflict do nothing", (ARTIST, NOW))
    connection.execute(
        "insert into integration.musicbrainz_artist_tags (artist_mbid, tag_name, tag_normalized, vote_count, is_genre,"
        " provenance, observed_at) values (%s, 'pop', 'pop', 3, true, 'musicbrainz', %s)", (ARTIST, NOW))
    connection.execute(
        "update library.local_artist_musicbrainz_matches set state = 'matched', artist_mbid = %s, confidence = 1"
        " where local_artist_id = %s", (ARTIST, artist_id))


def _release_group(connection, album_id, *, genres):
    """MusicBrainz knows the album: a release group decision, the group stored with these genres."""
    connection.execute(
        "insert into integration.musicbrainz_release_groups (mbid, title, genres, tags, refreshed_at)"
        " values (%s, 'Kingdom', %s::jsonb, '[]'::jsonb, %s)", (GROUP, genres, NOW))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " decision_source, matcher_version, observed_at) select library_id, album_key, 'release_group', %s,"
        " 'automatic', 14, %s from library.local_albums where id = %s", (GROUP, NOW, album_id))


def test_an_album_musicbrainz_knows_without_genres_shows_its_discogs_genres_before_its_artists(monkeypatch):
    """The release group gives no genre: the album's own Discogs genres show, not its artist's one genre."""
    setup_url, ids, albums = _stored(monkeypatch, genres=["Folk, World, & Country"], styles=[])
    with isolatedPostgres._connect(setup_url) as connection:
        _artist_genre(connection, ids["crows"])
        _release_group(connection, albums["crows"], genres="[]")
        shown = _card_genres(connection, albums["crows"])
    assert shown == ["folk, world, & country"]


def test_the_release_groups_own_genres_show_before_the_albums_discogs_genres(monkeypatch):
    setup_url, ids, albums = _stored(monkeypatch, genres=["Rock"], styles=["Avantgarde"])
    with isolatedPostgres._connect(setup_url) as connection:
        _artist_genre(connection, ids["crows"])
        _release_group(connection, albums["crows"], genres='[{"name": "art rock", "count": 2}]')
        shown = _card_genres(connection, albums["crows"])
    assert shown == ["art rock"]


def test_an_album_without_group_or_discogs_genres_shows_its_artists_genre(monkeypatch):
    """A Discogs release stored without genres or styles gives nothing, so the artist's genre is the last resort."""
    setup_url, ids, albums = _stored(monkeypatch, genres=[], styles=[])
    with isolatedPostgres._connect(setup_url) as connection:
        _artist_genre(connection, ids["crows"])
        _release_group(connection, albums["crows"], genres="[]")
        shown = _card_genres(connection, albums["crows"])
    assert shown == ["pop"]


def test_the_migration_fills_the_names_of_releases_stored_before_it_and_may_run_again(monkeypatch):
    from pathlib import Path

    setup_url, _ids, _albums = _stored(monkeypatch, genres=["Rock"], styles=["Prog Rock"])
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0966_*.sql")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.discogs_releases set genre_pill_names = '{}' where id = 601")
        for _run_twice in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        stored = connection.execute(
            "select genre_pill_names from integration.discogs_releases where id = 601").fetchone()["genre_pill_names"]
    assert list(stored) == ["progressive rock", "rock"]


def test_the_genre_list_refresh_renames_stored_discogs_names_in_keyed_batches(monkeypatch):
    """A list that newly knows a name changes what stored releases show: the explicit refresh job writes the
    releases whose names change, a batch at a time, and reports its progress."""
    from music_app.services.musicbrainz_genre_catalog_postgres import MusicBrainzGenreCatalogPostgres

    setup_url, _ids, _albums = _stored(monkeypatch, genres=["Rock"], styles=["Prog Rock", "Avantgarde"])
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into integration.discogs_releases (id, title, genres, styles, genre_pill_names, refreshed_at)"
            " values (602, 'Harbor', array['Rock'], '{}', array['rock'], %s)", (NOW,))
        # The list now has "avant-garde", which Discogs writes as one word.
        connection.execute(
            "insert into integration.musicbrainz_genres (mbid, name, normal_form, refreshed_at) values (%s,"
            " 'avant-garde', integration.musicbrainz_tag_normal_form('avant-garde'), %s)",
            (str(uuid.uuid5(uuid.NAMESPACE_URL, "discogs-genre-order:genre:avant-garde")), NOW))
        before = connection.execute(
            "select updated_at from integration.discogs_releases where id = 602").fetchone()["updated_at"]
    catalog = MusicBrainzGenreCatalogPostgres(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    progress = []

    done = catalog._rename_discogs_genres(batch_size=1, report=progress.append)

    with isolatedPostgres._connect(setup_url) as connection:
        rows = {row["id"]: (list(row["genre_pill_names"]), row["updated_at"]) for row in connection.execute(
            "select id, genre_pill_names, updated_at from integration.discogs_releases").fetchall()}
    assert done == 2
    assert rows[601][0] == ["progressive rock", "avant-garde", "rock"]
    assert rows[602] == (["rock"], before)
    assert [(step["phase"], step["done"], step["total"]) for step in progress] == [
        ("discogs genres", 1, 2), ("discogs genres", 2, 2)]


def test_an_album_with_no_genre_of_its_own_and_none_from_its_artist_sends_no_genres(monkeypatch):
    """No release group genre, no Discogs release and an artist without a genre: the album's row holds no names, so
    its card and Album Details get no genre list at all (no placeholder, no empty list)."""
    from music_app.services.library_browse_postgres import _album_genre_payload

    setup_url, _ids, albums = _stored(monkeypatch, genres=["Rock"], styles=[])
    with isolatedPostgres._connect(setup_url) as connection:
        shown = _card_genres(connection, albums["found"])
    assert shown is None
    assert _album_genre_payload({"album_genres": shown}) == {}
    assert _album_genre_payload({"album_genres": ["", "  "]}) == {}
