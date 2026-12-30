from __future__ import annotations

from music_app.services.local_cover_provenance import (
    attach_local_cover_sources,
    load_local_cover_sources,
    record_local_cover_provenance,
)

TASK = "0f8e3c1a-2b4d-4e6f-8a9b-1c2d3e4f5a6b"


class Connection:
    def __init__(self, rows=()):
        self.calls = []
        self.rows = list(rows)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        rows = self.rows
        return type("Cursor", (), {"fetchall": lambda _self: rows})()


def test_a_downloaded_cover_records_its_provider_per_file():
    # Owner 2026-11-17: a cover downloaded from a provider keeps that provider's badge.
    connection = Connection()
    record_local_cover_provenance(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, library_id=1,
        provenance={
            "/music/Album/cover.jpg": {"source": "discogs", "source_label": "Discogs",
                                       "lookup_task_id": TASK.replace("-", ""), "candidate_id": "c1"},
            "/music/Album/cover-2.jpg": {"source": ""},
        },
        connect=lambda _url: connection,
    )

    assert len(connection.calls) == 1
    sql, params = connection.calls[0]
    assert "local_cover_provenance_record" in sql and "on conflict (library_id, path) do update" in sql
    assert params == (1, "/music/Album/cover.jpg", "discogs", "Discogs", TASK, "c1", None, None)


class RoundTripConnection(Connection):
    """Keeps recorded rows by (library, path) so a load reads back what a save wrote."""

    def __init__(self):
        super().__init__()
        self.table = {}

    def execute(self, sql, params=()):
        if "local_cover_provenance_record" in sql:
            library_id, path, source, label, _task, _candidate, album_url, edition = params
            self.table[(library_id, path)] = {
                "path": path, "source": source, "source_label": label, "album_url": album_url, "edition": edition,
            }
            self.rows = []
        else:
            _album_id, library_id, paths = params
            self.rows = [row for (lib, path), row in self.table.items() if lib == library_id and path in paths]
        return super().execute(sql, params)


def test_a_downloaded_covers_album_page_round_trips_and_older_rows_keep_none():
    # Owner 2026-12-05: the badge links to the provider's page for the album. Only an http(s) link the
    # provider gave is kept; a row without one (every cover downloaded before 0351) reads back without it.
    connection = RoundTripConnection()
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
    record_local_cover_provenance(
        config, library_id=1,
        provenance={
            "/music/Album/cover.jpg": {"source": "apple", "source_label": "Apple Music",
                                       "album_url": " https://music.apple.com/us/album/test/1 "},
            "/music/Album/cover-2.jpg": {"source": "deezer", "album_url": "javascript:alert(1)"},
            "/music/Album/cover-3.jpg": {"source": "discogs", "edition": "1993, Japan"},
        },
        connect=lambda _url: connection,
    )

    assert load_local_cover_sources(
        config, library_id=1,
        paths=["/music/Album/cover.jpg", "/music/Album/cover-2.jpg", "/music/Album/cover-3.jpg"],
        connect=lambda _url: connection,
    ) == {
        "/music/Album/cover.jpg": {"source": "apple", "source_label": "Apple Music",
                                   "album_url": "https://music.apple.com/us/album/test/1"},
        "/music/Album/cover-2.jpg": {"source": "deezer", "source_label": ""},
        "/music/Album/cover-3.jpg": {"source": "discogs", "source_label": "", "edition": "1993, Japan"},
    }


def test_loading_providers_is_bounded_to_the_albums_three_covers():
    connection = Connection(rows=[{"path": "/a/cover.jpg", "source": "discogs", "source_label": "Discogs",
                                   "album_url": None}])
    sources = load_local_cover_sources(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, library_id=1,
        paths=["/a/cover.jpg", "/a/cover.jpg", "/a/2.jpg", "/a/3.jpg", "/a/4.jpg"],
        connect=lambda _url: connection,
    )

    assert sources == {"/a/cover.jpg": {"source": "discogs", "source_label": "Discogs"}}
    assert connection.calls[0][1] == (None, 1, ["/a/cover.jpg", "/a/2.jpg", "/a/3.jpg"])


def test_a_cover_saved_before_0351_links_the_page_of_the_candidate_it_came_from():
    # COVER-BADGES-01 (owner): a badge opens the provider's page for the release, never its search. A row
    # recorded before the album page column names its lookup and candidate; that candidate's own page is read
    # by key (the album's snapshot, the lookup task) and, like a recorded page, kept only as an http(s) link.
    connection = Connection(rows=[
        {"path": "/a/cover.jpg", "source": "discogs", "source_label": "Discogs",
         "album_url": "https://www.discogs.com/release/7116774-Muse-Drones"},
        {"path": "/a/2.jpg", "source": "apple", "source_label": "", "album_url": "javascript:alert(1)"},
    ])
    sources = load_local_cover_sources(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, library_id=1, album_id=7,
        paths=["/a/cover.jpg", "/a/2.jpg"], connect=lambda _url: connection,
    )

    assert sources == {
        "/a/cover.jpg": {"source": "discogs", "source_label": "Discogs",
                         "album_url": "https://www.discogs.com/release/7116774-Muse-Drones"},
        "/a/2.jpg": {"source": "apple", "source_label": ""},
    }
    sql, params = connection.calls[0]
    assert params == (7, 1, ["/a/cover.jpg", "/a/2.jpg"])
    assert "coalesce(provenance.album_url" in sql
    assert "snapshot.album_id = %s and snapshot.search_generation = provenance.lookup_task_id" in sql
    assert "task.task_key = replace(provenance.lookup_task_id::text, '-', '')" in sql
    assert "candidate ->> 'id' = provenance.candidate_id" in sql


def album(*slots):
    return {"selected_covers_loaded": True, "selected_covers_album_id": 7, "selected_covers": list(slots)}


def test_album_details_local_slots_carry_their_provider_only_for_remote_readers():
    selection = {7: {"selected_covers": [
        {"selection_id": "a", "kind": "local", "path": "/a/cover.jpg"},
        {"selection_id": "b", "kind": "local", "path": "/a/own.jpg"},
        {"selection_id": "c", "kind": "remote", "url": "https://example.test/c.jpg"},
    ]}}
    calls = []

    def load_sources(_config, *, library_id, paths, album_id):
        calls.append((library_id, paths, album_id))
        return {"/a/cover.jpg": {"source": "discogs", "source_label": "Discogs",
                                 "album_url": "https://www.discogs.com/release/1"}}

    slots = [{"selection_id": "a", "kind": "local"}, {"selection_id": "b", "kind": "local"},
             {"selection_id": "c", "kind": "remote"}]
    result = attach_local_cover_sources(
        {}, album(*[dict(slot) for slot in slots]), library_id=1, remote_read_allowed=True,
        load_selection=lambda ids: selection, load_sources=load_sources,
    )
    assert result["selected_covers"] == [
        {"selection_id": "a", "kind": "local", "source": "discogs", "source_label": "Discogs",
         "album_url": "https://www.discogs.com/release/1"},
        {"selection_id": "b", "kind": "local"},
        {"selection_id": "c", "kind": "remote"},
    ]
    assert calls == [(1, ["/a/cover.jpg", "/a/own.jpg"], 7)]
    # No path ever reaches the payload.
    assert "path" not in repr(result)

    unchanged = album(*[dict(slot) for slot in slots])
    assert attach_local_cover_sources(
        {}, unchanged, library_id=1, remote_read_allowed=False,
        load_selection=lambda ids: (_ for _ in ()).throw(AssertionError("no read without remote access")),
    )["selected_covers"] == slots
