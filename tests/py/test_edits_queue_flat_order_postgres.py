"""The stored order of the Edits Queue's Flat view (0950) on real isolated PostgreSQL: the names a group keeps, the
order they give, and the one-time fill of the groups stored before."""
from __future__ import annotations

from music_app.services import edits_queue_flat_order as flat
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


def _names(connection):
    return {row["album_key"]: (row["flat_artist"], row["flat_title"]) for row in connection.execute(
        f"select distinct album_key, flat_artist, flat_title from {GROUPS} where album_key like 'scale::%'").fetchall()}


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


def test_the_fill_steps_aside_for_a_request_before_every_batch(monkeypatch):
    from music_app.services import foreground_requests
    from music_app.services.musicbrainz_corrections_postgres import _LOCK_SQL

    setup_url, repository, _before = _renamed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(f"update {GROUPS} set flat_artist = null, flat_title = null")
        connection.execute(f"delete from {RUNS} where reason = 'flat-order'")
    steps = []

    def step_aside():
        with isolatedPostgres._connect(setup_url) as request, request.transaction():
            request.execute("set local lock_timeout = '1ms'")
            request.execute(_LOCK_SQL)
        steps.append("aside")

    monkeypatch.setattr(foreground_requests, "step_aside", step_aside)
    with isolatedPostgres._connect(setup_url) as connection:
        repository._fill_flat_order(connection)
        # One batch of albums, the completing pass and the pass that finds no run.
        assert steps == ["aside"] * 3 and _run(connection)[0][2] is True
