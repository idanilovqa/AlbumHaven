"""0400: the Discogs release's artist credits and why an album's Discogs lookup was asked."""
from __future__ import annotations

import re
from pathlib import Path

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / "0400_store_discogs_credits_and_lookup_reasons.sql"


def _sql() -> str:
    return " ".join(re.sub(r"--[^\n]*", "", MIGRATION.read_text(encoding="utf-8")).casefold().split())


def test_it_declares_its_dependency_and_changes_no_row():
    assert MIGRATION.read_text(encoding="utf-8").splitlines()[0] == \
        "-- depends on: 0272_create_album_discogs_lookups.sql"
    sql = _sql()
    for statement in ("insert into", "update ", "delete from", "drop table", "drop column"):
        assert statement not in sql


def test_a_release_keeps_its_credits_and_a_lookup_its_reason():
    sql = _sql()
    assert ("alter table integration.discogs_releases add column if not exists artists jsonb not null "
            "default '[]'::jsonb check (jsonb_typeof(artists) = 'array')") in sql
    # Before 0400 the lookup was asked only about albums MusicBrainz lacks, so that is every stored row's reason.
    assert ("alter table library.local_album_discogs_lookups add column if not exists reason text not null "
            "default 'no_title_match' check (reason in ('no_title_match', 'credit_disagrees', 'artist_unsure'))") in sql



def test_unresolved_albums_are_a_lookup_reason_and_nothing_else_changes():
    later = MIGRATION.parent / "0401_ask_discogs_about_unresolved_albums.sql"
    text = later.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "-- depends on: 0400_store_discogs_credits_and_lookup_reasons.sql"
    sql = " ".join(re.sub(r"--[^\n]*", "", text).casefold().split())
    assert ("check (reason in ('no_title_match', 'credit_disagrees', 'artist_unsure', "
            "'musicbrainz_unresolved'))") in sql
    for statement in ("insert into", "update ", "delete from", "drop table", "drop column"):
        assert statement not in sql

def test_only_artists_of_cyrillic_number_titles_are_compared_again_and_only_by_inserting_a_job():
    [requeue] = MIGRATION.parent.glob("*_compare_cyrillic_number_titles_again.sql")
    sql = " ".join(re.sub(r"--[^\n]*", "", requeue.read_text(encoding="utf-8")).casefold().split())
    assert sql.count("insert into ops.metadata_enrichment_jobs") == 1 and "do nothing" in sql
    for statement in ("update ", "delete from", "drop table", "alter table"):
        assert statement not in sql


def test_whole_releases_and_pairings_are_columns_and_stale_releases_are_only_marked():
    later = MIGRATION.parent / "0405_store_whole_discogs_releases.sql"
    text = later.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "-- depends on: 0403_queue_albums_without_an_artist.sql"
    sql = " ".join(re.sub(r"--[^\n]*", "", text).casefold().split())
    for column in ("extraartists jsonb", "genres text[]", "styles text[]", "labels jsonb", "country text",
                   "formats jsonb", "released text", "details_version smallint"):
        assert f"add column if not exists {column}" in sql
    for column in ("disc_position integer", "signals text[]", "match_quality text", "track_pairing jsonb"):
        assert f"add column if not exists {column}" in sql
    # The artist fallback's albums pair the same way (its signals predate 0405).
    fallback = sql.split("alter table library.local_album_discogs_releases", 1)[1].split(";", 1)[0]
    for column in ("disc_position integer", "match_quality text", "track_pairing jsonb"):
        assert f"add column if not exists {column}" in fallback
    # Found releases are refreshed lazily: insert-only marks per artist for each existing job.
    assert sql.count("insert into ops.metadata_enrichment_jobs") == 2 and sql.count("do nothing") == 2
    for statement in ("update ", "delete from", "drop table", "drop column"):
        assert statement not in sql


def test_0406_requeues_automatic_decisions_only_by_inserting_jobs():
    [requeue] = MIGRATION.parent.glob("0406_*.sql")
    text = requeue.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "-- depends on: 0190_create_musicbrainz_release_identity.sql"
    sql = " ".join(re.sub(r"--[^\n]*", "", text).casefold().split())
    assert sql.count("insert into ops.metadata_enrichment_jobs") == 1 and "do nothing" in sql
    assert "where decision.decision_source = 'automatic'" in sql
    assert "decision.diagnostic in ('tracks_differ', 'title_only')" in sql
    for statement in ("update ", "delete from", "drop ", "alter table"):
        assert statement not in sql


def test_0408_adds_the_group_columns_and_fills_them_lazily_only_by_inserting_jobs():
    [migration] = MIGRATION.parent.glob("0408_*.sql")
    text = migration.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "-- depends on: 0190_create_musicbrainz_release_identity.sql"
    sql = " ".join(re.sub(r"--[^\n]*", "", text).casefold().split())
    assert sql.count("alter table") == 1 and sql.count("add column if not exists group_") == 3
    assert sql.count("insert into ops.metadata_enrichment_jobs") == 1 and "do nothing" in sql
    assert "decision.decision_source = 'automatic' and decision.state = 'release'" in sql
    for statement in ("update ", "delete from", "drop "):
        assert statement not in sql
