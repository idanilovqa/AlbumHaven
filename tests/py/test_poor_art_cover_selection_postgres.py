from __future__ import annotations

import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services.library_browse_postgres import (
    PostgresLibraryBrowseRepository,
    _albums_with_poor_art_page_sql,
)
from tests.e2e.support import isolatedPostgres

# Owner (2026-11-29): after a quick or full rescan the cover pass searches albums with missing or poor art, a
# user-chosen cover included (suggestions only), and never an album with good art.
ALBUMS = {
    "no-cover": (None, {}),
    "poor-automatic": ("cover.jpg", {"local_cover_width": 600, "local_cover_height": 600}),
    "poor-user": ("cover.jpg", {"local_cover_width": 1400, "local_cover_height": 500,
                                "cover_selection_origin": "user"}),
    "size-unknown": ("cover.jpg", {}),
    "good-automatic": ("cover.jpg", {"local_cover_width": 1400, "local_cover_height": 1400}),
    "good-user": ("cover.jpg", {"local_cover_width": 1200, "local_cover_height": 3000,
                                "cover_selection_origin": "user"}),
}


@pytest.fixture
def poor_art_library():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "poor-art-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        root_id = connection.execute("""insert into library.library_roots
            (library_id,root_path,root_kind,is_active) values(%s,%s,'main_library',true) returning id""",
            (library_id, "/" + token)).fetchone()["id"]
        artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, token, token)).fetchone()["id"]
        for name, (cover, metadata) in ALBUMS.items():
            album_id = connection.execute("""insert into library.local_albums
                (library_id,artist_id,album_key,title,cover_path,metadata) values(%s,%s,%s,%s,%s,%s) returning id""",
                (library_id, artist_id, f"{token}::{name}", name, cover and f"/{token}/{name}/{cover}",
                 Jsonb(metadata))).fetchone()["id"]
            for index, stale in enumerate((False, True)):
                track_id = connection.execute("""insert into library.local_tracks
                    (library_id,album_id,artist_id,track_key,title) values(%s,%s,%s,%s,'Track') returning id""",
                    (library_id, album_id, artist_id, f"{token}::{name}::{index}")).fetchone()["id"]
                connection.execute("""insert into library.local_track_files
                    (track_id,library_root_id,private_path,metadata) values(%s,%s,%s,%s)""",
                    (track_id, root_id, f"/{token}/{name}/{index}.flac", Jsonb({"scan_cache": {"stale": stale}})))
    try:
        yield token, {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, runtime_url
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("""delete from library.local_track_files where library_root_id=%s""", (root_id,))
            connection.execute("""delete from library.local_tracks where artist_id=%s""", (artist_id,))
            connection.execute("""delete from library.local_albums where artist_id=%s""", (artist_id,))
            connection.execute("""delete from library.local_artists where id=%s""", (artist_id,))
            connection.execute("""delete from library.library_roots where id=%s""", (root_id,))


def _read_all_pages(config, token, limit):
    repository = PostgresLibraryBrowseRepository(config)
    found, after, pages = [], (-1, 0), 0
    while page := repository.albums_with_poor_art_page(minimum_edge=1200, after=after, limit=limit):
        pages += 1
        after = page[-1][0]
        found += [(position[0], key.split("::", 1)[1], paths) for position, key, paths in page
                  if key.startswith(token + "::")]
    return found, pages


def test_a_rescan_reads_every_album_with_missing_or_poor_art_and_none_with_good_art(poor_art_library):
    token, config, _runtime_url = poor_art_library

    found, _pages = _read_all_pages(config, token, limit=2)

    assert {name: paths for _edge, name, paths in found} == {
        name: {f"/{token}/{name}/0.flac"}
        for name in ("no-cover", "poor-automatic", "poor-user", "size-unknown")
    }, "good art is never searched; a stale file is not one of the album's tracks"
    edges = [edge for edge, _name, _paths in found]
    assert edges == [0, 0, 500, 600], "worst art first, through keyset pages of the index"


def test_the_poor_art_read_uses_the_min_edge_index(poor_art_library):
    _token, _config, runtime_url = poor_art_library
    with isolatedPostgres._connect(runtime_url) as connection:
        # A handful of fixture rows lets the planner prefer any index plus a Sort (or a bitmap scan, which
        # also needs one), whatever the statistics say. With those priced out, only an index that already
        # walks (library, shorter edge, id) in order can serve the keyset page: the 0311 index.
        for setting in ("enable_seqscan", "enable_sort", "enable_bitmapscan"):
            connection.execute(f"set local {setting} = off")
        plan = "\n".join(
            str(next(iter(row.values())))
            for row in connection.execute("explain " + _albums_with_poor_art_page_sql(), {
                "minimum_edge": 1200, "after_edge": -1, "after_id": 0, "limit": 25,
            })
        )
    assert "local_albums_cover_min_edge_idx" in plan, plan


def test_a_batch_read_aggregates_ignored_repairs_once_not_once_per_track(poor_art_library):
    """A rescan batch reads 25 albums' rows at once. Inlined, the ignored-repair rollup was rerun for every
    track row (140 s for one batch of the functional fixture); materialized it runs once."""
    from music_app.services.library_browse_postgres import _album_rows_by_track_paths_sql

    token, _config, runtime_url = poor_art_library
    paths = [f"/{token}/{name}/0.flac" for name in ALBUMS]
    with isolatedPostgres._connect(runtime_url) as connection:
        plan = "\n".join(
            str(next(iter(row.values())))
            for row in connection.execute("explain " + _album_rows_by_track_paths_sql(), {"track_paths": paths})
        )
    assert "CTE ignored_repair_rollup" in plan, plan
