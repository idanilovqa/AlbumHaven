"""A CUE edit saved while a scan runs stays (real Postgres).

A scan reads every CUE sheet at the end of its walk, publishes the library, and only then stores the sheets it
read. An edit saved in between was undone in the app: the scan stored the older sheet over it. The file kept the
edit, so a second edit of that sheet was refused as changed until the next scan.
"""

from __future__ import annotations

import logging
from pathlib import Path
from threading import Lock, Thread
import time
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_SHEET = """PERFORMER "Performer One"
TITLE "Two Tones"
FILE "image.flac" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 01 00:10:00
"""
_FRAMES = 75


@pytest.fixture(autouse=True)
def _no_background_gallery_refresh(monkeypatch):
    """A full scan's end queues a refresh off this thread, which would outlive the test's database."""
    from music_app.services import gallery_projection_postgres

    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh",
                        lambda *_arguments, **_options: None)


def _discover(fixture, image):
    from music_app.services.library_indexing import discover_cue_sources

    return discover_cue_sources(
        Path(fixture.roots[0]["path"]), [Path(image["path"]).with_name("image.cue")],
        metadata_by_path={image["path"]: image}, supported_extensions={".flac"}, root_id=fixture.roots[0]["id"],
    )


def _library_with_a_sheet(fixture, *, image_length_stored=True):
    image = fixture.entry("Rips/Two Tones/image.flac", album="Two Tones")
    image["duration_seconds"] = 20
    Path(image["path"]).with_name("image.cue").write_text(_SHEET, encoding="utf-8")
    fixture.seed(image)
    fixture.adapter.reconcile_cue_sources(root_id=fixture.roots[0]["id"], candidates=_discover(fixture, image))
    if image_length_stored:
        # What the scan's end does to an edit is under test here, not how the edit learns the image's length
        # (test_live_a_cue_edit_is_written_into_its_sheet).
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("update library.cue_media_sources set decoded_duration_frames = %s", (20 * _FRAMES,))
    return image


def _tracks(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute("""
            select track.id, track.track_key, track.title, segment.start_frame, program.revision_sha256
            from library.cue_track_segments segment
            join library.cue_programs program on program.id = segment.program_id and program.is_active
            join library.local_tracks track on track.id = segment.track_id
            order by segment.program_ordinal
        """).fetchall()


def _shown(fixture):
    return [(row["title"], row["start_frame"]) for row in _tracks(fixture)]


def _edit(fixture, ordinal, **edit):
    """One Apply of the CUE editor in a library that writes its files."""
    from music_app.services.cue_corrections import CueCorrectionService
    from music_app.services.cue_external_writer import CueExternalWriteService

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute("""
            select owner.account_id, lib.id as library_id
            from app.bootstrap_owners owner
            join library.libraries lib on lib.owner_account_id = owner.account_id and lib.name = 'Local Library'
            where owner.owner_key = 'local-bootstrap-owner'
        """).fetchone()
    track = _tracks(fixture)[ordinal]
    result = CueCorrectionService(
        fixture.config, connect=isolatedPostgres._connect, write_enabled=lambda _library_id: True,
        external_writer=CueExternalWriteService(fixture.config, connect=isolatedPostgres._connect),
    ).apply(
        actor=SimpleNamespace(
            account_id=owner["account_id"], current_library_id=owner["library_id"],
            library_relationships=(SimpleNamespace(library_id=owner["library_id"], is_primary_owner=True),),
        ),
        payload={"cue_segment_ref": track["track_key"], "base_revision_sha256": track["revision_sha256"], **edit},
    )
    assert result.get("written_to_tags", False) is edit.get("write_source", True)


def _title_and_start_edited(fixture):
    _edit(fixture, 0, kind="metadata", fields={"title": "First, corrected"})
    _edit(fixture, 1, kind="boundary", start_frame=12 * _FRAMES)


_EDITED = [("First, corrected", 0), ("Second", 12 * _FRAMES)]


def _scan(fixture, image, *, full, before_its_sheets=lambda: None, after_its_walk=lambda: None):
    """A scan through the real scan state machine and its real end. ``before_its_sheets`` runs in the walk before
    it reads the CUE sheets, ``after_its_walk`` once it has read them."""
    from music_app.services import library_indexing, scan_state, state as state_service

    config = {**fixture.config, "CACHE_MAX_AGE_SECONDS": 0}
    library_state = {
        "file_cache": {image["path"]: image}, "albums": [], "last_scan": 2.0, "scan_in_progress": True,
        "scan_mode": "manual_full_rescan" if full else "background", "rescan_ignore_existing_cache": full,
        "relation_views": fixture.adapter.load_snapshot_strict("watcher-repair")[2],
    }
    ends = []

    def walk(*, publication_state, on_entries_ready, **_options):
        publication_state["observed_library_root_ids"] = {root["id"] for root in fixture.roots}
        before_its_sheets()
        library_indexing.note_known_cue_sheets(publication_state)
        on_entries_ready(image["library_root_id"], {str(Path(image["path"]).parent): {image["path"]: image}},
                         False, frozenset())
        publication_state["_cue_source_candidates"] = _discover(fixture, image)
        after_its_walk()
        return {image["path"]: image}, 3.0

    def full_end(**options):
        ends.append("full")
        state_service.refresh_relation_views_for_state(library_state, config, **options)

    def quick_end(**options):
        ends.append("quick")
        state_service.finish_quick_scan_for_state(library_state, config, **options)

    scan_state.refresh_library_state(
        library_state, config=config, logger=logging.getLogger("cue-scan"), force=True, cache_lock=Lock(),
        scan_music_incremental=walk, refresh_relation_views=full_end, finish_quick_scan=quick_end,
        start_manual_cover_refresh=lambda **_options: {}, start_background_cover_refresh=lambda **_options: None,
    )
    assert library_state["scan_outcome"] == "completed", library_state.get("last_error")
    assert ends == ["full" if full else "quick"]


def test_live_a_cue_edit_is_written_into_its_sheet(watcher_repair_inventory):
    """No scan runs. The image's length is the one its scan stored, as in every library."""
    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture, image_length_stored=False)

    _title_and_start_edited(fixture)

    sheet = Path(image["path"]).with_name("image.cue").read_text(encoding="utf-8")
    assert 'TITLE "First, corrected"' in sheet and "INDEX 01 00:12:00" in sheet
    assert _shown(fixture) == _EDITED


def test_live_an_edited_cue_track_keeps_its_record(watcher_repair_inventory):
    """Loves, plays and saved loops belong to the track's record, and a title or a start changes its key."""
    fixture = watcher_repair_inventory
    _library_with_a_sheet(fixture)
    before = [row["id"] for row in _tracks(fixture)]

    _title_and_start_edited(fixture)

    assert _shown(fixture) == _EDITED
    assert [row["id"] for row in _tracks(fixture)] == before


def test_live_an_edit_writes_no_other_tracks_kept_correction(watcher_repair_inventory):
    """A correction an earlier refused edit left in the database waits there: another track's edit does not write
    it into the file, and it is not lost either."""
    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)
    _edit(fixture, 1, write_source=False, kind="metadata", fields={"title": "Second, kept"})

    _edit(fixture, 0, kind="metadata", fields={"title": "First, corrected"})

    sheet = Path(image["path"]).with_name("image.cue").read_text(encoding="utf-8")
    assert 'TITLE "First, corrected"' in sheet and "Second, kept" not in sheet
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        kept = connection.execute("""
            select correction.payload #>> '{fields,title}' as title
            from library.cue_corrections correction
            join library.cue_programs program on program.id = correction.base_program_id and program.is_active
            join library.cue_track_segments segment
              on segment.program_id = program.id and segment.track_id = correction.track_id
            where correction.status = 'active'""").fetchall()
    assert [row["title"] for row in kept] == ["Second, kept"]


@pytest.mark.parametrize("full", [True, False], ids=["full rescan", "ordinary scan"])
def test_live_a_cue_edit_saved_after_the_walk_stays(watcher_repair_inventory, full):
    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)

    _scan(fixture, image, full=full, after_its_walk=lambda: _title_and_start_edited(fixture))

    assert _shown(fixture) == _EDITED


def test_live_a_title_changed_and_changed_back_during_a_scan_stays(watcher_repair_inventory):
    """The scan reads the sheet between the two edits."""
    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)

    _scan(
        fixture, image, full=False,
        before_its_sheets=lambda: _edit(fixture, 0, kind="metadata", fields={"title": "First, corrected"}),
        after_its_walk=lambda: _edit(fixture, 0, kind="metadata", fields={"title": "First"}),
    )

    assert _shown(fixture) == [("First", 0), ("Second", 10 * _FRAMES)]


def test_live_a_sheet_edited_again_while_the_scan_reads_it_again_stays(watcher_repair_inventory, monkeypatch):
    """The scan gives way after its second look and says so without naming the sheet."""
    from music_app.services import library_indexing, scan_cache_persistence

    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)
    read_again = library_indexing.read_cue_source_again
    looks, lines = [], []

    def edited_after_the_second_look(*arguments, **options):
        looks.append(1)
        current = read_again(*arguments, **options)
        _edit(fixture, 1, kind="metadata", fields={"title": "Second, corrected"})
        return current

    monkeypatch.setattr(library_indexing, "read_cue_source_again", edited_after_the_second_look)
    monkeypatch.setattr(scan_cache_persistence._LOGGER, "info",
                        lambda text, *values, **_options: lines.append(text % values))
    _scan(fixture, image, full=False, after_its_walk=lambda: _title_and_start_edited(fixture))

    assert _shown(fixture) == [_EDITED[0], ("Second, corrected", 12 * _FRAMES)]
    assert looks == [1]
    assert [line for line in lines if "CUE" in line] == [
        "CUE sheets changed again while the scan stored them; left for the next scan: 1"]


def test_live_a_new_sheet_stored_during_a_scan_stays_when_it_is_the_newer_one(watcher_repair_inventory):
    """The scan reads a sheet's first version, and the watcher stores the next one before the scan's end."""
    fixture = watcher_repair_inventory
    image = fixture.entry("Rips/Two Tones/image.flac", album="Two Tones")
    image["duration_seconds"] = 20
    fixture.seed(image)
    sheet = Path(image["path"]).with_name("image.cue")
    sheet.write_text(_SHEET, encoding="utf-8")

    def stored_by_the_watcher():
        sheet.write_text(_SHEET.replace('"Second"', '"Second, finished"'), encoding="utf-8")
        fixture.adapter.reconcile_cue_sources(root_id=fixture.roots[0]["id"], candidates=_discover(fixture, image))

    _scan(fixture, image, full=False, after_its_walk=stored_by_the_watcher)

    assert _shown(fixture) == [("First", 0), ("Second, finished", 10 * _FRAMES)]


def test_live_two_copies_of_one_sheet_do_not_count_as_edited_during_a_scan(watcher_repair_inventory):
    """Storing one copy switches the other off. That one is read once more and stored as before."""
    fixture = watcher_repair_inventory
    images = [fixture.entry(f"Rips/{folder}/image.flac", album="Two Tones") for folder in ("Copy One", "Copy Two")]
    for image in images:
        image["duration_seconds"] = 20
        Path(image["path"]).with_name("image.cue").write_text(_SHEET, encoding="utf-8")
    fixture.seed(*images)
    candidates = tuple(found for image in images for found in _discover(fixture, image))
    assert len(candidates) == 2
    root_id = fixture.roots[0]["id"]
    fixture.adapter.reconcile_cue_sources(root_id=root_id, candidates=candidates)
    read_again = []

    results = fixture.adapter.reconcile_cue_sources(
        root_id=root_id, candidates=candidates, known_sheets=fixture.adapter.load_active_cue_sheets(),
        read_again=lambda candidate: read_again.append(candidate) or (candidate,),
    )

    assert len(results) == 2 and len(read_again) == 1
    assert _shown(fixture) == [("First", 0), ("Second", 10 * _FRAMES)]


def _file_missing(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [row["source_status"] == "offline" for row in connection.execute(
            "select source_status from library.cue_programs where is_active").fetchall()]


def test_live_a_sheet_removed_during_a_scan_stays_removed(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)
    sheet = Path(image["path"]).with_name("image.cue")

    def removed_and_told_by_the_watcher():
        sheet.unlink()
        fixture.adapter.reconcile_cue_sources(
            root_id=fixture.roots[0]["id"], candidates=(), changed_paths=(str(sheet),))

    _scan(fixture, image, full=False, after_its_walk=removed_and_told_by_the_watcher)
    assert _file_missing(fixture) == [True]

    _scan(fixture, image, full=False)
    assert _file_missing(fixture) == [True]


def test_live_a_scan_takes_in_a_removed_sheet_that_came_back(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)
    sheet = Path(image["path"]).with_name("image.cue")
    sheet.unlink()
    fixture.adapter.reconcile_cue_sources(root_id=fixture.roots[0]["id"], candidates=(), changed_paths=(str(sheet),))
    assert _file_missing(fixture) == [True]
    sheet.write_text(_SHEET, encoding="utf-8")

    _scan(fixture, image, full=False)

    assert _file_missing(fixture) == [False]


def test_live_a_sheet_edited_during_a_scan_can_be_edited_again(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)
    _scan(fixture, image, full=False, after_its_walk=lambda: _title_and_start_edited(fixture))

    _edit(fixture, 1, kind="metadata", fields={"title": "Second, corrected"})

    assert _shown(fixture) == [_EDITED[0], ("Second, corrected", 12 * _FRAMES)]


def test_live_a_cue_edit_that_commits_while_the_scans_end_waits_stays(watcher_repair_inventory, monkeypatch):
    """The edit is ahead of the scan's sheets in the queue for the publication lock."""
    from music_app.services import state as state_service
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)
    store_sheets = state_service.reconcile_scan_cue_candidates
    failed = []

    def waiting():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return connection.execute(
                "select count(*) as n from pg_locks where locktype = 'advisory' and not granted").fetchone()["n"]

    def until_waiting(count):
        deadline = time.monotonic() + 30
        while waiting() < count:
            assert time.monotonic() < deadline, "nobody waits for the publication lock"
            time.sleep(0.02)

    def store_behind_an_edit(*arguments, **options):
        holder = isolatedPostgres._connect(fixture.setup_url)
        holder.execute(inventory_publication_advisory_lock_sql())

        def run(action):
            try:
                action()
            except BaseException as error:  # a thread's own error would only be a warning
                failed.append(error)

        def let_both_pass():
            try:
                until_waiting(2)
            finally:
                holder.rollback()
                holder.close()

        edit = Thread(target=run, args=(
            lambda: _edit(fixture, 0, kind="metadata", fields={"title": "First, corrected"}),))
        release = Thread(target=run, args=(let_both_pass,))
        edit.start()
        try:
            until_waiting(1)
        finally:
            release.start()
        store_sheets(*arguments, **options)
        edit.join(timeout=60)
        release.join(timeout=60)

    monkeypatch.setattr(state_service, "reconcile_scan_cue_candidates", store_behind_an_edit)
    _scan(fixture, image, full=False)

    assert failed == []
    assert _shown(fixture) == [("First, corrected", 0), ("Second", 10 * _FRAMES)]


@pytest.mark.parametrize("full", [True, False], ids=["full rescan", "ordinary scan"])
def test_live_a_scan_still_takes_in_a_sheet_that_is_newer_on_disk(watcher_repair_inventory, full):
    fixture = watcher_repair_inventory
    image = _library_with_a_sheet(fixture)
    sheet = Path(image["path"]).with_name("image.cue")

    _scan(fixture, image, full=full, before_its_sheets=lambda: sheet.write_text(
        _SHEET.replace('"Second"', '"Second, by another program"'), encoding="utf-8"))

    assert _shown(fixture) == [("First", 0), ("Second, by another program", 10 * _FRAMES)]


def test_live_a_scan_still_takes_in_a_sheet_it_never_saw(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    image = fixture.entry("Rips/Two Tones/image.flac", album="Two Tones")
    image["duration_seconds"] = 20
    fixture.seed(image)
    Path(image["path"]).with_name("image.cue").write_text(_SHEET, encoding="utf-8")

    _scan(fixture, image, full=False)

    assert _shown(fixture) == [("First", 0), ("Second", 10 * _FRAMES)]
