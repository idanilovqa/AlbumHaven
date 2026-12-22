"""Summary identities must survive the Postgres detail candidate lookup."""

import pytest

from music_app.services import library_browse_postgres as browse
from music_app.services.library import _duplicate_album_identity_values


pytestmark = pytest.mark.usefixtures("whole_alias_maps_bridge")


@pytest.mark.parametrize(("requested_year", "requested_base"), [
    ("1988", "ддт::студийные записи"),
    ("1999", "ддт::студийные записи"),
    ("2005", "ддт::студийные записи"),
    ("1988", "ддт::missing title"),
    ("1988", "foreign artist::foreign title"),
])
def test_separate_release_summary_key_resolves_composite_persisted_credit(monkeypatch, requested_year, requested_base):
    monkeypatch.setattr("music_app.services.library_browse_postgres._require_duplicate_identity_helpers",
                        lambda _connection, _database_url: None)  # The fake has the identity helpers.
    base = "ддт::студийные записи"
    rows = []
    for identifier, artist, title, year in [
        (1, "ДДТ", "Студийные записи", "1988"),
        (1, "ДДТ", "Студийные записи", "1999"),
        (2, "ДДТ", "Other title", "1988"),
        (3, "Other artist", "Студийные записи", "1988"),
        (4, "Foreign artist", "Foreign title", "1988"),
        (5, "ДДТ", "Студийные записи", "1988"),
    ]:
        path = f"/music/{identifier}/{year}/01.flac"
        rows.append({
            "album_id": identifier,
            "library_id": 2 if identifier in {4, 5} else 1,
            "album_key": f"composite credit {identifier}::{title.casefold()}",
            "album_title": title,
            "album_release_year": None,
            "album_cover_path": None,
            "album_metadata": {"album_artist": artist, "artists": [artist]},
            "artist_name": artist,
            "track_id": identifier * 10000 + int(year),
            "track_key": f"{identifier}-{year}",
            "track_title": "Track",
            "track_number": 1,
            "disc_number": 1,
            "duration_seconds": 90,
            "file_private_path": path,
            "file_entry": {"path": path, "album": title, "album_artist": artist,
                           "artist": artist, "title": "Track", "year": year,
                           "track_number": 1, "disc_number": 1},
            "ignored_repair_keys": [],
            "separate_release_keys": [base, "foreign artist::foreign title"],
            "duplicate_file_count": 1,
        })

    selected = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, params=None):
            sql = " ".join(sql.split())
            if (
                sql.upper().startswith("SET LOCAL ")
                or "library.ignored_repair_intents" in sql
            ):
                # Planner settings (2aa35a1f7) and pending Ignore intents (deadlock part 3; none here)
                # carry no inventory scope. The known-artist lookup rides on the keyed row read.
                self.result = []
                return self
            if "album_keys" in (params or {}):
                # The keyed candidate read stays scoped to the local library: another library with an
                # identical identity is excluded.
                assert "libraries.owner_account_id = owners.account_id" in sql
                assert "owners.owner_key = 'local-bootstrap-owner'" in sql
                own = [row for row in rows if row["library_id"] == 1]

                def identity(row):
                    return _duplicate_album_identity_values(
                        row["artist_name"], row["album_title"], row["file_entry"]["year"])

                wanted = {identity(row) for row in own if row["album_key"] in params["album_keys"]}
                self.result = [{"album_id": album_id, "pg17_superset": False}
                               for album_id in sorted({row["album_id"] for row in own if identity(row) in wanted})]
                return self
            if "album_ids" in (params or {}):
                selected.extend(params["album_ids"])
                self.result = [row for row in rows if row["album_id"] in params["album_ids"]]
            else:
                # The item's albums come from the persisted index, read by key and scoped before returning
                # rows: the album stored under the release key and the albums holding the item's tracks.
                # Another library with an identical identity is excluded.
                assert "library.problematic_index_items" in sql
                assert "libraries.owner_account_id = owners.account_id" in sql
                assert "libraries.name = 'Local Library'" in sql
                assert "libraries.library_kind = 'local'" in sql
                assert "albums.library_id = (select library_id from library_scope)" in sql
                assert "owners.owner_key = 'local-bootstrap-owner'" in sql
                assert params == {"item_key": key, "release_key": requested_base}
                listed_paths = {path for item in summary if item["key"] == params["item_key"]
                                for path in item["track_paths"]}
                self.result = [dict(row, album=row["album_title"],
                                    album_artist=row["artist_name"],
                                    year=row["file_entry"]["year"])
                               for row in rows if row["library_id"] == 1 and (
                                   row["file_private_path"] in listed_paths
                                   or row["album_key"] == params["release_key"])]
            return self

        def fetchall(self):
            return self.result

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "identity-regression"},
        connect=lambda _url: Connection(),
    )
    monkeypatch.setattr(browse, "_duplicate_inventory_fingerprint", lambda _connection: None)
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_kwargs: {})
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **_kwargs: [])
    summary = [browse._problematic_album_summary_payload(album)
               for album in browse._problematic_album_projection_payloads(
                   [row for row in rows if row["library_id"] == 1])]
    key = f"{requested_base}::year::{requested_year}"
    expected = requested_year != "2005" and requested_base == base
    if expected:
        assert key in {item["key"] for item in summary}
    detail = repository.build_problematic_file_detail_payload(key)
    if not expected:
        assert detail is None
    else:
        assert detail is not None
        assert detail["key"] == key
        assert detail["year"] == requested_year
        assert [track["path"] for track in detail["tracks"]] == [f"/music/1/{requested_year}/01.flac"]
    assert set(selected) <= {1}


def test_problematic_detail_without_a_matching_album_runs_no_whole_library_duplicate_sql(monkeypatch):
    """A Problematic Files detail whose separate-release key matches no album has no duplicate identity to
    look up: it reads no duplicate candidates at all, never the whole library's identity index."""
    statements = []

    class Connection:
        result = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, params=None):
            statements.append(" ".join(sql.split()))
            self.result = []
            return self

        def fetchall(self):
            return self.result

        def fetchone(self):
            return None

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "pf-no-key-duplicates"}, connect=lambda _url: Connection(),
    )
    monkeypatch.setattr(repository, "queue_utility_projection_prewarm", lambda _kind: None)
    # A migrated database: the year key's own keyed duplicate read (its album only) may run.
    monkeypatch.setattr(browse, "_DUPLICATE_IDENTITY_HELPERS_READY", {"pf-no-key-duplicates"})

    rows = repository._load_problematic_file_rows(album_key="nobody::no such album::year::2001")

    assert rows == []
    whole_library = [sql for sql in statements
                     if "inventory_mutation_revision" in sql or "select distinct albums.id as album_id" in sql]
    assert whole_library == [], whole_library
