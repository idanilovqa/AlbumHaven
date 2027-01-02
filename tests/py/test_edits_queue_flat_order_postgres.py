"""The stored order of the Edits Queue's Flat view (0950) on real isolated PostgreSQL: the names a group keeps, the
order they give, the pages read by it, and the one-time fill of the groups stored before."""
from __future__ import annotations

import threading
from contextlib import nullcontext

import pytest
from psycopg.errors import DeadlockDetected

from music_app.services import edits_queue_flat_order as flat
from music_app.services.edits_queue_flat_pages import EditsQueueFlatPages
from music_app.services.loose_track_states import CHANGES
from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _corrections
from tests.py.test_musicbrainz_corrections_scale_postgres import _add_albums
from tests.py.test_musicbrainz_release_identity_postgres import NOW

GROUPS = "library.local_album_musicbrainz_correction_groups"
RUNS = "library.musicbrainz_correction_refresh_runs"
# Artist and title: capitals and small letters, an article, accents, Cyrillic, digits, equal names, no artist.
NAMES = [("harbor", "Tide"), ("Harbor", "tide"), ("Harbor", "Tide"), ("The Harbor", "Tide"), ("Élan", "Quay"),
         ("Elan", "Quay"), ("Гавань", "Пристань"), ("гавань", "Пристань"), ("9 Lanterns", "10"), ("9 Lanterns", "2"),
         ("Harbor", "Tide"), (None, "Tide"), (None, "élan"), ("Harbor", "Tide!"), ("Harbor ", "A")]


def _as_app():
    """The database as the app opens it: by its own role, which may do less than the tables' owner."""
    return isolatedPostgres.resolve_isolated_database_urls()[1]


def _names(connection):
    return {row["album_key"]: (row["flat_artist"], row["flat_title"]) for row in connection.execute(
        f"select distinct album_key, flat_artist, flat_title from {GROUPS} where album_key like 'scale::%'").fetchall()}


def _loose(setup_url, *names):
    """A loose track with a waiting title for each (artist, album) of ``names``, stored before the order; their keys."""
    keys = []
    with isolatedPostgres._connect(setup_url) as connection:
        tracks = connection.execute("select id, library_id from library.local_tracks order by id limit %s",
                                    (len(names),)).fetchall()
        for track, (artist, album) in zip(tracks, names, strict=True):
            connection.execute(
                "insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason,"
                " compared_title, compared_artist, compared_album, compared_seconds, matcher_version, observed_at)"
                " values (%s, %s, 'review', 'matched', 'Stray', %s, %s, 200, 1, %s)",
                (track["library_id"], track["id"], artist, album, NOW))
            connection.execute(
                "insert into library.local_track_musicbrainz_corrections (library_id, track_id, field, state,"
                " current_value, proposed_value, sort_title) values (%s, %s, 'title', 'review', 'Stray', 'Strays', 'stray')",
                (track["library_id"], track["id"]))
            keys.append(f"loose-track:{track['id']}")
        connection.execute(f"delete from {RUNS} where reason = 'flat-order'")
        connection.execute("update library.musicbrainz_edits_queue_fills set flat_ready = false")
    return keys


def _pages(*, limit=2, between=None, **options):
    """Every page from the top, each a list of albums; ``between`` runs after the first one."""
    reader = EditsQueueFlatPages({"ALBUM_HAVEN_APP_DATABASE_URL": _as_app()}, connect=isolatedPostgres._connect)
    pages, after = [], None
    while True:
        page = reader.page(after=after, limit=limit, rows=50, now=NOW, **options)
        pages.append(page["albums"])
        after = page["next"]
        if after is None or (options and page["reached"]):
            return pages
        if between and len(pages) == 1:
            between()


def _keys(albums):
    return list(dict.fromkeys(album["album_key"] for album in albums))


def _run(connection):
    return [(row["checked_albums"], row["total_albums"], row["completed"]) for row in connection.execute(
        f"select checked_albums, total_albums, completed_at is not null as completed from {RUNS}"
        " where reason = 'flat-order'").fetchall()]


def _renamed(monkeypatch):
    """Albums of the queue under NAMES, renamed after they were stored: their groups follow with the next refresh."""
    setup_url, repository, _ids = _corrections(monkeypatch)
    _add_albums(setup_url, 1, len(NAMES))
    with isolatedPostgres._connect(setup_url) as connection:
        for number, (artist, title) in enumerate(NAMES, start=1):
            connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, metadata)"
                " select library_id, %(key)s, %(name)s, '{}'::jsonb from library.local_albums where album_key = 'scale::1'"
                " and %(name)s::text is not null", {"key": f"flat-{number}", "name": artist})
            connection.execute(
                "update library.local_albums set title = %(title)s, artist_id = (select id from library.local_artists"
                " where artist_key = %(key)s) where album_key = %(album)s",
                {"title": title, "key": f"flat-{number}", "album": f"scale::{number}"})
        before = _names(connection)
    repository.refresh(observed_at=NOW)
    return setup_url, repository, before


def test_the_stored_order_is_the_one_the_page_sorts_by_and_follows_a_rename(monkeypatch):
    setup_url, _repository, before = _renamed(monkeypatch)
    expected = {f"scale::{number}": (artist or "", title) for number, (artist, title) in enumerate(NAMES, start=1)}

    with isolatedPostgres._connect(setup_url) as connection:
        stored = _names(connection)
        listed = [row["album_key"] for row in connection.execute(
            f"select album_key from {GROUPS} where section in ('applied', 'review') and album_key like 'scale::%'"
            ' group by flat_artist, flat_title, album_key order by flat_artist, flat_title, album_key collate "C"').fetchall()]

    assert before and not set(before.values()) & set(expected.values()), "the names change with the refresh alone"
    assert stored == {key: expected[key] for key in stored}
    # The page compares the names character by character (compareEditsQueueFlat).
    assert len(listed) > 10 and listed == sorted(listed, key=lambda key: (*expected[key], key))


def test_the_pages_list_every_album_and_loose_track_once_in_the_order_of_their_names_as_written(monkeypatch):
    setup_url, repository, _before = _renamed(monkeypatch)
    loose = _loose(setup_url, ("Harbor", "Tide"), ("Гавань", ""), ("", "Tide"))
    repository.refresh(observed_at=NOW)  # its fill gives the loose tracks their place

    pages = _pages()

    with isolatedPostgres._connect(setup_url) as connection:
        queued = {row["album_key"] for row in connection.execute(
            f"select album_key from {GROUPS} where section in ('applied', 'review') and leaves_at > %s", (NOW,)).fetchall()}
        rows = connection.execute(f"select sum(row_count)::integer as n from {GROUPS} where section in"
                                  " ('applied', 'review') and leaves_at > %s", (NOW,)).fetchone()["n"]
        placed_by = {row["key"]: (row["flat_artist"], row["flat_title"]) for row in connection.execute(
            f"select album_key as key, flat_artist, flat_title from {GROUPS} union all select 'loose-track:' || track_id,"
            " flat_artist, flat_title from library.local_track_musicbrainz_corrections").fetchall()}
    listed = [album for page in pages for album in page]
    assert _keys(listed) == [key for page in pages for key in _keys(page)], "no album on two pages"
    assert set(_keys(listed)) == queued | set(loose)
    assert all(len(_keys(page)) == 2 for page in pages[:-1])
    assert sum(len(album["rows"]) for album in listed) == rows + len(loose)
    # The order is that of the names in the tags, stored with the queue, character by character. A row names its album as
    # the app shows it now, so an album with a corrected name keeps its place: no row moves when a change is decided.
    places = [(*placed_by[album["album_key"]], album["album_key"]) for album in listed]
    assert places == sorted(places)
    # An album with changes in both sections has them together.
    assert {album["section"] for album in listed} == {"applied", "review"}


def test_an_album_renamed_between_two_pages_is_neither_lost_nor_met_twice(monkeypatch):
    setup_url, repository, _before = _renamed(monkeypatch)
    before = _keys(album for page in _pages() for album in page)
    seen, unread_up, unread_within = before[0], before[-1], before[-2]

    def rename():
        with isolatedPostgres._connect(setup_url) as connection:
            # Not read yet, and moved into the first page (an album without an artist stands first), its changes stored
            # under other kinds than the renamed album's will be: its new groups are ones no name was changed in.
            connection.execute(
                f"with old as (delete from {GROUPS} where album_key = %s and section in ('applied', 'review') returning *)"
                f" insert into {GROUPS} select (jsonb_populate_record(null::{GROUPS},"
                " to_jsonb(old) || jsonb_build_object('grouping', old.grouping || ' before'))).* from old", (unread_up,))
            connection.execute("update library.local_albums set artist_id = null, title = '!First' where album_key = %s",
                               (unread_up,))
            # Read already, and moved to the end; not read, and moved to another place still ahead.
            for key, artist in ((seen, "Яхта"), (unread_within, "Harbor")):
                connection.execute(
                    "with named as (insert into library.local_artists (library_id, artist_key, name, metadata)"
                    " select library_id, %(name)s, %(name)s, '{}'::jsonb from library.local_albums"
                    " where album_key = %(key)s returning id)"
                    " update library.local_albums set artist_id = (select id from named) where album_key = %(key)s",
                    {"name": artist, "key": key})
        repository.refresh(observed_at=NOW)

    pages = _pages(between=rename)

    met = [key for page in pages for key in _keys(page)]
    assert set(met) == set(before), "every album is met"
    assert _keys(pages[1])[0] == unread_up, "the one moved into the part already read comes with the next page"
    # Only the album read before it moved down is met again, and the reader keeps the row it has. The one moved within
    # the part still ahead is met at its new place alone.
    assert sorted(met) == sorted([*before, seen]) and _keys(pages[-1])[-1] == seen
    # A list read from the top holds each once, at its new place.
    again = _keys(album for page in _pages() for album in page)
    assert again[0] == unread_up and again[-1] == seen and sorted(again) == sorted(before)


def test_more_albums_renamed_above_than_a_page_holds_all_come(monkeypatch):
    setup_url, repository, _before = _renamed(monkeypatch)
    before = _keys(album for page in _pages() for album in page)

    def rename():
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_albums set artist_id = null, title = '!' || album_key"
                               " where album_key = any(%s)", (before[2:],))
        repository.refresh(observed_at=NOW)

    met = [key for page in _pages(between=rename) for key in _keys(page)]
    assert sorted(met) == sorted(before)


def test_a_page_read_through_an_album_says_when_it_is_reached(monkeypatch):
    setup_url, _repository, _before = _renamed(monkeypatch)
    order = _keys(album for page in _pages() for album in page)

    pages = _pages(through=order[4])
    assert len(pages) == 3 and order[4] in _keys(pages[-1])
    assert len(_pages(through="no-longer-queued")) == 1


def test_groups_stored_before_the_order_take_their_names_in_batches_with_progress(monkeypatch):
    setup_url, repository, _before = _renamed(monkeypatch)
    monkeypatch.setattr(flat, "_FILL_SQL", flat._FILL_SQL.replace(f"limit {flat.FILL_ALBUMS}", "limit 4"))
    with isolatedPostgres._connect(setup_url) as connection:
        assert _run(connection) == [(0, 0, True)], "a library whose groups have their names has nothing to fill"
        wanted = connection.execute(f"select to_jsonb(stored) as row from {GROUPS} stored order by album_key, section,"
                                    " grouping, leaves_at::text").fetchall()
        albums = connection.execute(f"select count(distinct album_key) as n from {GROUPS}").fetchone()["n"]
        connection.execute(f"update {GROUPS} set flat_artist = null, flat_title = null")
        connection.execute(f"delete from {RUNS} where reason = 'flat-order'")
        connection.execute("update library.musicbrainz_edits_queue_fills set flat_ready = false")

        # One album is stored again while the fill waits: it has its names, and the fill leaves them.
        connection.execute("update library.local_albums set title = 'Zenith' where album_key = 'scale::9'")
        unopened = flat.unopened_fills(connection)
        progress = []
        assert flat.fill_flat_order(connection, unopened=unopened)
        progress += _run(connection)
        connection.execute(f"update {GROUPS} set flat_artist = 'kept', flat_title = 'kept' where album_key = 'scale::9'")
        while flat.fill_flat_order(connection, unopened=flat.unopened_fills(connection)):
            progress += _run(connection)
        assert _names(connection)["scale::9"] == ("kept", "kept")
        assert not connection.execute(f"select 1 from {GROUPS} where flat_artist is null or flat_title is null").fetchall()

    assert progress[0] == (4, albums, False) and progress[-1] == (albums, albums, True)
    assert [step[2] for step in progress[:-1]] == [False] * (len(progress) - 1), "complete only once no album is left"
    checked = [step[0] for step in progress]
    assert checked == sorted(checked) and len(checked) == -(-albums // 4) + 1

    # Its next refresh gives the renamed album its place; every other group is as it was stored.
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        assert _names(connection)["scale::9"] == ("9 Lanterns", "Zenith")
        others = connection.execute(f"select to_jsonb(stored) as row from {GROUPS} stored where album_key <> 'scale::9'"
                                    " order by album_key, section, grouping, leaves_at::text").fetchall()
    assert [row["row"] for row in others] == [row["row"] for row in wanted if row["row"]["album_key"] != "scale::9"]


def test_the_fill_gives_loose_tracks_their_place_first_and_flat_is_ready_only_once_it_is_complete(monkeypatch):
    setup_url, repository, _before = _renamed(monkeypatch)
    loose = _loose(setup_url, ("Harbor", "Tide"), ("Elan", "Quay"), ("Elan", "Quay"))
    monkeypatch.setattr(flat, "_FILL_LOOSE_SQL",
                        flat._FILL_LOOSE_SQL.replace(f"limit {flat.FILL_LOOSE_TRACKS}", "limit 2"))
    steps = []
    with isolatedPostgres._connect(_as_app()) as connection:
        while flat.fill_flat_order(connection, unopened=flat.unopened_fills(connection)):
            steps.append(_run(connection)[0])
            connection.commit()
            assert repository.settings()["flat_ready"] is steps[-1][2]
        named = {f"loose-track:{row['track_id']}": (row["flat_artist"], row["flat_title"]) for row in connection.execute(
            "select track_id, flat_artist, flat_title from library.local_track_musicbrainz_corrections").fetchall()}
    assert steps[:2] == [(2, 3, False), (3, 3, False)] and steps[-1] == (3, 3, True)
    assert named == dict(zip(loose, [("Harbor", "Tide"), ("Elan", "Quay"), ("Elan", "Quay")], strict=True))


@pytest.mark.parametrize("turned_round", [False, True], ids=["in every writer's order", "turned round"])
def test_the_fill_and_a_decision_take_the_loose_tracks_in_one_order(monkeypatch, turned_round):
    """A decision has the first track and goes on to the second. The fill waits for it with none held; were it to begin
    with the last track, each would wait for the other and the database would end one."""
    setup_url, _repository, _before = _renamed(monkeypatch)
    _loose(setup_url, ("Harbor", "Tide"), ("Elan", "Quay"))
    if turned_round:
        order = "order by changes.track_id, changes.field for no key update"
        assert flat._FILL_LOOSE_SQL.count(order) == 1
        monkeypatch.setattr(flat, "_FILL_LOOSE_SQL", flat._FILL_LOOSE_SQL.replace(
            order, "order by changes.track_id desc, changes.field for no key update"))
    ended = {}

    def fill():
        try:
            with isolatedPostgres._connect(_as_app()) as connection:
                flat.fill_flat_order(connection, unopened=flat.unopened_fills(connection))
            ended["fill"] = "done"
        except Exception as error:  # noqa: BLE001 - the case says what the fill failed with
            ended["fill"] = type(error).__name__

    thread = threading.Thread(target=fill)
    with isolatedPostgres._connect(_as_app()) as click:
        picked = click.execute(f"select track_id, field, current_value, proposed_value from {CHANGES}"
                               " order by track_id").fetchall()
        assert len(picked) == 2
        click.execute(f"select 1 from {CHANGES} where track_id = %s for no key update", (picked[0]["track_id"],))
        thread.start()
        thread.join(1.0)
        assert thread.is_alive(), "the fill waits for the decision"
        try:
            decided = LooseTrackEdits({}, connect=lambda _url: nullcontext(click)).decide(
                decision="approved", from_states=("pending",), picked=picked, actor_account_id=None, now=NOW)
            click.commit()
            ended["decision"] = "done" if decided == 2 else decided
        except DeadlockDetected as error:
            click.rollback()
            ended["decision"] = type(error).__name__
    thread.join(30)

    if turned_round:
        assert sorted(ended.values()) == ["DeadlockDetected", "done"]
        return
    assert ended == {"fill": "done", "decision": "done"}
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute(f"select decision, flat_artist, flat_title from {CHANGES} order by track_id").fetchall()
    assert [tuple(row.values()) for row in stored] == [("approved", "Harbor", "Tide"), ("approved", "Elan", "Quay")]


def test_the_fill_steps_aside_for_a_request_before_every_batch(monkeypatch):
    from music_app.services import foreground_requests
    from music_app.services.musicbrainz_corrections_postgres import _LOCK_SQL

    setup_url, repository, _before = _renamed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(f"update {GROUPS} set flat_artist = null, flat_title = null")
        connection.execute(f"delete from {RUNS} where reason = 'flat-order'")
        connection.execute("update library.musicbrainz_edits_queue_fills set flat_ready = false")
    steps = []

    def step_aside():
        with isolatedPostgres._connect(setup_url) as request, request.transaction():
            request.execute("set local lock_timeout = '1ms'")
            request.execute(_LOCK_SQL)
        steps.append("aside")

    monkeypatch.setattr(foreground_requests, "step_aside", step_aside)
    with isolatedPostgres._connect(_as_app()) as connection:
        repository._fill_flat_order(connection)
        # One batch of albums, the completing pass and the pass that finds no run.
        assert steps == ["aside"] * 3 and _run(connection)[0][2] is True
