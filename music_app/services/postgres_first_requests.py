"""The reads a request runs first after a start, run on every warm pool connection before any request.

A fresh Postgres backend loads its catalog and statistics while it plans its first statements (0.4-2.7 s for
the search query), so each warm connection runs the selected-artist, search and Cover Look Up reads once,
through the same repositories, with values that match nothing. The pool runs them read-only, one connection
at a time and never beside a request. What the first page and the first artist read comes first, in every pool.
The plans of the search and Album Details statements, which stay on the connection, are made after that, each on
its own; a search or an album opened before then plans for itself.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from pathlib import Path

_LOGGER = logging.getLogger(__name__)
# No library holds this path, folder, task, reference or artist.
_NO_PATH = "/album-haven-warm-up/none"
_NO_REFERENCE = "AlbumHavenWarmUpNone00"
_NO_MATCH_QUERY = "albumhavenwarmupnone"
# No artist has this name; it asks for both label reads: a Latin form and the artists of a "(qualifier)" name.
_NO_ARTIST_LABEL = "\u05d0 albumhavenwarmupnone (none)"


def first_request_warmers(config: Mapping[str, object]) -> dict[str, Callable[[Callable[..., object]], None]]:
    """Per pool workload: the warm-up `postgres_connections.prewarm_connection_pool` runs on its connections."""
    return {
        "browse": lambda connect: _run((*_page_reads(config, connect), *_browse_reads(config, connect))),
        "default": lambda connect: _run(_cover_lookup_reads(config, connect)),
        "cover-references": lambda connect: _run(_cover_reference_reads(config, connect)),
        "cover_inventory": lambda connect: _run(_cover_inventory_reads(config, connect)),
        "track-references": lambda connect: _run(_track_reference_reads(config, connect)),
        "save": lambda connect: _run(_save_reads(config, connect)),
    }


def later_request_warmers(
    config: Mapping[str, object],
) -> dict[str, tuple[Callable[[Callable[..., object]], None], ...]]:
    """Per pool workload: what its connections run once every pool is warm for the first page, a step at a time."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository as Repository

    def planned(plan):
        return lambda connect: _run((lambda: plan(Repository(config, connect=connect)),))

    return {
        "browse": (planned(Repository.plan_search_statements), planned(Repository.plan_album_tracks_statement),
                   planned(Repository.plan_album_detail_statements)),
        # A page's added reads come here only when every gallery connection is lent.
        "default": (lambda connect: _run(_page_reads(config, connect)),),
    }


def _run(reads) -> None:
    # One read failing (a projection still being prepared) never skips the others.
    for read in reads:
        try:
            read()
        except Exception as error:
            _LOGGER.debug("Postgres first-request warm-up read failed: %s", error)


def _browse_reads(config, connect):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(config, connect=connect)
    # Only reads that match nothing: Cover Look Up's track cover states, a selected artist's page and a search.
    # Never the root gallery page or the whole artist sidebar, which are real work on a large library (11-28).
    return (
        lambda: repository.build_cover_state_entries_by_paths({_NO_PATH}),
        lambda: repository.build_selected_artist_payload(
            query_params={"artist": _NO_MATCH_QUERY, "payload_tier": "gallery_summary"},
        ),
        lambda: repository.build_search_payload(query_params={"q": _NO_MATCH_QUERY}),
        # A save's album lookups.
        lambda: repository.build_album_payloads_by_track_paths({_NO_PATH}),
    )


def _cover_lookup_reads(config, connect):
    from music_app.services.album_cover_candidate_snapshots_postgres import AlbumCoverCandidateSnapshotRepository
    from music_app.services.album_identity_lineage_postgres import AlbumIdentityLineageRepository
    from music_app.services.cover_lookup_tasks_postgres import CoverLookupTasksPostgresAdapter

    snapshots = AlbumCoverCandidateSnapshotRepository(config, connect=connect)
    return (
        lambda: CoverLookupTasksPostgresAdapter(config, connect=connect).load_notification(_NO_REFERENCE),
        lambda: snapshots.resolve_album_id_for_track_paths(track_paths={_NO_PATH}),
        lambda: snapshots.get_for_album_context(album_id=0),
        lambda: AlbumIdentityLineageRepository(config, connect=connect).resolve(
            album_id=0, album_key=_NO_PATH, track_paths={_NO_PATH},
        ),
    )


def _page_reads(config, connect):
    from music_app.services.artist_labels import attach_artist_labels
    from music_app.services.musicbrainz_correction_display import project_correction_display

    # What every gallery page adds to its albums and artists after it is built: the stored corrections its cards
    # show and its artists' labels. An idle gallery connection serves them, else a request connection.
    return (
        lambda: project_correction_display(
            config, {"key": _NO_PATH, "name": _NO_MATCH_QUERY, "album_artist": _NO_MATCH_QUERY}, connect=connect,
        ),
        lambda: attach_artist_labels(config, {"artist": _NO_ARTIST_LABEL}, connect=connect),
    )


def _cover_reference_reads(config, connect):
    from music_app.services.cover_references import CoverReferenceStore

    # Browse-only, so naming the path reads and never mints.
    store = CoverReferenceStore({**config, "SHARED_LIBRARY_BROWSE_ONLY": True}, connect=connect, cache_size=0)
    return (
        lambda: store.references_for(0, {_NO_PATH: "cover"}),
        lambda: store.paths_for(0, [_NO_REFERENCE]),
    )


def _track_reference_reads(config, connect):
    from music_app.services.track_references import TrackReferenceStore

    # Browse-only, so naming the path reads and never mints.
    store = TrackReferenceStore({**config, "SHARED_LIBRARY_BROWSE_ONLY": True}, connect=connect)
    return (lambda: store.references_for(0, {_NO_PATH}),)


def _save_reads(config, connect):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    # A title edit's validation: the track and file reads every save validates and then writes through.
    entry = {"path": _NO_PATH, "title": _NO_MATCH_QUERY}
    return (lambda: PostgresScanCacheAdapter(config, connect=connect).validate_structural_tag_edit(
        changed_paths={_NO_PATH}, previous_file_entries={_NO_PATH: entry},
        updated_file_entries={_NO_PATH: {**entry, "title": f"{_NO_MATCH_QUERY} edited"}},
        changed_field_names={"title"},
    ),)


def _cover_inventory_reads(config, connect):
    from music_app.services.library_roots import configured_library_root_paths_snapshot
    from music_app.services.local_cover_inventory import LocalCoverInventoryRepository

    repository = LocalCoverInventoryRepository(config, connect=connect)

    def folder_inventory():
        # Only a folder below a configured root is read.
        for root in configured_library_root_paths_snapshot(config)[:1]:
            repository.get(Path(root) / "album-haven-warm-up-none")

    return (lambda: repository.root_for_tracks({_NO_PATH}), folder_inventory)
