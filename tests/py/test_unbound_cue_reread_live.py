"""The one-time re-read of image albums whose CUE sheet never bound (scripts/reread_unbound_cue_images.py), on real
PostgreSQL.

A CUE sheet always wins: an image shows the sheet's tracks, never the image and never both. Listed: a sheet stored
before it bound to its folder's one renamed image, and a WavPack image (a stream inside a disc image) stored
without a duration beside the sheet naming it, which could not be stored. Each re-read goes through the watcher's
targeted reconciliation and stores the sheet's tracks. A sheet beside two images is never listed: which one it
plays is unknown. An image both its folder's sheet and the cuesheet in its own tags played (two track sets) is
listed; its re-read leaves the folder's sheet's set only.
"""
from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_cue_scan_publication_live import _cue_state, _publish_walked_scan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

SHEET = """PERFORMER "Owner"
TITLE "{album}"
FILE "{file}" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 01 00:10:00
"""


def _image(fixture, folder, name, suffix=".flac", duration=20):
    entry = fixture.entry(f"Owner/{folder}/{name}{suffix}", album=folder)
    entry.update(album_artist="Owner", duration_seconds=duration, embedded_cue=None)
    return entry


def test_live_an_unbound_sheet_beside_one_image_is_reread_into_its_tracks_and_never_beside_two(
        watcher_repair_inventory, monkeypatch, capsys):
    from music_app.services import library_indexing, unbound_cue_reread

    fixture = watcher_repair_inventory
    root = Path(fixture.roots[0]["path"])
    fixture.config["SUPPORTED_EXTENSIONS"] = {".flac", ".wv"}
    images = [_image(fixture, "Concert", "Concert"), _image(fixture, "Pair", "Pair"), _image(fixture, "Pair", "Encore"),
              _image(fixture, "Untimed", "Untimed.iso", ".wv", None)]
    for folder in ("Concert", "Pair"):
        (root / "Owner" / folder / f"{folder}.cue").write_text(
            SHEET.format(album=folder, file=f"{folder}.by.uploader.flac"), encoding="utf-8")
    (root / "Owner" / "Untimed" / "Untimed.cue").write_text(
        SHEET.format(album="Untimed", file="Untimed.iso.wv"), encoding="utf-8")
    fixture.seed(*images)

    # Stored as before the fix: neither sheet plays a file.
    with monkeypatch.context() as before:
        before.setattr(library_indexing, "sheet_image", lambda *_args: None)
        stored = library_indexing.discover_cue_sources(
            root, [root / "Owner" / folder / f"{folder}.cue" for folder in ("Concert", "Pair", "Untimed")],
            metadata_by_path={entry["path"]: entry for entry in images}, supported_extensions={".flac", ".wv"},
            root_id=fixture.roots[0]["id"])
        _publish_walked_scan(fixture, {entry["path"]: entry for entry in images}, stored, monkeypatch)
    programs, tracks, _albums = _cue_state(fixture)
    assert [programs[f"Owner/{folder}/{folder}.cue"]["is_active"] for folder in ("Concert", "Pair")] == [False, False]
    assert "Owner/Untimed/Untimed.cue" not in programs, "a sheet whose image has no duration is never stored"
    assert tracks == []

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = unbound_cue_reread.candidates(connection)
        albums = {row["title"]: row["id"] for row in connection.execute(
            "select id, title from library.local_albums").fetchall()}
    assert [(row["album_id"], Path(row["image_path"]).name) for row in found] == sorted(
        [(albums["Concert"], "Concert.flac"), (albums["Untimed"], "Untimed.iso.wv")])

    script = _script()
    assert script.main([], config=fixture.config, connect=lambda: isolatedPostgres._connect(fixture.runtime_url)) == 0
    assert ("never bound to the image, bound twice or keeps a short hidden track, or whose lone WavPack image has no"
            " length: 2\n") in capsys.readouterr().out

    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    def reader(path):
        entry = {**_image(fixture, path.parent.name, path.stem, path.suffix)}
        entry["mtime"], entry["size"] = path.stat().st_mtime, path.stat().st_size
        return entry

    reconciler = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots, metadata_reader=reader)
    totals = unbound_cue_reread.reread(
        found, reconcile=lambda request: reconciler.reconcile(request, require_stable_writes=False),
        connect=lambda: isolatedPostgres._connect(fixture.runtime_url), report=print)

    assert totals == {"split": 2, "timed": 0, "missing": 0, "not_split": 0, "not_timed": 0}
    programs, tracks, _albums = _cue_state(fixture)
    for folder in ("Concert", "Untimed"):
        sheet = f"Owner/{folder}/{folder}.cue"
        assert (programs[sheet]["is_valid"], programs[sheet]["is_active"], programs[sheet]["problems"]) == (
            True, True, [])
    assert tracks == [(f"Owner/{folder}/{folder}.cue", title, folder)
                      for folder in ("Concert", "Untimed") for title in ("First", "Second")]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        # Never both: each image is its active sheet's media, which the album's track list shows in its place
        # (library_browse_postgres' eligible album tracks).
        media = [connection.execute(unbound_cue_reread._OUTCOME_SQL, {"path": row["image_path"], "folded": 750}).fetchone()
                 for row in found]
        assert unbound_cue_reread.candidates(connection) == []
    assert [row["cue_tracks"] for row in media] == [2, 2]


EMBEDDED = """TITLE "Tagged Album"
FILE "Symphony.iso.wv" WAVE
  TRACK 01 AUDIO
    TITLE "Tagged First"
    INDEX 01 00:01:00
  TRACK 02 AUDIO
    TITLE "Tagged Second"
    INDEX 01 00:10:00
"""


def test_live_an_image_its_folders_sheet_and_its_tagged_sheet_both_played_keeps_the_folders_set(
        watcher_repair_inventory, monkeypatch):
    # An ".iso.wv" image carries a cuesheet in its own tags besides its folder's sheet. Once its stream was read,
    # both programs were active: the album listed two track sets. The folder's sheet wins.
    from music_app.services import library_indexing, unbound_cue_reread

    fixture = watcher_repair_inventory
    root = Path(fixture.roots[0]["path"])
    fixture.config["SUPPORTED_EXTENSIONS"] = {".flac", ".wv"}
    image = _image(fixture, "Symphony", "Symphony.iso", ".wv")
    image["embedded_cue"] = EMBEDDED
    sheet = root / "Owner" / "Symphony" / "Symphony.cue"
    sheet.write_text(SHEET.format(album="Symphony", file="Symphony.iso.wv"), encoding="utf-8")
    fixture.seed(image)
    files = {image["path"]: image}

    def discover(paths):
        return library_indexing.discover_cue_sources(root, paths, metadata_by_path=files,
                                                     supported_extensions={".flac", ".wv"},
                                                     root_id=fixture.roots[0]["id"])

    # The state the fix met: each sheet stored as before it, both active.
    _publish_walked_scan(fixture, files, discover([sheet]), monkeypatch)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""create table public.kept_external_segments as select segment.*
            from library.cue_track_segments segment
            join library.cue_programs program on program.id = segment.program_id and program.source_kind = 'external'""")
        # Publishing the tagged sheet retires the folder sheet's tracks, which then name nothing: keep them too.
        connection.execute("""create table public.kept_external_tracks as select track.*
            from library.local_tracks track where track.id in (select track_id from public.kept_external_segments)""")
        connection.commit()
    with monkeypatch.context() as before:
        before.setattr(library_indexing, "external_sheet_playing", lambda _path: None)
        _publish_walked_scan(fixture, files, discover([Path(image["path"])]), monkeypatch)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.cue_programs set is_active = true where source_kind = 'external'")
        stored = ", ".join(row["column_name"] for row in connection.execute(
            """select column_name from information_schema.columns
               where table_schema = 'library' and table_name = 'local_tracks' and is_generated = 'NEVER'
               order by ordinal_position""").fetchall())
        connection.execute(f"""insert into library.local_tracks ({stored}) overriding system value
            select {stored} from public.kept_external_tracks kept
            where not exists (select 1 from library.local_tracks track where track.id = kept.id)""")
        connection.execute("insert into library.cue_track_segments select * from public.kept_external_segments")
        connection.execute("drop table public.kept_external_segments, public.kept_external_tracks")
        connection.commit()
    _programs, tracks, _albums = _cue_state(fixture)
    assert [title for _sheet, title, _album in tracks] == [
        "First", "Second", "Tagged First", "Tagged Second"]

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = unbound_cue_reread.candidates(connection)
    assert [(Path(row["sheet_path"]).name, Path(row["image_path"]).name) for row in found] == [
        ("Symphony.cue", "Symphony.iso.wv")]

    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    reconciler = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {**image, "mtime": path.stat().st_mtime, "size": path.stat().st_size})
    totals = unbound_cue_reread.reread(
        found, reconcile=lambda request: reconciler.reconcile(request, require_stable_writes=False),
        connect=lambda: isolatedPostgres._connect(fixture.runtime_url), report=print)

    assert totals == {"split": 1, "timed": 0, "missing": 0, "not_split": 0, "not_timed": 0}
    programs, tracks, _albums = _cue_state(fixture)
    assert (programs["Owner/Symphony/Symphony.cue"]["is_active"],
            programs["Owner/Symphony/Symphony.iso.wv#embedded-cue"]["is_active"]) == (True, False)
    assert tracks == [("Owner/Symphony/Symphony.cue", "First", "Symphony"),
                      ("Owner/Symphony/Symphony.cue", "Second", "Symphony")]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        outcome = connection.execute(unbound_cue_reread._OUTCOME_SQL, {"path": found[0]["image_path"],
                                                                     "folded": 750}).fetchone()
        assert unbound_cue_reread.candidates(connection) == []
    assert (outcome["cue_tracks"], outcome["programs"]) == (2, 1)


def test_live_a_short_pregap_stored_as_hidden_track_zero_is_reread_into_track_one_with_every_track_kept(
        watcher_repair_inventory, monkeypatch):
    # A pregap under ten seconds was stored as its own "Hidden Track One Audio" track. The re-read plays it as the
    # start of track 1: no track 0, the same boundaries, and tracks 1 and up keep their rows.
    from music_app.services import cue_program, library_indexing, unbound_cue_reread

    fixture = watcher_repair_inventory
    root = Path(fixture.roots[0]["path"])
    image = _image(fixture, "Overture", "Overture")
    sheet = root / "Owner" / "Overture" / "Overture.cue"
    sheet.write_text(SHEET.replace("INDEX 01 00:00:00", "INDEX 01 00:02:00").format(
        album="Overture", file="Overture.flac"), encoding="utf-8")
    fixture.seed(image)
    files = {image["path"]: image}
    with monkeypatch.context() as before:
        before.setattr(cue_program, "HIDDEN_TRACK_MINIMUM_FRAMES", 0)
        _publish_walked_scan(fixture, files, library_indexing.discover_cue_sources(
            root, [sheet], metadata_by_path=files, supported_extensions={".flac"}, root_id=fixture.roots[0]["id"]),
            monkeypatch)

    def segments():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return [tuple(row.values()) for row in connection.execute("""
                select track.id, track.track_number, segment.start_frame, segment.end_frame
                from library.cue_track_segments segment
                join library.cue_programs program on program.id = segment.program_id and program.is_active
                join library.local_tracks track on track.id = segment.track_id
                order by segment.program_ordinal""").fetchall()]

    stored = segments()
    assert [row[1:] for row in stored] == [(0, 0, 150), (1, 150, 750), (2, 750, 1_500)]
    _hidden, (first, *_), (second, *_) = stored
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        found = unbound_cue_reread.candidates(connection)
    assert [(Path(row["sheet_path"]).name, Path(row["image_path"]).name) for row in found] == [
        ("Overture.cue", "Overture.flac")]

    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    reconciler = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {**image, "mtime": path.stat().st_mtime, "size": path.stat().st_size})
    totals = unbound_cue_reread.reread(
        found, reconcile=lambda request: reconciler.reconcile(request, require_stable_writes=False),
        connect=lambda: isolatedPostgres._connect(fixture.runtime_url), report=print)

    assert totals == {"split": 1, "timed": 0, "missing": 0, "not_split": 0, "not_timed": 0}
    assert segments() == [(first, 1, 0, 750), (second, 2, 750, 1_500)], (
        "track 1 starts at frame 0 and ends where it did; tracks 1 and up keep their rows")
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert unbound_cue_reread.candidates(connection) == []


def _script():
    import importlib.util

    path = Path(__file__).parents[2] / "scripts" / "reread_unbound_cue_images.py"
    spec = importlib.util.spec_from_file_location("reread_unbound_cue_images", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
