"""An automatic cover fetch that commits while a library scan runs keeps its cover (FTC-COVERS-027 on P9-CI-033).

The scan reads the library's cover selections into its walk; the scan's cover lookup, which runs alongside it by
design, then downloads and commits a new automatic cover for one disc folder of the album. The walk's folder cover
rule clears the album's other copy's now-stale inferred cover, and the scan's progressive batch publishes those
entries. The selection the fetch committed after the walk read the library must survive that publication, on the
tracks it was written for and on the album row, and stay automatic: nothing here is a user's choice.

Deterministic: the walk runs to the end before the fetch commits, and the batches publish only after that commit,
in the order production's progressive publisher uses. Generated media and a throwaway database only.
"""
import hashlib
import io
import logging
from pathlib import Path

import pytest
from PIL import Image

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401


def _png(path: Path, edge: int, color: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (edge, edge), color).save(path)


def _jpeg_bytes(edge: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (edge, edge), "teal").save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def _album_row(setup_url: str, album_id: int):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            """select cover_path,
                      metadata ->> 'cover_revision' as cover_revision,
                      metadata ->> 'cover_selection_origin' as origin,
                      metadata ->> 'cover_selection_provenance' as provenance,
                      metadata ->> 'local_cover_width' as width
               from library.local_albums where id = %s""",
            (album_id,),
        ).fetchone()


def _albums_of(setup_url: str, paths):
    """The album rows holding these files now: a batch may re-key the album row they belong to."""
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            """select distinct albums.id, albums.title, albums.cover_path,
                      albums.metadata ->> 'cover_revision' as cover_revision,
                      albums.metadata ->> 'cover_selection_origin' as origin,
                      albums.metadata ->> 'cover_selection_provenance' as provenance
               from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               join library.local_albums albums on albums.id = tracks.album_id
               where files.private_path = any(%s::text[])""",
            (sorted(paths),),
        ).fetchall()


def _file_entries(setup_url: str, paths):
    with isolatedPostgres._connect(setup_url) as connection:
        return {
            row["private_path"]: row["entry"]
            for row in connection.execute(
                """select private_path, metadata #> '{scan_cache,file_entry}' as entry
                   from library.local_track_files where private_path = any(%s::text[])""",
                (sorted(paths),),
            ).fetchall()
        }


def test_scan_batch_publication_keeps_automatic_cover_committed_after_the_walk_read_the_library(
    watcher_repair_inventory,
):
    from music_app.services.cache import persist_cover_selection_in_shared_transaction
    from music_app.services.cover_workflow import cover_revision_for_path
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.library_indexing import scan_library_file_cache
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
    from music_app.services.progressive_scan_publication import ProgressiveScanPublisher
    from music_app.services.scan_cache_persistence import shared_scan_cache_connection
    from music_app.services.scan_state import publish_scan_folders

    fixture = watcher_repair_inventory
    config = {**fixture.config, "IMAGE_EXTENSIONS": {".png", ".jpg"}}
    owner = Path(fixture.roots[0]["path"]) / "Owner"

    # The FTC-COVERS-027 fixture's shape (albumSourceOwnershipFixture.js GENERATE): two complete copies of one
    # two-disc album, one tagged with an accented title, and an unrelated song in a folder of its own, in the
    # walk's (case-folded path) order, so the album is titled from its first file as the E2E's album 442 is.
    entries = []
    for folder, title in (("Complete copy", "Real Album"), ("Real Album", "REAL ÄLBUM")):
        for disc in (1, 2):
            for number in (1, 2):
                entries.append({
                    **fixture.entry(f"Owner/{folder}/CD{disc}/{number}.flac", album=title),
                    "title": f"Disc {disc} Song {number}", "track_number": number, "disc_number": disc,
                })
    entries.append({**fixture.entry("Owner/Random songs/unrelated.flac", album="Unrelated Album"),
                    "title": "Unrelated song", "track_number": 8})
    for entry in entries:
        # A current reader's entry, so the walk reuses it as the E2E's unchanged MP3s are reused.
        entry.update(metadata_schema_version=FILE_METADATA_SCHEMA_VERSION, release_date=None, compilation_tag=None)
    for folder, edge, color in (("Real Album", 1600, "red"), ("Complete copy", 1600, "red"),
                                ("Random songs", 200, "blue")):
        _png(owner / folder / "cover.png", edge, color)
    fixture.seed(*entries)
    paths = {entry["path"] for entry in entries}

    # Staged as LEGACY_COVER_STATE 'stage-in-folder-automatic' does while the app is stopped: the in-folder cover,
    # shrunk to 640 px, is the album's automatic selection with no provenance, and every fixture file's entry names it.
    staged_cover = owner / "Real Album" / "cover.png"
    _png(staged_cover, 640, "red")
    staged_revision = hashlib.sha256(staged_cover.read_bytes()).hexdigest()
    staged = {"cover_path": str(staged_cover), "cover_revision": staged_revision,
              "cover_selection_origin": "automatic", "local_cover_width": 640, "local_cover_height": 640}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album_ids = {row["id"] for row in connection.execute(
            """select distinct albums.id from library.local_albums albums
               join library.local_tracks tracks on tracks.album_id = albums.id
               join library.local_track_files files on files.track_id = tracks.id
               where starts_with(files.private_path, %s)""",
            (str(owner / "Real Album") + "\\",),
        ).fetchall()}
        assert len(album_ids) == 1, "the copies are one album, as album 442 is"
        album_id = album_ids.pop()
        from psycopg.types.json import Jsonb
        connection.execute(
            """update library.local_albums set cover_path = %s,
                 metadata = (metadata - 'cover_selection_provenance' - 'cover_selection_repair_previous') || %s
               where id = %s""",
            (str(staged_cover), Jsonb(staged), album_id),
        )
        connection.execute(
            """update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry}',
                 (coalesce(metadata #> '{scan_cache,file_entry}', '{}'::jsonb)
                  - 'cover_selection_provenance' - 'cover_selection_repair_previous') || %s, true)
               where starts_with(private_path, %s)""",
            (Jsonb(staged), str(owner) + "\\"),
        )
        complete_copy_album_ids = {row["album_id"] for row in connection.execute(
            """select tracks.album_id from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               where starts_with(files.private_path, %s)""",
            (str(owner / "Complete copy") + "\\",),
        ).fetchall()}
        assert complete_copy_album_ids == {album_id}

    # The app restarts: its runtime cache is the persisted library, read per path.
    file_cache = PostgresLibraryBrowseRepository(config).build_track_file_entries_by_paths(paths)
    assert set(file_cache) == paths
    library_state = {"file_cache": file_cache, "albums": build_albums_from_file_cache(file_cache, set())}

    # The scan reads the cover revision first, as refresh_library_state does before it walks.
    scan_cover_revision = int(fixture.adapter.load_cover_mutation_revision())

    # 1. The scan walks the library, reading the selections the cache holds, and reports its album folders.
    reported = []
    scanned, _last_scan = scan_library_file_cache(
        library_state,
        roots=[Path(fixture.roots[0]["path"])],
        supported_extensions={".flac"},
        image_extensions=config["IMAGE_EXTENSIONS"],
        exception_overrides={},
        root_definitions=[fixture.roots[0]],
        publication_state={"file_cache": file_cache, "albums": library_state["albums"]},
        on_entries_ready=lambda *args: reported.append(args),
    )
    assert set(scanned) == paths

    # 2. Meanwhile the scan's cover lookup downloads adequate art for one disc of the album and its guarded writer
    #    commits it (cover_refresh_execution._build_automatic_cover_write_guard's persistence call). The runtime
    #    cache is not touched while a scan runs (cover_refresh_execution.publication_is_current).
    fetched = owner / "Complete copy" / "CD1" / "cover.jpg"
    fetched.write_bytes(_jpeg_bytes(2000))
    fetched_revision = cover_revision_for_path(fetched)
    fetched_paths = {path for path in paths if Path(path).parent == fetched.parent}
    with shared_scan_cache_connection(config):  # as run_cover_jobs holds it for the run
        result = persist_cover_selection_in_shared_transaction(
            config, fetched_paths, fetched, cover_revision=fetched_revision, cover_selection_origin="automatic",
            local_cover_width=2000, local_cover_height=2000, reject_if_user_controlled=True,
            reject_if_mixed_album_folder=True, automatic_file_write=True,
        )
    assert not any(result.get(key) for key in (
        "blocked_by_user_selection", "blocked_by_expected_cover_state", "blocked_by_mixed_album_folder",
    )), result
    committed = _album_row(fixture.setup_url, album_id)
    assert (committed["cover_path"], committed["cover_revision"], committed["origin"]) == (
        str(fetched), fetched_revision, "automatic",
    ), "precondition: the fetch committed its selection"

    # 3. The scan's progressive publisher then publishes the folders it reported, through the same call
    #    scan_state.refresh_library_state's publish_batch makes, with the cover revision the scan began at.
    def publish_batch(root_id, batch_entries):
        return publish_scan_folders(
            fixture.adapter.persist_targeted_inventory_mutation, root_id, batch_entries, scan_cover_revision,
        )

    publisher = ProgressiveScanPublisher(publish_batch, logger=logging.getLogger(__name__)).start()
    for args in reported:
        publisher.submit(*args)
    publisher.close()
    assert not publisher.failed

    # The selection the fetch committed after the walk read the library wins, on the album and on its tracks,
    # and stays automatic: never inferred as the user's.
    albums = _albums_of(fixture.setup_url, fetched_paths)
    assert [row["id"] for row in albums] == [album_id], "the tracks stay on their album"
    album = albums[0]
    assert (album["cover_path"], album["cover_revision"], album["origin"]) == (
        str(fetched), fetched_revision, "automatic",
    ), f"album cover after the scan published: {dict(album)}"
    assert album["provenance"] != "explicit"
    # A track keeps the cover's path and revision, stored and as the app loads it; the album row (above) owns
    # the selection's origin, which file serialization leaves to it.
    loaded = PostgresLibraryBrowseRepository(config).build_track_file_entries_by_paths(fetched_paths)
    assert set(loaded) == fetched_paths
    for label, entries in (("stored", _file_entries(fixture.setup_url, fetched_paths)), ("loaded", loaded)):
        for path, entry in entries.items():
            assert (entry.get("cover_path"), entry.get("cover_revision")) == (str(fetched), fetched_revision), (
                f"{label} track {Path(path).name} after the scan published"
            )
            assert entry.get("cover_selection_provenance") != "explicit"
