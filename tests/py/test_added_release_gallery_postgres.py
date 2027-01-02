"""Albums added with Add to Library in the stored gallery, on real Postgres (migration 0912)."""
from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from music_app.services.release_catalog import PostgresReleaseCatalog
from music_app.services.release_identity import release_identity_key
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import OperationCounts
from tests.py.live_library_contracts import counting_library_sql, live_app, measure_live_scans, seed_scaled_library
from tests.py.test_edits_always_save_postgres import (  # noqa: F401 (live fixture and helpers)
    _generation,
    _headers,
    _publish_custom_scopes,
    _rows,
    library,
)
from tests.py.test_gallery_membership_catch_up_postgres import _common_scope, _lower, _membership, _rebuilt_membership
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


@pytest.fixture
def release():
    """Makes a catalogue album with a day-precise future date, and removes what it made."""
    made = []

    def make(fixture, artist, title):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            row = connection.execute(
                """insert into integration.release_catalog
                     (identity_key, artist, title, release_date, date_precision, release_type, genre, cover_url,
                      track_count, length_seconds)
                   values (%s, %s, %s, %s, 'day', 'Album', 'Prog', 'https://covers.example/a.jpg', 9, 2700) returning id""",
                (release_identity_key(artist, title), artist, title, date.today() + timedelta(days=40))).fetchone()
        made.append((fixture, row["id"]))
        return row["id"]

    yield make
    for fixture, release_id in made:
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("delete from integration.release_catalog where id = %s", (release_id,))


def _scope(fixture):
    return _rows(fixture, """select libraries.id as library_id, owners.account_id from app.bootstrap_owners owners
        join library.libraries libraries on libraries.owner_account_id = owners.account_id
          and libraries.name = 'Local Library' where owners.owner_key = 'local-bootstrap-owner'""")[0]


def _add(fixture, release_id):
    assert PostgresReleaseCatalog(fixture.config).add_to_library(release_id, **_scope(fixture)) is True


def _remove(fixture, release_id):
    assert PostgresReleaseCatalog(fixture.config).remove_from_library(
        release_id, **_scope(fixture), may_remove=False) == "removed"


def _shown_in(fixture, release_id):
    return {row["scope_key"] for row in _rows(
        fixture, "select distinct scope_key from library.gallery_membership_entries where album_key = %s",
        (f"added-release::{release_id}",))}


def _browse(fixture, account_id=None):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    return PostgresLibraryBrowseRepository(
        fixture.config, account_id=account_id or _scope(fixture)["account_id"])


def _albums(payload):
    groups = [*payload.get("artist_groups", ()), *payload.get("primary_artist_groups", ()),
              *payload.get("family_artist_groups", ())]
    return {album["key"]: album for group in groups for album in group["albums"]}


def test_live_an_added_album_is_in_the_gallery_the_artist_page_search_and_tree_until_removed(library, release):
    artist, title = f"Newcomer {uuid.uuid4().hex[:8]}", "Wanted Album"
    release_id, key = (made := release(library, artist, title)), f"added-release::{made}"
    browse, scope = _browse(library), _common_scope(library)
    page = {"surface": "albums", "gallery_page_size": "100"}
    before, generation = browse.build_root_counts_payload(query_params={}), _generation(library)

    _add(library, release_id)
    assert _generation(library) == generation + 1  # what an open page follows
    assert _headers(library)[scope] == generation + 1
    after = browse.build_root_counts_payload(query_params={})
    assert (after["album_count"], after["artist_count"]) == (before["album_count"] + 1, before["artist_count"] + 1)
    root = _albums(browse.build_root_startup_preview_payload(query_params=page))
    assert len(root) == after["album_count"], "the counts are the cards"
    card = root[key]
    assert (card["inventory_status"], card["name"], card["album_artist"], card["track_count_preview"]) == (
        "added", title, artist, 9)
    assert card["cover_preview_url"] == f"/home/releases/{release_id}/cover?size=thumb"
    assert key in _albums(browse.build_selected_artist_payload(query_params={"artist": artist}))
    assert key in _albums(browse.build_search_payload(query_params={"q": title}))
    assert artist in str(browse.build_artist_tree_window_payload(query_params={"artist": artist}))
    assert browse.build_album_detail_payload(key)["inventory_status"] == "added"
    assert key not in str(browse.build_problematic_files_page(limit=200))

    # The keyed publication leaves exactly what a full one builds.
    published = _membership(library, scope)
    assert _rebuilt_membership(library, scope) == published

    _remove(library, release_id)
    assert _shown_in(library, release_id) == set()
    assert browse.build_root_counts_payload(query_params={}) == before


def test_live_the_want_list_search_shows_every_added_album_and_no_other_until_it_is_removed(library, release):
    artist = f"Newcomer {uuid.uuid4().hex[:8]}"
    first, second = (release(library, artist, title) for title in ("Wanted One", "Wanted Two"))
    browse = _browse(library)
    for release_id in (first, second):
        _add(library, release_id)
    with isolatedPostgres._connect(library.setup_url) as connection:  # an album that came out stays on the list
        connection.execute("update integration.release_catalog set release_date = current_date - 3 where id = %s", (first,))
    wanted = {f"added-release::{first}", f"added-release::{second}"}
    assert set(_albums(browse.build_search_payload(query_params={"q": ":want"}))) == wanted
    assert set(_albums(browse.build_search_payload(query_params={"q": " :WANT "}))) == wanted
    _remove(library, first)
    assert set(_albums(browse.build_search_payload(query_params={"q": ":want"}))) == {f"added-release::{second}"}


def test_live_an_added_album_follows_the_main_library_source(library, release):
    _publish_custom_scopes(library)
    release_id = release(library, f"Newcomer {uuid.uuid4().hex[:8]}", "Sourced")
    _add(library, release_id)
    states = {row["scope_key"]: row["view_state"].get("visible_library_categories") for row in _rows(
        library, "select scope_key, view_state from library.gallery_membership_headers")}
    expected = {key for key, categories in states.items() if not categories or "main_library" in categories}
    assert _shown_in(library, release_id) == expected


def test_live_a_lagging_header_gets_the_album_and_stays_behind(library, release):
    scope = _common_scope(library)
    # A generation of its own, so the header can stand one behind it.
    _add(library, release(library, f"First {uuid.uuid4().hex[:8]}", "One"))
    behind = _generation(library) - 1
    _lower(library, scope, behind)
    release_id = release(library, f"Second {uuid.uuid4().hex[:8]}", "Two")
    _add(library, release_id)
    assert scope in _shown_in(library, release_id)
    assert _headers(library)[scope] == behind


def test_live_the_library_s_own_copy_of_the_album_is_the_only_one_shown(library, release):
    owned = _rows(library, """select albums.title, artists.name from library.local_albums albums
        join library.local_artists artists on artists.id = albums.artist_id order by albums.id limit 1""")[0]
    release_id = release(library, f"The {owned['name']}", owned["title"])
    before = _browse(library).build_root_counts_payload(query_params={})
    _add(library, release_id)
    assert _shown_in(library, release_id) == set()
    assert _browse(library).build_root_counts_payload(query_params={}) == before

    # The want list keeps it until it is removed (owner, 2026-12-29), and its details still open.
    key = f"added-release::{release_id}"
    assert key in _albums(_browse(library).build_search_payload(query_params={"q": ":want"}))
    assert _browse(library).build_album_detail_payload(key)["inventory_status"] == "added"
    _remove(library, release_id)
    assert key not in _albums(_browse(library).build_search_payload(query_params={"q": ":want"}))


@pytest.mark.parametrize("adder", ("owner", "member"))
def test_live_an_album_its_member_has_played_and_rated_leaves_the_want_list(library, release, adder):
    scope = _scope(library)
    owner = scope["account_id"]
    with isolatedPostgres._connect(library.setup_url) as connection:
        name = f"wants-{uuid.uuid4().hex[:8]}"
        member = connection.execute(
            "insert into app.accounts (display_name, account_kind, username_display, username_normalized,"
            " contact_email, contact_email_normalized) values (%s, 'managed_user', %s, %s, %s, %s) returning id",
            (name, name, name, *(f"{name}@example.test",) * 2)).fetchone()["id"]
    account, other = (owner, member) if adder == "owner" else (member, owner)
    owned = _rows(library, """select albums.id, albums.album_key, albums.title, artists.name,
          array(select tracks.id from library.local_tracks tracks where tracks.album_id = albums.id order by tracks.id) as tracks
        from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
        order by albums.id limit 1""")[0]
    release_id = release(library, owned["name"], owned["title"])
    key = f"added-release::{release_id}"
    catalog = PostgresReleaseCatalog(library.config)
    assert catalog.add_to_library(release_id, library_id=scope["library_id"], account_id=account) is True
    wanted = lambda: key in _albums(  # noqa: E731
        _browse(library, account).build_search_payload(query_params={"q": ":want"}))

    def rate(rating, by=account):
        with isolatedPostgres._connect(library.setup_url) as connection:
            connection.execute(
                """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
                   values (%s, %s, %s, %s, 'test') on conflict (account_id, library_id, album_key)
                   do update set rating = excluded.rating""",
                (by, scope["library_id"], owned["album_key"], rating))

    def play(tracks, offset, by=account):
        with isolatedPostgres._connect(library.setup_url) as connection:
            for track_id in tracks:
                connection.execute(
                    "insert into integration.listen_history (library_id, account_id, track_id, played_at)"
                    " values (%s, %s, %s, now() + %s)", (scope["library_id"], by, track_id, offset))

    rate(None)
    rate(9, by=other)
    play(owned["tracks"], timedelta(minutes=1), by=other)
    assert key not in _albums(_browse(library, other).build_search_payload(query_params={"q": ":want"}))
    assert wanted() and catalog.remove_finished_wants() == 0, "someone else's plays and rating are not this member's"
    rate(8)
    play(owned["tracks"], timedelta(days=-2))
    assert wanted(), "plays from before it was added do not count"
    rate(None)
    play(owned["tracks"][:(len(owned["tracks"]) + 1) // 2], timedelta(minutes=1))
    assert wanted() and catalog.remove_finished_wants() == 0, "played, not rated"
    rate(8)
    assert not wanted()
    assert catalog.remove_finished_wants() == 1
    assert _rows(library, f"select 1 from library.added_releases where release_id = {release_id}") == []
    assert catalog.remove_finished_wants() == 0


def test_live_adding_and_removing_one_album_reads_no_more_at_production_library_size(
    watcher_repair_inventory, release, tmp_path, monkeypatch,  # noqa: F811
):
    from tests.py.asgi_testing import run_asgi_request

    fixture = watcher_repair_inventory
    owned = {**fixture.entry("Owned/Here/01.flac", artist="Owned", album="Here"), "album_artist": "Owned"}

    def measured(method):
        def run(album_count: int) -> OperationCounts:
            seed_scaled_library(fixture, album_count, [owned])
            release_id = release(fixture, "Owned", "Not Yet Out")
            app = live_app(fixture, tmp_path / f"{method}-{album_count}", monkeypatch)
            # The test app's stand-in auth settings name no database; the real app adds it (auth_asgi._policy_config).
            app.state.auth_policy_config = {
                **app.state.auth_policy_config, "ALBUM_HAVEN_APP_DATABASE_URL": fixture.runtime_url}
            if method == "DELETE":
                _add(fixture, release_id)
                isolatedPostgres.settle_maintenance(fixture.setup_url)
            counts = OperationCounts()
            with counting_library_sql(monkeypatch, counts):
                status, _headers_sent, body = run_asgi_request(app, method, f"/home/releases/{release_id}/library")
            assert status == 200, body
            assert bool(_shown_in(fixture, release_id)) is (method == "POST")
            return counts
        return run

    measure_live_scans("py:routes/home_releases_asgi.py#add_release_to_library", measured("POST"))
    measure_live_scans("py:routes/home_releases_asgi.py#remove_release_from_library", measured("DELETE"))


def test_live_a_wanted_album_is_followed_from_its_countdown_through_its_release_day_to_its_plays_and_rating(library, release):
    """Owner (2027-01-01): one album across a moving calendar. The calendar is the day the notice is asked for and
    the day its plays are dated; nothing waits for a real day to pass."""
    scope = _scope(library)
    account, library_id = scope["account_id"], scope["library_id"]
    owned = _rows(library, """select albums.album_key, albums.title, artists.name,
          array(select tracks.id from library.local_tracks tracks where tracks.album_id = albums.id order by tracks.id) as tracks
        from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
        order by albums.id limit 1""")[0]
    release_id = release(library, owned["name"], owned["title"])
    key = f"added-release::{release_id}"
    catalog = PostgresReleaseCatalog(library.config)
    today, out = date.today(), date.today() + timedelta(days=40)

    def rate(rating):
        with isolatedPostgres._connect(library.setup_url) as connection:
            connection.execute(
                """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
                   values (%s, %s, %s, %s, 'test') on conflict (account_id, library_id, album_key)
                   do update set rating = excluded.rating""",
                (account, library_id, owned["album_key"], rating))

    def play(day):
        with isolatedPostgres._connect(library.setup_url) as connection:
            for track_id in owned["tracks"]:
                connection.execute(
                    "insert into integration.listen_history (library_id, account_id, track_id, played_at)"
                    " values (%s, %s, %s, now() + %s)", (library_id, account, track_id, day - today))

    want = lambda: _albums(  # noqa: E731
        _browse(library, account).build_search_payload(query_params={"q": ":want"})).get(key)
    noticed = lambda day: [album["id"] for album in catalog.released_albums(library_id, account, day)]  # noqa: E731

    rate(None)
    assert catalog.add_to_library(release_id, library_id=library_id, account_id=account) is True
    # Forty days before it is out: on the want list with the day its countdown runs to, and no notice.
    assert want()["release_date"] == out.isoformat()
    assert noticed(today) == [] and noticed(out - timedelta(days=1)) == []
    # Its release day, and every day after, until the notice is dismissed.
    assert noticed(out) == [release_id] and noticed(out + timedelta(days=3)) == [release_id]
    catalog.dismiss_released_album(release_id, library_id, account)
    assert noticed(out + timedelta(days=3)) == []
    assert want() and catalog.remove_finished_wants() == 0, "out, and neither rated nor played since"
    # Played through the day after it came out: still wanted, for it is not rated.
    play(out + timedelta(days=1))
    assert want() and catalog.remove_finished_wants() == 0, "played, not rated"
    # Rated a week later: it leaves the want list, and stays off it.
    rate(8)
    assert want() is None
    assert catalog.remove_finished_wants() == 1
    assert _rows(library, f"select 1 from library.added_releases where release_id = {release_id}") == []
    assert noticed(out + timedelta(days=8)) == [] and catalog.remove_finished_wants() == 0
