"""0770 on a throwaway database: 0464's triggers queue and wake the same albums, and ask the queue nothing when a
statement changed nothing they watch. Synthetic albums only."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_drain_postgres import _account
from tests.py.test_album_separation_postgres import library  # noqa: F401 - fixture
from tests.py.test_album_separation_release_order_postgres import _job, _split
from tests.py.test_edits_always_save_rows_postgres import _rename_album, saved_album  # noqa: F401 - fixture
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 - fixture

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
QUEUE_FUNCTIONS = {
    "queue_album_separation": "bigint[], bigint[]",
    "queue_album_separation_families": "bigint[], text[], boolean",
    "wake_album_separation_families": "bigint[], bigint[]",
    "wake_album_separation_families_by_key": "bigint[], text[]",
}


def _trigger_function(migration):
    source = (MIGRATIONS / migration).read_text(encoding="utf-8")
    start = source.index("create or replace function library.capture_album_separation_changes()")
    return source[start:source.index("end $$;", start) + len("end $$;")]


BEFORE = _trigger_function("0464_queue_album_separation.sql")
AFTER = _trigger_function("0770_skip_separation_queries_that_queue_nothing.sql")

# (table, event, does it change what the trigger watches, statement). Every statement names its albums by
# %(ids)s, so the same list runs for one album and for several. Rows added here are gone again at the end.
_ALBUMS = "library.local_albums albums where albums.id = any(%(ids)s)"
_KEYED = "from library.local_albums albums where albums.id = any(%(ids)s) and {0}.library_id = albums.library_id" \
         " and {0}.album_key = albums.album_key"
_EXTRA_FILES = "from library.local_tracks tracks where tracks.id = files.track_id and tracks.track_key like 'extra-%%'"
STEPS = [
    ("local_tracks", "INSERT", True, f"""insert into library.local_tracks
        (library_id, album_id, artist_id, track_key, title, disc_number, track_number)
        select library_id, id, artist_id, 'extra-' || id, 'Extra', 1, 90 from {_ALBUMS}"""),
    ("local_tracks", "UPDATE", True,
     "update library.local_tracks set title = 'Extra again' where track_key like 'extra-%%'"),
    ("local_tracks", "UPDATE", False,
     "update library.local_tracks set last_seen_at = now() where album_id = any(%(ids)s)"),
    ("local_track_files", "INSERT", True, """insert into library.local_track_files (track_id, library_root_id, private_path)
        select id, %(root)s, '/extra/' || id || '.flac' from library.local_tracks where track_key like 'extra-%%'"""),
    ("local_track_files", "UPDATE", True,
     f"update library.local_track_files files set private_path = files.private_path || '.moved' {_EXTRA_FILES}"),
    ("local_track_files", "UPDATE", False,
     f"""update library.local_track_files files set metadata = files.metadata || '{{"seen": 1}}' {_EXTRA_FILES}"""),
    ("local_track_files", "DELETE", True, f"delete from library.local_track_files files using library.local_tracks tracks"
                                          " where tracks.id = files.track_id and tracks.track_key like 'extra-%%'"),
    ("local_tracks", "DELETE", True, "delete from library.local_tracks where track_key like 'extra-%%'"),
    ("local_album_musicbrainz_releases", "INSERT", True, f"""insert into library.local_album_musicbrainz_releases
        (library_id, album_key, state, release_group_mbid, release_mbid, matcher_version, observed_at)
        select library_id, album_key, 'release', %(group)s, %(release)s, 1, now() from {_ALBUMS}"""),
    ("local_album_musicbrainz_releases", "UPDATE", True,
     f"update library.local_album_musicbrainz_releases kept set match_quality = 'order_exact' {_KEYED.format('kept')}"),
    ("local_album_musicbrainz_releases", "UPDATE", False,
     f"update library.local_album_musicbrainz_releases kept set observed_at = now() {_KEYED.format('kept')}"),
    ("local_album_musicbrainz_releases", "DELETE", True,
     f"delete from library.local_album_musicbrainz_releases kept using {_KEYED.format('kept')[5:]}"),
    ("local_album_discogs_lookups", "INSERT", True, f"""insert into library.local_album_discogs_lookups
        (library_id, album_key, state, searched_signature, observed_at)
        select library_id, album_key, 'not_found', 'test', now() from {_ALBUMS}"""),
    ("local_album_discogs_lookups", "UPDATE", True, f"""update library.local_album_discogs_lookups kept
        set state = 'found', discogs_release_id = %(discogs)s {_KEYED.format('kept')}"""),
    ("local_album_discogs_lookups", "UPDATE", False,
     f"update library.local_album_discogs_lookups kept set searched_signature = 'other' {_KEYED.format('kept')}"),
    ("local_album_discogs_lookups", "DELETE", True,
     f"delete from library.local_album_discogs_lookups kept using {_KEYED.format('kept')[5:]}"),
    ("local_album_artist_identities", "INSERT", True, f"""insert into library.local_album_artist_identities
        (library_id, album_key, artist_mbid, matcher_version) select library_id, album_key, %(artist)s, 1 from {_ALBUMS}"""),
    ("local_album_artist_identities", "UPDATE", True,
     f"update library.local_album_artist_identities kept set artist_mbid = %(other_artist)s {_KEYED.format('kept')}"),
    ("local_album_artist_identities", "UPDATE", False,
     f"update library.local_album_artist_identities kept set updated_at = now() {_KEYED.format('kept')}"),
    ("local_album_artist_identities", "DELETE", True,
     f"delete from library.local_album_artist_identities kept using {_KEYED.format('kept')[5:]}"),
    ("local_artist_musicbrainz_matches", "INSERT", True, """insert into library.local_artist_musicbrainz_matches
        (library_id, local_artist_id, state, decision_source, evidence_summary)
        select distinct library_id, artist_id, 'pending', 'automatic', 'test' from library.local_albums
        where id = any(%(ids)s)"""),
    ("local_artist_musicbrainz_matches", "UPDATE", True,
     "update library.local_artist_musicbrainz_matches set state = 'not_found' where library_id = %(library)s"),
    ("local_artist_musicbrainz_matches", "UPDATE", False,
     "update library.local_artist_musicbrainz_matches set updated_at = now() where library_id = %(library)s"),
    ("local_artist_musicbrainz_matches", "DELETE", True,
     "delete from library.local_artist_musicbrainz_matches where library_id = %(library)s"),
    ("metadata_enrichment_jobs", "UPDATE", False,
     "update ops.metadata_enrichment_jobs set updated_at = now() where library_id = %(library)s"),
    ("metadata_enrichment_jobs", "UPDATE", True,
     "update ops.metadata_enrichment_jobs set state = 'succeeded' where library_id = %(library)s"),
    ("local_albums", "UPDATE", True,
     "update library.local_albums set cover_path = '/covers/' || id || '.jpg' where id = any(%(ids)s)"),
    ("local_albums", "UPDATE", False,
     """update library.local_albums set metadata = metadata || '{"seen": 1}' where id = any(%(ids)s)"""),
    ("local_album_additional_artworks", "INSERT", True, f"""insert into library.local_album_additional_artworks
        (album_id, slot, source_kind, cover_path) select id, 1, 'local', '/art/' || id || '.jpg' from {_ALBUMS}"""),
    ("local_album_additional_artworks", "UPDATE", True, """update library.local_album_additional_artworks
        set cover_path = cover_path || '.png' where album_id = any(%(ids)s)"""),
    ("local_album_additional_artworks", "UPDATE", False, """update library.local_album_additional_artworks
        set selected_at = now() where album_id = any(%(ids)s)"""),
    ("local_album_additional_artworks", "DELETE", True,
     "delete from library.local_album_additional_artworks where album_id = any(%(ids)s)"),
    *(step for table, more, value in (("album_ratings", "", ""), ("album_disc_ratings", ", disc_key", ", 'disc 1'"))
      for step in (
        (table, "INSERT", True, f"""insert into app.{table} (account_id, library_id, album_key, rating, provenance{more})
            select %(account)s, library_id, album_key, 7, 'user'{value} from {_ALBUMS}"""),
        (table, "UPDATE", True, f"update app.{table} kept set rating = 8 {_KEYED.format('kept')}"),
        (table, "UPDATE", False, f"update app.{table} kept set updated_at = now() {_KEYED.format('kept')}"),
        (table, "DELETE", True, f"delete from app.{table} kept using {_KEYED.format('kept')[5:]}"))),
    # An emptied album's row: its foreign keys run a delete on every table above, most of them on no row.
    ("local_tracks", "DELETE", True, "delete from library.local_tracks where album_id = any(%(ids)s)"),
    ("local_albums", "DELETE", False, "delete from library.local_albums where id = any(%(ids)s)"),
]


def _prepare(connection, library_id, root_id, albums, *, parts):
    """The rows the steps refer to; the ids of one album and of several, a family with parts among them."""
    group, release, artist, other_artist = uuid4(), uuid4(), uuid4(), uuid4()
    discogs, now = int(uuid4().int % 10**12) + 1, datetime.now(timezone.utc)
    connection.execute("insert into integration.musicbrainz_release_groups (mbid,title,refreshed_at) values(%s,%s,%s)",
                       (group, "Solenium", now))
    connection.execute("""insert into integration.musicbrainz_releases (mbid,release_group_mbid,title,media,refreshed_at)
        values(%s,%s,%s,'[]',%s)""", (release, group, "Solenium", now))
    connection.execute("insert into integration.discogs_releases (id,title,tracks,refreshed_at) values(%s,%s,'[]',%s)",
                       (discogs, "Solenium", now))
    for mbid in (artist, other_artist):
        connection.execute("insert into integration.musicbrainz_artists (mbid,canonical_name,refreshed_at) values(%s,%s,%s)",
                           (mbid, "Avlen", now))
    solenium = albums["Solenium"]
    family = _split(connection, library_id, solenium) if parts else {solenium["album_key"]: 19}
    ids = [row["id"] for row in connection.execute(
        "select id from library.local_albums where library_id = %s and album_key = any(%s) order by id",
        (library_id, list(family))).fetchall()]
    if not parts:  # the split queued one
        _job(connection, library_id, solenium["id"], "queued")
    return ids[:1], [*ids, albums["Interleaved"]["id"], albums["Other 000"]["id"], albums["Other 001"]["id"]], {
        "library": library_id, "root": root_id, "account": _account(connection), "group": group, "release": release,
        "discogs": discogs, "artist": artist, "other_artist": other_artist}


def _queue(connection, library_id):
    """The queue: album, waiting, whether this transaction marked it."""
    return [tuple(row.values()) for row in connection.execute(
        """select album_id, waiting, marked_xid = pg_current_xact_id() as marked
           from library.album_separation_due where library_id = %s order by album_id, marked""", (library_id,)).fetchall()]


def _refill(connection, library_id, filled):
    """Nothing due, or every album waiting under an earlier transaction's mark."""
    connection.execute("delete from library.album_separation_due where library_id = %s", (library_id,))
    if filled:
        connection.execute("""insert into library.album_separation_due (library_id, album_id, marked_xid, waiting)
            select library_id, id, '3', true from library.local_albums where library_id = %s""", (library_id,))


def _queued_by_every_step(connection, function, library_id, ids, values):
    """What each step leaves in the queue with this trigger function, and whether that differs from before it."""
    results = []
    connection.execute("savepoint compared")
    connection.execute(function)
    for filled in (False, True):
        connection.execute("savepoint steps")
        for table, event, _changes, statement in STEPS:
            _refill(connection, library_id, filled)
            before = _queue(connection, library_id)
            connection.execute(statement, {**values, "ids": ids})
            after = _queue(connection, library_id)
            results.append((table, event, statement, after, after != before))
        connection.execute("rollback to savepoint steps")
    connection.execute("rollback to savepoint compared")
    return results


@pytest.mark.parametrize("parts", (False, True), ids=("no-parts", "a-family-with-parts"))
def test_every_change_queues_and_wakes_the_same_albums_as_before(library, parts):  # noqa: F811
    setup_url, library_id, root_id, albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        one, several, values = _prepare(connection, library_id, root_id, albums, parts=parts)
        moved = set()
        for ids in (one, several):
            before = _queued_by_every_step(connection, BEFORE, library_id, ids, values)
            after = _queued_by_every_step(connection, AFTER, library_id, ids, values)
            for expected, actual in zip(before, after, strict=True):
                assert actual == expected
            moved |= {(table, event, statement) for table, event, statement, _queue_rows, changed in after if changed}
        if parts:
            # Not a comparison of nothing with nothing: every change a trigger watches moved the queue.
            assert {step[:2] + step[3:] for step in STEPS if step[2]} <= moved
            fired = {(row["relname"], event) for row in connection.execute(
                """select relname, tgname from pg_trigger join pg_class on pg_class.oid = tgrelid
                   where tgname like '%\\_separation\\_due\\_%' and not tgisinternal""").fetchall()
                for event in ("INSERT", "UPDATE", "DELETE") if row["tgname"].endswith(event.lower())}
            assert len({table for table, _event in fired}) == 11
            assert fired <= {step[:2] for step in STEPS if step[2]}
        connection.rollback()


def _count_queue_calls(connection):
    """Each queue function counts its calls first, until _stop_counting. A sequence, so a rollback keeps the count."""
    for name, arguments in QUEUE_FUNCTIONS.items():
        given = ", ".join(f"${position}" for position in range(1, arguments.count(",") + 2))
        connection.execute(f"create sequence library.{name}_calls")
        connection.execute(f"alter function library.{name}({arguments}) rename to {name}_counted")
        connection.execute(f"""create function library.{name}({arguments}) returns void language plpgsql
            security definer set search_path = pg_catalog as $$
            begin
              perform nextval('library.{name}_calls');
              perform library.{name}_counted({given});
            end $$""")


def _stop_counting(connection):
    for name, arguments in QUEUE_FUNCTIONS.items():
        connection.execute(f"drop function library.{name}({arguments})")
        connection.execute(f"alter function library.{name}_counted({arguments}) rename to {name}")
        connection.execute(f"drop sequence library.{name}_calls")


def _calls(connection):
    return {name: (lambda row: row["last_value"] if row["is_called"] else 0)(
        connection.execute(f"select last_value, is_called from library.{name}_calls").fetchone())
        for name in QUEUE_FUNCTIONS}


@pytest.mark.parametrize("parts", (False, True), ids=("no-parts", "a-family-with-parts"))
def test_a_statement_that_changes_nothing_watched_asks_the_queue_nothing(library, parts):  # noqa: F811
    setup_url, library_id, root_id, albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        one, several, values = _prepare(connection, library_id, root_id, albums, parts=parts)
        _count_queue_calls(connection)
        for ids in (one, several):
            connection.execute("savepoint steps")
            for table, event, changes, statement in STEPS:
                before = _calls(connection)
                connection.execute(statement, {**values, "ids": ids})
                made = {name: calls - before[name] for name, calls in _calls(connection).items()}
                if not changes:
                    assert not any(made.values()), (table, event, made)
                # One statement asks once, however many rows it changed (an identity also wakes its family).
                assert max(made.values()) <= 1, (table, event, made)
                if not parts and table in ("album_ratings", "album_disc_ratings", "local_albums",
                                           "local_album_additional_artworks"):
                    assert not any(made.values()), (table, event, made)
            connection.execute("rollback to savepoint steps")
        connection.rollback()


@pytest.mark.parametrize("target, calls", (
    ("Renamed Row Album", {"queue_album_separation": 0}),  # the album's own row is renamed: no part of a family changed
    ("Second Row Album", {"queue_album_separation": 1}),  # the tracks move to the other album, once for all of them
), ids=("renamed", "moved-to-another-album"))
def test_live_a_save_asks_the_queue_only_for_what_changed(saved_album, target, calls):  # noqa: F811
    """The whole tag save. The second one empties the album; its row holds no song afterwards."""
    other = saved_album.entry("Owner/Second Row Album/01.flac", album="Second Row Album")
    saved_album.seed(*saved_album.tracks, other)
    with isolatedPostgres._connect(saved_album.setup_url) as connection:
        _count_queue_calls(connection)
    try:
        _rename_album(saved_album, target)
        with isolatedPostgres._connect(saved_album.setup_url) as connection:
            made = _calls(connection)
            titles = {row["title"] for row in connection.execute(
                "select title from library.local_albums where exists ("
                "  select 1 from library.local_tracks held where held.album_id = local_albums.id)").fetchall()}
    finally:
        with isolatedPostgres._connect(saved_album.setup_url) as connection:
            _stop_counting(connection)
    assert titles == {target, "Second Row Album"}
    assert made == dict.fromkeys(QUEUE_FUNCTIONS, 0) | calls


_DUE_READ = """select seq_tup_read + coalesce(idx_tup_fetch, 0) as read from pg_stat_xact_user_tables
    where schemaname = 'library' and relname = 'album_separation_due'"""


@pytest.mark.parametrize("call", (
    "select library.wake_album_separation_families(array[%(library)s::bigint], array[%(album)s::bigint])",
    "select library.wake_album_separation_families_by_key(array[%(library)s::bigint], array[%(key)s::text])",
), ids=("by-id", "by-key"))
def test_a_family_is_woken_by_one_mark_of_an_album_however_many_it_has(library, call):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    album = albums["Solenium"]
    values = {"library": library_id, "album": album["id"], "key": album["album_key"]}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.album_separation_due where library_id = %(library)s", values)
        connection.execute(call, values)
        assert _queue(connection, library_id) == [], "an album without a mark is not due"
        connection.execute("""insert into library.album_separation_due (library_id, album_id, marked_xid, waiting)
            select %(library)s, %(album)s, number::text::xid8, true from generate_series(3, 42) number""", values)
        before = connection.execute(_DUE_READ).fetchone()["read"]
        connection.execute(call, values)
        read = connection.execute(_DUE_READ).fetchone()["read"] - before
        assert (album["id"], False, True) in _queue(connection, library_id)
        connection.rollback()
    assert read <= 2
