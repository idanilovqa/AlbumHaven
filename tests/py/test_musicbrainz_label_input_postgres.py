"""library.musicbrainz_label_input on the fully migrated database: every table a label trigger watches has its
branch, and every value a label reads changes the function's result (real Postgres).

A migration that redefines the function from an older body drops what a later one added (0450 lost 0439's
diagnostic and its bonus-disc exceptions; 0463 restores them). This fails on such a loss.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _sql,
    labelled_library,
    watcher_repair_inventory,
)

# Each watched table: a row its branch reads, and the values a change of which must change the result.
WATCHED = {
    "musicbrainz_contribution_flags": ({"target_kind": "album"}, ("source", "reason")),
    "local_album_musicbrainz_leftovers": ({}, ("folder", "outcome")),
    "local_album_musicbrainz_corrections": ({}, ("correction_count", "auto_count", "review_count", "review_whole")),
    "local_album_musicbrainz_correction_groups": ({"section": "needed"}, ("grouping",)),
    "local_album_artist_suggestions": (
        {}, ("artist_mbid", "found_count", "sampled_count", "folder_album", "favoured")),
    "local_album_release_unlinks": ({}, ()),
    "local_album_musicbrainz_release_suggestions": (
        {}, ("rank", "release_group_mbid", "title_agrees", "tracks_agree", "track_count")),
    "local_album_musicbrainz_releases": ({"state": "release"}, (
        "release_mbid", "disc_position", "track_pairing", "unpaired_release_positions", "no_matching_edition",
        "signals", "diagnostic")),
    "local_album_discogs_lookups": ({"state": "found"}, ("discogs_release_id", "mb_needs_update")),
    "local_album_discogs_releases": ({}, ("discogs_release_id",)),
    "local_album_tag_exceptions": ({"field": "bonus_disc"}, ("user_value", "musicbrainz_value")),
    # The verdict picks the rows a label reads, so it is fixed here.
    "research_answers": ({"is_current": True, "verdict": "not_sure"}, ("reason", "check_note", "sources", "replacements")),
    "web_facts": ({"field": "label"}, ("field", "site", "url")),
}


def _input(fixture, table, row):
    [result] = _sql(fixture, "select library.musicbrainz_label_input(%(table)s, %(row)s) as value",
                    {"table": table, "row": Jsonb(row)})
    return result["value"]


def test_live_every_table_a_label_trigger_watches_is_a_label_input(labelled_library):
    watched = {row["table_name"] for row in _sql(labelled_library, """
        select distinct relation.relname as table_name from pg_trigger trigger_row
        join pg_class relation on relation.oid = trigger_row.tgrelid
        join pg_proc function on function.oid = trigger_row.tgfoid
        where function.proname = 'mark_musicbrainz_label_albums' and not trigger_row.tgisinternal""")}
    assert watched == set(WATCHED), "a label trigger watches a table this test does not name, or no longer one"
    for table, (row, _values) in WATCHED.items():
        assert _input(labelled_library, table, row) is not None, f"{table} has no branch in the label input"


def test_live_every_value_a_label_reads_changes_the_label_input(labelled_library):
    unread = [f"{table}.{value}" for table, (row, values) in WATCHED.items() for value in values
              if _input(labelled_library, table, {**row, value: "before"})
              == _input(labelled_library, table, {**row, value: "after"})]
    assert not unread, f"a change of these no longer changes the label input: {unread}"


def test_live_a_decided_release_group_is_a_label_input_and_an_open_decision_is_none(labelled_library):
    """"MBID: Album not found" and "MBID: Edition missing on MusicBrainz" differ by it."""
    table = "local_album_musicbrainz_releases"
    decided = {"state": "release_group", "release_group_mbid": "a"}
    assert _input(labelled_library, table, decided) != _input(labelled_library, table, {
        **decided, "release_group_mbid": "b"})
    assert _input(labelled_library, table, {"state": "unresolved"}) is None
