from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.services import cue_corrections
from music_app.services.cue_corrections import CueCorrectionError, CueCorrectionService


REVISION = "a" * 64


class Cursor:
    def __init__(self, *, row=None, rows=()):
        self._row = row
        self._rows = list(rows)

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class Connection:
    def __init__(self):
        self.writes = []
        self.order = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, sql, params=()):
        if "cue_correction_target" in sql:
            return Cursor(row={
                "track_id": 42,
                "program_id": 7,
                "source_kind": "external",
                "revision_sha256": REVISION,
                "program_ordinal": 1,
                "start_frame": 900,
                "end_frame": 1800,
            })
        if "cue_lock_program" in sql:
            return Cursor()
        if "cue_boundary_neighbours" in sql:
            return Cursor(rows=[
                {"program_ordinal": 0, "start_frame": 0, "end_frame": 900, "corrected_start": None},
                {"program_ordinal": 2, "start_frame": 1800, "end_frame": 2700, "corrected_start": None},
            ])
        if "cue_program_boundaries" in sql:
            return Cursor(rows=[
                {"track_id": 41, "program_ordinal": 0, "media_source_id": 1, "start_frame": 0, "end_frame": 900,
                 "corrected_start": None},
                {"track_id": 42, "program_ordinal": 1, "media_source_id": 1, "start_frame": 900, "end_frame": 1800,
                 "corrected_start": None},
                {"track_id": 43, "program_ordinal": 2, "media_source_id": 1, "start_frame": 1800, "end_frame": 2700,
                 "corrected_start": None},
            ])
        if "cue_editor_tracks" in sql:
            return Cursor(rows=[{
                "cue_segment_ref": "cue:track-2",
                "title": "Track Two",
                "program_id": 7,
                "source_kind": "external",
                "revision_sha256": REVISION,
                "start_frame": 1050,
                "end_frame": 1800,
                "internal_indexes": [],
                "media_path": "/music/Album/image.flac",
                "metadata_correction": {"title": "Corrected title"},
            }])
        if "cue_program_metadata" in sql:
            # Track 42 (the edited one) already holds a title correction; its program has tracks 41 to 43.
            _library_id, _program_id, whole_sheet, track_ids = params
            held = {41: None, 42: {"title": "Corrected title"}, 43: None}
            return Cursor(rows=[{"track_id": track, "fields": fields} for track, fields in held.items()
                                if whole_sheet or track in track_ids])
        if "cue_programs_of_tracks" in sql:
            _library_id, track_ids = params
            return Cursor(rows=[{"track_id": track, "program_id": 7} for track in track_ids if track in (41, 42, 43)])
        if "cue_record_sheet_write" in sql:
            self.writes.append((sql, params))
            return Cursor(row={"id": 31})
        if "cue_retire_correction" in sql:
            self.order.append("retire")
            return Cursor()
        if "cue_restore_correction" in sql or "cue_store_correction" in sql:
            self.order.append("store" if "cue_store_correction" in sql else "restore")
            self.writes.append((sql, params))
            return Cursor(row={"id": 9})
        raise AssertionError(sql)


def actor(*, owner=True):
    return SimpleNamespace(
        account_id=3,
        current_library_id=5,
        library_relationships=(
            SimpleNamespace(library_id=5, is_primary_owner=owner),
        ),
    )


def test_owner_cue_editor_state_names_only_the_image_and_includes_active_overlays():
    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: Connection(),
        write_enabled=lambda _library_id: False,
    )

    state = service.load_editor(actor=actor(), cue_segment_ref="cue:track-2")

    assert state == {
        "base_revision_sha256": REVISION,
        "can_edit_structure": True,
        "can_restore_source": False,
        "writes_source": False,
        "tracks": [{
            "cue_segment_ref": "cue:track-2",
            "title": "Corrected title",
            "cue_boundary_corrected": False,
            "cue_metadata_corrected": False,
            "cue_structure": {
                "base_revision_sha256": REVISION,
                "start_frame": 1050,
                "end_frame": 1800,
                "internal_indexes": [],
                # Owner 2026-12-05: Edit Tags names the image beside the artbox. A raw track path would leave as an
                # opaque track reference (the response boundary), so only its file name is sent.
                "media_file_name": "image.flac",
            },
        }],
    }


def test_non_owner_cue_editor_gets_metadata_without_structural_controls():
    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: Connection(),
        write_enabled=lambda _library_id: False,
    )

    state = service.load_editor(actor=actor(owner=False), cue_segment_ref="cue:track-2")

    assert state["can_edit_structure"] is False
    assert state["tracks"][0]["title"] == "Corrected title"
    assert "cue_structure" not in state["tracks"][0]
    assert "path" not in repr(state).lower()


def test_cue_editor_reports_retained_source_restore_without_exposing_a_path():
    calls = []

    class Writer:
        def has_retained_revision(self, *, library_id, program_id):
            calls.append((library_id, program_id))
            return True

    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: Connection(),
        external_writer=Writer(),
        write_enabled=lambda _library_id: True,
    )

    state = service.load_editor(actor=actor(owner=False), cue_segment_ref="cue:track-2")

    assert state["can_restore_source"] is True
    assert state["writes_source"] is True
    assert calls == [(5, 7)]
    assert "path" not in repr(state).lower()


def test_cue_editor_stays_available_when_retained_revision_check_is_stale():
    from music_app.services.cue_external_writer import CueExternalWriteConflict

    class Writer:
        def has_retained_revision(self, **_kwargs):
            raise CueExternalWriteConflict("The CUE program changed.")

    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: Connection(),
        external_writer=Writer(),
        write_enabled=lambda _library_id: True,
    )

    state = service.load_editor(actor=actor(owner=False), cue_segment_ref="cue:track-2")

    assert state["can_restore_source"] is False
    assert state["writes_source"] is True


def test_boundary_correction_requires_owner_and_current_revision():
    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: Connection(),
    )

    with pytest.raises(CueCorrectionError, match="owner"):
        service.apply(actor=actor(owner=False), payload={
            "cue_segment_ref": "cue:track-2",
            "base_revision_sha256": REVISION,
            "kind": "boundary",
            "start_frame": 1050,
        })
    with pytest.raises(CueCorrectionError, match="changed"):
        service.apply(actor=actor(), payload={
            "cue_segment_ref": "cue:track-2",
            "base_revision_sha256": "b" * 64,
            "kind": "boundary",
            "start_frame": 1050,
        })


def test_boundary_correction_and_restore_are_reversible_database_overlays():
    connection = Connection()
    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: connection,
        write_enabled=lambda _library_id: False,
    )

    applied = service.apply(actor=actor(), payload={
        "cue_segment_ref": "cue:track-2",
        "base_revision_sha256": REVISION,
        "kind": "boundary",
        "start_frame": 1050,
    })
    restored = service.restore(
        actor=actor(),
        cue_segment_ref="cue:track-2",
        kind="boundary",
    )

    assert applied == {"ok": True, "correction_id": 9}
    assert restored == {"ok": True, "restored": True}
    assert len(connection.writes) == 2


def test_metadata_correction_uses_the_shared_editable_fields_without_owner_only_structure():
    connection = Connection()
    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: connection,
        write_enabled=lambda _library_id: False,
    )

    result = service.apply(actor=actor(owner=False), payload={
        "cue_segment_ref": "cue:track-2",
        "base_revision_sha256": REVISION,
        "kind": "metadata",
        "fields": {"title": "Corrected title", "artist": "Corrected artist"},
    })

    assert result == {"ok": True, "correction_id": 9}
    assert len(connection.writes) == 1


def test_a_sheet_field_edited_on_one_track_applies_to_the_whole_sheet_and_is_saved_to_its_album(monkeypatch):
    # Owner, Sandbox1 2026-12-07: track 1 selected, Album Name changed, Apply; neither the card nor Album Details
    # changed. The album (CUE TITLE) is the sheet's: every track of the program takes it, each keeping its own
    # earlier corrections, and the image's album is saved as an Edit Tags save of the image would be.
    connection = Connection()
    published = []
    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: connection,
        write_enabled=lambda _library_id: False,
    )
    monkeypatch.setattr(cue_corrections, "_SHEET_FIELDS_EXECUTOR", SimpleNamespace(
        submit=lambda function, saver, **options: published.append((function, saver, options))))

    result = service.apply(actor=actor(owner=False), payload={
        "cue_segment_ref": "cue:track-2",
        "base_revision_sha256": REVISION,
        "kind": "metadata",
        "fields": {"album": "Four Tone2", "artist": "Track artist"},
    })

    assert result == {"ok": True, "correction_id": 9}
    stored = {params[1]: params[5].obj["fields"] for _sql, params in connection.writes}
    assert stored == {
        41: {"album": "Four Tone2"},
        42: {"title": "Corrected title", "album": "Four Tone2", "artist": "Track artist"},
        43: {"album": "Four Tone2"},
    }
    # Saved off the request, as an Edit Tags save's finalize is.
    assert published == [(cue_corrections.save_sheet_fields_in_background, service,
                          {"program_id": 7, "sheet_fields": {"album": "Four Tone2"}})]


def test_a_track_field_correction_keeps_the_tracks_earlier_corrections_and_saves_nothing_to_the_album(monkeypatch):
    connection = Connection()
    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: connection,
        write_enabled=lambda _library_id: False,
    )
    monkeypatch.setattr(cue_corrections, "_SHEET_FIELDS_EXECUTOR", SimpleNamespace(
        submit=lambda *_args, **_options: pytest.fail("saved a track field to the album")))

    service.apply(actor=actor(owner=False), payload={
        "cue_segment_ref": "cue:track-2",
        "base_revision_sha256": REVISION,
        "kind": "metadata",
        "fields": {"artist": "Track artist"},
    })

    assert [params[5].obj["fields"] for _sql, params in connection.writes] == [
        {"title": "Corrected title", "artist": "Track artist"},
    ]


def test_corrections_from_outside_the_editor_are_saved_as_the_editor_saves_them_and_the_sheet_written(monkeypatch):
    # MusicBrainz corrections on an album the app plays from its CUE sheet: each track's own fields, and an album
    # field (the sheet's) on every track of its program; then the sheet is written once (no backup file beside the
    # music: the sheet as it was kept beside it as its inactive copy, its old bytes in Postgres) and the album saved.
    connection = Connection()
    written, saved = [], []

    class Writer:
        def write_program(self, *, library_id, program_id, backup=True, written_by_app=None):
            written.append((library_id, program_id, backup, written_by_app("/music/Album/image.cue", b"old sheet")))
            return {"written_to_tags": True, "program_id": program_id, "path": "/music/Album/image.cue",
                    "previous": b"old sheet", "content": b"new sheet", "inactive": "/music/Album/image.cue.inactive"}

    service = CueCorrectionService({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
                                   connect=lambda _url: connection, external_writer=Writer(),
                                   write_enabled=lambda _library_id: True)
    def save(**options):
        saved.append(options)
        return {"images": ["/music/Album/image.flac"], "before": {"album": "Harbor Light"}}

    monkeypatch.setattr(service, "save_sheet_fields_to_image_album", save)
    # Whether the app wrote the sheet as it is now is asked of this album's own records.
    asked = []
    monkeypatch.setattr(service, "_written_by_app", lambda **key: asked.append(key) or False)

    writes = service.apply_track_fields(library_id=5, album_key="harbor", account_id=3, fields_by_track={
        41: {"album": "Harbor Lights", "artist": "Fixture Band"}, 42: {"album": "Harbor Lights", "title": "Lantern Song"}})

    assert writes == [31]
    # Its inactive copy, its images and each album field it changed there (old and new) are kept for the write's Undo.
    assert [params[:7] + (params[7].obj,) for sql, params in connection.writes if "cue_record_sheet_write" in sql] == [
        (5, "harbor", "/music/Album/image.cue", b"old sheet", b"new sheet", "/music/Album/image.cue.inactive",
         ["/music/Album/image.flac"], {"album": {"old": "Harbor Light", "new": "Harbor Lights"}})]
    stored = {params[1]: params[5].obj["fields"] for sql, params in connection.writes if "cue_store_correction" in sql}
    assert stored == {41: {"album": "Harbor Lights", "artist": "Fixture Band"},
                      42: {"title": "Lantern Song", "album": "Harbor Lights"},
                      43: {"album": "Harbor Lights"}}
    assert {params[2] for sql, params in connection.writes if "cue_store_correction" in sql} == {3}  # The run's actor.
    assert written == [(5, 7, False, False)]
    assert asked == [{"library_id": 5, "album_key": "harbor", "cue_path": "/music/Album/image.cue",
                      "content": b"old sheet"}]
    assert saved == [{"program_id": 7, "sheet_fields": {"album": "Harbor Lights"}}]


class _Answer:
    def __init__(self, row=None):
        self._row = row

    def fetchone(self):
        return self._row

    def fetchall(self):
        return [self._row] if self._row else []


def _image_inventory(monkeypatch, entries):
    """The images' scan entries by path, and each structural save of them (their entries and changed fields)."""
    from music_app.services import cache, scan_cache_persistence

    saved = []

    class Inventory:
        def load_file_entries(self, paths):
            return {path: dict(entries[path]) for path in paths if path in entries}

    def persist(_config, *, changed_paths, updated_file_entries, changed_field_names, before_commit, **_options):
        before_commit(SimpleNamespace(execute=lambda *_args: _Answer()))
        entries.update({path: updated_file_entries[path] for path in changed_paths})
        saved.append(changed_field_names)

    monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: Inventory())
    monkeypatch.setattr(cache, "persist_structural_tag_edit_for_config", persist)
    return saved


def test_a_sheet_album_save_returns_what_each_field_held_and_a_second_save_of_the_same_values_saves_nothing(
        monkeypatch):
    image = "/music/Harbor/image.flac"
    entries = {image: {"album": "Harbor Light", "album_artist": "Fixture Band", "year": 1998, "release_date": "1998",
                       "genre": None}}
    saved = _image_inventory(monkeypatch, entries)
    service = CueCorrectionService({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
                                   connect=lambda _url: pytest.fail("the images are known: nothing to look up"))

    fields = {"album": "Harbor Lights", "year": "2001", "genre": "Ambient"}
    assert service.save_sheet_fields_to_image_album(program_id=None, sheet_fields=fields, images=[image]) == {
        "images": [image], "before": {"album": "Harbor Light", "year": "1998", "genre": ""}}
    assert entries[image]["album"] == "Harbor Lights" and entries[image]["year"] == 2001
    assert service.image_sheet_fields([image, "/music/Gone/image.flac"]) == {image: {
        "album": "Harbor Lights", "album_artist": "Fixture Band", "year": "2001", "genre": "Ambient"}}
    # An empty value goes back to empty; the same values again change nothing and save nothing.
    back = {"album": "Harbor Light", "year": "1998", "genre": ""}
    service.save_sheet_fields_to_image_album(program_id=None, sheet_fields=back, images=[image])
    assert entries[image]["genre"] is None and entries[image]["release_date"] == "1998"
    assert service.save_sheet_fields_to_image_album(program_id=None, sheet_fields=back, images=[image]) == {
        "images": [image], "before": {}}
    assert len(saved) == 2


def test_put_back_album_fields_follow_the_program_that_plays_the_images_now(monkeypatch):
    statements, saves = [], []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, params=()):
            statements.append((sql, params))
            return _Answer({"program_id": 12})

    service = CueCorrectionService({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
                                   connect=lambda _url: Connection())
    monkeypatch.setattr(service, "save_sheet_fields_to_image_album", lambda **options: saves.append(options))
    service.put_back_sheet_fields(library_id=5, images=["/music/Harbor/image.flac"], sheet_fields={"album": "Old"})
    [(sql, params)] = statements
    assert "cue_program_of_images" in sql and params == (5, ["/music/Harbor/image.flac"])
    assert saves == [{"program_id": 12, "sheet_fields": {"album": "Old"}, "images": ["/music/Harbor/image.flac"]}]


def test_outside_corrections_for_a_track_no_sheet_plays_or_with_two_album_values_are_refused():
    service = CueCorrectionService({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
                                   connect=lambda _url: Connection(), write_enabled=lambda _library_id: False)
    with pytest.raises(CueCorrectionError, match="A CUE track is unavailable."):
        service.apply_track_fields(library_id=5, album_key="harbor", account_id=3, fields_by_track={99: {"title": "X"}})
    with pytest.raises(CueCorrectionError, match="different values to one CUE sheet's album"):
        service.apply_track_fields(library_id=5, album_key="harbor", account_id=3, fields_by_track={
            41: {"album": "One"}, 42: {"album": "Two"}})


def test_write_in_tags_mode_uses_the_same_apply_action_for_external_cue():
    connection = Connection()
    calls = []
    enabled_for = []

    class Writer:
        def write_program(self, *, library_id, program_id):
            calls.append((library_id, program_id))
            return {"written_to_tags": True, "program_id": 8}

    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: connection,
        external_writer=Writer(),
        write_enabled=lambda library_id: enabled_for.append(library_id) or True,
    )

    result = service.apply(actor=actor(owner=False), payload={
        "kind": "metadata",
        "cue_segment_ref": "cue:track-2",
        "base_revision_sha256": REVISION,
        "fields": {"title": "Written title"},
    })

    assert result == {
        "ok": True,
        "correction_id": 9,
        "written_to_tags": True,
        "program_id": 8,
    }
    assert enabled_for == [5]
    assert calls == [(5, 7)]


def test_metadata_batch_can_defer_source_write_until_its_final_correction():
    class Writer:
        def write_program(self, **_kwargs):
            pytest.fail("an intermediate batch correction must not write the source")

    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: Connection(),
        external_writer=Writer(),
        write_enabled=lambda _library_id: True,
    )

    result = service.apply(actor=actor(owner=False), payload={
        "kind": "metadata",
        "cue_segment_ref": "cue:track-2",
        "base_revision_sha256": REVISION,
        "fields": {"title": "First batch row"},
        "write_source": False,
    })

    assert result == {"ok": True, "correction_id": 9}


def test_restore_action_restores_the_retained_external_cue_revision():
    calls = []

    class Writer:
        def restore_program(self, *, library_id, program_id):
            calls.append((library_id, program_id))
            return {"restored_source": True, "program_id": 8}

    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: Connection(),
        external_writer=Writer(),
        write_enabled=lambda _library_id: True,
    )

    result = service.restore(
        actor=actor(owner=False),
        cue_segment_ref="cue:track-2",
        kind="source",
    )

    assert result == {"ok": True, "restored_source": True, "program_id": 8}
    assert calls == [(5, 7)]


def test_default_write_check_reads_the_media_host_settings(monkeypatch):
    # Owner 2026-11-17: opening a CUE album's Edit Tags failed with "Library is not the configured media
    # host", so the Tags / CUE structure views never appeared. The default check passed only library_id,
    # which takes the scoped path that also needs the media host id.
    from music_app.services import library_roots

    calls = []

    def load(config, **kwargs):
        calls.append(kwargs)
        return {"metadata_corrections": library_roots.METADATA_CORRECTIONS_WRITE_TAGS}

    monkeypatch.setattr(library_roots, "load_library_root_settings", load)
    service = CueCorrectionService({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=lambda _url: None)

    assert service._write_enabled(1) is True
    assert calls == [{}]


def test_a_second_correction_retires_the_active_one_before_storing():
    # Owner 2026-11-21 ("Cannot edit CUE"): in one statement the retiring CTE need not run before the insert, so a
    # second boundary edit of a track violated cue_corrections_active_kind_idx.
    connection = Connection()
    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: connection,
        write_enabled=lambda _library_id: False,
    )
    for start_frame in (1050, 1100):
        service.apply(actor=actor(), payload={
            "cue_segment_ref": "cue:track-2",
            "base_revision_sha256": REVISION,
            "kind": "boundary",
            "start_frame": start_frame,
        })
    assert connection.order == ["retire", "store", "retire", "store"]
    assert all("with restored" not in sql for sql, _params in connection.writes)


class ProgramConnection:
    """Four ten-second tracks of one CUE program, with their active boundary corrections."""

    SHEET = ((0, 750), (750, 1500), (1500, 2250), (2250, 3000))
    MEDIA = (1, 1, 1, 1)

    def __init__(self, corrected=None):
        self.corrected = dict(corrected or {})
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, sql, params=()):
        self.statements.append(sql)
        if "cue_correction_target" in sql:
            ordinal = int(params[1].rsplit("-", 1)[1])
            start, end = self.SHEET[ordinal]
            return Cursor(row={
                "track_id": ordinal, "program_id": 7, "program_ordinal": ordinal,
                "revision_sha256": REVISION, "start_frame": start, "end_frame": end,
            })
        if "cue_lock_program" in sql:
            return Cursor()
        if "cue_boundary_neighbours" in sql:
            return Cursor(rows=[{
                "program_ordinal": ordinal,
                "start_frame": self.SHEET[ordinal][0],
                "end_frame": self.SHEET[ordinal][1],
                "corrected_start": self.corrected.get(ordinal),
            } for ordinal in params[-1] if 0 <= ordinal < len(self.SHEET)])
        if "cue_program_boundaries" in sql:
            return Cursor(rows=[{
                "track_id": ordinal, "program_ordinal": ordinal, "media_source_id": self.MEDIA[ordinal],
                "start_frame": start, "end_frame": end, "corrected_start": self.corrected.get(ordinal),
            } for ordinal, (start, end) in enumerate(self.SHEET)])
        if "cue_retire_correction" in sql:
            self.corrected.pop(params[1], None)
            return Cursor()
        if "cue_store_correction" in sql:
            self.corrected[params[1]] = params[5].obj["start_frame"]
            return Cursor(row={"id": 9})
        if "cue_restore_correction" in sql:
            restored = self.corrected.pop(int(params[2].rsplit("-", 1)[1]), None)
            return Cursor(row=None if restored is None else {"id": 9})
        raise AssertionError(sql)

    def playable(self):
        # The span playback issues: a track's own corrected start, up to the next track's corrected start.
        return all(
            self.corrected.get(ordinal, start) < self.corrected.get(ordinal + 1, end)
            for ordinal, (start, end) in enumerate(self.SHEET)
        )


def move_start(connection, ordinal, start_frame):
    return CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: connection,
        write_enabled=lambda _library_id: False,
    ).apply(actor=actor(), payload={
        "cue_segment_ref": f"cue:track-{ordinal}",
        "base_revision_sha256": REVISION,
        "kind": "boundary",
        "start_frame": start_frame,
    })


def restore_start(connection, ordinal):
    return CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: connection,
    ).restore(actor=actor(), cue_segment_ref=f"cue:track-{ordinal}", kind="boundary")


def test_a_start_past_the_next_tracks_start_moves_that_boundary_along():
    # Owner 2026-12-05 (CUE-OVERLAP-01): "the border of the next cue track index should move. no overlapping."
    connection = ProgramConnection({2: 12 * 75})

    move_start(connection, 1, 15 * 75)

    assert connection.corrected == {1: 15 * 75, 2: 16 * 75}, "track 2 keeps a second; track 3 is untouched"
    assert connection.playable()


def test_a_start_before_the_previous_tracks_start_moves_every_boundary_it_crosses():
    connection = ProgramConnection({1: 15 * 75})

    move_start(connection, 3, 5 * 75)

    assert connection.corrected == {1: 3 * 75, 2: 4 * 75, 3: 5 * 75}, "track 1 already starts at 00:00:00"
    assert connection.playable()


@pytest.mark.parametrize(("ordinal", "start_frame", "allowed"), [
    (1, 0, "from 00:01:00 to 00:37:00"),
    (2, 39 * 75, "from 00:02:00 to 00:38:00"),
])
def test_a_start_with_no_room_for_a_second_per_track_is_refused_with_the_allowed_range(ordinal, start_frame, allowed):
    connection = ProgramConnection()

    with pytest.raises(CueCorrectionError, match=f"no room for the other tracks. Choose a time {allowed}"):
        move_start(connection, ordinal, start_frame)

    assert connection.corrected == {}


def test_a_moved_boundary_never_moves_the_tracks_of_another_image():
    connection = ProgramConnection()
    connection.MEDIA = (1, 1, 2, 2)
    connection.SHEET = ((0, 750), (750, 1500), (0, 750), (750, 1500))

    move_start(connection, 1, 1400)

    assert connection.corrected == {1: 1400}
    with pytest.raises(CueCorrectionError, match="to 00:19:00"):
        move_start(connection, 1, 1450)


def test_a_correction_may_follow_a_neighbour_that_made_room_for_it():
    connection = ProgramConnection({2: 25 * 75})

    move_start(connection, 1, 22 * 75)

    assert connection.playable()


@pytest.mark.parametrize(("corrected", "ordinal", "neighbour"), [
    ({1: 22 * 75, 2: 25 * 75}, 2, "before"),
    ({1: 5 * 75, 2: 8 * 75}, 1, "after"),
])
def test_restoring_a_start_cannot_overlap_a_corrected_neighbour(corrected, ordinal, neighbour):
    connection = ProgramConnection(corrected)

    with pytest.raises(CueCorrectionError, match=f"overlap the track {neighbour} it"):
        restore_start(connection, ordinal)

    assert connection.corrected == corrected


@pytest.mark.parametrize("ordinal", [1, 2])
def test_either_side_of_an_already_overlapping_pair_can_be_restored(ordinal):
    connection = ProgramConnection({1: 15 * 75, 2: 12 * 75})

    assert restore_start(connection, ordinal)["restored"] is True
    assert connection.playable()


def test_no_accepted_sequence_of_corrections_and_restores_leaves_an_unplayable_track():
    changes = [(ordinal, start) for ordinal in range(4) for start in (*range(0, 3000, 225), None)]
    reached = {()}
    pending = [()]
    for _depth in range(3):
        following = []
        for before in pending:
            for ordinal, start in changes:
                connection = ProgramConnection(before)
                try:
                    if start is None:
                        restore_start(connection, ordinal)
                    else:
                        move_start(connection, ordinal, start)
                except CueCorrectionError:
                    continue
                assert connection.playable(), (before, ordinal, start)
                after = tuple(sorted(connection.corrected.items()))
                if after not in reached:
                    reached.add(after)
                    following.append(after)
        pending = following


def test_a_boundary_move_locks_the_program_then_reads_its_tracks_once():
    connection = ProgramConnection()

    move_start(connection, 2, 22 * 75)

    reads = [sql for sql in connection.statements if "cue_program_boundaries" in sql]
    assert len(reads) == 1 and "where s.program_id = %s" in reads[0]
    target = next(sql for sql in connection.statements if "cue_correction_target" in sql)
    assert "over (" not in target, "the target lookup must not window every program in the library"
    lock = next(index for index, sql in enumerate(connection.statements) if "cue_lock_program" in sql)
    assert lock < connection.statements.index(reads[0])


def test_a_rating_the_database_refuses_says_so_and_writes_no_sheet():
    import psycopg

    class Refusing(Connection):
        def execute(self, sql, params=()):
            if "app.album_ratings" in sql:
                raise psycopg.OperationalError("unavailable")
            return super().execute(sql, params)

    service = CueCorrectionService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=lambda _url: Refusing(),
        write_enabled=lambda _library_id: True,
        external_writer=SimpleNamespace(write_program=lambda **_options: pytest.fail("the sheet was written")),
    )
    with pytest.raises(CueCorrectionError, match="The album rating could not be saved. Try again."):
        service.apply(actor=actor(owner=False), payload={
            "kind": "metadata", "cue_segment_ref": "cue:track-2", "base_revision_sha256": REVISION,
            "fields": {"title": "New title"}, "album_rating": "4",
        })
