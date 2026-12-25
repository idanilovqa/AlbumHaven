"""0493 on a real isolated Postgres queues again only the certain matches the instrumental and part rules can change,
and marks for comparing only the albums with a stored row that breaks a version-word, part or capitals rule."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_group_title_marks_postgres import _clear, _decided, _marked

MIGRATION = next((Path(__file__).resolve().parents[2] / "migrations" / "postgres").glob("0493_*.sql"))


@pytest.fixture(scope="module")
def decided():
    with pytest.MonkeyPatch.context() as patch:
        yield _decided(patch)


def _run(setup_url, *statements):
    """What 0493 queues and marks after ``statements``, all undone again."""
    connection = isolatedPostgres._connect(setup_url)
    try:
        connection.execute("delete from ops.metadata_enrichment_jobs")
        for statement in statements:
            connection.execute(*statement)
        _clear(connection)  # a changed tag marks its album by itself
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        jobs = connection.execute("select reason, job_kind from ops.metadata_enrichment_jobs"
                                  " where reason = 'version_and_part_rules'").fetchall()
        run = connection.execute("select total_albums, completed_at is null as open from"
                                 " library.musicbrainz_correction_refresh_runs order by id desc limit 1").fetchone()
        return len(jobs), _marked(connection), (run["total_albums"], run["open"])
    finally:
        connection.rollback()
        connection.close()


@pytest.mark.parametrize(("change", "queued"), [
    ("update library.local_albums set title = title", 0),
    ("update library.local_albums set title = 'Amber Cedar: Instrumentals' where album_key = 'rel-cedar'", 1),
    ("update library.local_albums set title = 'Amber Cedar, Vol. 2' where album_key = 'rel-cedar'", 1),
    ("update library.local_albums set title = 'Amber Cedar II' where album_key = 'rel-cedar'", 1),
    ("update library.local_tracks set title = 'Song (instrumental)' where track_key = 'rel-cedar-1'", 1),
    ("update library.local_tracks set title = 'Песня (ИНСТРУМЕНТАЛ)' where track_key = 'rel-cedar-1'", 1),
    ("update library.local_tracks set title = 'Song (instrumental)' where track_key = 'rel-harbor-1'", 0),
    ("update integration.musicbrainz_releases set disambiguation = 'instrumental'", 1),
    ("update library.local_albums set title = 'Amber Cedar (Live)' where album_key = 'rel-cedar'", 1),
    ("update library.local_tracks set title = 'Harbour' where track_key = 'rel-cedar-1'", 0),
])
def test_only_a_certain_match_the_new_rules_can_change_is_queued(decided, change, queued):
    assert _run(decided, (change,)) == (queued, [], (0, False))


@pytest.mark.parametrize(("source", "field", "current", "proposed", "kind", "marked"), [
    ("musicbrainz", "title", "Keys To The Harbour", "Keys to the Harbour", "case", False),
    ("musicbrainz", "title", "Keys to the Harbour", "Keys To The Harbour", "case", True),
    ("musicbrainz", "title", "Shore (Live)", "Shore (live)", "case", False),
    ("discogs", "title", "Shore (Live)", "Shore (live)", "case", True),
    ("musicbrainz", "title", "Shore", "Shore (instrumental)", "edition_suffix", False),
    ("musicbrainz", "artist", "Björn Vale", "Bjorn Vale", "accents", True),
    ("musicbrainz", "artist", "Bjorn Vale", "Björn Vale", "accents", False),
    ("musicbrainz", "title", "Зелёный мыс", "Зеленый мыс", "accents", True),
    ("musicbrainz", "title", "Тихая гавань", "Тихая Гавань", "case", True),
    ("musicbrainz", "title", "Тихая Гавань", "Тихая гавань", "case", False),
    ("musicbrainz", "title", "Quiet Harbour", "QUIET HARBOUR", "case", True),
    ("musicbrainz", "artist", "Ada north", "Ada North", "case", False),
    ("discogs", "artist", "Ada north", "Ada North", "case", True),
    ("musicbrainz", "title", "Shore (Live)", "Shore", "edition_suffix", True),
    ("musicbrainz", "album", "Harbour Vol. 2", "Harbour", "album_title", True),
    ("musicbrainz", "title", "Quiet Harbur", "Quiet Harbour", "small_edit", False),
])
def test_only_an_album_with_a_row_against_the_rules_is_marked(decided, source, field, current, proposed, kind, marked):
    key = "where album_key = 'rel-cedar'"
    found = _run(
        decided,
        (f"delete from library.local_album_musicbrainz_correction_rows {key}",),
        ("insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature, correction_count,"
         f" computed_at, source, discogs_release_id) select library_id, album_key, 's', 1, now(), %s, %s::bigint"
         f" from library.local_albums {key} on conflict (library_id, album_key)"
         " do update set source = excluded.source, discogs_release_id = excluded.discogs_release_id",
         (source, 77 if source == "discogs" else None)),
        ("insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, current_value,"
         " proposed_value, kind, mode) select library_id, album_key, %s, %s, %s, %s, 'auto'"
         f" from library.local_albums {key}", (field, current, proposed, kind)))
    assert found == (0, ["rel-cedar"] if marked else [], (int(marked), marked))


@pytest.mark.parametrize(("current", "proposed", "mode", "source", "certain", "marked"), [
    ("Shore", "Shore (live)", "review", "musicbrainz", True, True),
    ("Shore", "Shore (instrumental)", "review", "musicbrainz", True, True),
    ("Берег", "Берег (ДЕМО)", "review", "musicbrainz", True, True),
    ("Shore (live)", "Shore (live) (acoustic)", "review", "musicbrainz", True, True),
    ("Shore", "Shore (live)", "review", "musicbrainz", False, False),
    ("Shore", "Shore (live)", "review", "discogs", True, False),
    ("Shore", "Shore (live)", "auto", "musicbrainz", True, False),
    ("Shore", "Shore (radio edit)", "review", "musicbrainz", True, False),
    ("Shore", "Shore (Deluxe Edition)", "review", "musicbrainz", True, False)])
def test_a_waiting_title_that_adds_a_version_marker_is_marked_on_a_certain_match(
        decided, current, proposed, mode, source, certain, marked):
    key = "where album_key = 'rel-cedar'"
    assert _run(
        decided,
        *(() if certain else (("update library.local_album_musicbrainz_releases set certainty_tier = 'cautious',"
                               f" uncertain_evidence = array['title'] {key}",),)),
        (f"delete from library.local_album_musicbrainz_correction_rows {key}",),
        ("insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature, correction_count,"
         f" computed_at, source, discogs_release_id) select library_id, album_key, 's', 1, now(), %s, %s::bigint"
         f" from library.local_albums {key} on conflict (library_id, album_key)"
         " do update set source = excluded.source, discogs_release_id = excluded.discogs_release_id",
         (source, 77 if source == "discogs" else None)),
        ("insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, current_value,"
         " proposed_value, kind, mode) select library_id, album_key, 'title', %s, %s, 'edition_suffix', %s"
         f" from library.local_albums {key}", (current, proposed, mode)))[1] == (["rel-cedar"] if marked else [])


@pytest.mark.parametrize(("state", "marked"), [("release_group", ["rel-cedar"]), ("release", [])])
def test_a_waiting_original_year_is_marked_only_for_a_release_group_alone(decided, state, marked):
    key = "where album_key = 'rel-cedar'"
    assert _run(
        decided,
        (f"update library.local_album_musicbrainz_releases set state = %s, release_mbid = case when %s = 'release'"
         " then release_mbid end, match_quality = case when %s = 'release' then match_quality end,"
         f" track_order_differs = %s = 'release' and track_order_differs {key}", (state,) * 4),
        (f"delete from library.local_album_musicbrainz_correction_rows {key}",),
        ("insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature, correction_count,"
         f" computed_at) select library_id, album_key, 's', 1, now() from library.local_albums {key}"
         " on conflict (library_id, album_key) do nothing",),
        ("insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, current_value,"
         " proposed_value, kind, mode) select library_id, album_key, 'year', '1994', '1977', 'original_year', 'review'"
         f" from library.local_albums {key}",))[1] == marked
