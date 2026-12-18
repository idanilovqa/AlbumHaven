"""The matcher's per-album proposals, which Edits Queue merges into its corrections (0281)."""
from __future__ import annotations

from pathlib import Path

from music_app.services import empty_local_album_retirement

TABLE = "library.local_album_musicbrainz_proposals"
MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / "0281_create_musicbrainz_proposals.sql"


def _sql() -> str:
    return " ".join(MIGRATION.read_text(encoding="utf-8").lower().split()).replace("( ", "(")


def test_the_migration_creates_the_per_album_proposals_table():
    sql = _sql()
    assert sql.startswith("-- depends on: 0278_add_automatic_musicbrainz_correction_kinds.sql")
    assert f"create table if not exists {TABLE}" in sql
    assert "primary key (library_id, album_key, field, disc_number, track_number)" in sql
    assert "references library.local_albums(library_id, album_key) on update cascade on delete cascade" in sql
    assert ("field in ('album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', "
            "'track_number', 'year')") in sql
    # Only the kinds the values alone can't show; Edits Queue classifies the rest.
    assert "kind is null or kind in ('sequence_title', 'disc_split', 'bonus_disc', 'original_year')" in sql
    assert "insert into" not in sql and "update library" not in sql, "no backfill"
    assert f"revoke all on table {TABLE} from public" in sql


def test_a_proposal_change_marks_its_album_for_the_edits_queue_refresh():
    sql = _sql()
    assert f"after insert or update or delete on {TABLE}" in sql
    assert "for each row execute function library.mark_musicbrainz_correction_album()" in sql


def test_an_emptied_albums_proposals_go_with_it():
    assert TABLE in empty_local_album_retirement.ALBUM_OWNED_CHILD_TABLES


def test_the_matcher_proposes_the_original_year_for_its_batch_only():
    from music_app.services.musicbrainz_release_identity_postgres import _REPLACE_YEAR_PROPOSALS

    sql = " ".join(_REPLACE_YEAR_PROPOSALS.split())
    assert "albums.id = any(%(album_ids)s::bigint[])" in sql
    assert "'year', 0, 0" in sql and "'original_year'" in sql
    assert "original_year is not null and release_year is distinct from original_year" in sql
    # A stale year proposal of the batch goes; another field's proposal is never touched.
    assert "proposal.field = 'year'" in sql
    assert "do update" in sql and "is distinct from" in sql
