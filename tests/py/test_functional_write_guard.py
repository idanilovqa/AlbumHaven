"""The functional write guard (scripts/ci/functional_write_guard.py, P9-CI-033)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "scripts" / "ci"))
import functional_write_guard as guard  # noqa: E402
from tests.e2e.support import isolatedPostgres  # noqa: E402


def _resolver(media_root: str = "C:/runner/fixture/media") -> guard._Resolver:
    """Rows encoded as COPY writes them (a backslash doubled), keyed by primary key."""
    decoded = {
        "library.local_track_files": [
            {"id": "1", "track_id": "10", "private_path": "C:\\runner\\fixture\\media\\Owned\\Album\\CD 1\\01.flac"},
            {"id": "2", "track_id": "20", "private_path": "C:\\runner\\fixture\\media\\ДДТ\\Студийные записи\\01.flac"},
        ],
        "library.local_tracks": [{"id": "10", "album_id": "100"}, {"id": "20", "album_id": "200"}],
        "library.local_albums": [
            {"id": "100", "album_key": "owned", "artist_id": "7"}, {"id": "200", "album_key": "ddt", "artist_id": "7"},
        ],
        "app.bootstrap_owners": [{"account_id": "42"}],
        "app.accounts": [{"id": "42"}, {"id": "43"}],
    }
    columns = {name: list(table) for name, table in guard.RESOLUTION_TABLES.items()}
    image = {
        name: {
            row.get("id", str(index)): ("h", "\t".join(row[column].replace("\\", "\\\\") for column in columns[name]))
            for index, row in enumerate(rows)
        }
        for name, rows in decoded.items()
    }
    return guard._Resolver(media_root, image, {}, columns)


def test_copy_text_fields_are_unescaped_and_null_is_none():
    assert guard._field("\\N") is None
    assert guard._field("a\\tb\\\\c\\nd") == "a\tb\\c\nd"


def test_each_reference_resolves_to_media_relative_folders():
    resolver = _resolver()
    assert resolver.folders("track", "10") == ({"Owned/Album/CD 1"}, "all")
    assert resolver.folders("album", "200") == ({"ДДТ/Студийные записи"}, "all")
    assert resolver.folders("album_key", "owned") == ({"Owned/Album/CD 1"}, "any")
    assert resolver.folders("artist", "7") == ({"Owned/Album/CD 1", "ДДТ/Студийные записи"}, "any")
    assert resolver.folders("path", "c:/RUNNER/fixture/media/Owned/Album/cover.jpg") == ({"Owned/Album"}, "all")
    assert resolver.folders("folder", "C:/runner/fixture/media/Owned/Album") == ({"Owned/Album"}, "all")
    assert resolver.folders("path", "C:/runner/fixture/media/loose.mp3") == (None, "all")
    assert resolver.folders("path", "D:/elsewhere/loop.wav") == (None, "all")
    assert resolver.folders("track", "999") == (None, "all")


def test_owner_rules_follow_the_catalog():
    resolver = _resolver()
    track = {"owner": [["id", "track"]]}
    assert guard._owner(track, {"id": "20"}, resolver) == ("folders", "all", ("ДДТ/Студийные записи",))
    mbid = {"owner": [["track_id", "track"], ["album_id", "album"]]}
    assert guard._owner(mbid, {"track_id": None, "album_id": "100"}, resolver)[2] == ("Owned/Album/CD 1",)
    accounts = guard._LiveResolver(None, "C:/runner/fixture/media", resolver, {"42"}, {"42", "43"})
    account = {"account": "account_id"}
    assert guard._owner(account, {"account_id": "42"}, accounts) == ("account", "worker")
    assert guard._owner(account, {"account_id": "43"}, accounts) == ("account", "image")
    assert guard._owner(account, {"account_id": "99"}, accounts) == ("account", "created")
    assert guard._owner({"kind": "aggregate"}, {}, resolver) == ("kind", "aggregate")
    assert guard._owner(None, {}, resolver) == ("kind", "unclassified")
    assert guard._owner(track, {"id": "999"}, resolver) == ("unresolved", "track:id")


def test_the_catalog_names_valid_references_and_kinds(tmp_path):
    assert guard.load_catalog()
    bad = tmp_path / "catalog.json"
    bad.write_text('{"tables": {"library.x": {"owner": [["id", "row"]]}}}', encoding="utf-8")
    with pytest.raises(ValueError, match="owner references"):
        guard.load_catalog(bad)
    bad.write_text('{"tables": {"library.x": {}}}', encoding="utf-8")
    with pytest.raises(ValueError, match="needs an owner"):
        guard.load_catalog(bad)


def _isolated_urls():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs are not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    return setup_url


def _read_only(url: str):
    # The guard only reads: under a read-only session any write it attempted would fail.
    connection = psycopg.connect(url, autocommit=True)
    connection.execute("set default_transaction_read_only = on")
    return connection


def test_every_application_table_is_classified_with_existing_columns():
    with _read_only(_isolated_urls()) as connection:
        assert guard.catalog_problems(guard._table_shapes(connection), guard.load_catalog()) == []


def test_writes_names_each_changed_row_by_its_folder_and_never_writes(tmp_path):
    setup_url = _isolated_urls()
    token = "guard-" + uuid4().hex
    media_root = f"/{token}/media"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute(
            "select l.id from app.bootstrap_owners o join library.libraries l on l.owner_account_id = o.account_id "
            "where o.owner_key = 'local-bootstrap-owner'"
        ).fetchone()["id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active) "
            "values (%s, %s, 'main_library', true) returning id", (library_id, media_root),
        ).fetchone()["id"]
        artist_id = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name) values (%s, %s, %s) returning id",
            (library_id, token, token),
        ).fetchone()["id"]
        tracks = {}
        for folder in ("Owned Artist/Owned Album", "Shared Artist/Shared Album"):
            album_id = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title) "
                "values (%s, %s, %s, %s) returning id", (library_id, artist_id, f"{token}-{folder}", folder),
            ).fetchone()["id"]
            track_id = connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title) "
                "values (%s, %s, %s, %s, 'Track') returning id", (library_id, album_id, artist_id, f"{token}-{folder}"),
            ).fetchone()["id"]
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path) values (%s, %s, %s)",
                (track_id, root_id, f"{media_root}/{folder}/01.flac"),
            )
            tracks[folder] = (album_id, track_id)
        connection.commit()
    try:
        with _read_only(setup_url) as connection:
            guard.fingerprint(connection, tmp_path, "ready", keep_rows=True)
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_tracks set title = 'Changed' where id = %s",
                               (tracks["Shared Artist/Shared Album"][1],))
            album_id = tracks["Owned Artist/Owned Album"][0]
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title) "
                "values (%s, %s, %s, %s, 'New')", (library_id, album_id, artist_id, f"{token}-new"),
            )
            connection.commit()
        with _read_only(setup_url) as connection:
            report = guard.writes(connection, tmp_path, "ready", media_root, detail=True)
        tracks_changed = {
            entry["op"]: entry["owner"]["folders"] for entry in report["writes"]
            if entry["table"] == "library.local_tracks" and entry["owner"].get("match") == "all"
        }
        assert tracks_changed["update"].get("Shared Artist/Shared Album") == 1
        assert tracks_changed["insert"].get("Owned Artist/Owned Album") == 1
        assert "Owned Artist/Owned Album" not in tracks_changed["update"]
        # The detail names the changed column with its value before and after, and shows inserted rows.
        updated = report["details"]["library.local_tracks"]["update"]
        assert "title" in updated["columns"]
        shared_track = str(tracks["Shared Artist/Shared Album"][1])
        assert [sample["title"] for sample in updated["samples"] if sample["key"] == shared_track] == [["Track", "Changed"]]
        inserted = report["details"]["library.local_tracks"]["insert"]["samples"]
        assert any(sample.get("title") == "New" for sample in inserted)
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("delete from library.local_track_files where library_root_id = %s", (root_id,))
            connection.execute("delete from library.local_tracks where artist_id = %s", (artist_id,))
            connection.execute("delete from library.local_albums where artist_id = %s", (artist_id,))
            connection.execute("delete from library.local_artists where id = %s", (artist_id,))
            connection.execute("delete from library.library_roots where id = %s", (root_id,))
            connection.commit()


def test_detail_values_are_cut_short():
    assert guard._short("x" * 200) == "x" * guard.DETAIL_VALUE_CHARS + "..."
    assert guard._short({"b": 1, "a": "é"}) == '{"a": "é", "b": 1}'
    assert guard._short(None) is None


def test_detail_names_the_changed_key_paths_of_a_json_column():
    before = {"profile": "functional-core", "scan_cache": {"last_scan": 1.0, "root": "r"}, "removed": 1}
    after = {"profile": "functional-core", "scan_cache": {"last_scan": 2.0, "root": "r"}, "revision": 2}
    assert guard._json_paths(before, after) == {"scan_cache.last_scan", "removed", "revision"}
    # Paths stop at the configured depth; equal documents and non-objects have none.
    assert guard._json_paths({"a": {"b": {"c": 1}}}, {"a": {"b": {"c": 2}}}) == {"a.b"}
    assert guard._json_paths(before, dict(before)) == set()
    assert guard._json_paths("old", "new") == set()


def test_a_reference_the_live_rows_no_longer_name_resolves_through_the_image():
    live = guard._LiveResolver(None, "C:/runner/fixture/media", _resolver(), set(), set())
    live.live[("track", "10")] = {"Owned/Moved"}
    assert live.folders("track", "10") == ({"Owned/Moved"}, "all")
    # Track 20 was deleted: only the image still names its folder.
    assert live.folders("track", "20") == ({"ДДТ/Студийные записи"}, "all")
    assert live.folders("artist", "7")[1] == "any"


def _library_row(revision, last_scan=1.0, updated_at="2026-12-13T01:00:00+00:00"):
    return {"id": 2, "name": "Local Library", "updated_at": updated_at, "metadata": {
        "inventory_mutation_revision": revision, "scan_cache": {"last_scan": last_scan, "source": "scan"}}}


def test_a_library_update_that_only_bumps_the_inventory_revision_is_an_aggregate(tmp_path, monkeypatch):
    allowed = guard.load_catalog()["library.libraries"]["aggregateUpdates"]
    assert allowed == ["metadata.inventory_mutation_revision", "updated_at"]
    (tmp_path / "library.libraries.rows.tsv").write_text(
        "\n".join(f"{key}\t{json.dumps(row)}" for key, row in {
            "1": _library_row(4), "2": _library_row(4), "3": _library_row(4)}.items()) + "\n", encoding="utf-8")
    live = {
        # Only the revision and updated_at: an aggregate.
        "1": _library_row(5, updated_at="2026-12-13T02:00:00+00:00"),
        # The revision and the rescan's last_scan: the whole update stays global.
        "2": _library_row(5, last_scan=2.0, updated_at="2026-12-13T02:00:00+00:00"),
        # Only last_scan.
        "3": _library_row(4, last_scan=2.0),
    }
    monkeypatch.setattr(guard, "_copy_rows", lambda _connection, _statement: "".join(
        f"{key}\t{json.dumps(row)}\n" for key, row in live.items()).encode("utf-8"))
    monkeypatch.setattr(guard, "_select_rows", lambda name, shape: None)
    assert guard._aggregate_only_keys(tmp_path, None, {}, "library.libraries", {"1", "2", "3"}, allowed) == {"1"}
    # An image that kept no rows (missing, deploy) charges every update.
    assert guard._aggregate_only_keys(tmp_path / "none", None, {}, "library.libraries", {"1"}, allowed) == set()


def test_aggregate_updates_are_only_for_global_tables(tmp_path):
    bad = tmp_path / "catalog.json"
    bad.write_text('{"tables": {"library.x": {"kind": "aggregate", "aggregateUpdates": ["updated_at"]}}}',
                   encoding="utf-8")
    with pytest.raises(ValueError, match="aggregateUpdates"):
        guard.load_catalog(bad)


@pytest.mark.parametrize(("change", "owner"), [
    ("jsonb_set(metadata, '{inventory_mutation_revision}', to_jsonb(coalesce((metadata->>'inventory_mutation_revision')::bigint, 0) + 1))",
     {"kind": "aggregate"}),
    ("jsonb_set(jsonb_set(metadata, '{inventory_mutation_revision}', to_jsonb(coalesce((metadata->>'inventory_mutation_revision')::bigint, 0) + 1)),"
     " '{last_scan}', to_jsonb(extract(epoch from now())))", {"kind": "global"}),
])
def test_writes_charges_the_library_row_by_the_paths_it_changed(tmp_path, change, owner):
    setup_url = _isolated_urls()
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, metadata, updated_at = connection.execute(
            "select l.id, l.metadata, l.updated_at from app.bootstrap_owners o join library.libraries l"
            " on l.owner_account_id = o.account_id where o.owner_key = 'local-bootstrap-owner'"
        ).fetchone().values()
    try:
        with _read_only(setup_url) as connection:
            guard.fingerprint(connection, tmp_path, "ready", keep_rows=True)
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(f"update library.libraries set metadata = {change}, updated_at = now() where id = %s",
                               (library_id,))
            connection.commit()
        with _read_only(setup_url) as connection:
            report = guard.writes(connection, tmp_path, "ready", "/unused/media")
        assert [entry["owner"] for entry in report["writes"] if entry["table"] == "library.libraries"] == [owner]
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.libraries set metadata = %s, updated_at = %s where id = %s",
                               (psycopg.types.json.Jsonb(metadata), updated_at, library_id))
            connection.commit()
