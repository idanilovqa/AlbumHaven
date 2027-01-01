"""A release and an artist saved for an album read its row once for all who ask (0989), on real isolated PostgreSQL:
everything a decision or an identity marks is marked as before, from that one read."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_scale_postgres import _add_albums
from tests.py.test_musicbrainz_release_identity_postgres import AMBER
from tests.py.test_other_local_edition_postgres import library  # noqa: F401 (live fixture)

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations/postgres"
ONCE = MIGRATIONS / "0989_read_a_matched_album_once_for_all_who_ask.sql"
SIBLINGS = MIGRATIONS / "0942_tag_saves_ask_only_what_changed.sql"

# Two new decisions of one statement: an album with a part of its own beside it, and another album.
DECISIONS = """
    insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
      release_mbid, decision_source, matcher_version, observed_at)
    select library_id, album_key, 'release', md5('once group')::uuid, md5('once release')::uuid, 'manual', 14, now()
    from library.local_albums where album_key = any(%s)
"""
IDENTITIES = """
    insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, decision_source, matcher_version)
    select library_id, album_key, %s, 'manual', 14 from library.local_albums where album_key = any(%s)
"""


def _prepare(connection, *, tags, seqscan=False):
    if not seqscan:
        connection.execute("set local enable_seqscan = off")  # A table of a page is read whole otherwise.
    connection.execute(
        "insert into integration.musicbrainz_release_groups (mbid, title, primary_type, tags, refreshed_at)"
        " values (md5('once group')::uuid, 'Harbor Field', 'EP', %s::jsonb, now())", (tags,))
    connection.execute(
        "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media, refreshed_at)"
        " values (md5('once release')::uuid, md5('once group')::uuid, 'Harbor Field', '[]', '[]', now())")
    connection.execute(
        "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
        " select library_id, artist_id, album_key || '::part::2', title, '{}' from library.local_albums"
        " where album_key = 'rel-harbor'")
    for table in ("album_separation_due", "track_identity_marks", "musicbrainz_correction_refresh_marks",
                  "series_tree_dirty_albums", "problematic_index_dirty_albums", "album_edition_checks"):
        connection.execute(f"delete from library.{table}")


def _albums(connection, table, where="true"):
    return sorted(row["album_key"] for row in connection.execute(
        f"select distinct albums.album_key from library.{table} held"
        f" join library.local_albums albums on albums.id = held.album_id where {where}").fetchall())


def _rows_read(connection, statement, parameters):
    """The rows each table gives the statement, its triggers and its key checks."""
    def read():
        return {row["name"]: row["rows"] for row in connection.execute(
            "select schemaname || '.' || relname as name, coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as rows"
            " from pg_stat_xact_user_tables").fetchall()}

    before = read()
    connection.execute(statement, parameters)
    return {name: rows - before.get(name, 0) for name, rows in read().items()}


def test_new_decisions_tell_every_reader_what_they_told_before(library):  # noqa: F811
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _prepare(connection, tags="[]")
        connection.execute(DECISIONS, (["rel-cedar", "rel-harbor"],))
        decided = ["rel-cedar", "rel-harbor"]
        for table in ("track_identity_marks", "musicbrainz_correction_refresh_marks", "series_tree_dirty_albums",
                      "problematic_index_dirty_albums", "album_edition_checks"):
            assert _albums(connection, table) == decided, table
        assert _albums(connection, "local_album_types", "held.album_type = 'ep' and held.source = 'musicbrainz'") == decided
        # The whole family is due, the part without a decision too.
        assert _albums(connection, "album_separation_due") == ["rel-cedar", "rel-harbor", "rel-harbor::part::2"]
        flags = connection.execute(
            "select album_key from library.musicbrainz_contribution_flags where reason = 'musicbrainz_genre_missing'"
            " order by album_key").fetchall()
        assert [row["album_key"] for row in flags] == decided


def test_a_new_decision_reads_its_album_and_release_group_once(library):  # noqa: F811
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _prepare(connection, tags=None)
        read = _rows_read(connection, DECISIONS, (["rel-cedar"],))
    # The statement finds the album, the triggers read it once, and the rows written for it check their keys: the
    # decision, the look for its edition's covers, its type and its Contribute item.
    assert read["library.local_albums"] <= 6, read
    # The triggers once, and the decision's key.
    assert read["integration.musicbrainz_release_groups"] <= 2, read


def test_saving_one_album_among_a_thousand_reads_no_table_of_the_library(library):  # noqa: F811
    """With the tables' statistics and the planner's own choice: a table read for every album shows here."""
    _add_albums(library.url, 1, 1000)
    library.run("insert into library.album_cover_states (album_id, state) select id, 'waiting' from library.local_albums"
                " on conflict (album_id) do nothing")
    library.run("insert into library.album_edition_checks (album_id) select id from library.local_albums"
                " on conflict (album_id) do nothing")
    library.run("insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
                " select library_id, album_key, %s, 14 from library.local_albums where album_key like 'scale::%%'", AMBER)
    for table in ("album_cover_states", "album_edition_checks", "local_album_artist_identities", "local_album_types",
                  "local_albums", "local_album_musicbrainz_releases", "musicbrainz_contribution_items"):
        library.run(f"analyze library.{table}")
        if table in ("album_cover_states", "local_albums", "local_album_musicbrainz_releases"):
            assert library.run(f"select count(*) as n from library.{table}")[0]["n"] >= 1000, table
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _prepare(connection, tags=None, seqscan=True)
        for statement, parameters in ((DECISIONS, (["rel-cedar"],)), (IDENTITIES, (AMBER, ["rel-cedar"]))):
            read = _rows_read(connection, statement, parameters)
            # A few rows of each table, found by key; a table of a handful of rows may be read whole.
            assert max(read.values()) <= 10, {name: rows for name, rows in read.items() if rows}


def test_a_look_for_covers_writes_the_states_it_finds_and_no_other(library):  # noqa: F811
    """One album whose right cover gets another look, one that waits already, and one nobody asked about."""
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _prepare(connection, tags=None)
        connection.execute("update library.local_albums set cover_path = 'fixture-root/cover.jpg'"
                           " where album_key in ('rel-cedar', 'rel-else')")
        connection.execute("delete from library.album_cover_states")
        connection.execute(
            "insert into library.album_cover_states (album_id, state, priority, attempt_count)"
            " select id, case album_key when 'rel-harbor' then 'waiting' else 'confirmed' end, 1,"
            " case album_key when 'rel-harbor' then 3 else 0 end from library.local_albums"
            " where album_key in ('rel-cedar', 'rel-harbor', 'rel-else')")
        connection.execute(DECISIONS, (["rel-cedar", "rel-harbor"],))
        states = {row["album_key"]: (row["state"], row["priority"], row["attempt_count"], row["free_look"],
                                     row["asked_from_state"]) for row in connection.execute(
            "select albums.album_key, states.* from library.album_cover_states states"
            " join library.local_albums albums on albums.id = states.album_id").fetchall()}
    assert states == {"rel-cedar": ("waiting", 3, 0, True, "confirmed"), "rel-harbor": ("waiting", 1, 0, False, None),
                      "rel-else": ("confirmed", 1, 0, False, None)}


def test_a_new_identity_wakes_a_waiting_family_and_marks_its_album(library):  # noqa: F811
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _prepare(connection, tags=None)
        connection.execute(
            "insert into library.album_separation_due (library_id, album_id, marked_xid, waiting)"
            " select library_id, id, '3'::xid8, true from library.local_albums where album_key like 'rel-harbor%%'")
        connection.execute(IDENTITIES, (AMBER, ["rel-cedar", "rel-harbor"]))
        assert _albums(connection, "musicbrainz_correction_refresh_marks") == ["rel-cedar", "rel-harbor"]
        # No mark waits for the other album, so none is made.
        assert _albums(connection, "album_separation_due", "not held.waiting") == ["rel-harbor", "rel-harbor::part::2"]


@pytest.mark.parametrize("waiting", [True, False])
def test_a_mark_of_this_transaction_is_due_after_a_new_identity(library, waiting):  # noqa: F811
    with isolatedPostgres._connect(library.url) as connection, connection.transaction(force_rollback=True):
        _prepare(connection, tags=None)
        connection.execute("insert into library.album_separation_due (library_id, album_id, waiting)"
                           " select library_id, id, %s from library.local_albums where album_key = 'rel-cedar'", (waiting,))
        connection.execute(IDENTITIES, (AMBER, ["rel-cedar"]))
        marks = connection.execute("select waiting from library.album_separation_due").fetchall()
    assert [row["waiting"] for row in marks] == [False]


def test_the_edition_part_index_names_the_decisions_as_the_marks_do():
    index = re.search(r"edition_part_idx\b.*?\bwhere\s+(.*?);", ONCE.read_text(encoding="utf-8"), re.S).group(1)
    asked = re.search(r"where decisions\.release_mbid = any\(releases\) and (.*?)\s+loop", SIBLINGS.read_text(
        encoding="utf-8"), re.S).group(1)
    assert " ".join(index.split()) == " ".join(asked.replace("decisions.", "").split())
