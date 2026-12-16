"""The contribution flags' reason check (0410, 0413, 0415): every reason keeps its own row (owner, 2026-12-15).

Migrations may apply in any order, so each one that sets the check sets the same ten reasons, and whichever
applies last leaves all ten accepted."""
from __future__ import annotations

import re
from pathlib import Path

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import _seed

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
REASONS = {
    "missing_from_musicbrainz", "owner_marked", "musicbrainz_credit_differs", "musicbrainz_tracklist_malformed",
    "musicbrainz_track_length_missing", "musicbrainz_lengths_differ", "musicbrainz_incomplete",
    "musicbrainz_no_matching_edition", "credit_repeats_artist", "part_number_style",
}
# The drop and re-add of the check, as each setter writes it.
_CHECK = re.compile(
    r"alter table library\.musicbrainz_contribution_flags\s+drop constraint if exists "
    r"musicbrainz_contribution_flags_reason_check;\s*alter table library\.musicbrainz_contribution_flags\s+"
    r"add constraint musicbrainz_contribution_flags_reason_check\s+check \(reason in \(([^)]*)\)\);", re.I)


def _setters() -> dict[str, re.Match[str]]:
    """The check each D2 migration (0410 and later) sets, by file name."""
    found = {}
    for path in sorted(MIGRATIONS.glob("04*.sql")):
        if path.name >= "0410" and (match := _CHECK.search(path.read_text(encoding="utf-8"))):
            found[path.name] = match
    return found


def test_every_migration_that_sets_the_reason_check_sets_the_same_ten_reasons():
    setters = _setters()
    assert "0413_flag_musicbrainz_credits_repeating_an_artist.sql" in setters
    for name, match in setters.items():
        assert set(re.findall(r"'([a-z_]+)'", match.group(1))) == REASONS, name


@pytest.mark.parametrize("order", ["numbered", "reversed"])
def test_the_reason_checks_applied_in_either_order_accept_all_ten_reasons(monkeypatch, order):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    setters = sorted(_setters().items(), reverse=order == "reversed")
    with isolatedPostgres._connect(setup_url) as connection:
        for _name, match in setters:
            connection.execute(match.group(0))
        album = connection.execute("select library_id, album_key from library.local_albums limit 1").fetchone()
        # Each reason is accepted on its own (rolled back: one album holds several only once 0415's index is in).
        for reason in sorted(REASONS):
            with connection.transaction(force_rollback=True):
                connection.execute(
                    "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source,"
                    " reason) values (%s, 'album', %s, 'automatic', %s)",
                    (album["library_id"], album["album_key"], reason))
        with pytest.raises(psycopg.errors.CheckViolation):
            with connection.transaction():
                connection.execute(
                    "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source,"
                    " reason) values (%s, 'album', %s, 'owner', 'not_a_reason')",
                    (album["library_id"], album["album_key"]))
