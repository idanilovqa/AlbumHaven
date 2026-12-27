"""U6.3b: a Full Rescan's relation publication writes only the rows that changed.

`save_snapshot(rebuild_relation_projection=True)` computes the relation projection in full and writes each of
its seven tables as a diff. The diff from empty tables is the full rebuild, so the oracle runs in the same
database: after each diffed publication a savepoint deletes the library's rows from the seven tables, reruns
the same publication, and must find the same rows (ids and the per-row "last written" stamps excluded).
Randomized edit sequences, with keyed watcher publications interleaved so that diffs also start from
keyed-written state, drive it. A rescan that changes nothing must write or delete no row of any of the seven
tables: every row keeps its row version (`xmin`).

Without the isolated database these tests fail rather than skip.
"""

from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres

_ROOT_ID = "relation-diff-main"
# 120 diffed publications, checked against the rebuild after every step. Each case stays well under PR
# Gates' 60 s faulthandler watchdog (about 2 s a step there): a watchdog dump of a running Windows process
# can itself crash it with an access violation, which lost a whole Python shard (run 47677100665).
_SEEDS = (11, 23, 47, 59, 71, 83)
_STEPS = 20
_ALBUMS = 200

# The seven tables a full relation publication writes, with what identifies a row's content: the
# surrogate `id` and the per-row "last written" stamps are not part of it.
_PUBLISHED_TABLES = {
    "library.local_relation_album_facts":
        "album_id, album_key, source_rows, connection_keys, low_value_keys, low_value_artists",
    "library.local_relation_projection_entries":
        "section, entry_key, payload, sort_key, artist_names, connection_keys, low_value_keys",
    "library.local_relation_compatibility_entries":
        "section, entry_key, payload, sort_key, artist_names, connection_keys, low_value_keys",
    "library.local_artist_search_projection_current_entries":
        "normalized_artist_key, canonical_artist_name, builder_version",
    "library.local_artist_search_projection":
        "normalized_artist_key, canonical_artist_name, builder_version",
    "library.local_artist_family_links_current":
        "artist_id, related_artist_id, relationship_weight, source_family, source_ref,"
        " metadata - 'relations_last_built' as metadata",
    "library.local_artist_family_links":
        "artist_id, related_artist_id, relationship_weight, source_family, source_ref,"
        " metadata - 'relations_last_built' as metadata",
}

_ARTISTS = [f"Artist {index:02d}" for index in range(24)]
_FAMILIES = ["Family North", "Family South", "Family East"]


class RelationLibrary:
    """A migrated isolated library whose albums a seeded random walk edits."""

    def __init__(self, runtime_url: str, music_root: Path, seed: int):
        from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

        self.random = random.Random(seed)
        self.music_root = music_root
        self.root = {"id": _ROOT_ID, "path": str(music_root), "layout_mode": "artist", "category": "main_library_roots"}
        self.config = {
            "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, "MUSIC_DIR": str(music_root), "APP_NAME": "Album Haven",
            "SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": {".jpg"},
        }
        self.adapter = PostgresScanCacheAdapter(self.config, connect=isolatedPostgres._connect)
        self.albums: dict[int, dict[str, object]] = {}
        self.next_album = 0
        self.edits = 0

    # The model: an album is its folder, title, album artist and per-track artists.
    def add_album(self, **overrides) -> int:
        artist = self.random.choice(_ARTISTS)
        family = self.random.choice([None, None, *_FAMILIES])
        album = {
            "folder": [family, artist] if family else [artist],
            "title": f"Record {self.next_album:04d}",
            "album_artist": artist,
            "track_artists": [artist, artist],
            **overrides,
        }
        self.albums[self.next_album] = album
        self.next_album += 1
        return self.next_album - 1

    def file_cache(self) -> dict[str, dict[str, object]]:
        entries = {}
        for album_id, album in self.albums.items():
            for number, artist in enumerate(album["track_artists"], start=1):
                path = self.music_root.joinpath(*album["folder"], f"{album['title']} [{album_id}]", f"{number:02d}.flac")
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"media fixture")
                entries[str(path)] = {
                    "path": str(path), "mtime": 1_720_000_000.0 + self.edits, "size": 13,
                    "album": album["title"], "album_artist": album["album_artist"], "artist": artist,
                    "title": album.get("track_title", f"Track {number:02d}"), "track_number": number,
                    "disc_number": album.get("discs", {}).get(number, 1), "duration_seconds": album.get("seconds", 60),
                    "year": album.get("year", 2026), "edition": "", "album_rating": 0,
                    "library_root_id": _ROOT_ID, "library_root_category": "main_library", "exception_type": None,
                }
        return entries

    def full_rescan(self) -> object:
        return self.adapter.save_snapshot(
            self.file_cache(), "relation-diff", time.time(), observed_library_root_ids={_ROOT_ID},
            rebuild_relation_projection=True,
        )

    # One random edit of the kinds a Full Rescan publishes.
    def edit(self) -> str:
        self.edits += 1
        album_id = self.random.choice(sorted(self.albums))
        album = self.albums[album_id]
        kind = self.random.choice([
            "retitle_track", "typo_fold", "alias_join", "alias_split", "collaboration", "compilation",
            "unknown", "move_folder", "add_album", "delete_album", "stray_duplicate", "remove_duplicate",
            "featured_artist",
        ])
        artist = str(album["album_artist"])
        if kind == "retitle_track":
            album["track_title"] = f"Edit {self.edits:04d}"
        elif kind == "typo_fold":
            # A case and accent variant folds into the same artist key.
            variant = artist.upper() if artist != artist.upper() else artist.title()
            album["album_artist"] = variant
            album["track_artists"] = [variant for _ in album["track_artists"]]
        elif kind == "alias_join":
            other = self.random.choice(_ARTISTS)
            album["track_artists"] = [artist, f"{artist} & {other}"]
        elif kind == "alias_split":
            album["track_artists"] = [artist for _ in album["track_artists"]]
        elif kind == "collaboration":
            other = self.random.choice(_ARTISTS)
            album["album_artist"] = f"{artist} & {other}"
            album["track_artists"] = [album["album_artist"] for _ in album["track_artists"]]
        elif kind == "compilation":
            album["album_artist"] = "Various Artists"
            album["track_artists"] = self.random.sample(_ARTISTS, len(album["track_artists"]))
        elif kind == "unknown":
            album["album_artist"] = "Unknown Artist"
            album["track_artists"] = ["Unknown Artist" for _ in album["track_artists"]]
        elif kind == "move_folder":
            family = self.random.choice([None, *_FAMILIES])
            target = self.random.choice(_ARTISTS)
            album["folder"] = [family, target] if family else [target]
        elif kind == "add_album":
            self.add_album()
        elif kind == "delete_album" and len(self.albums) > 1:
            del self.albums[album_id]
        elif kind == "stray_duplicate":
            folder = [*album["folder"][:-1], self.random.choice(_ARTISTS)]
            self.add_album(**{**album, "folder": folder, "track_artists": list(album["track_artists"])})
        elif kind == "remove_duplicate":
            twins = [other for other, value in self.albums.items()
                     if other != album_id and value["title"] == album["title"]]
            if twins:
                del self.albums[twins[0]]
        elif kind == "featured_artist":
            other = self.random.choice(_ARTISTS)
            album["track_artists"] = [f"{artist} feat. {other}", *album["track_artists"][1:]]
        return kind

    def watcher_publication(self) -> None:
        """A keyed watcher pass over one album's changed tracks, then the keyed relation publication it queues."""
        from music_app.services.gallery_projection_postgres import drain_journaled_relations
        from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

        before = self.file_cache()
        album = self.albums[self.random.choice(sorted(self.albums))]
        album["album_artist"] = self.random.choice(_ARTISTS)
        album["track_artists"] = [album["album_artist"] for _ in album["track_artists"]]
        after = self.file_cache()
        changed = [path for path, entry in after.items() if before.get(path) != entry]
        TargetedLibraryReconciler(
            self.config, repository=self.adapter, root_definitions=[self.root],
            metadata_reader=lambda path: after[str(path)], wait=lambda _seconds: None,
        ).reconcile(SimpleNamespace(
            root_id=_ROOT_ID, paths=tuple(Path(path) for path in changed),
            deleted_paths=(), deleted_subtrees=(), moves=(),
        ))
        drain_journaled_relations(self.config, connect=isolatedPostgres._connect)


def _canonical(value):
    """Unordered member lists compare as sets, as `_relation_views_equal` does; everything else exactly."""
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        items = [_canonical(item) for item in value]
        return sorted(items) if all(isinstance(item, str) for item in items) else items
    return value


def _published_rows(connection) -> dict[str, list]:
    return {
        table: sorted(
            json.dumps(_canonical(dict(row)), sort_keys=True, default=str)
            for row in connection.execute(
                f"""select {columns} from {table}
                where library_id = (select id from library.libraries where library_kind = 'local')"""
            ).fetchall()
        )
        for table, columns in _PUBLISHED_TABLES.items()
    }


def _rebuilt_from_empty(setup_url: str, config) -> dict[str, list]:
    """The same publication, run in a rolled-back savepoint over emptied tables: the full rebuild."""
    from music_app.services.artist_family_postgres import replace_artist_family_projection_in_transaction
    from music_app.services.cache import deserialize_relation_views, serialize_relation_views
    from music_app.services.relation_projection_postgres import (
        build_relation_views_from_postgres_rows, load_relation_source_rows_sql,
        replace_artist_search_projection_in_transaction,
    )
    from music_app.services.scoped_relation_projection import replace_scoped_relation_projection

    with isolatedPostgres._connect(setup_url) as connection:
        try:
            published = connection.execute(
                """select metadata #> '{scan_cache,relation_projection}' as metadata,
                  (metadata #>> '{scan_cache,relations_last_built}')::double precision as stamp
                from library.libraries where library_kind = 'local'"""
            ).fetchone()
            for table in _PUBLISHED_TABLES:
                connection.execute(
                    f"delete from {table} where library_id = (select id from library.libraries where library_kind = 'local')"
                )
            rows = list(connection.execute(load_relation_source_rows_sql()).fetchall())
            payload = serialize_relation_views(build_relation_views_from_postgres_rows(config, rows))
            replace_artist_family_projection_in_transaction(connection, payload, relations_last_built=published["stamp"])
            replace_artist_search_projection_in_transaction(
                connection, payload, metadata=published["metadata"], relations_last_built=published["stamp"])
            replace_scoped_relation_projection(
                connection, rows, deserialize_relation_views(payload),
                metadata=published["metadata"], relations_last_built=published["stamp"])
            return _published_rows(connection)
        finally:
            connection.rollback()


@pytest.fixture
def isolated_library(tmp_path):
    from music_app.services import gallery_projection_postgres, scoped_relation_projection
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    if not (os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV) and os.environ.get(isolatedPostgres.RUNTIME_DATABASE_ENV)):
        pytest.fail(
            "These contracts need their own isolated Postgres database: set "
            f"{isolatedPostgres.SETUP_DATABASE_ENV} and {isolatedPostgres.RUNTIME_DATABASE_ENV}.",
            pytrace=False,
        )
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    patches = pytest.MonkeyPatch()
    # Queued publications run where a step asks for them instead.
    patches.setattr(gallery_projection_postgres, "_queue", lambda *_a, **_k: None)
    # A few rows a page, so that 200 albums cross many pages.
    patches.setattr(scoped_relation_projection, "_PAGE_ROWS", 7)
    patches.setattr(gallery_projection_postgres, "_MEMBERSHIP_PAGE_ROWS", 7)

    def build(seed: int) -> RelationLibrary:
        library = RelationLibrary(runtime_url, tmp_path / f"music-{seed}", seed)
        PostgresLibraryRootSettingsStore(library.config).save_settings(
            {"main_library_roots": [library.root], "hoarding_library_roots": [], "new_arrivals_roots": []}
        )
        return library

    try:
        yield setup_url, build
    finally:
        patches.undo()
        isolatedPostgres.reset_application_tables(setup_url)


@pytest.mark.parametrize("seed", _SEEDS)
def test_diffed_full_rescan_equals_the_full_rebuild_over_random_edits(isolated_library, seed):
    setup_url, build = isolated_library
    library = build(seed)
    for _ in range(_ALBUMS):
        library.add_album()
    library.full_rescan()
    for step in range(_STEPS):
        kind = library.edit()
        if library.random.random() < 0.3:
            library.watcher_publication()
            kind += " after a keyed watcher publication"
        library.full_rescan()
        with isolatedPostgres._connect(setup_url) as connection:
            diffed = _published_rows(connection)
        rebuilt = _rebuilt_from_empty(setup_url, library.config)
        mismatched = [table for table in _PUBLISHED_TABLES if diffed[table] != rebuilt[table]]
        assert not mismatched, f"seed {seed}, step {step} ({kind}): the diff differs from the rebuild in {mismatched}"


def _row_versions(setup_url: str) -> dict[str, set[tuple[str, str]]]:
    """Each published row's primary key and row version: a write or a delete changes the set."""
    with isolatedPostgres._connect(setup_url) as connection:
        return {
            table: {
                (str(row["key"]), str(row["xmin"]))
                for row in connection.execute(
                    f"""select xmin::text as xmin, row({key})::text as key
                    from {table}
                    where library_id = (select id from library.libraries where library_kind = 'local')"""
                ).fetchall()
            }
            for table, key in _ROW_KEYS.items()
        }


_ROW_KEYS = {
    "library.local_relation_album_facts": "album_id",
    "library.local_relation_projection_entries": "section, entry_key",
    "library.local_relation_compatibility_entries": "section, entry_key",
    "library.local_artist_search_projection_current_entries": "normalized_artist_key",
    "library.local_artist_search_projection": "normalized_artist_key",
    "library.local_artist_family_links_current": "artist_id, related_artist_id, relationship_weight, source_family",
    "library.local_artist_family_links": "artist_id, related_artist_id, relationship_weight, source_family",
}


def test_unchanged_full_rescan_writes_no_published_row(isolated_library):
    """Idempotence: a rescan that changes nothing writes or deletes no row of the seven tables. It also
    catches builder output that is not deterministic."""
    setup_url, build = isolated_library
    library = build(_SEEDS[0])
    for _ in range(_ALBUMS):
        library.add_album()
    for _ in range(12):
        library.edit()
    library.full_rescan()
    before = _row_versions(setup_url)
    assert all(before.values()), "every published table needs rows for this case to prove anything"
    library.full_rescan()
    after = _row_versions(setup_url)
    rewritten = {table: len(before[table] ^ after[table]) for table in _ROW_KEYS if before[table] != after[table]}
    assert not rewritten, f"an unchanged Full Rescan wrote or deleted published rows: {rewritten}"


# What a gallery scope holds. A tree block is a position, not content: a patched scope may cut its blocks elsewhere,
# but every artist keeps the rank a page reads through them.
_GALLERY_TABLES = {
    "library.gallery_membership_entries":
        "scope_key, artist_id, album_key, artist_sort, artist_display, album_year, album_sort, payload",
    "library.gallery_membership_artists":
        "scope_key, artist_id, artist_sort, artist_name, artist_display, occurrence_count",
    "library.gallery_membership_headers":
        "scope_key, album_count, occurrence_count, artist_count",
}


def _gallery_rows(setup_url: str) -> dict[str, list]:
    reads = {table: f"select {columns} from {table}" for table, columns in _GALLERY_TABLES.items()}
    reads["the artists' ranks"] = """select artist.scope_key, artist.artist_id, tree.rank
        from library.gallery_membership_artists artist cross join lateral
          library.gallery_artist_tree_rank(artist.library_id, artist.scope_key, artist.artist_id) tree"""
    with isolatedPostgres._connect(setup_url) as connection:
        return {
            name: sorted(json.dumps(dict(row), sort_keys=True, default=str)
                         for row in connection.execute(read).fetchall())
            for name, read in reads.items()
        }


def _build_missing_gallery_scopes(library) -> None:
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready

    ensure_gallery_projection_ready(library.config, connect=isolatedPostgres._connect)


def _membership_versions(setup_url: str) -> dict[tuple[str, str, str], str]:
    with isolatedPostgres._connect(setup_url) as connection:
        return {
            (row["scope_key"], row["artist_id"], row["album_key"]): row["xmin"]
            for row in connection.execute("""select scope_key, artist_id, album_key, xmin::text as xmin
                from library.gallery_membership_entries""").fetchall()
        }


def _add_albums_of_every_kind(library) -> None:
    """Values that could read back from the database as another type or spelling than they were written with."""
    library.add_album(year=None)
    library.add_album(year="1987", title="A Year As Text")
    library.add_album(title="Two Discs", track_artists=["Artist 01"] * 4, discs={3: 2, 4: 2}, seconds=61.25)
    library.add_album(title="Several Artists", album_artist="Various Artists",
                      track_artists=["Artist 02", "Artist 03 feat. Artist 04", "Artist 05 & Artist 06"])
    library.add_album(title="\u201cAccents\u201d \u00c9t\u00e9", album_artist="Bj\u00f6rk \u00c9l\u00e8ve",
                      track_artists=["Bj\u00f6rk \u00c9l\u00e8ve"] * 2)
    library.add_album(title="Unknown", album_artist="", track_artists=["", ""])
    library.add_album(title="Goes Missing")


def test_a_rescan_that_changes_nothing_moves_every_scope_to_the_current_generation(isolated_library):
    setup_url, build = isolated_library
    library = build(_SEEDS[0])
    for _ in range(20):
        library.add_album()
    library.full_rescan()
    _build_missing_gallery_scopes(library)
    before = _membership_versions(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.gallery_projection_state set generation = generation + 1")
        connection.commit()
    library.full_rescan()
    assert _membership_versions(setup_url) == before
    with isolatedPostgres._connect(setup_url) as connection:
        behind = connection.execute("""select count(*) as headers, count(*) filter (
              where header.source_generation <> state.generation) as behind
            from library.gallery_membership_headers header
            join library.gallery_projection_state state using (library_id)""").fetchone()
    assert behind["headers"] and behind["behind"] == 0, behind


def test_a_rescan_repairs_an_artist_whose_stored_count_drifted(isolated_library):
    """No album changed: only the artists' own rows are wrong, one count and one row that is gone."""
    setup_url, build = isolated_library
    library = build(_SEEDS[0])
    for _ in range(40):
        library.add_album()
    library.full_rescan()
    _build_missing_gallery_scopes(library)
    table = "library.gallery_membership_artists"
    right = _gallery_rows(setup_url)[table]
    with isolatedPostgres._connect(setup_url) as connection:
        for change, position in ((f"update {table} set occurrence_count = occurrence_count + 5", 0),
                                 (f"delete from {table}", 1)):
            connection.execute(f"""{change} where (scope_key, artist_id) in (select scope_key, artist_id from (
                select scope_key, artist_id, row_number() over (partition by scope_key order by artist_id) as position
                from {table}) numbered where position = {position + 1})""")
        connection.commit()
    assert _gallery_rows(setup_url)[table] != right
    library.full_rescan()
    assert _gallery_rows(setup_url)[table] == right


def test_a_rescan_repairs_wrong_counts_beside_a_changed_album_and_moves_the_generation_once(isolated_library, caplog):
    """A repair hands its albums over twice, first to go and then to come back, in the publication of the changed one."""
    setup_url, build = isolated_library
    library = build(_SEEDS[0])
    for _ in range(60):
        library.add_album()
    library.full_rescan()
    _build_missing_gallery_scopes(library)

    def generation():
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute("select generation from library.gallery_projection_state").fetchone()["generation"]

    def rescan_with_a_changed_album(number):
        artist = library.albums[number]["album_artist"]
        library.albums[number].update(album_artist="An Artist Of Its Own", track_artists=["An Artist Of Its Own"] * 2)
        library.edits += 1
        before = generation()
        library.full_rescan()
        return artist, generation() - before

    _artist, moved = rescan_with_a_changed_album(0)
    # One of the wrong counts is the changed album's own artist, the other one's albums stay as they are.
    wrong = {library.albums[1]["album_artist"]}
    wrong.add(next(album["album_artist"] for album in library.albums.values()
                   if album["album_artist"] not in {*wrong, "An Artist Of Its Own"}))
    with isolatedPostgres._connect(setup_url) as connection:
        planted = connection.execute("""update library.gallery_membership_artists
            set occurrence_count = occurrence_count + 5 where artist_name = any(%s)""", (sorted(wrong),)).rowcount
        connection.commit()
    assert planted >= 2
    caplog.clear()
    assert rescan_with_a_changed_album(1)[1] == moved
    assert "2 artists were counted wrong and are written again" in caplog.text
    with isolatedPostgres._connect(setup_url) as connection:
        totals = connection.execute("""select header.artist_count, header.occurrence_count,
              header.source_generation = state.generation as current,
              (select count(*) from library.gallery_membership_artists artist
                where (artist.library_id, artist.scope_key) = (header.library_id, header.scope_key)) as artists,
              (select count(*) from library.gallery_membership_entries entry
                where (entry.library_id, entry.scope_key) = (header.library_id, header.scope_key)) as memberships,
              (select coalesce(sum(block.artist_count), 0) from library.gallery_artist_tree_blocks block
                where (block.library_id, block.scope_key) = (header.library_id, header.scope_key)) as in_blocks,
              (select coalesce(sum(upper.artist_count), 0) from library.gallery_artist_tree_upper_blocks upper
                where (upper.library_id, upper.scope_key) = (header.library_id, header.scope_key)) as in_upper_blocks
            from library.gallery_membership_headers header
            join library.gallery_projection_state state using (library_id)""").fetchall()
    assert any(scope["artists"] for scope in totals)
    for scope in totals:
        assert scope["current"], scope
        assert scope["artist_count"] == scope["artists"] == scope["in_blocks"] == scope["in_upper_blocks"], scope
        assert scope["occurrence_count"] == scope["memberships"], scope
    _assert_gallery_equals_a_rebuild(library, setup_url, "wrong counts beside a changed album")


def test_a_rescan_logs_an_artist_left_over_without_any_membership(isolated_library, caplog):
    """The gallery function never removed such a row, whether it was handed one album or all of them."""
    setup_url, build = isolated_library
    library = build(_SEEDS[0])
    for _ in range(20):
        library.add_album()
    library.full_rescan()
    _build_missing_gallery_scopes(library)
    library.full_rescan()
    assert "without a membership" not in caplog.text, "a sound gallery was reported"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("""insert into library.gallery_membership_artists
              (library_id, scope_key, artist_id, artist_sort, artist_name, artist_display, occurrence_count)
            select library_id, scope_key, 'left over', array['left over'], 'Left Over', 'Left Over', 1
            from library.gallery_membership_headers order by scope_key limit 1""")
        connection.commit()
    library.full_rescan()
    assert "Not repaired: 1 artists without a membership" in caplog.text


def test_membership_pages_read_the_keys_index(isolated_library):
    """20,000 memberships in one scope, analysed: every page reads one range of the primary key, no longer than a page."""
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services.keyset_pages import pages_by_key

    setup_url, build = isolated_library
    library = build(_SEEDS[0])
    library.add_album()
    library.full_rescan()
    _build_missing_gallery_scopes(library)
    statements = []

    class Recording:
        def execute(self, sql, params):
            statements.append((sql, params))
            return connection.execute(sql, params)

    with isolatedPostgres._connect(setup_url) as connection:
        header = connection.execute("select library_id, scope_key from library.gallery_membership_headers limit 1").fetchone()
        connection.execute("""insert into library.gallery_membership_entries
            select %(library_id)s, %(scope_key)s, 'artist ' || number / 3, 'album ' || number, array['a'], 'a', 2000, 'a', '{}'
            from generate_series(1, 20000) number""", header)
        connection.execute("analyze library.gallery_membership_entries")
        pages = pages_by_key(Recording(), "library.gallery_membership_entries", dict(header),
                             gallery._MEMBERSHIP_KEY, 1000, gallery._MEMBERSHIP_COLUMNS)
        assert sum(len(page) for page in pages) >= 20_000
        plans = [next(iter(connection.execute("explain (analyze, format json) " + sql, params).fetchone().values()))
                 for sql, params in statements]
        connection.rollback()

    def nodes(plan):
        yield plan
        for child in plan.get("Plans", ()):
            yield from nodes(child)

    reads = [[node for node in nodes(plan[0]["Plan"]) if "Relation Name" in node or "Index Name" in node] for plan in plans]
    shapes = [[(node["Node Type"], node["Actual Rows"], node.get("Rows Removed by Filter", 0)) for node in page]
              for page in reads]
    print("each page's reads:", *shapes, sep="\n")
    assert len(plans) >= 20
    for page, shape in zip(reads, shapes):
        assert {node["Index Name"] for node in page if "Index Name" in node} == {"gallery_membership_entries_pkey"}, shape
        assert all(rows + removed <= 1000 for _node, rows, removed in shape), shape
    condition = next(node["Index Cond"] for node in reads[1] if "Index Cond" in node)
    assert all(name in condition for name in ("library_id", "scope_key", "artist_id", "album_key")), condition


def test_a_full_rescan_rewrites_only_the_changed_albums_gallery_rows(isolated_library):
    """One changed album made every scope that shows it rewrite all of its rows, under the inventory lock."""
    setup_url, build = isolated_library
    library = build(_SEEDS[0])
    for _ in range(_ALBUMS):
        library.add_album()
    _add_albums_of_every_kind(library)
    library.full_rescan()
    del library.albums[max(library.albums)]  # its files are gone: a missing album
    library.edits += 1
    library.full_rescan()
    _build_missing_gallery_scopes(library)
    before = _membership_versions(setup_url)
    assert len({album_key for _scope, _artist, album_key in before}) > 100, "the gallery scopes hold too few albums"

    library.full_rescan()
    assert _membership_versions(setup_url) == before, "a rescan that changed nothing rewrote gallery rows"

    album = library.albums[0]
    album["album_artist"] = next(name for name in _ARTISTS if name != album["album_artist"])
    album["track_artists"] = [album["album_artist"] for _ in album["track_artists"]]
    library.edits += 1
    library.full_rescan()
    after = _membership_versions(setup_url)
    rewritten = {key[2] for key, _version in set(before.items()) ^ set(after.items())}
    assert rewritten, "the changed album did not reach the gallery"
    assert len(rewritten) <= 2, f"one changed album rewrote the gallery rows of {len(rewritten)} albums"


def _assert_gallery_equals_a_rebuild(library, setup_url: str, label: str) -> None:
    patched = _gallery_rows(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.gallery_membership_headers")
        connection.commit()
    _build_missing_gallery_scopes(library)
    rebuilt = _gallery_rows(setup_url)
    assert all(rebuilt.values()), "every gallery table needs rows for this case to prove anything"
    mismatched = [name for name in rebuilt if patched[name] != rebuilt[name]]
    assert not mismatched, f"{label}: the rescans' gallery differs from a rebuild in {mismatched}"


@pytest.mark.parametrize("seed", _SEEDS[:3])
def test_gallery_scopes_after_rescans_equal_a_rebuild_over_random_edits(isolated_library, seed):
    setup_url, build = isolated_library
    library = build(seed)
    for _ in range(_ALBUMS):
        library.add_album()
    library.full_rescan()
    _build_missing_gallery_scopes(library)
    for _ in range(_STEPS // 2):
        library.edit()
        library.full_rescan()
    _assert_gallery_equals_a_rebuild(library, setup_url, f"seed {seed}")


def test_gallery_scopes_equal_a_rebuild_after_one_album_changed_was_added_or_was_removed(isolated_library):
    setup_url, build = isolated_library
    library = build(_SEEDS[0])
    for _ in range(_ALBUMS):
        library.add_album()
    library.full_rescan()
    _build_missing_gallery_scopes(library)

    def change():
        library.albums[0].update(album_artist="An Artist Of Its Own", track_artists=["An Artist Of Its Own"] * 2)

    def add():
        library.add_album(album_artist="Zoe Added", track_artists=["Zoe Added"] * 2)

    def remove():
        del library.albums[1]

    for step in (change, add, remove):
        before = _membership_versions(setup_url)
        library.edits += 1
        step()
        library.full_rescan()
        assert _membership_versions(setup_url) != before, f"{step.__name__}: the album did not reach the gallery"
        _assert_gallery_equals_a_rebuild(library, setup_url, f"one album, {step.__name__}")
