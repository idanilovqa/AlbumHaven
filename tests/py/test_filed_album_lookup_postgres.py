"""The question every owner-credit write asks, "does a saved choice file this album?" (musicbrainz_album_filing), on
real isolated PostgreSQL: with 0932's index it reads no row for an album that is not filed, and still finds one that is."""
from __future__ import annotations

import json

from music_app.services.musicbrainz_album_filing import FILED, not_filed_sql
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import scanned_table_rows
from tests.py.test_musicbrainz_release_identity_postgres import _seed

INDEX = "local_album_featured_artists_filed_by_choice_idx"
CREDITS = "local_album_featured_artists"
QUESTION = f"select {not_filed_sql('%(album_id)s')} as not_filed"


def _indexes(plan):
    own = {plan["Index Name"]} if plan.get("Relation Name") == CREDITS and plan.get("Index Name") else set()
    return own.union(*(_indexes(child) for child in plan.get("Plans", ())))


def _credit_rows_read(connection, album_id):
    """(rows the question read, counted as the route contracts count them; the indexes it read credits through)."""
    row = connection.execute("explain (analyze, format json) " + QUESTION, {"album_id": album_id}).fetchone()
    plan = next(iter(row.values()))
    plan = (json.loads(plan) if isinstance(plan, str) else plan)[0]["Plan"]
    return scanned_table_rows(plan), _indexes(plan)


def test_live_the_filed_question_reads_no_credit_of_an_album_that_is_not_filed(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        album = connection.execute(
            "select id, library_id, artist_id from library.local_albums order by id limit 1").fetchone()
        album_id, library_id, artist_id = album["id"], album["library_id"], album["artist_id"]
        # An ordinary album: its owner from the tags and two more credits, none filed by a choice.
        connection.execute(
            "insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)"
            " select %s, %s, %s, kind from unnest(array['owner', 'featured_member', 'featured_track_artist']) kind"
            " on conflict do nothing", (library_id, album_id, artist_id))
        connection.commit()
        # The table is a few rows here; the planner is held to an index as it is at a library's size.
        connection.execute("set enable_seqscan = off")

        connection.execute(f"drop index library.{INDEX}")
        without_rows, without_indexes = _credit_rows_read(connection, album_id)
        connection.rollback()  # the index is back; the setting went with the transaction
        connection.execute("set enable_seqscan = off")
        with_rows, with_indexes = _credit_rows_read(connection, album_id)
        assert without_rows == 3 and INDEX not in without_indexes, "before 0932: every credit of the album"
        assert (with_rows, with_indexes) == (0, {INDEX})
        assert connection.execute(QUESTION, {"album_id": album_id}).fetchone()["not_filed"] is True

        # A choice files the album: the question finds that one row, through the same index.
        connection.execute(
            "update library.local_album_featured_artists set metadata = metadata || %s::jsonb"
            " where album_id = %s and featured_kind = 'owner'", (json.dumps({FILED: True}), album_id))
        row = connection.execute(QUESTION, {"album_id": album_id}).fetchone()
        assert row["not_filed"] is False
        assert _credit_rows_read(connection, album_id) == (1, {INDEX})
        connection.rollback()
