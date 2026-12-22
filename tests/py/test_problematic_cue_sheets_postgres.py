"""A CUE sheet whose audio has no album is listed in Problematic Files on its own (real Postgres).

Owner, 2026-12-11: "Show them in PF list only (not in the library). With proper type." Such a sheet is stored as
an inactive program with the problem "The audio file this CUE sheet plays has no album in the library." and has no
album or track, so no album mark names it. Its source's mark (migration 0376) keeps one persisted index item
current: the sheet stored with the problem adds it; the audio getting an album, or the sheet going missing,
removes it. Pages, search and filters read it like every other item, and it never reaches the library.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_cue_scan_publication_live import _image_with_sheet, _publish_scan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_albums import _ready_problematic_index

PROBLEM = "The audio file this CUE sheet plays has no album in the library."


@pytest.fixture
def cue_library(watcher_repair_inventory, monkeypatch):
    from music_app.services import library_browse_postgres as browse, problematic_index

    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Owner/Plain Album/01.flac", album="Plain Album"))
    fixture.database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    _ready_problematic_index(fixture.database_url)
    problematic_index.wait_for_background_work()
    # Marks stay where a test reads them: only a page read drains them, inline.
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    fixture.repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url, problematic_index.ENABLED_KEY: "1",
    })
    return fixture


def _rows(fixture, sql, params=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def _cue_items(fixture, **search):
    """The CUE sheet entries one page (or a search page) serves."""
    from music_app.services import problematic_index

    page = (fixture.repository.build_problematic_files_search(limit=50, **search) if search
            else fixture.repository.build_problematic_files_page(limit=50))
    assert page["projection_cache_status"] == "indexed"
    return [item for item in page["items"] if item.get("entity_kind") == problematic_index.CUE_SHEET_ENTITY_KIND]


def _marked_sources(fixture):
    return {row["source_identity"] for row in _rows(
        fixture, "select source_identity from library.problematic_dirty_cue_sources")}


def test_live_a_sheet_without_album_is_listed_with_its_type_and_leaves_once_its_audio_has_an_album(
    cue_library, monkeypatch,
):
    from music_app.services import problematic_index

    fixture = cue_library
    untagged = _image_with_sheet(fixture, "Untagged Rip", album="")
    plain = fixture.entry("Owner/Plain Album/01.flac", album="Plain Album")

    _publish_scan(fixture, [untagged, plain], monkeypatch)

    assert _marked_sources(fixture) == {"Owner/Untagged Rip/image.cue"}, "storing the problem marks its sheet"
    [item] = _cue_items(fixture)
    assert item["key"].startswith(problematic_index.CUE_SHEET_KEY_PREFIX)
    assert "Untagged Rip" not in item["key"], "a key never carries the sheet's path"
    assert (item["name"], item["album_artist"], item["track_count"]) == ("image.cue", "Owner", 2)
    assert item["problem_reasons"] == [problematic_index.CUE_SHEET_WITHOUT_ALBUM]
    assert item["problem_message"] == PROBLEM
    # Owner, 2026-12-11: "you need to put path to the cue sheet, so user can open it". The stored entry holds the
    # sheet's path; the route sends it to path readers only.
    assert item["display_path"] == str(Path(untagged["path"]).with_name("image.cue"))
    assert _marked_sources(fixture) == set(), "the read drained the sheet's mark"
    # Its type is a filter of the list, and a filter or a search reaches it like any other entry.
    first = fixture.repository.build_problematic_files_page(limit=50)
    assert problematic_index.CUE_SHEET_WITHOUT_ALBUM in first["problem_reason_types"]
    assert _cue_items(fixture, query="image", reasons=(problematic_index.CUE_SHEET_WITHOUT_ALBUM,)) == [item]
    assert _cue_items(fixture, query="image", reasons=("Missing cover art",)) == []
    # Never in the library: no album or track holds the sheet.
    assert _rows(fixture, "select title from library.local_albums where title = 'Untagged Rip'") == []
    assert _rows(fixture, "select count(*) as n from library.cue_track_segments")[0]["n"] == 0
    stored = _rows(fixture, "select root_id, album_id from library.problematic_index_items where item_key = %s",
                   (item["key"],))
    assert len(stored) == 1 and stored[0]["album_id"] is None and stored[0]["root_id"] is not None

    # The owner tags the image: the next scan persists the sheet, and its entry goes.
    untagged["album"] = "Untagged Rip"
    _publish_scan(fixture, [untagged, plain], monkeypatch)

    assert _cue_items(fixture) == []
    assert _rows(fixture, "select item_key from library.problematic_index_items where item_key = %s",
                 (item["key"],)) == []
    assert _marked_sources(fixture) == set()


def test_live_a_sheet_found_missing_leaves_the_list_and_returns_when_it_is_back(cue_library, monkeypatch):
    fixture = cue_library
    untagged = _image_with_sheet(fixture, "Untagged Rip", album="")
    plain = fixture.entry("Owner/Plain Album/01.flac", album="Plain Album")
    _publish_scan(fixture, [untagged, plain], monkeypatch)
    [item] = _cue_items(fixture)
    sheet = Path(untagged["path"]).with_name("image.cue")
    text = sheet.read_text(encoding="utf-8")

    # The watcher meets the deleted sheet.
    sheet.unlink()
    fixture.adapter.reconcile_cue_sources(root_id=fixture.roots[0]["id"], candidates=(),
                                          changed_paths=(str(sheet),))
    assert _cue_items(fixture) == []

    # It is put back: the scan stores the same revision again, online.
    sheet.write_text(text, encoding="utf-8")
    _publish_scan(fixture, [untagged, plain], monkeypatch)
    assert _cue_items(fixture) == [item]


def test_live_a_new_valid_revision_beside_the_stored_problem_clears_the_entry(cue_library, monkeypatch):
    fixture = cue_library
    untagged = _image_with_sheet(fixture, "Untagged Rip", album="")
    plain = fixture.entry("Owner/Plain Album/01.flac", album="Plain Album")
    _publish_scan(fixture, [untagged, plain], monkeypatch)
    assert len(_cue_items(fixture)) == 1

    # The sheet is edited and its image tagged: a new revision is stored valid and active; the old problem
    # revision stays as it was.
    sheet = Path(untagged["path"]).with_name("image.cue")
    sheet.write_text(sheet.read_text(encoding="utf-8").replace('TITLE "Second"', 'TITLE "Second Take"'),
                     encoding="utf-8")
    untagged["album"] = "Untagged Rip"
    _publish_scan(fixture, [untagged, plain], monkeypatch)

    assert _rows(fixture, "select count(*) as n from library.cue_programs where problems ? %s", (PROBLEM,))[0]["n"] == 1
    assert _cue_items(fixture) == []


def test_live_the_backfill_lists_every_stored_sheet_and_readiness_counts_waiting_ones(cue_library, monkeypatch):
    from music_app.services import problematic_index

    fixture = cue_library
    untagged = _image_with_sheet(fixture, "Untagged Rip", album="")
    _publish_scan(fixture, [untagged], monkeypatch)
    assert problematic_index.serving_readiness(fixture.repository)["changed_cue_sheets_waiting"] == 1
    [item] = _cue_items(fixture)
    assert problematic_index.serving_readiness(fixture.repository)["changed_cue_sheets_waiting"] == 0

    # A sheet stored before 0376 has no mark and no item, under an index of builder version 9: the migration
    # inserts nothing, and the version-10 backfill (with its progress) lists it from the stored programs alone.
    _rows(fixture, "delete from library.problematic_dirty_cue_sources")
    _rows(fixture, "delete from library.problematic_index_items where starts_with(item_key, 'cue-sheet::')")
    _rows(fixture, "update library.problematic_index_state set builder_version = '9'")
    problematic_index.prepare_for_serving(fixture.repository)
    assert _cue_items(fixture) == [item]
    assert _marked_sources(fixture) == set()


def test_live_a_sources_evaluation_reads_its_programs_by_key(cue_library):
    """One marked sheet costs one lookup of its own revisions through 0181's revision index, whatever the
    library holds."""
    import json

    from music_app.services import problematic_index
    from music_app.services.library_inventory_postgres import read_without_sequential_scans

    fixture = cue_library
    with isolatedPostgres._connect(fixture.setup_url) as connection, connection.transaction():
        plan = read_without_sequential_scans(connection, lambda: connection.execute(
            "explain (format json) " + problematic_index._LISTED_CUE_SOURCES_SQL,
            {"library_id": 1, "problem": PROBLEM, "keys": ["cue-sheet::x"], "roots": [1], "kinds": ["external"],
             "identities": ["Owner/Untagged Rip/image.cue"]},
        ).fetchone())
    plan = plan[0] if isinstance(plan, (list, tuple)) else next(iter(plan.values()))
    text = json.dumps(plan)
    assert "cue_programs_revision_idx" in text and "Seq Scan" not in text, text


def test_the_journal_trigger_names_the_problem_the_scan_stores():
    """0376's trigger matches the stored problem by its text; the scan's text is the one it names, and the
    migration only creates the journal (the builder-version backfill lists the sheets stored before it)."""
    from music_app.services.scan_cache_persistence import CUE_AUDIO_WITHOUT_ALBUM

    sql = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0376_list_cue_sheets_without_album_in_problematic_files.sql").read_text(encoding="utf-8")
    assert PROBLEM == CUE_AUDIO_WITHOUT_ALBUM
    assert f"problem constant text := '{CUE_AUDIO_WITHOUT_ALBUM}';" in sql
    # Its one insert is the mark function's body: the migration itself seeds no marks.
    assert sql.count("insert into") == 1
    assert "insert into" in sql.split("function library.mark_problematic_cue_source(", 1)[1].split("$$;", 1)[0]
