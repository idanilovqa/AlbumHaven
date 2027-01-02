"""A CUE album edit shows at once everywhere a file album edit does (real Postgres).

Owner, Sandbox1 2026-12-07: "Any tag change should be immediately seen in the app, regardless of the
format". Renaming the CUE album "Four Tone CUE Boundary Fixture" in Edit Tags stored a CUE correction,
but neither the card nor Album Details nor search showed the new name.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation,
    watcher_repair_inventory,
)

_SHEET = """PERFORMER "Owner"
TITLE "Four Tone"
FILE "image.flac" WAVE
  TRACK 01 AUDIO
    TITLE "Thin Low Sine"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Warm Harmonic Stack"
    INDEX 01 00:10:00
"""


def _cue_album(fixture, *others):
    from music_app.services.library_indexing import discover_cue_sources

    image = fixture.entry("Owner/Four Tone/image.flac", album="Four Tone")
    image["duration_seconds"] = 20
    sheet = Path(image["path"]).with_name("image.cue")
    sheet.write_text(_SHEET, encoding="utf-8")
    fixture.seed(image, *others)
    root = Path(fixture.roots[0]["path"])
    candidates = discover_cue_sources(
        root, [sheet], metadata_by_path={image["path"]: image}, supported_extensions={".flac"},
        root_id=fixture.roots[0]["id"],
    )
    fixture.adapter.reconcile_cue_sources(root_id=fixture.roots[0]["id"], candidates=candidates)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute("""
            select owner.account_id, lib.id as library_id
            from app.bootstrap_owners owner
            join library.libraries lib on lib.owner_account_id = owner.account_id and lib.name = 'Local Library'
            where owner.owner_key = 'local-bootstrap-owner'
        """).fetchone()
        tracks = connection.execute("""
            select track.track_key, program.revision_sha256
            from library.cue_track_segments segment
            join library.local_tracks track on track.id = segment.track_id
            join library.cue_programs program on program.id = segment.program_id and program.is_active
            order by segment.program_ordinal
        """).fetchall()
    assert len(tracks) == 2
    actor = SimpleNamespace(
        account_id=owner["account_id"], current_library_id=owner["library_id"],
        library_relationships=(SimpleNamespace(library_id=owner["library_id"], is_primary_owner=True),),
    )
    return actor, tracks


def _cue_track_albums(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute("""
            select album.id, album.title, album.album_key
            from library.cue_track_segments segment
            join library.local_tracks track on track.id = segment.track_id
            join library.local_albums album on album.id = track.album_id
            order by segment.program_ordinal
        """).fetchall()


def test_live_a_cue_album_rename_on_one_track_renames_the_whole_sheets_album_everywhere(
    watcher_repair_inventory, monkeypatch,
):
    from music_app.services import cache, cue_corrections
    from music_app.services.cue_corrections import CueCorrectionService
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: fixture.adapter)
    actor, tracks = _cue_album(fixture)
    before = _cue_track_albums(fixture)
    assert {row["title"] for row in before} == {"Four Tone"}

    # The owner's edit: track 1 selected, Album Name changed, Apply.
    result = CueCorrectionService(
        fixture.config, connect=isolatedPostgres._connect, write_enabled=lambda _library_id: False,
    ).apply(actor=actor, payload={
        "kind": "metadata", "cue_segment_ref": tracks[0]["track_key"],
        "base_revision_sha256": tracks[0]["revision_sha256"], "fields": {"album": "Four Tone2"},
    })
    assert result["ok"] is True
    # The album is saved off the request by the one-worker executor: a later job runs after it.
    cue_corrections._SHEET_FIELDS_EXECUTOR.submit(lambda: None).result(timeout=60)

    # The album the CUE tracks belong to is renamed in place: one album, the same id, the new name and key.
    after = _cue_track_albums(fixture)
    assert [row["id"] for row in after] == [row["id"] for row in before]
    assert {(row["title"], row["album_key"]) for row in after} == {("Four Tone2", "owner::four tone2")}
    _finish_live_reconciliation(fixture.config)
    browse = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    details = browse.build_album_detail_payload_by_id(after[0]["id"])
    assert details is not None and "Four Tone2" in str(details)
    found = browse.build_search_payload(query_params={"q": "Four Tone2", "surface": "albums"})
    assert "Four Tone2" in str(found)
    # Every track of the sheet now reads the sheet's new album in the editor (TITLE is sheet-wide).
    editor = CueCorrectionService(fixture.config, connect=isolatedPostgres._connect,
                                  write_enabled=lambda _library_id: False).load_editor(
        actor=actor, cue_segment_ref=tracks[1]["track_key"])
    assert [track.get("album") for track in editor["tracks"]] == ["Four Tone2", "Four Tone2"]


def _service(fixture):
    from music_app.services.cue_corrections import CueCorrectionService

    def write_program(**_options):
        raise AssertionError("a rating never writes the sheet")

    return CueCorrectionService(fixture.config, connect=isolatedPostgres._connect,
                                write_enabled=lambda _library_id: True,
                                external_writer=SimpleNamespace(
                                    write_program=write_program, has_retained_revision=lambda **_kwargs: False))


def _payload(track, **edit):
    return {"kind": "metadata", "cue_segment_ref": track["track_key"],
            "base_revision_sha256": track["revision_sha256"], "fields": {}, **edit}


def _held_ratings(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["album_key"]: (row["rating"], row["provenance"]) for row in connection.execute(
            "select album_key, rating, provenance from app.album_ratings")}


def _titles(service, actor, track):
    return [row.get("title") for row in service.load_editor(actor=actor, cue_segment_ref=track["track_key"])["tracks"]]


def test_live_a_cue_albums_rating_is_the_listeners_own_and_no_file_changes(watcher_repair_inventory):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    actor, tracks = _cue_album(fixture)
    album = _cue_track_albums(fixture)[0]
    folder = next(path.parent for path in Path(fixture.roots[0]["path"]).rglob("image.cue"))
    files = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in folder.iterdir()}
    service = _service(fixture)
    before = _held_ratings(fixture)

    assert service.apply(actor=actor, payload=_payload(tracks[1], album_rating="4"))["ok"] is True

    assert _held_ratings(fixture) == {**before, album["album_key"]: (4, "user")}
    assert {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in folder.iterdir()} == files
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as held from library.cue_corrections").fetchone()["held"] == 0
    details = PostgresLibraryBrowseRepository(
        fixture.config, connect=isolatedPostgres._connect).build_album_detail_payload_by_id(album["id"])
    assert details["album_preference"]["rating"] == 4, "Album Details after a reload"

    assert service.apply(actor=actor, payload=_payload(tracks[0], album_rating=""))["ok"] is True
    assert _held_ratings(fixture)[album["album_key"]] == (None, "user")


def test_live_a_title_and_a_rating_are_saved_together_or_not_at_all(watcher_repair_inventory):
    import pytest

    from music_app.services.cue_corrections import CueCorrectionError
    from music_app.services.edit_tags_album_rating import RATING_ERROR

    fixture = watcher_repair_inventory
    actor, tracks = _cue_album(fixture)
    service, before = _service(fixture), _held_ratings(fixture)
    titles = _titles(service, actor, tracks[0])
    edit = {"fields": {"title": "Another Sine"}, "write_source": False}

    with pytest.raises(CueCorrectionError, match=RATING_ERROR):
        service.apply(actor=actor, payload=_payload(tracks[0], **edit, album_rating="11"))
    with pytest.raises(CueCorrectionError):
        service.apply(actor=actor, payload=_payload(tracks[0], fields={"edition": "Live"}, album_rating="4"))
    assert _held_ratings(fixture) == before and _titles(service, actor, tracks[0]) == titles

    assert service.apply(actor=actor, payload=_payload(tracks[0], **edit, album_rating="7"))["ok"] is True
    assert _held_ratings(fixture)[_cue_track_albums(fixture)[0]["album_key"]] == (7, "user")
    assert _titles(service, actor, tracks[0]) == ["Another Sine", titles[1]]


def test_live_a_rating_typed_with_a_name_that_joins_a_rated_album_is_the_one_kept(watcher_repair_inventory, monkeypatch):
    """As for an album of files: the typed rating is on the album the songs end in, whatever that one held."""
    from music_app.services import cache, cue_corrections

    fixture = watcher_repair_inventory
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: fixture.adapter)
    actor, tracks = _cue_album(fixture, fixture.entry("Owner/Other/one.flac", album="Other"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        other = connection.execute("select album_key, library_id from library.local_albums where title = 'Other'").fetchone()
        connection.execute(
            "insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)"
            " values (%s, %s, %s, 6, 'user')", (actor.account_id, other["library_id"], other["album_key"]))

    _service(fixture).apply(actor=actor, payload=_payload(
        tracks[0], fields={"album": "Other"}, album_rating="8", write_source=False))
    cue_corrections._SHEET_FIELDS_EXECUTOR.submit(lambda: None).result(timeout=60)

    assert {row["album_key"] for row in _cue_track_albums(fixture)} == {other["album_key"]}
    assert _held_ratings(fixture)[other["album_key"]] == (8, "user")
