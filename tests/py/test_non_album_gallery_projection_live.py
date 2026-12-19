"""Album projections must omit all known Loose Tracks exception types."""
import pytest
from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory


def _start_up_loose_tracks(fixture):
    """What the app's start-up owner does before any request: prepare the Loose Tracks store, which
    every loose-track read serves from (3c401fc4d: a request never builds it)."""
    from music_app.services.loose_track_store import LooseTrackStoreOwner

    assert LooseTrackStoreOwner(fixture.config).prepare_now() is None


@pytest.mark.parametrize("field,value,query,found", [
    ("year", 2001, "2001", True),
    ("artist", "Scan Artist", "Scan Artist", True),
    ("album_artist", "Scan Owner", "Scan Owner", True),
    ("album", "Scan Release", "Scan Release", True),
    ("album_artist", "Raw Artist", "Canonical Artist", True),
    # Loose search also matches an exact year, exception type or collection name.
    # A stored "non album rarity" is the "Non-album rarity" type; case does not matter.
    ("exception_type", "non album rarity", "non-album rarity", True),
    ("override", "Custom Collection", "Custom Collection", True),
    # Literal search: no typo matching.
    ("title", "Morning", "Mornng", False),
    ("exception_type", "non album rarity", "Non-album rarty", False),
])
def test_global_loose_track_search_keeps_persisted_field_matches(
    watcher_repair_inventory, field, value, query, found,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    track = fixture.entry("Generic/Folder/audio.flac", album="", exception="Interview")
    unrelated = fixture.entry("Generic/Other/unrelated.flac", album="", exception="Interview")
    fixture.seed(track, unrelated)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        if field == "override":
            connection.execute("""
                insert into library.exception_overrides(library_id, track_key, override_payload)
                select library_id, track_key, %s::jsonb from library.local_tracks where track_key = %s
            """, (Jsonb({"exception_type": value}), track["path"]))
        else:
            connection.execute("""
                update library.local_track_files set metadata = jsonb_set(
                  metadata, array['scan_cache','file_entry',%s], %s::jsonb)
                where private_path = %s
            """, (field, Jsonb(value), track["path"]))
    _start_up_loose_tracks(fixture)
    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    _, entries = repository._load_non_album_entries(
        view_state={"visible_library_categories": ["main_library"]},
        alias_to_canonical={"Raw Artist": "Canonical Artist"},
        canonical_to_aliases={"Canonical Artist": ["Raw Artist"]}, query=query,
        include_library_wide=True,
    )
    assert [entry["path"] for entry in entries] == ([track["path"]] if found else [])


@pytest.mark.parametrize("source, exception", [
    ("stored", "Interview"), ("stored", " non album rarity "),
    ("path_override", "INTERVIEW"), ("track_override", "Interview"),
    ("clear_null", "Interview"), ("clear_empty", "Interview"),
    ("stored", "Unknown exception"), ("path_override", "Unknown exception"),
])
def test_live_album_projections_keep_exceptions_only_in_loose_tracks(watcher_repair_inventory, source, exception):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    fixture = watcher_repair_inventory
    excluded = fixture.entry("Owner/Interview/interview.flac", album="Interview Album", exception=None)
    normal = fixture.entry("Owner/Normal/song.flac", album="Normal Album")
    mixed_normal = fixture.entry("Owner/Mixed/song.flac", album="Mixed Album")
    mixed_interview = fixture.entry("Owner/Mixed/interview.flac", album="Mixed Album", exception=None)
    fixture.seed(excluded, normal, mixed_normal, mixed_interview)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry,exception_type}', %s::jsonb) where private_path = %s", (Jsonb("Interview"), mixed_interview["path"]))
        if source in {"stored", "clear_null", "clear_empty"}:
            connection.execute("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry,exception_type}', %s::jsonb) where private_path = %s", (Jsonb(exception), excluded["path"]))
    if source != "stored":
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            track_id = connection.execute("select id from library.local_tracks where track_key = %s", (excluded["path"],)).fetchone()["id"]
            value = None if source == "clear_null" else "" if source == "clear_empty" else exception
            connection.execute("""insert into library.exception_overrides(library_id, track_key, track_id, override_payload)
                select library_id, %s, %s::bigint, %s::jsonb from library.local_tracks where id = %s""",
                ("owned-track-override" if source == "track_override" else excluded["path"], track_id if source == "track_override" else None, Jsonb({"exception_type": value}), track_id))
    _start_up_loose_tracks(fixture)
    repository = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    state = {"visible_library_categories": ["main_library", "new_arrivals", "hoard"]}
    ordinary_exception = source in {"clear_null", "clear_empty"} or exception == "Unknown exception"
    expected = {"owner::normal album", "owner::mixed album"} | ({"owner::interview album"} if ordinary_exception else set())
    # The tree's membership, as the gallery's owners publish it (the request-time sidebar reads are gone, audit
    # 2026-12-09 H2/H6).
    from music_app.services import library_browse_postgres as browse
    with repository._connect_to_database() as connection:
        membership = connection.execute(
            browse._root_gallery_membership_sql(), browse._root_sidebar_params(state)).fetchall()
        # A published page's rows, read by the page's album ids.
        page_rows = connection.execute(browse._root_gallery_page_rows_sql(), {
            **browse._root_sidebar_params(state),
            "gallery_album_ids": [row["album_id"] for row in membership if row.get("album_id") is not None],
        }).fetchall()
    assert {row["album_key"] for row in membership} == expected
    # The startup preview reads the scope's published membership (root-gallery-v7), as the route does once the
    # scope's header answers: publish this scope as its owners do.
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready
    ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect, view_state=state)
    surfaces = {
        "root page": page_rows,
        "startup": repository._load_root_startup_preview_rows(state, candidate_artists=["Owner"]),
        "selected": repository._load_selected_artist_preview_rows(["Owner"], state),
        "family": repository._load_artist_preview_rows(["Owner"], state),
        "search": repository._load_search_rows("Owner", state),
    }
    errors = []
    for name, rows in surfaces.items():
        actual = {row["album_key"] for row in rows}
        if actual != expected:
            errors.append(f"{name}: {actual} != {expected}")
        mixed = [row for row in rows if row["album_key"] == "owner::mixed album"]
        for row in mixed:
            if "track_count" in row and row["track_count"] != 1:
                errors.append(f"{name}: mixed track_count={row['track_count']}")
    assert not errors, "\n".join(errors)
    loose = repository._load_non_album_entries(view_state=state, alias_to_canonical={}, canonical_to_aliases={})
    assert any(entry.get("path") == mixed_interview["path"] for entry in loose), ([(entry.get("album"), entry.get("exception_type")) for entry in loose], errors)
    assert any(entry.get("path") == excluded["path"] for entry in loose) is (source not in {"clear_null", "clear_empty"} and not (source == "stored" and exception == "Unknown exception"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_track_files set metadata=jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb)")
        assert connection.execute("select bool_and(scan_cache_stale) as stale from library.local_track_files").fetchone()["stale"] is True
    missing = {row["album_key"] for row in repository._load_missing_album_rows()}
    if missing != expected:
        errors.append(f"missing: {missing} != {expected}")
    assert not errors, "\n".join(errors)
