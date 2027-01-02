from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.services.playback_references import PlaybackContractError, PlaybackReferenceService


class _Cursor:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._row


class _Connection:
    def __init__(self, rows):
        self._rows = rows
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, sql, params):
        self.queries.append(sql)
        if "library.library_memberships" in sql:
            return _Cursor({"library_id": params[1]})
        identity = params[1]
        if isinstance(identity, list):
            return _Cursor([dict(item) for item in self._rows if item["private_path"] in identity])
        row = next((item for item in self._rows if identity in {item["id"], item["private_path"]}), None)
        return _Cursor(dict(row) if row else None)


def test_resume_tokens_resolve_to_current_library_paths_in_one_authorized_batch(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    paths = [root / "one.flac", root / "two.flac"]
    for path in paths:
        path.touch()
    rows = [
        {"id": index, "private_path": str(path), "root_path": str(root)}
        for index, path in enumerate(paths, 1)
    ]
    connection = _Connection(rows)
    actor = SimpleNamespace(
        is_authenticated=True,
        account_id=8,
        current_library_id=23,
        library_relationships=(SimpleNamespace(library_id=23),),
    )
    service = PlaybackReferenceService(
        {
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused",
            "hmac": {"secret": "x" * 32, "key_version": 1},
        },
        connect=lambda _url: connection,
    )
    issued = service.issue_batch(actor, [
        {"clientKey": "two", "path": str(paths[1])},
        {"clientKey": "one", "path": str(paths[0])},
    ])
    tokens = [track["resumeToken"] for track in issued["tracks"]]

    assert service.resolve_resume_library_paths(actor, tokens) == {
        tokens[0]: str(paths[1]),
        tokens[1]: str(paths[0]),
    }

    # Inventory identities only: an edit or preference batch probes no file (freeze guard BI-05/BI-06).
    for path in paths:
        path.unlink()
    assert service.resolve_resume_library_paths(actor, tokens) == {
        tokens[0]: str(paths[1]),
        tokens[1]: str(paths[0]),
    }


def test_cue_segment_reference_resolves_an_immutable_authorized_boundary_snapshot(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    media = root / "image.flac"
    media.touch()
    actor = SimpleNamespace(
        is_authenticated=True, account_id=8, current_library_id=23,
        library_relationships=(SimpleNamespace(library_id=23),),
    )

    resolved_sample_rate = [44_100]

    class Connection(_Connection):
        def execute(self, sql, params):
            self.queries.append(sql)
            if "library.library_memberships" in sql:
                return _Cursor({"library_id": params[1]})
            if "cue_issue_segment" in sql:
                return _Cursor([{
                    "track_key": "cue:logical", "track_id": 41, "program_id": 51, "media_source_id": 61,
                    "private_path": str(media), "root_path": str(root),
                    "start_frame": 75, "end_frame": 225,
                    "sample_rate": 44100, "revision_sha256": "a" * 64,
                }])
            if "cue_resolve_segment" in sql:
                return _Cursor({
                    "track_id": params[1], "program_id": params[2],
                    "media_source_id": params[3], "private_path": str(media),
                    "root_path": str(root), "sample_rate": resolved_sample_rate[0],
                    "revision_sha256": "a" * 64,
                })
            return super().execute(sql, params)

    connection = Connection([])
    service = PlaybackReferenceService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused",
         "hmac": {"secret": "x" * 32, "key_version": 1}},
        connect=lambda _url: connection,
    )

    issued = service.issue_batch(actor, [{"clientKey": "cue-1", "cueSegmentRef": "cue:logical"}])
    assert any("library.cue_corrections" in query for query in connection.queries)
    assert any("c.base_program_id = s.program_id" in query for query in connection.queries)
    playback_ref = issued["tracks"][0]["playbackRef"]
    assert issued["tracks"][0]["sampleRate"] == 44_100, "its stream opens at the segment's rate the first time"
    resolved_sample_rate[0] = 48_000

    assert "resumeToken" not in issued["tracks"][0]
    assert service.resolve_segment(actor, playback_ref) == {
        "source_path": media,
        "start_frame": 44_100,
        "end_frame": 132_300,
        "sample_rate": 44100,
        "revision_sha256": "a" * 64,
        "track_id": 41,
    }
    assert service.resolve_listen_identity(actor, playback_ref) == {
        "library_track_id": "41",
    }
    assert service.resolve(actor, playback_ref) == media
    # A player restored after a reload names its CUE track by its key alone, and gets the same segment.
    resolved_sample_rate[0] = 44_100
    assert service.resolve_cue_track_segment(actor, "cue:logical") == service.resolve_segment(actor, playback_ref)
    with pytest.raises(PlaybackContractError):
        service.resolve_cue_track_segment(actor, str(media))


def test_listing_references_read_every_file_id_in_one_statement_and_leave_out_an_unknown_path(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    rows = {str(root / f"{index}.flac"): index for index in range(1, 4)}

    class _Listing(_Connection):
        def execute(self, sql, params):
            self.queries.append(sql)
            if "library.library_memberships" in sql:
                return _Cursor({"library_id": params[1]})
            return SimpleNamespace(fetchall=lambda: [
                {"private_path": path, "id": rows[path]} for path in params[1] if path in rows
            ])

    connection = _Listing([])
    actor = SimpleNamespace(
        is_authenticated=True, account_id=8, current_library_id=23,
        library_relationships=(SimpleNamespace(library_id=23),),
    )
    service = PlaybackReferenceService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused", "hmac": {"secret": "x" * 32, "key_version": 1}},
        connect=lambda _url: connection,
    )

    expires_at, issued = service.issue_for_listing(actor, [*rows, *rows])

    assert len(connection.queries) == 2 and isinstance(expires_at, str)
    assert list(issued) == list(rows)
    # No file exists: the listing names inventory rows only, and each token names its own file.
    for path, file_id in rows.items():
        assert service._resume_file_id(actor, issued[path]["resumeToken"]) == file_id
    # One song that is gone leaves the others playable: its row in the listing has no reference.
    assert list(service.issue_for_listing(actor, [*rows, str(root / "gone.flac")])[1]) == list(rows)


def test_a_hundred_songs_of_which_fifty_are_gone_take_two_statements(tmp_path):
    root = tmp_path / "music"
    root.mkdir()
    rows = [{"id": index, "private_path": str(root / f"{index}.flac"), "root_path": str(root)} for index in range(1, 101)]
    for row in rows[:50]:
        (root / row["private_path"]).touch()
    connection = _Connection(rows[:75])
    actor = SimpleNamespace(is_authenticated=True, account_id=8, current_library_id=23,
                            library_relationships=(SimpleNamespace(library_id=23),))
    service = PlaybackReferenceService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused", "hmac": {"secret": "x" * 32, "key_version": 1}},
        connect=lambda _url: connection,
    )
    # Of the fifty gone, half are in the library without their file and half are not in it at all.
    issued = service.issue_batch(actor, [{"clientKey": str(row["id"]), "path": row["private_path"]} for row in rows])

    assert len(connection.queries) == 2, "the membership check and one read for every song"
    assert [item["clientKey"] for item in issued["tracks"]] == [str(row["id"]) for row in rows]
    assert [bool(item["playbackRef"]) for item in issued["tracks"]] == [
        index < 50 for index in range(100)]
    assert ["resumeToken" in item for item in issued["tracks"]] == [index < 75 for index in range(100)]


def test_a_reference_names_the_rate_the_scan_read_so_the_first_open_is_not_refused(tmp_path):
    # Sandbox1, 2026-12-08: an MP3 after a 48 kHz FLAC was opened at 48 kHz and refused (rate_mismatch).
    root = tmp_path / "music"
    root.mkdir()
    rows = [
        {"id": 1, "private_path": str(root / "sea.mp3"), "root_path": str(root), "sample_rate": "44100"},
        {"id": 2, "private_path": str(root / "unscanned.mp3"), "root_path": str(root), "sample_rate": None},
        {"id": 3, "private_path": str(root / "odd.mp3"), "root_path": str(root), "sample_rate": "nonsense"},
    ]
    for row in rows:
        (root / row["private_path"]).touch()
    actor = SimpleNamespace(is_authenticated=True, account_id=8, current_library_id=23,
                            library_relationships=(SimpleNamespace(library_id=23),))
    service = PlaybackReferenceService(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused", "hmac": {"secret": "x" * 32, "key_version": 1}},
        connect=lambda _url: _Connection(rows),
    )

    issued = service.issue_batch(actor, [{"clientKey": str(row["id"]), "path": row["private_path"]} for row in rows])

    assert [track.get("sampleRate") for track in issued["tracks"]] == [44_100, None, None]
