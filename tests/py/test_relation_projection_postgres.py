from __future__ import annotations

from copy import deepcopy
from threading import Event, Thread

import pytest

from music_app.services import artist_family_postgres, relation_projection_postgres as projection
from music_app.services.library_inventory_postgres import local_inventory_identity_key


def test_relation_projection_cancels_active_source_query_without_persisting_failure():
    cancel_requested = Event()
    source_started = Event()
    source_cancelled = Event()
    errors = []
    connections = []

    class ReadyCheckConnection:
        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc, _traceback):
            return False

        def execute(self, _sql, _params=None):
            return _Cursor([{}])

    class BlockingSourceConnection:
        def execute(self, _sql, _params=None):
            source_started.set()
            assert source_cancelled.wait(timeout=5)
            raise RuntimeError("query cancelled")

        def cancel(self):
            source_cancelled.set()

        def close(self):
            return None

    def connect(_database_url):
        connection = (
            ReadyCheckConnection()
            if not connections
            else BlockingSourceConnection()
        )
        connections.append(connection)
        return connection

    def ensure_ready():
        try:
            projection.ensure_relation_projection_ready(
                _config(),
                connect=connect,
                cancel_requested=cancel_requested,
            )
        except BaseException as exc:
            errors.append(exc)

    worker = Thread(target=ensure_ready, daemon=True)
    worker.start()
    assert source_started.wait(timeout=2)

    cancel_requested.set()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert source_cancelled.is_set()
    assert len(connections) == 2
    assert len(errors) == 1
    assert isinstance(errors[0], InterruptedError)


class _Cursor:
    def __init__(self, rows=None):
        self._rows = list(rows or [])

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _ProjectionDatabase:
    def __init__(
        self,
        *,
        scan_cache=None,
        source_rows=None,
        family_links=None,
        current_family_links=None,
        search_projection=None,
        valid_artist_keys=None,
        before_failure_merge=None,
        before_advisory_lock=None,
        fail_on_replace=False,
        fail_on_scan_cache_save=False,
    ):
        self.scan_cache = deepcopy(scan_cache or {})
        self.source_rows = list(source_rows or [])
        self.family_links = deepcopy(family_links or [])
        self.current_family_links = deepcopy(current_family_links or [])
        self.search_projection = deepcopy(search_projection or [])
        self.legacy_search_projection = []
        self.relation_facts = {}
        self.relation_entries = {}
        self.compatibility_entries = {}
        self.compatibility_state = {}
        self.relation_state = deepcopy(self.scan_cache.get(projection.RELATION_PROJECTION_METADATA_KEY) or {})
        self.transaction_number = 0
        self.valid_artist_keys = set(
            valid_artist_keys
            or {
                local_inventory_identity_key(row.get("owner_artist_name"))
                for row in self.source_rows
            }
        )
        self.executed = []
        self.events = []
        self.before_failure_merge = before_failure_merge
        self.before_advisory_lock = before_advisory_lock
        self.advisory_lock_count = 0
        self.inventory_mutation_revision = 0
        self.source_gallery_generation = 0
        self.fail_on_replace = fail_on_replace
        self.fail_on_scan_cache_save = fail_on_scan_cache_save

    def connect(self, _database_url):
        return _ProjectionConnection(self)


def _published_relation_views(connection):
    """library.local_relation_views: the indexed entries once published, else the stored copy (0312)."""
    if not connection.relation_entries:
        return deepcopy(connection.scan_cache.get("relation_views"))
    views = {section: [] for section in ("artists", "artists_sidebar", "sidebar_families")}
    views.update({section: {} for section in (
        "alias_to_canonical", "canonical_to_aliases", "family_to_artists", "folder_related")})
    for (section, key), row in sorted(connection.relation_entries.items(),
                                      key=lambda item: (item[1]["sort_key"], item[0][1])):
        if isinstance(views[section], list):
            views[section].append(deepcopy(row["payload"]))
        else:
            views[section][key] = deepcopy(row["payload"])
    return views


class _ProjectionConnection:
    def __init__(self, database):
        self.database = database
        database.transaction_number += 1
        self.transaction_xid = str(database.transaction_number)
        self.scan_cache = deepcopy(database.scan_cache)
        self.inventory_mutation_revision = database.inventory_mutation_revision
        self.family_links = deepcopy(database.family_links)
        self.current_family_links = deepcopy(database.current_family_links)
        self.search_projection = deepcopy(database.search_projection)
        self.legacy_search_projection = deepcopy(database.legacy_search_projection)
        self.relation_facts = deepcopy(database.relation_facts)
        self.relation_entries = deepcopy(database.relation_entries)
        self.compatibility_entries = deepcopy(database.compatibility_entries)
        self.compatibility_state = deepcopy(database.compatibility_state)
        self.relation_state = deepcopy(database.relation_state)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is None:
            self.database.scan_cache = self.scan_cache
            self.database.family_links = self.family_links
            self.database.current_family_links = self.current_family_links
            self.database.search_projection = self.search_projection
            self.database.legacy_search_projection = self.legacy_search_projection
            self.database.relation_facts = self.relation_facts
            self.database.relation_entries = self.relation_entries
            self.database.compatibility_entries = self.compatibility_entries
            self.database.compatibility_state = self.compatibility_state
            self.database.relation_state = self.relation_state
            self.database.events.append("commit")
        else:
            self.database.events.append("rollback")
        return False

    def execute(self, sql, params=None):
        self.database.executed.append((sql, params))
        from music_app.services import scoped_relation_projection as scoped
        if "join library.gallery_projection_state state on state.library_id = library.id" in sql:
            return _Cursor([])
        if sql == scoped._CONTEXT:
            return _Cursor([{
                'library_id': 1, 'metadata': deepcopy(self.scan_cache.get(projection.RELATION_PROJECTION_METADATA_KEY) or {}),
                'relations_last_built': self.scan_cache.get('relations_last_built'),
                'normalized_builder_version': self.relation_state.get('builder_version'),
                'normalized_source_fingerprint': self.relation_state.get('source_fingerprint'),
                'normalized_publication_xid': self.relation_state.get('publication_xid'),
            }])
        if sql.startswith('select id,album_key from library.local_albums'):
            return _Cursor([{'id': album_id, 'album_key': str(album_id)}
                            for album_id in sorted({row['album_id'] for row in self.database.source_rows})])
        if sql.startswith('with desired as'):  # U6.3b: a table's whole desired row set, written as a diff
            rows = _unwrap_json(params['rows'])
            if 'library.local_relation_album_facts' in sql:
                self.relation_facts = {row['album_id']: row for row in rows}
            elif 'library.local_relation_compatibility_entries' in sql:
                self.compatibility_entries = {(row['section'], row['entry_key']): row for row in rows}
            else:
                self.relation_entries = {(row['section'], row['entry_key']): row for row in rows}
            return _Cursor([{'changed': len(rows)}])
        if sql.startswith('delete from library.local_relation_album_facts'):
            self.relation_facts = {}
            return _Cursor()
        if sql.startswith('delete from library.local_relation_projection_entries'):
            self.relation_entries = {}
            return _Cursor()
        if sql.startswith('delete from library.local_relation_compatibility_entries'):
            self.compatibility_entries = {}
            return _Cursor()
        if sql.startswith('insert into library.local_relation_compatibility_entries'):
            self.compatibility_entries.update({(row['section'], row['entry_key']): row for row in _unwrap_json(params['rows'])})
            return _Cursor()
        if sql.startswith('insert into library.local_relation_compatibility_state'):
            self.compatibility_state = {
                'legacy_semantics': params[1], 'current_semantics': params[2],
                'source_fingerprint': params[3], 'relations_last_built': params[4],
                'publication_xid': self.relation_state.get('publication_xid'),
            }
            return _Cursor()
        if sql.startswith('insert into library.local_relation_album_facts'):
            self.relation_facts.update({row['album_id']: row for row in _unwrap_json(params['rows'])})
            return _Cursor()
        if sql.startswith('insert into library.local_relation_projection_entries'):
            self.relation_entries.update({(row['section'], row['entry_key']): row for row in _unwrap_json(params['rows'])})
            return _Cursor()
        if sql.startswith('insert into library.local_relation_projection_state'):
            self.relation_state = {'builder_version': params[1], 'source_fingerprint': params[2],
                                   'publication_xid': self.transaction_xid}
            return _Cursor()
        if sql.startswith('delete from library.local_relation_dirty_albums'):
            return _Cursor()
        if sql == projection.inventory_publication_advisory_lock_sql():
            self.database.events.append("inventory_advisory_lock")
            return _Cursor([])
        if "pg_advisory_xact_lock" in sql:
            self.database.advisory_lock_count += 1
            if self.database.before_advisory_lock is not None:
                self.database.before_advisory_lock(
                    self.database,
                    self.database.advisory_lock_count,
                )
                self.scan_cache = deepcopy(self.database.scan_cache)
                self.inventory_mutation_revision = self.database.inventory_mutation_revision
            self.database.events.append("advisory_lock")
            return _Cursor([{}])
        if sql == projection._load_scan_cache_sql():
            return _Cursor([{
                "scan_cache": {**deepcopy(self.scan_cache), "relation_views": _published_relation_views(self)},
                "inventory_mutation_revision": self.inventory_mutation_revision,
                "source_gallery_generation": self.database.source_gallery_generation,
                "artist_search_projection": deepcopy(self.search_projection),
            }])
        if "relation_views" in sql and projection.RELATION_PROJECTION_METADATA_KEY in sql:
            return _Cursor([{
                "relation_views": _published_relation_views(self),
                projection.RELATION_PROJECTION_METADATA_KEY: deepcopy(
                    self.scan_cache.get(projection.RELATION_PROJECTION_METADATA_KEY)
                ),
                "relations_last_built": self.scan_cache.get("relations_last_built"),
                "artist_search_projection": deepcopy(self.search_projection),
            }])
        if "owner_artist_id" in sql and "track_file_id" in sql:
            self.database.events.append("source_load")
            return _Cursor(self.database.source_rows)
        if "publish_local_artist_search_projection_diff" in sql:
            rows = [
                {
                    **deepcopy(row),
                    "builder_version": params["builder_version"],
                    "source_fingerprint": params["source_fingerprint"],
                    "relations_last_built": params["relations_last_built"],
                }
                for row in _unwrap_json(params["rows"])
            ]
            if "publish_local_artist_search_projection_diff_current" in sql:
                self.search_projection = rows
            else:
                self.legacy_search_projection = rows
            self.database.events.append("search_projection_replace")
            return _Cursor([{"changed_row_count": len(rows)}])
        if "replacement_row_count" in sql:
            rows = _unwrap_json(params["rows"])
            resolved_count = sum(
                row["artist_key"] in self.database.valid_artist_keys
                and row["family_artist_key"] in self.database.valid_artist_keys
                and row["artist_key"] != row["family_artist_key"]
                for row in rows
            )
            unresolved = {"selected": [], "family": []}
            for row in rows:
                for side, key_name, display_name in (
                    ("selected", "artist_key", "selected_artist"),
                    ("family", "family_artist_key", "family_artist"),
                ):
                    if row[key_name] in self.database.valid_artist_keys:
                        continue
                    unresolved[side].append(
                        {
                            "display": str(row["metadata"].get(display_name) or "")[:80],
                            "key": str(row[key_name] or "")[:80],
                        }
                    )
            return _Cursor([{
                "replacement_row_count": resolved_count,
                "unresolved_selected_count": len(unresolved["selected"]),
                "unresolved_family_count": len(unresolved["family"]),
                "unresolved_selected_samples": unresolved["selected"][:5],
                "unresolved_family_samples": unresolved["family"][:5],
            }])
        if ("delete_existing as" in sql or "removed as" in sql) and "local_artist_family_links" in sql:
            if self.database.fail_on_replace:
                raise RuntimeError("family replacement failed")
            relationship_source = params["relationship_source"]
            rows = _unwrap_json(params["rows"])
            table = "current_family_links" if "local_artist_family_links_current" in sql else "family_links"
            links = [row for row in getattr(self, table) if row["source_family"] != relationship_source]
            links.extend(
                {
                    "source_family": relationship_source,
                    "artist_key": row["artist_key"],
                    "family_artist_key": row["family_artist_key"],
                    "metadata": deepcopy(row["metadata"]),
                }
                for row in rows
            )
            setattr(self, table, links)
            self.database.events.append("family_replace")
            return _Cursor()
        if "jsonb_build_object('scan_cache'" in sql:
            if self.database.fail_on_scan_cache_save:
                raise RuntimeError("scan cache save failed")
            self.scan_cache = deepcopy(_unwrap_json(params["scan_cache"]))
            self.scan_cache.pop("relation_views", None)  # 0312: the statement strips it
            self.database.events.append("scan_cache_save")
            return _Cursor()
        if "'relation_projection'" in sql and "relation_projection" in (params or {}):
            if self.database.before_failure_merge is not None:
                self.database.before_failure_merge(self.database)
                self.scan_cache = deepcopy(self.database.scan_cache)
            self.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY] = deepcopy(
                _unwrap_json(params["relation_projection"])
            )
            return _Cursor()
        raise AssertionError(f"Unexpected SQL: {sql}")


def _unwrap_json(value):
    return getattr(value, "obj", value)


def _config():
    return {
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "MUSIC_DIR": "C:/Music",
    }


def _morse_rows():
    return [
        {
            "album_id": 1,
            "owner_artist_id": 10,
            "owner_artist_name": "Morse Portnoy George",
            "album_artist": "Morse Portnoy George",
            "member_artist_id": 10,
            "member_artist_name": "Morse Portnoy George",
            "featured_kind": "owner",
            "track_file_id": 100,
            "track_path": "C:/Music/Shared/MPG A/song.mp3",
        },
        {
            "album_id": 2,
            "owner_artist_id": 20,
            "owner_artist_name": "Morse, Portnoy & George",
            "album_artist": "Morse, Portnoy & George",
            "member_artist_id": 20,
            "member_artist_name": "Morse, Portnoy & George",
            "featured_kind": "owner",
            "track_file_id": 200,
            "track_path": "C:/Music/Shared/MPG B/song.mp3",
        },
    ]


def _compilation_rows(*, is_compilation=True):
    return [
        {
            "album_id": 101,
            "owner_artist_id": 30,
            "owner_artist_name": "Festival Anthology",
            "album_artist": "Festival Anthology",
            "album_is_compilation": is_compilation,
            "member_artist_id": member_artist_id,
            "member_artist_name": member_artist_name,
            "featured_kind": "featured_member",
            "track_file_id": track_file_id,
            "library_root_id": 11,
            "root_kind": "main_library",
            "root_path": "C:/Music",
            "relative_path": relative_path,
            "private_path": f"C:/Music/{relative_path}",
        }
        for member_artist_id, member_artist_name, track_file_id, relative_path in [
            (31, "Artist A", 301, "Compilations/Shared Release/Disc 1/01.flac"),
            (32, "Artist B", 302, "Compilations/Shared Release/Disc 2/02.flac"),
        ]
    ]


def _complete_relation_views(folder_related=None):
    return {
        "artists": ["Morse Portnoy George", "Morse, Portnoy & George"],
        "artists_sidebar": ["Morse Portnoy George"],
        "family_to_artists": {},
        "folder_related": folder_related or {},
        "sidebar_families": [],
        "alias_to_canonical": {},
        "canonical_to_aliases": {},
    }


def test_patch_structural_relation_views_replaces_orphaned_typo_artist():
    relation_views = {
        **_complete_relation_views(),
        "artists": ["Morse Portnoy George", "Ovderhead"],
        "artists_sidebar": [
            {"artist": "Morse Portnoy George", "count": 4},
            {"artist": "Ovderhead", "count": 1},
        ],
        "alias_to_canonical": {
            "Morse Portnoy George": "Morse Portnoy George",
            "Ovderhead": "Ovderhead",
        },
        "canonical_to_aliases": {
            "Morse Portnoy George": ["Morse Portnoy George"],
            "Ovderhead": ["Ovderhead"],
        },
        "folder_related": {
            "Morse Portnoy George": set(),
            "Ovderhead": set(),
        },
    }

    patched = projection.patch_structural_relation_views(
        relation_views,
        affected_rows=[
            {
                "owner_artist_name": "Overhead",
                "album_artist": "Overhead",
                "member_artist_name": "Overhead",
            }
        ],
        source_artist_names={"Ovderhead"},
        destination_artist_names={"Overhead"},
        source_album_vacated=True,
    )

    assert patched["artists"] == ["Morse Portnoy George", "Overhead"]
    assert patched["artists_sidebar"] == [
        {"artist": "Morse Portnoy George", "count": 4},
        {"artist": "Overhead", "count": 1},
    ]
    assert patched["alias_to_canonical"] == {
        "Morse Portnoy George": "Morse Portnoy George",
        "Overhead": "Overhead",
    }
    assert patched["canonical_to_aliases"] == {
        "Morse Portnoy George": ["Morse Portnoy George"],
        "Overhead": ["Overhead"],
    }
    assert patched["folder_related"] == {
        "Morse Portnoy George": set(),
        "Overhead": set(),
    }
    assert relation_views["artists_sidebar"][-1] == {
        "artist": "Ovderhead",
        "count": 1,
    }


def test_patch_structural_relation_views_keeps_referenced_source_artist():
    relation_views = {
        **_complete_relation_views(),
        "artists": ["Ovderhead"],
        "artists_sidebar": [{"artist": "Ovderhead", "count": 2}],
    }

    patched = projection.patch_structural_relation_views(
        relation_views,
        affected_rows=[
            {"owner_artist_name": "Overhead", "album_artist": "Overhead"},
        ],
        source_artist_names={"Ovderhead"},
        destination_artist_names={"Overhead"},
        source_album_vacated=True,
    )

    assert patched["artists_sidebar"] == [
        {"artist": "Ovderhead", "count": 1},
        {"artist": "Overhead", "count": 1},
    ]


def test_patch_structural_relation_views_canonicalizes_case_only_artist_rename():
    relation_views = {
        **_complete_relation_views(),
        "artists": ["overhead"],
        "artists_sidebar": [{"artist": "overhead", "count": 1}],
    }

    patched = projection.patch_structural_relation_views(
        relation_views,
        affected_rows=[
            {"owner_artist_name": "Overhead", "album_artist": "Overhead"},
        ],
        source_artist_names={"overhead"},
        destination_artist_names={"Overhead"},
        source_album_vacated=True,
    )

    assert patched["artists"] == ["Overhead"]
    assert patched["artists_sidebar"] == [{"artist": "Overhead", "count": 1}]


def test_patch_structural_relation_views_keeps_source_on_partial_artist_transfer():
    relation_views = {
        **_complete_relation_views(),
        "artists": ["Ovderhead"],
        "artists_sidebar": [{"artist": "Ovderhead", "count": 1}],
    }

    patched = projection.patch_structural_relation_views(
        relation_views,
        affected_rows=[{"owner_artist_name": "Overhead"}],
        source_artist_names={"Ovderhead"},
        destination_artist_names={"Overhead"},
        source_album_vacated=False,
    )

    assert patched["artists"] == ["Ovderhead", "Overhead"]
    assert patched["artists_sidebar"] == [
        {"artist": "Ovderhead", "count": 1},
        {"artist": "Overhead", "count": 1},
    ]


@pytest.mark.parametrize(
    "relation_overrides",
    [
        {"alias_to_canonical": {"Ovderhead": "Overhead"}},
        {"family_to_artists": {"Progressive Metal": ["Ovderhead"]}},
        {"folder_related": {"Ovderhead": {"Overhead"}}},
    ],
)
def test_patch_structural_relation_views_refuses_unsafe_relation_shapes(
    relation_overrides,
):
    relation_views = {**_complete_relation_views(), **relation_overrides}

    with pytest.raises(projection.TargetedRelationPatchUnsupported):
        projection.patch_structural_relation_views(
            relation_views,
            affected_rows=[{"owner_artist_name": "Overhead"}],
            source_artist_names={"Ovderhead"},
            destination_artist_names={"Overhead"},
        )


def test_patch_artist_search_projection_in_transaction_deletes_source_and_upserts_destination(
    monkeypatch,
):
    monkeypatch.setattr(projection, "Jsonb", None)
    relation_views = _complete_relation_views()
    relation_views["artists"] = ["Overhead", "Unrelated Artist"]
    relation_views["artists_sidebar"] = ["Overhead", "Unrelated Artist"]
    relation_views["canonical_to_aliases"] = {"Overhead": []}
    executed: list[tuple[str, dict[str, object]]] = []

    class RecordingConnection:
        def execute(self, sql, params):
            executed.append((sql, params))
            return _Cursor([{"patch_row_count": 2}])

    patch_count = projection.patch_artist_search_projection_in_transaction(
        RecordingConnection(),
        relation_views,
        affected_artist_names={"Ovderhead", "Overhead"},
        metadata={
            "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
            "source_fingerprint": "a" * 64,
        },
        relations_last_built=123.5,
    )

    assert patch_count == 2
    assert len(executed) == 1
    sql, params = executed[0]
    assert "patch_local_artist_search_projection" in sql
    assert params["affected_normalized_keys"] == ["ovderhead", "overhead"]
    assert params["rows"] == [{
        "normalized_artist_key": "overhead",
        "canonical_artist_name": "Overhead",
    }]
    assert "Unrelated Artist" not in repr(params)


def test_patch_artist_search_projection_in_transaction_rejects_unbounded_identity_set():
    class UnexpectedConnection:
        def execute(self, _sql, _params):
            raise AssertionError("Unbounded patch must fail before SQL execution")

    with pytest.raises(ValueError, match="at most 256"):
        projection.patch_artist_search_projection_in_transaction(
            UnexpectedConnection(),
            _complete_relation_views(),
            affected_artist_names={f"Artist {index}" for index in range(257)},
            metadata={
                "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
                "source_fingerprint": "b" * 64,
            },
            relations_last_built=123.5,
        )


def test_relation_source_fingerprint_is_order_independent_and_source_sensitive():
    rows = _morse_rows()

    assert projection.relation_source_fingerprint(rows) == projection.relation_source_fingerprint(
        list(reversed(rows))
    )

    changed = deepcopy(rows)
    changed[1]["album_artist"] = "Morse Portnoy and George"
    assert projection.relation_source_fingerprint(rows) != projection.relation_source_fingerprint(changed)


def test_relation_source_fingerprint_cooperates_during_large_source_hashing():
    source = _morse_rows()[0]
    rows = [{**source, "album_id": index + 1} for index in range(513)]
    cooperative_yields = []

    fingerprint = projection.relation_source_fingerprint(
        rows,
        cooperate=lambda: cooperative_yields.append(None),
    )

    assert fingerprint
    assert len(cooperative_yields) >= 2


def test_relation_source_fingerprint_keeps_the_digest_stored_projections_carry():
    # Computed by the earlier single json.dumps of the whole sorted array: a changed digest would
    # rebuild every stored projection at the next start.
    assert projection.relation_source_fingerprint(_morse_rows()) == (
        "674448567fee0b7f6e3bc6634f6c4d2bb1d42c0418b36e52a6f7201bd520041d"
    )
    assert projection.relation_source_fingerprint(_compilation_rows()) == (
        "69f59a84a4e6935e129e75ddc20bf13070d87236ba245592123728ac26374892"
    )


def test_relation_source_fingerprint_yields_while_hashing_not_only_while_collecting():
    source = _morse_rows()[0]
    rows = [{**source, "album_id": index + 1} for index in range(2048)]
    cooperative_yields = []

    projection.relation_source_fingerprint(rows, cooperate=lambda: cooperative_yields.append(None))

    # 8 yields collecting 2048 rows, 1 before sorting their one run and 8 hashing the 2048 facts: no
    # long stretch holds the interpreter lock while requests wait.
    assert len(cooperative_yields) == 17


def test_relation_source_fingerprint_sorts_in_short_runs(monkeypatch):
    # One sorted() over every fact is a single C call that holds the interpreter lock throughout
    # (about 450 ms for 53k facts on a CI runner, py-spy at start-up), so requests waited for it.
    import builtins
    import random

    source = _morse_rows()[0]
    rows = [{**source, "album_id": index + 1, "track_file_id": index} for index in range(3 * 2048 + 17)]
    random.Random(7).shuffle(rows)
    expected = projection.relation_source_fingerprint(rows)
    sorted_lengths = []
    real_sorted = builtins.sorted

    def recording_sorted(items, *args, **kwargs):
        items = list(items)
        sorted_lengths.append(len(items))
        return real_sorted(items, *args, **kwargs)

    monkeypatch.setattr(projection, "sorted", recording_sorted, raising=False)
    assert projection.relation_source_fingerprint(rows) == expected
    assert sorted_lengths and max(sorted_lengths) <= projection._FINGERPRINT_SORT_RUN


def test_relation_source_fingerprint_changes_with_root_category():
    rows = _compilation_rows()
    changed = deepcopy(rows)
    changed[0]["root_kind"] = "hoarding_library"
    assert projection.relation_source_fingerprint(rows) != projection.relation_source_fingerprint(changed)


def test_relation_source_fingerprint_changes_with_compilation_state():
    compilation_rows = _compilation_rows(is_compilation=True)
    ordinary_rows = _compilation_rows(is_compilation=False)

    assert projection.relation_source_fingerprint(compilation_rows) != (
        projection.relation_source_fingerprint(ordinary_rows)
    )


def test_relation_source_fingerprint_changes_with_album_wide_track_artist_ownership():
    ordinary_rows = _compilation_rows(is_compilation=False)
    album_wide_rows = deepcopy(ordinary_rows)
    album_wide_rows[0]["member_artist_is_album_wide_track_artist"] = True

    assert projection.relation_source_fingerprint(ordinary_rows) != (
        projection.relation_source_fingerprint(album_wide_rows)
    )


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("library_root_id", 99),
        ("root_path", r"D:\Archive"),
        ("relative_path", r"Other\MPG B\song.mp3"),
        ("private_path", r"D:\Archive\Shared\MPG B\song.mp3"),
    ],
)
def test_relation_source_fingerprint_changes_with_each_root_location_fact(
    field,
    replacement,
):
    rows = [
        {
            **row,
            "library_root_id": 11,
            "root_path": r"C:\Music",
            "relative_path": str(row["track_path"]).removeprefix("C:/Music/"),
            "private_path": row["track_path"],
        }
        for row in _morse_rows()
    ]
    changed = deepcopy(rows)
    changed[1][field] = replacement

    assert projection.relation_source_fingerprint(rows) != projection.relation_source_fingerprint(
        changed
    )


def test_postgres_rows_reuse_production_builder_for_morse_aliases():
    relation_views = projection.build_relation_views_from_postgres_rows(
        _config(),
        _morse_rows(),
    )

    assert relation_views["alias_to_canonical"] == {
        "Morse Portnoy George": "Morse Portnoy George",
        "Morse, Portnoy & George": "Morse Portnoy George",
    }
    assert set(relation_views["canonical_to_aliases"]["Morse Portnoy George"]) == {
        "Morse Portnoy George",
        "Morse, Portnoy & George",
    }


def test_startup_postgres_projection_excludes_compilation_member_cocredits():
    relation_views = projection.build_relation_views_from_postgres_rows(
        _config(),
        _compilation_rows(),
    )

    assert relation_views["family_to_artists"] == {}
    assert relation_views["folder_related"] == {}


def test_startup_postgres_projection_excludes_guest_only_featured_track_artist():
    rows = _compilation_rows(is_compilation=False)
    rows[0]["owner_artist_name"] = "Sia"
    rows[0]["album_artist"] = "Sia"
    rows[0]["member_artist_name"] = "Featured Guest"
    rows[0]["featured_kind"] = "featured_track_artist"
    rows[1]["owner_artist_name"] = "Sia"
    rows[1]["album_artist"] = "Sia"
    rows[1]["member_artist_name"] = "Sia"
    rows[1]["featured_kind"] = "owner"

    relation_views = projection.build_relation_views_from_postgres_rows(_config(), rows)

    assert "Featured Guest" not in relation_views["folder_related"].get("Sia", set())
    assert "Sia" not in relation_views["folder_related"].get("Featured Guest", set())


@pytest.mark.parametrize(
    "is_compilation",
    [False, None, "", "false", "0", "not-a-boolean", 0, 2, -1],
)
def test_startup_postgres_projection_preserves_non_compilation_member_cocredits(
    is_compilation,
):
    relation_views = projection.build_relation_views_from_postgres_rows(
        _config(),
        _compilation_rows(is_compilation=is_compilation),
    )

    assert "Artist B" in relation_views["folder_related"]["Artist A"]
    assert "Artist A" in relation_views["folder_related"]["Artist B"]


def test_startup_postgres_projection_treats_missing_compilation_state_as_false():
    rows = _compilation_rows()
    for row in rows:
        row.pop("album_is_compilation")

    relation_views = projection.build_relation_views_from_postgres_rows(
        _config(),
        rows,
    )

    assert "Artist B" in relation_views["folder_related"]["Artist A"]
    assert "Artist A" in relation_views["folder_related"]["Artist B"]


@pytest.mark.parametrize(
    "is_compilation",
    [True, 1, "true", "T", "yes", "Y", "on", "1"],
)
def test_startup_postgres_projection_recognizes_safe_compilation_truthy_values(
    is_compilation,
):
    relation_views = projection.build_relation_views_from_postgres_rows(
        _config(),
        _compilation_rows(is_compilation=is_compilation),
    )

    assert relation_views["family_to_artists"] == {}
    assert relation_views["folder_related"] == {}


def test_ensure_relation_projection_ready_rebuilds_missing_projection_and_persists_metadata(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    database = _ProjectionDatabase(source_rows=_morse_rows())
    log_calls = []

    class RecordingLogger:
        def info(self, message, *args):
            log_calls.append((message, args))

        def error(self, message, *args):
            log_calls.append((message, args))

    result = projection.ensure_relation_projection_ready(
        _config(),
        logger=RecordingLogger(),
        connect=database.connect,
    )

    assert result["ready"] is True
    assert result["startup_rebuilt"] is True
    assert result["rebuild_reason"] == "missing_projection"
    assert result["relation_views"]["alias_to_canonical"]["Morse, Portnoy & George"] == "Morse Portnoy George"
    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    assert metadata["status"] == "ready"
    assert metadata["source_fingerprint"] == metadata["built_from_fingerprint"]
    assert metadata["builder_version"] == projection.RELATION_PROJECTION_BUILDER_VERSION
    assert {
        (row["normalized_artist_key"], row["canonical_artist_name"])
        for row in database.search_projection
    } >= {
        ("morse portnoy george", "Morse Portnoy George"),
        ("morse, portnoy & george", "Morse Portnoy George"),
    }


    assert result["builder_version"] == projection.RELATION_PROJECTION_BUILDER_VERSION
    assert result["source_row_count"] == len(_morse_rows())
    assert set(result["phase_timings_ms"]) == {
        "source_load",
        "fingerprint",
        "pure_build",
        "family_link_replacement",
        "search_projection_replacement",
        "snapshot_publication",
    }
    assert all(value >= 0 for value in result["phase_timings_ms"].values())
    assert "track_path" not in result
    assert "source_rows" not in result
    rendered_log = "\n".join(
        " ".join([message, *[str(argument) for argument in arguments]])
        for message, arguments in log_calls
    )
    assert "source_row_count" in rendered_log
    for phase in result["phase_timings_ms"]:
        assert phase in rendered_log
    for private_value in ("C:/Music", "MPG A", "MPG B", "song.mp3"):
        assert private_value not in rendered_log


def test_cancellable_relation_projection_build_cooperates_with_foreground_work(
    monkeypatch,
):
    monkeypatch.setattr(projection, "Jsonb", None)
    rows = _morse_rows()
    relation_views = projection.build_relation_views_from_postgres_rows(_config(), rows)
    database = _ProjectionDatabase(source_rows=rows)
    cooperative_callbacks = []

    def build(_config, _rows, *, cooperate=None):
        cooperative_callbacks.append(cooperate)
        cooperate()
        return relation_views

    monkeypatch.setattr(projection, "build_relation_views_from_postgres_rows", build)

    result = projection.ensure_relation_projection_ready(
        _config(),
        connect=database.connect,
        cancel_requested=Event(),
    )

    assert result["ready"] is True
    assert len(cooperative_callbacks) == 1
    assert callable(cooperative_callbacks[0])


def test_healthy_relation_snapshot_rebuilds_missing_artist_search_projection(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    rows = _morse_rows()
    source_fingerprint = projection.relation_source_fingerprint(rows)
    relation_views = _complete_relation_views()
    relation_views["alias_to_canonical"] = {
        "Morse, Portnoy & George": "Morse Portnoy George",
    }
    relation_views["canonical_to_aliases"] = {
        "Morse Portnoy George": [
            "Morse Portnoy George",
            "Morse, Portnoy & George",
        ],
    }
    database = _ProjectionDatabase(
        scan_cache={
            "relation_views": relation_views,
            "relations_last_built": 123.0,
            projection.RELATION_PROJECTION_METADATA_KEY:
                projection.build_ready_relation_projection_metadata(
                    source_fingerprint,
                    reason="existing_ready_projection",
                    duration_ms=1,
                ),
        },
        source_rows=rows,
        search_projection=[],
    )

    result = projection.ensure_relation_projection_ready(
        _config(),
        connect=database.connect,
    )

    assert result["ready"] is True
    assert result["startup_rebuilt"] is True
    assert result["rebuild_reason"] == "missing_artist_search_projection"
    assert {
        row["normalized_artist_key"]: row["canonical_artist_name"]
        for row in database.search_projection
    } == {
        "morse portnoy george": "Morse Portnoy George",
        "morse, portnoy & george": "Morse Portnoy George",
    }


def test_artist_search_projection_readiness_validates_publication_metadata():
    relation_views = _complete_relation_views()
    relation_views["alias_to_canonical"] = {"Alias": "Canonical"}
    relation_views["canonical_to_aliases"] = {"Canonical": ["Alias"]}
    metadata = projection.build_ready_relation_projection_metadata(
        "current-source",
        reason="scan_publication",
        duration_ms=1,
    )
    scan_cache = {
        "relation_views": relation_views,
        "relations_last_built": 123.0,
        projection.RELATION_PROJECTION_METADATA_KEY: metadata,
        projection._ARTIST_SEARCH_PROJECTION_ROWS_KEY: [
            {
                "normalized_artist_key": "alias",
                "canonical_artist_name": "Canonical",
                "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
                "source_fingerprint": "current-source",
                "relations_last_built": 123.0,
            },
            {
                "normalized_artist_key": "canonical",
                "canonical_artist_name": "Canonical",
                "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
                "source_fingerprint": "current-source",
                "relations_last_built": 123.0,
            },
        ],
    }

    assert projection.artist_search_projection_stale_reason(scan_cache) == ""

    scan_cache[projection._ARTIST_SEARCH_PROJECTION_ROWS_KEY][0][
        "source_fingerprint"
    ] = "stale-source"

    assert (
        projection.artist_search_projection_stale_reason(scan_cache)
        == "artist_search_projection_changed"
    )


def test_v2_rebuild_atomically_replaces_projection_links_before_ready_and_preserves_manual(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    relation_views = _complete_relation_views(
        {"Morse Portnoy George": {"Morse, Portnoy & George"}}
    )
    monkeypatch.setattr(
        projection,
        "build_relation_views_from_postgres_rows",
        lambda *_args: relation_views,
    )
    database = _ProjectionDatabase(
        source_rows=_morse_rows(),
        family_links=[
            {
                "source_family": "folder_derived_runtime",
                "artist_key": "old",
                "family_artist_key": "old-related",
                "metadata": {},
            },
            {
                "source_family": "manual",
                "artist_key": "morse portnoy george",
                "family_artist_key": "manual-related",
                "metadata": {"note": "keep"},
            },
        ],
    )

    projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert [row["source_family"] for row in database.family_links] == [
        "manual",
    ]
    assert [row["source_family"] for row in database.current_family_links] == [
        "folder_derived_current_v11",
    ]
    assert database.current_family_links[-1]["artist_key"] == "morse portnoy george"
    assert database.current_family_links[-1]["family_artist_key"] == "morse, portnoy & george"
    assert database.events.index("family_replace") < database.events.index("scan_cache_save")
    assert database.events.index("search_projection_replace") < database.events.index(
        "scan_cache_save"
    )
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["status"] == "ready"


def test_startup_projection_reuses_inventory_whitespace_identity_for_both_directed_links(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    relation_views = _complete_relation_views(
        {
            "Morse  Portnoy George": {"Paul  Gilbert"},
            "Paul  Gilbert": {"Morse  Portnoy George"},
        }
    )
    monkeypatch.setattr(
        projection,
        "build_relation_views_from_postgres_rows",
        lambda *_args: relation_views,
    )
    rows = [
        {**_morse_rows()[0], "owner_artist_name": "Morse  Portnoy George"},
        {**_morse_rows()[1], "owner_artist_name": "Paul  Gilbert"},
    ]
    database = _ProjectionDatabase(
        source_rows=rows,
        valid_artist_keys={"morse portnoy george", "paul gilbert"},
    )

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert result["ready"] is True
    assert {
        (row["artist_key"], row["family_artist_key"])
        for row in database.current_family_links
    } == {
        ("morse portnoy george", "paul gilbert"),
        ("paul gilbert", "morse portnoy george"),
    }
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["status"] == "ready"


@pytest.mark.parametrize(
    ("display_name", "expected_key"),
    [
        ("  Artist Name  ", "artist name"),
        ("Artist   Name", "artist name"),
        ("\tArtist\nName\t", "artist name"),
        ("\u00a0Artist\u00a0Name\u00a0", "artist name"),
        ("ArTiSt NaMe", "artist name"),
        ("  FranГ§ois  K  ", "franг§ois k"),
    ],
)
def test_scan_writer_and_projection_share_pure_inventory_identity(display_name, expected_key):
    from music_app.services import scan_cache_persistence

    assert local_inventory_identity_key(display_name) == expected_key
    assert scan_cache_persistence._key(display_name) == expected_key
    assert artist_family_postgres._artist_key(display_name) == expected_key
    assert artist_family_postgres._projection_rows(
        {"folder_related": {display_name: {"Other Artist"}}}
    )[0]["artist_key"] == expected_key


def test_whitespace_only_inventory_identity_stays_empty_and_never_enters_projection():
    from music_app.services import scan_cache_persistence

    display_name = " \t\n\u00a0 "

    assert local_inventory_identity_key(display_name) == ""
    assert scan_cache_persistence._key(display_name) == ""
    assert artist_family_postgres._artist_key(display_name) == ""
    assert artist_family_postgres._projection_rows(
        {"folder_related": {display_name: {"Other Artist"}}}
    ) == []


def test_resolution_mismatch_diagnostics_are_bounded_and_redact_path_like_values():
    samples = [
        {"display": f"Artist {index}", "key": f"artist {index}"}
        for index in range(7)
    ]
    samples[0] = {
        "display": "X:/PrivateRoot/Music/private.mp3",
        "key": "provider://private-payload",
    }

    diagnostics = artist_family_postgres._projection_resolution_mismatch_diagnostics(
        {
            "unresolved_selected_count": 7,
            "unresolved_selected_samples": samples,
            "unresolved_family_count": 0,
            "unresolved_family_samples": [],
        }
    )

    assert "unresolved_selected_count=7" in diagnostics
    assert diagnostics.count("'display':") == 5
    assert diagnostics.count("<redacted>") == 2
    assert "private.mp3" not in diagnostics
    assert "provider://" not in diagnostics
    assert "Artist 5" not in diagnostics


def test_v2_rebuild_clears_only_projection_owned_links_when_projection_is_empty(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    monkeypatch.setattr(
        projection,
        "build_relation_views_from_postgres_rows",
        lambda *_args: _complete_relation_views(),
    )
    database = _ProjectionDatabase(
        source_rows=_morse_rows(),
        current_family_links=[{
            "source_family": "folder_derived_current_v11",
            "artist_key": "old-current", "family_artist_key": "old-related", "metadata": {},
        }],
        family_links=[
            {
                "source_family": "folder_derived_runtime",
                "artist_key": "old",
                "family_artist_key": "old-related",
                "metadata": {},
            },
            {
                "source_family": "manual",
                "artist_key": "manual",
                "family_artist_key": "manual-related",
                "metadata": {},
            },
        ],
    )

    projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert database.current_family_links == []
    assert database.family_links == [
        {
            "source_family": "manual",
            "artist_key": "manual",
            "family_artist_key": "manual-related",
            "metadata": {},
        }
    ]


def test_invalid_projection_pair_rolls_back_without_publishing_ready(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    monkeypatch.setattr(
        projection,
        "build_relation_views_from_postgres_rows",
        lambda *_args: _complete_relation_views({"Morse Portnoy George": {"Missing Artist"}}),
    )
    original_links = [{
        "source_family": "folder_derived_runtime",
        "artist_key": "old",
        "family_artist_key": "old-related",
        "metadata": {},
    }]
    database = _ProjectionDatabase(source_rows=_morse_rows(), family_links=original_links)

    with pytest.raises(RuntimeError, match="did not resolve") as exc_info:
        projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    message = str(exc_info.value)
    assert "unresolved_selected_count=0" in message
    assert "unresolved_family_count=1" in message
    assert "'display': 'Missing Artist'" in message
    assert "'key': 'missing artist'" in message
    assert database.family_links == original_links
    assert database.current_family_links == []
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["status"] == "failed"
    assert "scan_cache_save" not in database.events


def test_scan_cache_write_failure_rolls_back_replaced_links_and_never_commits_ready(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    monkeypatch.setattr(
        projection,
        "build_relation_views_from_postgres_rows",
        lambda *_args: _complete_relation_views(
            {"Morse Portnoy George": {"Morse, Portnoy & George"}}
        ),
    )
    original_links = [{
        "source_family": "folder_derived_runtime",
        "artist_key": "old",
        "family_artist_key": "old-related",
        "metadata": {},
    }]
    database = _ProjectionDatabase(
        source_rows=_morse_rows(),
        family_links=original_links,
        search_projection=[
            {
                "normalized_artist_key": "old alias",
                "canonical_artist_name": "Old Artist",
            }
        ],
        fail_on_scan_cache_save=True,
    )

    with pytest.raises(RuntimeError, match="scan cache save failed"):
        projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert database.family_links == original_links
    assert database.current_family_links == []
    assert database.search_projection == [
        {
            "normalized_artist_key": "old alias",
            "canonical_artist_name": "Old Artist",
        }
    ]
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["status"] == "failed"
    assert "rollback" in database.events


def test_v2_ready_metadata_forces_compilation_aware_builder_rebuild(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    relation_views = _complete_relation_views()
    fingerprint = projection.relation_source_fingerprint(_morse_rows())
    scan_cache = {
        "relation_views": relation_views,
        projection.RELATION_PROJECTION_METADATA_KEY: {
            "status": "ready",
            "builder_version": "local-relation-builder-v2",
            "source_fingerprint": fingerprint,
            "built_from_fingerprint": fingerprint,
        },
    }
    database = _ProjectionDatabase(scan_cache=scan_cache, source_rows=_morse_rows())

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert result["startup_rebuilt"] is True
    assert result["rebuild_reason"] == "builder_version_changed"
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["builder_version"] == (
        projection.RELATION_PROJECTION_BUILDER_VERSION
    )


def test_v4_ready_metadata_forces_corrected_alias_builder_rebuild(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    rows = _morse_rows()
    fingerprint = projection.relation_source_fingerprint(rows)
    scan_cache = {
        "relation_views": _complete_relation_views(),
        projection.RELATION_PROJECTION_METADATA_KEY: {
            "status": "ready",
            "builder_version": "local-relation-builder-v4",
            "source_fingerprint": fingerprint,
            "built_from_fingerprint": fingerprint,
        },
    }
    database = _ProjectionDatabase(scan_cache=scan_cache, source_rows=rows)

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert result["startup_rebuilt"] is True
    assert result["rebuild_reason"] == "builder_version_changed"
    assert result["builder_version"] == projection.RELATION_PROJECTION_BUILDER_VERSION


@pytest.mark.parametrize("old_version", ["local-relation-builder-v7", "local-relation-builder-v9", "local-relation-builder-v10"])
def test_old_ready_metadata_forces_corrected_folder_evidence_rebuild(old_version):
    fingerprint = projection.relation_source_fingerprint(_morse_rows())
    scan_cache = {
        "relation_views": _complete_relation_views(),
        projection.RELATION_PROJECTION_METADATA_KEY: {
            "status": "ready",
            "builder_version": old_version,
            "source_fingerprint": fingerprint,
            "built_from_fingerprint": fingerprint,
        },
    }

    assert projection.relation_projection_stale_reason(scan_cache) == (
        "builder_version_changed"
    )


def test_legacy_ready_metadata_with_old_fingerprint_rebuilds_once_instead_of_retrying(
    monkeypatch,
):
    monkeypatch.setattr(projection, "Jsonb", None)
    rows = _morse_rows()
    current_fingerprint = projection.relation_source_fingerprint(rows)
    legacy_fingerprint = "legacy-v5-fingerprint"
    assert legacy_fingerprint != current_fingerprint
    scan_cache = {
        "relation_views": _complete_relation_views(),
        projection.RELATION_PROJECTION_METADATA_KEY: {
            "status": "ready",
            "builder_version": "local-relation-builder-v5",
            "source_fingerprint": legacy_fingerprint,
            "built_from_fingerprint": legacy_fingerprint,
        },
    }
    database = _ProjectionDatabase(scan_cache=scan_cache, source_rows=rows)

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    assert result["startup_rebuilt"] is True
    assert result["rebuild_reason"] == "builder_version_changed"
    assert metadata["builder_version"] == projection.RELATION_PROJECTION_BUILDER_VERSION
    assert metadata["source_fingerprint"] == current_fingerprint
    assert metadata["built_from_fingerprint"] == current_fingerprint
    assert database.advisory_lock_count == 1
    assert database.events.count("source_load") == 1


def test_unchanged_stale_scan_fingerprint_rebuilds_current_sources_instead_of_retrying(
    monkeypatch,
):
    monkeypatch.setattr(projection, "Jsonb", None)
    rows = _morse_rows()
    current_fingerprint = projection.relation_source_fingerprint(rows)
    scan_publication_fingerprint = "fingerprint-before-post-scan-fixture-mutations"
    previously_built_fingerprint = "fingerprint-from-previous-ready-projection"
    assert scan_publication_fingerprint != current_fingerprint
    scan_cache = {
        "relation_views": _complete_relation_views(),
        projection.RELATION_PROJECTION_METADATA_KEY: {
            "status": "stale",
            "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
            "source_fingerprint": scan_publication_fingerprint,
            "built_from_fingerprint": previously_built_fingerprint,
            "rebuild_reason": "scan_inventory_changed",
        },
    }
    database = _ProjectionDatabase(scan_cache=scan_cache, source_rows=rows)

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    assert result["startup_rebuilt"] is True
    assert result["rebuild_reason"] == "projection_not_ready"
    assert metadata["status"] == "ready"
    assert metadata["source_fingerprint"] == current_fingerprint
    assert metadata["built_from_fingerprint"] == current_fingerprint
    assert database.advisory_lock_count == 1
    assert database.events.count("source_load") == 1


def test_projection_marked_stale_over_unchanged_sources_is_restored_without_rebuilding(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    database = _ProjectionDatabase(source_rows=_morse_rows())
    built = projection.ensure_relation_projection_ready(_config(), connect=database.connect)
    # An inventory publication (a watcher event or an album move) marks the
    # projection stale without checking whether relation sources changed.
    database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["status"] = "stale"
    family_links = list(database.family_links)

    def unexpected(*_args, **_kwargs):
        pytest.fail("unchanged relation sources must not be rebuilt")

    monkeypatch.setattr(projection, "build_relation_views_from_postgres_rows", unexpected)
    monkeypatch.setattr(projection, "replace_artist_family_projection_in_transaction", unexpected)

    restored = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    assert restored["rebuild_reason"] == "source_unchanged"
    assert restored["startup_rebuilt"] is False
    assert metadata["status"] == "ready"
    assert metadata["built_from_fingerprint"] == projection.relation_source_fingerprint(_morse_rows())
    assert restored["relation_views"] == built["relation_views"]
    assert database.family_links == family_links
    # 0312: readers take the relation views from the indexed rows, not from the library row.
    assert "relation_views" not in database.scan_cache
    assert not projection.relation_projection_readiness_stale_reason(database.scan_cache | {
        "relation_views": restored["relation_views"],
        projection._ARTIST_SEARCH_PROJECTION_ROWS_KEY: database.search_projection,
    })


@pytest.mark.parametrize("invalidity", ["changed_source", "unknown_status", "old_builder"])
def test_projection_marked_stale_is_rebuilt_unless_it_is_restorable(monkeypatch, invalidity):
    """Only a projection marked stale over unchanged sources, and otherwise
    valid, is restored; anything else is rebuilt and republished whole."""
    monkeypatch.setattr(projection, "Jsonb", None)
    database = _ProjectionDatabase(source_rows=_morse_rows())
    projection.ensure_relation_projection_ready(_config(), connect=database.connect)
    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    metadata["status"] = "unknown" if invalidity == "unknown_status" else "stale"
    if invalidity == "changed_source":
        database.source_rows.append({
            **database.source_rows[0], "album_id": 3, "track_file_id": 300,
            "track_path": "C:/Music/Shared/MPG C/song.mp3",
        })
    elif invalidity == "old_builder":
        metadata["builder_version"] = "obsolete"
    database.events.clear()
    builds = []
    original_builder = projection.build_relation_views_from_postgres_rows

    def build(*args, **kwargs):
        builds.append(True)
        return original_builder(*args, **kwargs)

    monkeypatch.setattr(projection, "build_relation_views_from_postgres_rows", build)

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert result["startup_rebuilt"] is True
    assert builds == [True]
    assert {"family_replace", "search_projection_replace", "scan_cache_save"} <= set(database.events)
    assert not projection.relation_projection_readiness_stale_reason(database.scan_cache | {
        "relation_views": result["relation_views"],
        projection._ARTIST_SEARCH_PROJECTION_ROWS_KEY: database.search_projection,
    })


def test_ensure_relation_projection_ready_healthy_fast_path_loads_only_projection_fields(monkeypatch):
    fingerprint = projection.relation_source_fingerprint(_morse_rows())
    relation_views = _complete_relation_views()
    metadata = projection.build_ready_relation_projection_metadata(
        fingerprint,
        reason="scan_publication",
        duration_ms=7,
        built_at="2026-10-22T12:00:01+00:00",
        source_row_count=2,
        phase_timings_ms={"source_load": 3},
    )
    database = _ProjectionDatabase(
        scan_cache={
            "file_cache": {"must-not-be-loaded": {"path": "C:/Music/song.flac"}},
            "relation_views": relation_views,
            projection.RELATION_PROJECTION_METADATA_KEY: metadata,
        },
        source_rows=_morse_rows(),
    )

    class ProjectionFieldsOnlyConnection(_ProjectionConnection):
        def execute(self, sql, params=None):
            self.database.executed.append((sql, params))
            if "metadata -> 'scan_cache' as scan_cache" in sql:
                pytest.fail("healthy fast path loaded the full scan_cache JSON")
            if "relation_views" in sql and projection.RELATION_PROJECTION_METADATA_KEY in sql:
                return _Cursor(
                    [
                            {
                                "relation_views": deepcopy(self.scan_cache["relation_views"]),
                                projection.RELATION_PROJECTION_METADATA_KEY: deepcopy(
                                    self.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
                                ),
                                "relations_last_built": None,
                                "artist_search_projection": [],
                            }
                    ]
                )
            raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(
        projection,
        "build_relation_views_from_postgres_rows",
        lambda *_args, **_kwargs: pytest.fail("healthy fast path invoked the relation builder"),
    )

    result = projection.ensure_relation_projection_ready(
        _config(),
        connect=lambda _database_url: ProjectionFieldsOnlyConnection(database),
    )

    assert result["ready"] is True
    assert result["startup_rebuilt"] is False
    assert result["rebuild_reason"] == "healthy"
    assert result["last_rebuild_reason"] == "scan_publication"
    assert result["last_rebuild_timestamp"] == "2026-10-22T12:00:01+00:00"
    assert result["relation_views"] == relation_views
    assert result["source_row_count"] == 2
    assert result["phase_timings_ms"] == {"source_load": 3.0}
    assert not any("owner_artist_id" in sql for sql, _params in database.executed)


def test_ensure_relation_projection_ready_failure_marks_projection_failed_and_raises(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    database = _ProjectionDatabase(source_rows=_morse_rows())
    monkeypatch.setattr(
        projection,
        "build_relation_views_from_postgres_rows",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("builder failed")),
    )

    with pytest.raises(RuntimeError, match="startup rebuild failed"):
        projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["status"] == "failed"
    assert sum("pg_advisory_xact_lock" in sql for sql, _params in database.executed) == 1


def test_failure_status_merge_preserves_interleaved_scan_publication(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)

    def publish_scan(database):
        database.scan_cache.update(
            file_cache={"fresh-track": {"path": "C:/Music/fresh.flac"}},
            last_scan=42.0,
        )

    database = _ProjectionDatabase(
        scan_cache={"file_cache": {"old-track": {}}},
        source_rows=_morse_rows(),
        before_failure_merge=publish_scan,
    )
    monkeypatch.setattr(
        projection,
        "build_relation_views_from_postgres_rows",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("builder failed")),
    )

    with pytest.raises(RuntimeError, match="startup rebuild failed"):
        projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert database.scan_cache["file_cache"] == {
        "fresh-track": {"path": "C:/Music/fresh.flac"}
    }
    assert database.scan_cache["last_scan"] == 42.0
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["status"] == "failed"


@pytest.mark.parametrize(
    "missing_key",
    [
        "alias_to_canonical",
        "canonical_to_aliases",
        "family_to_artists",
        "folder_related",
        "artists",
        "artists_sidebar",
        "sidebar_families",
    ],
)
def test_relation_projection_completeness_requires_every_builder_owned_key(missing_key):
    relation_views = projection.build_relation_views_from_postgres_rows(_config(), _morse_rows())
    assert projection.relation_projection_structure_complete(relation_views) is True

    relation_views.pop(missing_key)

    assert projection.relation_projection_structure_complete(relation_views) is False


def test_relation_projection_source_query_does_not_multiply_memberships_by_track_files():
    sql = " ".join(projection.load_relation_source_rows_sql().split()).lower()

    location_branch, separator, member_branch = sql.rpartition(" union all ")

    assert separator
    assert "join library.local_album_featured_artists" in member_branch
    assert "join library.local_tracks" in location_branch
    assert "library.local_album_featured_artists" not in location_branch


def test_relation_projection_source_queries_read_only_files_under_active_roots():
    """FTC-LIBROOTS-026: the Artist Tree drops a removed (inactive) root's albums."""
    for sql in (projection.load_relation_alias_source_rows_sql(), projection.load_relation_source_rows_sql(),
                projection._relation_source_rows_sql(scoped=True)):
        normalized = " ".join(sql.split()).lower()
        assert normalized.count("join library.library_roots") == normalized.count("roots.is_active is true") == 1


def test_relation_projection_source_query_collapses_track_files_by_album_directory():
    sql = " ".join(projection.load_relation_source_rows_sql().split()).lower()

    assert "relation_locations as materialized" in sql
    assert "group by live_files.library_id, live_files.album_id" in sql
    assert "regexp_replace(" in sql
    assert "'(^|/)[^/]*$'" in sql


def test_relation_projection_source_query_uses_safe_generated_stale_normalization():
    sql = projection.load_relation_source_rows_sql()

    assert "library.local_track_files.scan_cache_stale is false" in sql
    assert "metadata #>> '{scan_cache,stale}'" not in sql
    assert "library.local_albums.metadata ->> 'is_compilation'" in sql
    assert "lower(btrim(coalesce(" in sql
    assert "in ('true', 't', 'yes', 'y', 'on', '1')" in sql
    assert "'is_compilation')::boolean" not in sql
    assert "as album_is_compilation" in sql
    assert "library.local_track_files.library_root_id" in sql
    assert "library.local_track_files.relative_path" in sql
    assert "library.library_roots.root_path" in sql
    assert "join library.library_roots" in sql
    assert "library.library_roots.library_id = bootstrap_context.library_id" in sql
    assert "as private_path" in sql


def test_relation_projection_source_query_marks_only_single_track_artist_albums_as_album_wide():
    sql = " ".join(projection.load_relation_source_rows_sql().split()).lower()

    assert "album_track_artist_summary" in sql
    assert "count(*) = count(live_files.track_artist_id)" in sql
    assert "count(distinct live_files.track_artist_id) = 1" in sql
    assert "album_facts.sole_track_artist_id = member_artist.id" in sql
    assert "as member_artist_is_album_wide_track_artist" in sql


def test_relation_projection_source_query_projects_structured_relation_evidence():
    sql = " ".join(projection.load_relation_source_rows_sql().split()).lower()

    assert "relation_evidence_kind" in sql
    assert "library.local_albums.metadata" in sql
    assert "library.local_album_featured_artists.metadata" in sql
    assert "as relation_evidence_kind" in sql


def test_relation_projection_source_query_derives_soundtrack_root_evidence_from_location():
    sql = " ".join(projection.load_relation_source_rows_sql().split()).lower()

    assert "library.library_roots.root_path" in sql
    assert "library.local_track_files.relative_path" in sql
    assert "soundtrack_root" in sql
    assert "soundtracks" in sql
    assert "(soundtracks?|ost)" in sql
    assert all(
        collaboration_token not in sql
        for collaboration_token in (" feat. ", " featuring ", " with ", " vs ")
    )


def test_relation_projection_source_query_prefers_soundtrack_path_evidence_over_metadata():
    sql = " ".join(projection.load_relation_source_rows_sql().split()).lower()

    derived_path_evidence = sql.index("case when regexp_replace(")
    featured_metadata_evidence = sql.index(
        "library.local_album_featured_artists.metadata ->> 'relation_evidence_kind'"
    )
    album_metadata_evidence = sql.index(
        "album_facts.metadata ->> 'relation_evidence_kind'"
    )

    assert derived_path_evidence < featured_metadata_evidence
    assert derived_path_evidence < album_metadata_evidence


def test_relation_projection_source_query_derives_soundtrack_from_private_path_when_relative_path_missing():
    sql = " ".join(projection.load_relation_source_rows_sql().split()).lower()
    evidence_case_start = sql.index("coalesce( case")
    evidence_case_end = sql.index("then 'soundtrack_root'", evidence_case_start)
    evidence_case = sql[evidence_case_start:evidence_case_end]

    assert "relation_locations.root_path" in evidence_case
    assert "relation_locations.private_path" in evidence_case
    assert "(soundtracks?|ost)(/|$)" in evidence_case
    assert all(
        collaboration_token not in evidence_case
        for collaboration_token in (" feat. ", " featuring ", " with ", " vs ")
    )


def test_projection_revalidates_changed_sources_under_lock_then_rebuilds_outside_lock(
    monkeypatch,
):
    monkeypatch.setattr(projection, "Jsonb", None)
    initial_rows = _morse_rows()
    changed_rows = deepcopy(initial_rows)
    changed_rows[1]["owner_artist_name"] = "Paul Gilbert"
    changed_rows[1]["album_artist"] = "Paul Gilbert"
    changed_rows[1]["member_artist_name"] = "Paul Gilbert"
    old_fingerprint = projection.relation_source_fingerprint(initial_rows)
    changed_fingerprint = projection.relation_source_fingerprint(changed_rows)

    def change_sources_at_first_lock(database, lock_count):
        if lock_count == 1:
            database.source_rows = changed_rows
            database.valid_artist_keys.add("paul gilbert")
            database.scan_cache = {
                "relation_views": _complete_relation_views(),
                projection.RELATION_PROJECTION_METADATA_KEY: {
                    "status": "stale",
                    "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
                    "source_fingerprint": changed_fingerprint,
                    "built_from_fingerprint": old_fingerprint,
                    "rebuild_reason": "scan_inventory_changed",
                },
            }
            database.events.append("concurrent_inventory_publication")

    database = _ProjectionDatabase(
        source_rows=initial_rows,
        before_advisory_lock=change_sources_at_first_lock,
    )
    original_builder = projection.build_relation_views_from_postgres_rows
    original_fingerprint = projection.relation_source_fingerprint

    def recording_fingerprint(rows):
        database.events.append("fingerprint")
        return original_fingerprint(rows)

    def recording_builder(config, rows):
        database.events.append("pure_build")
        return original_builder(config, rows)

    monkeypatch.setattr(projection, "relation_source_fingerprint", recording_fingerprint)
    monkeypatch.setattr(projection, "build_relation_views_from_postgres_rows", recording_builder)

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    assert metadata["built_from_fingerprint"] == changed_fingerprint
    assert "Paul Gilbert" in result["relation_views"]["artists"]
    assert database.events.count("advisory_lock") >= 2
    first_lock = database.events.index("advisory_lock")
    next_source_load = database.events.index("source_load", first_lock)
    next_fingerprint = database.events.index("fingerprint", next_source_load)
    next_build = database.events.index("pure_build", next_fingerprint)
    assert "commit" in database.events[first_lock:next_source_load]
    assert first_lock < next_source_load < next_fingerprint < next_build


@pytest.mark.parametrize("initial_status", ["ready", "stale"])
@pytest.mark.parametrize("changed_marker", ["inventory_mutation_revision", "source_gallery_generation"])
def test_projection_retries_inventory_revision_change_with_unchanged_metadata(monkeypatch, initial_status, changed_marker):
    monkeypatch.setattr(projection, "Jsonb", None)
    initial_rows = _morse_rows()
    changed_rows = deepcopy(initial_rows)
    changed_rows[1].update(owner_artist_name="Paul Gilbert", album_artist="Paul Gilbert",
                           member_artist_name="Paul Gilbert")
    metadata = {
        "status": initial_status,
        "builder_version": "local-relation-builder-v9",
        "source_fingerprint": "a" * 64,
        "built_from_fingerprint": "a" * 64,
    }

    def change_sources_at_first_lock(database, lock_count):
        if lock_count == 1:
            database.source_rows = changed_rows
            database.valid_artist_keys.add("paul gilbert")
            setattr(database, changed_marker, getattr(database, changed_marker) + 1)
            assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY] == metadata

    database = _ProjectionDatabase(
        scan_cache={"relation_views": _complete_relation_views(),
                    projection.RELATION_PROJECTION_METADATA_KEY: metadata},
        source_rows=initial_rows, before_advisory_lock=change_sources_at_first_lock,
    )

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert database.events.count("source_load") == 2
    assert "Paul Gilbert" in result["relation_views"]["artists"]
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["built_from_fingerprint"] == (
        projection.relation_source_fingerprint(changed_rows)
    )
    assert "inventory_mutation_revision" not in database.scan_cache
    assert "as inventory_mutation_revision" in projection._load_scan_cache_sql()
    assert "source_gallery_generation" not in database.scan_cache
    assert "as source_gallery_generation" in projection._load_scan_cache_sql()


def test_inventory_publication_over_an_already_stale_projection_forces_a_rebuild_from_current_sources(
    monkeypatch,
):
    """A watcher event that lands while a pending rebuild is building only flips
    an already-stale status to stale again; its revision still invalidates the
    build, so its new artist is not lost behind a ready publication."""
    monkeypatch.setattr(projection, "Jsonb", None)
    initial_rows = _morse_rows()
    changed_rows = deepcopy(initial_rows)
    changed_rows[1]["owner_artist_name"] = "Paul Gilbert"
    changed_rows[1]["album_artist"] = "Paul Gilbert"
    changed_rows[1]["member_artist_name"] = "Paul Gilbert"
    stale_metadata = {
        "status": "stale",
        "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
        "source_fingerprint": "fingerprint-at-the-earlier-watcher-event",
        "built_from_fingerprint": "fingerprint-of-the-last-ready-projection",
        "rebuild_reason": "scan_inventory_changed",
    }

    def watcher_publication_at_first_lock(database, lock_count):
        if lock_count == 1:
            database.source_rows = changed_rows
            database.valid_artist_keys.add("paul gilbert")
            database.inventory_mutation_revision += 1
            assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY] == stale_metadata

    database = _ProjectionDatabase(
        scan_cache={
            "relation_views": _complete_relation_views(),
            projection.RELATION_PROJECTION_METADATA_KEY: deepcopy(stale_metadata),
        },
        source_rows=initial_rows,
        before_advisory_lock=watcher_publication_at_first_lock,
    )

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    assert metadata["status"] == "ready"
    assert metadata["built_from_fingerprint"] == projection.relation_source_fingerprint(changed_rows)
    assert "Paul Gilbert" in result["relation_views"]["artists"]
    assert database.events.count("source_load") == 2


def test_exhausted_retries_do_not_overwrite_concurrently_published_ready_metadata(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    rows = _morse_rows()
    current_fingerprint = projection.relation_source_fingerprint(rows)
    ready_metadata = projection.build_ready_relation_projection_metadata(
        current_fingerprint,
        reason="concurrent_scan_publication",
        duration_ms=1,
    )

    def publish_changed_metadata(database, lock_count):
        if lock_count <= 3:
            database.scan_cache = {
                "relation_views": _complete_relation_views(),
                projection.RELATION_PROJECTION_METADATA_KEY: {
                    "status": "stale",
                    "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
                    "source_fingerprint": f"changed-source-{lock_count}",
                    "built_from_fingerprint": f"previous-source-{lock_count}",
                    "rebuild_reason": "scan_inventory_changed",
                },
            }
        elif lock_count == 4:
            database.scan_cache = {
                "relation_views": _complete_relation_views(),
                projection.RELATION_PROJECTION_METADATA_KEY: deepcopy(ready_metadata),
            }

    database = _ProjectionDatabase(
        source_rows=rows,
        before_advisory_lock=publish_changed_metadata,
    )

    with pytest.raises(RuntimeError, match="sources changed during all bounded publication attempts"):
        projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    assert database.advisory_lock_count == 4
    assert metadata["status"] == "ready"
    assert metadata["source_fingerprint"] == current_fingerprint
    assert metadata["built_from_fingerprint"] == current_fingerprint


def test_relation_projection_shapes_sources_before_short_locked_publication(monkeypatch):
    monkeypatch.setattr(projection, "Jsonb", None)
    database = _ProjectionDatabase(source_rows=_morse_rows())
    original_fingerprint = projection.relation_source_fingerprint
    original_builder = projection.build_relation_views_from_postgres_rows

    def recording_fingerprint(rows):
        database.events.append("fingerprint")
        return original_fingerprint(rows)

    def recording_builder(config, rows):
        database.events.append("pure_build")
        return original_builder(config, rows)

    monkeypatch.setattr(projection, "relation_source_fingerprint", recording_fingerprint)
    monkeypatch.setattr(projection, "build_relation_views_from_postgres_rows", recording_builder)

    result = projection.ensure_relation_projection_ready(_config(), connect=database.connect)

    assert result["ready"] is True
    rebuild_events = [
        event
        for event in database.events
        if event in {
            "source_load",
            "fingerprint",
            "pure_build",
            "inventory_advisory_lock",
            "advisory_lock",
            "family_replace",
            "search_projection_replace",
            "scan_cache_save",
            "commit",
        }
    ]
    # Search rows are replaced before the snapshot that declares them ready.
    assert rebuild_events[-11:] == [
        "source_load",
        "fingerprint",
        "pure_build",
        "inventory_advisory_lock",
        "advisory_lock",
        "family_replace",
        "search_projection_replace",
        "search_projection_replace",
        "family_replace",
        "scan_cache_save",
        "commit",
    ]
    metadata = database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]
    assert {row["source_fingerprint"] for row in database.search_projection} == {
        metadata["source_fingerprint"],
    }

    locks = [sql for sql, _params in database.executed if "pg_advisory_xact_lock" in sql]
    assert locks == [
        projection.inventory_publication_advisory_lock_sql(),
        projection.relation_projection_advisory_lock_sql(),
    ]


@pytest.mark.parametrize("cancel_follower", [False, True])
def test_concurrent_relation_readiness_callers_share_one_source_build(monkeypatch, cancel_follower):
    from concurrent.futures import Future, ThreadPoolExecutor
    from threading import Event
    from music_app.services import relation_projection_postgres as relations

    entered, joined, release, cancelled = Event(), Event(), Event(), Event()
    builds = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout=timeout)

    def build(config, **kwargs):
        builds.append(True)
        entered.set()
        assert release.wait(5)
        return {"status": "ready"}

    monkeypatch.setattr(relations, "Future", ObservedFuture)
    monkeypatch.setattr(relations, "_ensure_relation_projection_ready", build)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://single-flight-fixture"}
    with ThreadPoolExecutor(max_workers=2) as executor:
        owner = executor.submit(relations.ensure_relation_projection_ready, config)
        try:
            assert entered.wait(5)
            follower = executor.submit(
                relations.ensure_relation_projection_ready, dict(config), connect=lambda url: None,
                cancel_requested=cancelled,
            )
            assert joined.wait(5)
            assert builds == [True]
            if cancel_follower:
                cancelled.set()
                with pytest.raises(InterruptedError, match="cancelled"):
                    follower.result(timeout=1)
                assert not owner.done()
        finally:
            release.set()
        assert owner.result(timeout=5) == {"status": "ready"}
        if not cancel_follower:
            assert follower.result(timeout=5) == {"status": "ready"}
    assert config["ALBUM_HAVEN_APP_DATABASE_URL"] not in relations._RELATION_REPAIRS


@pytest.mark.parametrize(
    ('relation_views', 'expected_reason'),
    [(None, 'missing_projection'), ({'alias_to_canonical': {}}, 'incomplete_projection')],
)
def test_missing_normalized_index_preserves_legacy_readiness_reason(relation_views, expected_reason):
    scan_cache = {'normalized_relation_ready': False, 'relation_views': relation_views}
    assert projection.relation_projection_readiness_stale_reason(scan_cache) == expected_reason


def test_valid_legacy_projection_requires_normalized_index():
    scan_cache = {
        'relation_views': _complete_relation_views(),
        'normalized_relation_ready': False,
        projection.RELATION_PROJECTION_METADATA_KEY: projection.build_ready_relation_projection_metadata(
            'current-source', reason='existing_ready_projection', duration_ms=1,
        ),
    }
    assert projection.relation_projection_stale_reason(scan_cache) == ''
    assert projection.relation_projection_readiness_stale_reason(scan_cache) == 'normalized_relation_index_not_initialized'


def test_scoped_relation_sql_checks_its_replacements_without_assert():
    """Review L5: the scoped relation SQL is the whole-library SQL with keyed lookups replaced in. It checked
    each replacement with assert, which python -O strips, so a lost target would silently read the library.
    The checks raise explicitly, and every replacement applies."""
    import ast
    import inspect

    from music_app.services import relation_projection_postgres as relations

    tree = ast.parse(inspect.getsource(relations._relation_source_rows_sql))
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Assert)]
    scoped = relations._relation_source_rows_sql(scoped=True)
    assert "scoped_tracks as materialized" in scoped
    assert "join library.local_album_featured_artists" not in scoped


@pytest.mark.parametrize("metadata", [
    None,  # the published readiness is gone
    {"status": "ready", "builder_version": "local-relation-builder-v10", "source_fingerprint": "old",
     "built_from_fingerprint": "old"},  # published by an older builder
])
def test_startup_owner_rebuilds_an_initialized_library_whose_published_readiness_is_gone(monkeypatch, metadata):
    """FTC-GALLERY-STARTUP-005Q: no journal replay or stored row stands in for it; requests keep serving the
    stored rows, and only the start-up owner runs the one-time build, reporting each step."""
    from music_app.services import scoped_relation_projection as scoped

    monkeypatch.setattr(projection, "Jsonb", None)
    scan_cache = {"relation_views": _complete_relation_views()}
    if metadata is not None:
        scan_cache[projection.RELATION_PROJECTION_METADATA_KEY] = metadata
    database = _ProjectionDatabase(scan_cache=scan_cache, source_rows=_morse_rows())
    snapshot = projection._relation_projection_scan_cache_from_row
    monkeypatch.setattr(projection, "_relation_projection_scan_cache_from_row", lambda row: {
        **snapshot(row), "normalized_relation_initialized": True, "normalized_relation_dirty": True})

    def refuse(*_args, **_kwargs):
        raise projection.RelationReconciliationRequired("Legacy publication is not ready.")

    monkeypatch.setattr(scoped, "ensure_pending_relation_projection_ready", refuse)
    monkeypatch.setattr(scoped, "load_current_relation_state",
                        lambda _config, connect=None: {"relation_views": _complete_relation_views()})

    served = projection.ensure_relation_projection_ready(_config(), connect=database.connect)
    assert served["rebuild_reason"] == "reconciliation_required"
    assert "source_load" not in database.events

    updates = []
    result = projection.ensure_relation_projection_ready(
        _config(), connect=database.connect, rebuild_unpublished=True, progress=updates.append)

    assert result["startup_rebuilt"] is True
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["status"] == "ready"
    assert database.scan_cache[projection.RELATION_PROJECTION_METADATA_KEY]["builder_version"] == (
        projection.RELATION_PROJECTION_BUILDER_VERSION)
    assert [update["step"] for update in updates if update["state"] == "running"] == [1, 2, 3, 4]
    assert updates[-1]["state"] == "completed"
    assert all(update["steps"] == projection.FULL_BUILD_STEPS for update in updates)


def test_startup_owner_still_serves_stored_rows_for_a_journaled_staleness(monkeypatch):
    """A readiness only marked stale (status, fingerprint) belongs to the journal replay, never a full build."""
    from music_app.services import scoped_relation_projection as scoped

    fingerprint = projection.relation_source_fingerprint(_morse_rows())
    database = _ProjectionDatabase(scan_cache={
        "relation_views": _complete_relation_views(),
        projection.RELATION_PROJECTION_METADATA_KEY: {
            "status": "stale", "builder_version": projection.RELATION_PROJECTION_BUILDER_VERSION,
            "source_fingerprint": fingerprint, "built_from_fingerprint": fingerprint},
    }, source_rows=_morse_rows())
    snapshot = projection._relation_projection_scan_cache_from_row
    monkeypatch.setattr(projection, "_relation_projection_scan_cache_from_row", lambda row: {
        **snapshot(row), "normalized_relation_initialized": True})
    monkeypatch.setattr(scoped, "load_current_relation_state",
                        lambda _config, connect=None: {"relation_views": _complete_relation_views()})
    updates = []

    result = projection.ensure_relation_projection_ready(
        _config(), connect=database.connect, rebuild_unpublished=True, progress=updates.append)

    assert result["rebuild_reason"] == "reconciliation_required"
    assert "source_load" not in database.events
    assert updates == []


@pytest.mark.parametrize("metadata", [None, {}])
def test_absent_readiness_metadata_reads_as_missing_however_it_is_loaded(metadata):
    """Browse's snapshot SQL coalesces the absent object to {}; readiness reads it as NULL (005Q)."""
    assert projection.relation_projection_metadata_stale_reason(metadata) == "missing_readiness_metadata"


def test_start_up_projection_read_steps_aside_for_a_request_and_reads_again_after_it():
    """11-30 (FIRST-SEARCH-AFTER-LOAD): the start-up read of the stored projection (the whole library's
    relation views) slowed a first search beside it. A request arriving mid-read cancels the read; it runs
    again only once the request has finished."""
    import contextvars

    from music_app.services import foreground_requests

    stop = Event()
    executions = []
    request_finished = Event()

    class SnapshotConnection:
        def __init__(self):
            self.cancelled = Event()

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc, _traceback):
            return False

        def execute(self, _sql, _params=None):
            executions.append({"request_finished": request_finished.is_set()})
            if len(executions) == 1:
                request = foreground_requests.foreground_request()
                # The request's own context (as its ASGI task has): it starts and ends there.
                request_context = contextvars.copy_context()
                request_context.run(request.__enter__)  # the first search arrives mid-read

                def finish_request():
                    assert self.cancelled.wait(timeout=5), "the read is cancelled for the request"
                    request_finished.set()
                    request_context.run(request.__exit__, None, None, None)

                Thread(target=finish_request, daemon=True).start()
                assert self.cancelled.wait(timeout=5)
                raise RuntimeError("canceling statement due to user request")
            return _Cursor([{"relation_views": {"artists": []}}])

        def cancel(self):
            self.cancelled.set()

    row = projection._read_relation_projection_snapshot_between_requests(
        lambda _url: SnapshotConnection(), "postgresql://test/isolated", stop,
    )

    assert row == {"relation_views": {"artists": []}}
    assert executions == [{"request_finished": False}, {"request_finished": True}]
    assert not foreground_requests.busy()


def test_start_up_projection_read_stops_with_the_warm_up_while_a_request_is_in_flight():
    from music_app.services import foreground_requests

    stop = Event()
    stop.set()
    with foreground_requests.foreground_request():
        with pytest.raises(InterruptedError):
            projection._read_relation_projection_snapshot_between_requests(
                lambda _url: pytest.fail("no read starts once the warm-up stops"), "postgresql://test/isolated", stop,
            )
