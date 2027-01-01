"""0271 (tag exceptions, unlinked albums, save choices) and 0272 (album Discogs lookups)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
EXCEPTIONS = MIGRATIONS / "0271_create_musicbrainz_tag_exceptions.sql"
LOOKUPS = MIGRATIONS / "0272_create_album_discogs_lookups.sql"


def _sql(path: Path) -> str:
    return " ".join(re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8")).casefold().split())


@pytest.mark.parametrize("path, dependency", [
    (EXCEPTIONS, "0258_invalidate_gallery_on_split_labels.sql"),
    (LOOKUPS, "0191_create_discogs_fallback_identity.sql"),
])
def test_migration_declares_its_dependency_and_is_additive(path, dependency):
    assert path.read_text(encoding="utf-8").splitlines()[0] == f"-- depends on: {dependency}"
    assert path.name > dependency
    sql = _sql(path)
    # No exception, rejection or lookup answer is ever inferred from what is already stored.
    for statement in ("insert into", "update library", "delete from", "drop table", "alter table"):
        assert statement not in sql


def test_tag_exception_follows_its_album_key_and_its_track_row():
    sql = _sql(EXCEPTIONS)
    assert "create table if not exists library.local_album_tag_exceptions" in sql
    assert sql.count(
        "references library.local_albums(library_id, album_key) on update cascade on delete cascade"
    ) == 2
    assert "local_track_id bigint references library.local_tracks(id) on delete cascade" in sql
    assert "check ((field in ('album', 'album_artist')) = (local_track_id is null))" in sql
    assert "(library_id, album_key, field, coalesce(local_track_id, 0))" in sql
    # Rules pages newest first without reading the whole table.
    assert "(library_id, created_at desc, id desc)" in sql


def test_an_unlinked_album_takes_suggestions_and_blocks_no_release():
    sql = _sql(EXCEPTIONS)
    # An unlinked album may match again, to any release, but nothing is selected for it.
    assert "rejection" not in sql
    assert "create table if not exists library.local_album_release_unlinks" in sql
    assert "create table if not exists library.local_album_release_suggestions" in sql
    assert "references library.local_album_release_unlinks(library_id, album_key) on update cascade on delete cascade" in sql


def test_save_choice_lives_with_its_intent_for_crash_recovery():
    sql = _sql(EXCEPTIONS)
    assert "intent_id uuid primary key references library.tag_edit_intents(id) on delete cascade" in sql
    assert "check (choice in ('continue', 'unlink'))" in sql


def test_album_lookup_stores_only_an_answer_and_what_was_searched():
    sql = _sql(LOOKUPS)
    assert "create table if not exists library.local_album_discogs_lookups" in sql
    assert "primary key (library_id, album_key)" in sql
    assert "check (state in ('found', 'not_found'))" in sql
    assert "check ((state = 'found') = (discogs_release_id is not null))" in sql
    # An album retagged since its lookup is waiting again, never "not found".
    assert "searched_signature text not null" in sql
    assert "(library_id, album_key) where state = 'not_found'" in sql


@pytest.mark.parametrize("path, tables", [
    (EXCEPTIONS, ("library.local_album_tag_exceptions", "library.local_album_release_unlinks",
                  "library.local_album_release_suggestions", "ops.tag_edit_match_choices")),
    (LOOKUPS, ("library.local_album_discogs_lookups",)),
])
def test_tables_are_private_and_granted_to_the_app(path, tables):
    sql = _sql(path)
    public_revoke = re.search(r"revoke all on table ([^;]+) from public", sql).group(1)
    app_grants = " ".join(re.findall(r"grant [a-z, ]+ on table ([^;]+) to album_haven_app", sql))
    for table in tables:
        assert table in public_revoke
        assert table in app_grants


EXTENSION = MIGRATIONS / "0283_extend_tag_exceptions_for_data_correction.sql"


def test_the_data_correction_extension_follows_0271_and_infers_no_origin():
    lines = EXTENSION.read_text(encoding="utf-8").splitlines()
    assert lines[0] == ("-- depends on: 0271_create_musicbrainz_tag_exceptions.sql,"
                        " 0260_bound_musicbrainz_correction_reads.sql")
    sql = _sql(EXTENSION)
    # No origin is guessed for a stored row: none exist, and one would make the migration fail.
    for statement in ("insert into", "update library", "delete from", "drop table", " default "):
        assert statement not in sql
    assert "add column if not exists origin text check (origin in ('confirmed_edit', 'removed_correction'))" in sql
    assert "alter column origin set not null" in sql


def test_an_exception_can_keep_every_data_correction_field():
    sql = _sql(EXTENSION)
    assert ("check (field in ( 'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total',"
            " 'track_number', 'year'))") in sql
    # Album fields have no track; track fields name one; disc numbers come either way.
    assert "check (field not in ('album', 'album_artist', 'year') or local_track_id is null)" in sql
    # A release group match's original year has no release to keep it against.
    assert "alter column release_mbid drop not null" in sql
    assert "check (field not in ('title', 'artist', 'track_number') or local_track_id is not null)" in sql


def test_an_exception_added_or_removed_marks_its_album_for_data_correction():
    assert ("create trigger musicbrainz_correction_exception_change after insert or update or delete"
            " on library.local_album_tag_exceptions for each row"
            " execute function library.mark_musicbrainz_correction_album()") in _sql(EXTENSION)
