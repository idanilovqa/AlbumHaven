"""More routes that read library tables read them by key (BI-20, audit 2026-12-09).

The routes main added while the audit's branch was open: Custom Collections, their artwork, ordered cover
selection, duplicate-copy removal, CUE corrections, track preferences and the library warning. Each opens through
the real middleware stack on a real migrated database, in a small and a production-size library (the selected
album, its CUE sheet, its copy and its collection stay the same), and counts the table rows Postgres read to
answer it (`scanned_rows`). Provider network work is a double; Postgres, the routes and the files are real.
"""
from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from PIL import Image

from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import decode_json
from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.live_route_scans import counting_postgres, settle_background_writes
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_route_library_sql_scans_postgres import _Library

COLLECTION = "Route Collection"
_SHEET = """PERFORMER "Cue Artist"
TITLE "Cue Album"
FILE "image.flac" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 01 00:10:00
"""


def _jpeg_data_url(color=(40, 200, 40)) -> str:
    buffer = BytesIO()
    Image.new("RGB", (64, 64), color).save(buffer, format="JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


class _MoreLibrary(_Library):
    """The route-scans library, with a CUE album, one album copied under the hoard and a Custom Collection."""

    def __init__(self, fixture, tmp_path, monkeypatch):
        seed = fixture.seed

        def seed_with_extras(*entries, **kwargs):
            seed(*entries, *self._extra_entries(), **kwargs)

        fixture.seed = seed_with_extras
        super().__init__(fixture, tmp_path, monkeypatch)
        from music_app.routes import api_wave_d_asgi_routes

        monkeypatch.setenv("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1")
        self.app.state.config["ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED"] = "1"
        # Without it the Last.fm routes answer before they read anything; nothing here asks Last.fm.
        self.app.state.config.update(LASTFM_API_ENABLED=True, LASTFM_API_KEY="key", LASTFM_API_SECRET="secret")
        monkeypatch.setattr(api_wave_d_asgi_routes, "fetch_remote_cover_bytes",
                            lambda *_args, **_kwargs: (base64.b64decode(_jpeg_data_url().split(",", 1)[1]), "image/jpeg"))

    def _extra_entries(self):
        fixture = self.fixture
        image = fixture.entry("Cue Artist/Cue Album/image.flac", artist="Cue Artist", album="Cue Album")
        image["duration_seconds"] = 20
        self.cue_image = image
        # The album in the main library and two copies in the hoard: the warm and the counted removal each take
        # one, and the main library's copy survives both.
        self.copies = []
        for root, folder in ((0, "Copied Album"), (1, "Copied Album"), (1, "Copied Album (second)")):
            copy = []
            for number in (1, 2):
                entry = fixture.entry(f"Copy Artist/{folder}/{number:02d}.flac", root=root,
                                      artist="Copy Artist", album="Copied Album")
                entry.update(album_artist="Copy Artist", year=2001, track_number=number, title=f"Song {number}")
                copy.append(entry)
            self.copies.append(copy)
        for item in (image,):
            item["album_artist"] = item["artist"]
        return [image, *(entry for copy in self.copies for entry in copy)]

    def grow(self, album_count: int) -> None:
        from music_app.services import library_browse_postgres as browse
        from music_app.services import problematic_index
        from music_app.services.library_indexing import discover_cue_sources

        super().grow(album_count)
        fixture = self.fixture
        sheet = Path(self.cue_image["path"]).with_name("image.cue")
        sheet.write_text(_SHEET, encoding="utf-8")
        root = Path(fixture.roots[0]["path"])
        fixture.adapter.reconcile_cue_sources(root_id=fixture.roots[0]["id"], candidates=discover_cue_sources(
            root, [sheet], metadata_by_path={self.cue_image["path"]: self.cue_image}, supported_extensions={".flac"},
            root_id=fixture.roots[0]["id"]))
        problematic_index.prepare_for_serving(browse.PostgresLibraryBrowseRepository(fixture.config))
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            # The override outlives a reseed of the snapshot: one per size.
            connection.execute("delete from library.exception_overrides where track_key = %s", (self.track_paths[0],))
            connection.execute(
                "insert into library.exception_overrides (library_id, track_id, track_key, override_payload) "
                "values (%s, %s, %s, %s::jsonb)",
                (self.actor.current_library_id, self.track_id, self.track_paths[0],
                 '{"exception_type": "Custom Collection", "custom_collection_name": "%s"}' % COLLECTION))
            self.copy_album_key = connection.execute(
                "select a.album_key from library.local_track_files f join library.local_tracks t on t.id = f.track_id "
                "join library.local_albums a on a.id = t.album_id where f.private_path = %s",
                (self.copies[1][0]["path"],)).fetchone()["album_key"]
            connection.execute("analyze")
        browse.invalidate_postgres_utility_projection_cache()


@pytest.fixture
def library(watcher_repair_inventory, tmp_path, monkeypatch):
    from music_app.services import problematic_index

    # The background pass runs only where a test runs it.
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    return _MoreLibrary(watcher_repair_inventory, tmp_path, monkeypatch)


# Library warning ------------------------------------------------------------------------------------------------

def _warned(library) -> str:
    """One unavailable root, as the watcher records it; the alert's token names it."""
    problem = {"root_id": library.fixture.roots[1]["id"], "state": "root_unavailable",
               "detected_at": "2026-12-14T00:00:00+00:00", "event_id": str(uuid4())}
    library.app.state.library_watch_health_service = type(
        "Health", (), {"load_problems": lambda _self: [problem]})()
    _status, _headers, body = library.request("GET", "/status")
    token = decode_json(body)["watcher_health"]["warning_token"]
    assert len(token) == 64, "the alert names a warning"
    return token


# Duplicate copies -----------------------------------------------------------------------------------------------

def _hoard_copy(library) -> list[dict[str, object]]:
    """The first hoard copy still on disk: each removal takes the next."""
    return next(copy for copy in library.copies[1:] if Path(copy[0]["path"]).exists())


def _copy_ref(library) -> str:
    from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService

    return DuplicateCopyReferenceService(library.app.state.auth_policy_config).issue(
        library_id=library.actor.current_library_id, album_key=library.copy_album_key,
        paths=[entry["path"] for entry in _hoard_copy(library)])


def _preview(library) -> dict[str, object]:
    _status, _headers, body = library.request(
        "GET", "/utilities/problematic-files/duplicate-copy-preview",
        query={"album_key": library.copy_album_key, "copy_ref": _copy_ref(library)})
    preview = decode_json(body)["preview"]
    assert preview["indexed_audio_file_count"] == 2 and preview["surviving_copy_count"] >= 1
    return preview


def _confirm_removal(library) -> None:
    """The Delete dialog opens on the copies listed now: after a removal, the Problematic Files pass the removal
    queued has rewritten the album's stored duplicate result (here run uncounted, as its own entry)."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services import problematic_index

    problematic_index._maintain(browse.PostgresLibraryBrowseRepository(library.fixture.config))
    library.state["confirmation_ref"] = _preview(library)["confirmation_ref"]


def _remove_copy(library) -> None:
    copy = _hoard_copy(library)
    _status, _headers, body = library.request(
        "POST", "/utilities/problematic-files/duplicate-copy-remove", json_body={
            "album_key": library.copy_album_key, "copy_ref": _copy_ref(library),
            "confirmation_ref": library.state["confirmation_ref"], "confirmed": True})
    assert decode_json(body)["result"]["retired_file_count"] == 2
    assert not Path(copy[0]["path"]).exists()


# CUE corrections ------------------------------------------------------------------------------------------------

def _cue_tracks(library):
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        return connection.execute("""
            select track.track_key, program.revision_sha256
            from library.cue_track_segments segment
            join library.local_tracks track on track.id = segment.track_id
            join library.cue_programs program on program.id = segment.program_id and program.is_active
            order by segment.program_ordinal
        """).fetchall()


def _cue_editor(library) -> None:
    _status, _headers, body = library.request(
        "GET", "/utilities/cue-editor", query={"cue_segment_ref": _cue_tracks(library)[0]["track_key"]})
    # The rename before it (corrections sort first) retitles the first track.
    titles = [track["title"] for track in decode_json(body)["tracks"]]
    assert len(titles) == 2 and titles[0].startswith("First") and titles[1] == "Second", titles


def _cue_rename(library) -> None:
    from music_app.services import cue_corrections

    first = _cue_tracks(library)[0]
    library.request("POST", "/utilities/cue-corrections", json_body={
        "action": "apply", "kind": "metadata", "cue_segment_ref": first["track_key"],
        "base_revision_sha256": first["revision_sha256"], "fields": {"title": f"First {uuid4().hex[:6]}"}})
    # The sheet's fields are saved off the request by the one-worker executor: a later job runs after it.
    cue_corrections._SHEET_FIELDS_EXECUTOR.submit(lambda: None).result(timeout=60)


# Ordered covers ---------------------------------------------------------------------------------------------------

def _selected_covers(library) -> dict[str, object]:
    _status, _headers, body = library.request("GET", f"/albums/{library.album_id}/selected-covers")
    return decode_json(body)


def _save_selected_covers(library) -> None:
    from tests.py.test_route_library_sql_scans_postgres import _candidate_ref

    revision = _selected_covers(library)["selected_covers_revision"]
    library.request("PUT", f"/albums/{library.album_id}/selected-covers", json_body={
        "expected_revision": revision, "mutation_id": str(uuid4()), "references": [
            {"kind": "local", "candidate_cover_ref": _candidate_ref(library, library.folder / "front.jpg")},
            {"kind": "local", "candidate_cover_ref": _candidate_ref(library, library.cover)},
        ]})


# Song ratings -----------------------------------------------------------------------------------------------------

def _media_ref(library) -> str:
    """The player names its song by a playback reference, which the route resolves to the song's file."""
    from music_app.services.playback_references import PlaybackReferenceService

    path = library.track_paths[0]
    _expires_at, issued = PlaybackReferenceService({
        **library.app.state.config, **library.app.state.auth_policy_config,
    }).issue_for_listing(library.actor, [path])
    return issued[path]["resumeToken"]


# Custom Collections -----------------------------------------------------------------------------------------------

def _collections(library) -> None:
    _status, _headers, body = library.request("GET", "/library/custom-collections")
    assert {"name": COLLECTION, "count": 1} in decode_json(body)["custom_collections"]


# Last.fm matches and visits --------------------------------------------------------------------------------------------

def _played_name(library) -> None:
    """One name played on Last.fm that waits for a match, with a song of the album as its suggestion."""
    account_id = library.actor.account_id
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute("delete from integration.lastfm_play_names where account_id = %s", (account_id,))
        connection.execute(
            """insert into integration.lastfm_import_state
                 (account_id, library_id, provider_username, history_complete, matched_at, plays_stored)
               values (%s, %s, 'scan-listener', true, now(), 1)
               on conflict (account_id) do update set history_complete = true, matched_at = now()""",
            (account_id, library.actor.current_library_id))
        name_id = connection.execute(
            """insert into integration.lastfm_play_names (account_id, artist, title, album, artist_key)
               values (%s, 'Owner', 'Quayside Lantern', '', 'owner') returning id""", (account_id,)).fetchone()["id"]
        connection.execute(
            """insert into integration.lastfm_unmatched_names
                 (name_id, account_id, artist_key, section, reason, plays, track_id, candidates)
               values (%s, %s, 'owner', 'need', 'similar_title', 1, null, %s)""", (name_id, account_id, [library.track_id]))
    library.state["name_id"] = name_id


def _match(library, method: str, path: str, **options):
    _status, _headers, body = library.request(method, f"/utilities/lastfm/matches{path}", **options)
    return decode_json(body)


def _match_songs(library) -> None:
    path = f"/{library.state['name_id']}/songs"
    assert [song["id"] for song in _match(library, "GET", path)["songs"]] == [library.track_id]
    assert _match(library, "GET", path, query={"q": "quayside"})["songs"] == []


def _choose_match(library) -> None:
    reply = _match(library, "PUT", f"/{library.state['name_id']}/choice", json_body={"song_id": library.track_id})
    assert reply["item"]["choice"]["song"]["id"] == library.track_id


def _chosen_name(library) -> None:
    _played_name(library)
    _choose_match(library)


def _uncounted_song(library) -> None:
    """A song Last.fm gave no plays for."""
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute("""insert into integration.lastfm_popularity (kind, local_id, plays, estimated, score, score_version)
                              values ('track', %s, 0, false, 0, 1) on conflict (kind, local_id) do update set plays = 0""",
                           (library.track_id,))


def _counted_album(library) -> None:
    """The album and its artist have a number: without one the plan reads nothing, or the album, as it pleases."""
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute(
            """insert into integration.lastfm_popularity (kind, local_id, plays, estimated, score, score_version)
               select kind, local_id, 500, false, 50, 1
               from library.local_albums album
               cross join lateral (values ('album', album.id), ('artist', album.artist_id)) as counted(kind, local_id)
               where album.id = %s and counted.local_id is not null
               on conflict (kind, local_id) do nothing""", (library.album_id,))


def _unread_artist(library) -> None:
    """The album's artist has a Last.fm page that was not read for a day."""
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        page = connection.execute(
            """insert into integration.lastfm_artist_pages (name, name_key) values ('Scan Visit', 'scan visit')
               on conflict do nothing returning id""").fetchone() or connection.execute(
            "select id from integration.lastfm_artist_pages where name = 'Scan Visit'").fetchone()
        connection.execute("update integration.lastfm_artist_pages set full_fetched_at = now() - interval '1 day' where id = %s",
                           (page["id"],))
        connection.execute(
            """insert into integration.lastfm_artist_page_links (artist_id, page_id)
               select artist_id, %s from library.local_albums where id = %s on conflict do nothing""",
            (page["id"], library.album_id))


def _uncounted_total(library) -> None:
    assert _match(library, "GET", "/summary")["no_count"]["missing"] == 1


def _uncounted_page(library) -> None:
    _status, _headers, body = library.request("GET", "/utilities/lastfm/no-count", query={"section": "missing"})
    assert [song["id"] for song in decode_json(body)["items"]] == [library.track_id]


def _visit(library) -> None:
    _status, _headers, body = library.request("POST", "/lastfm-listens/visit", expect=(202,),
                                              json_body={"album_id": library.album_id})
    assert decode_json(body)["asked"] == 1


REQUESTS = {
    "py:routes/api_read_asgi_routes.py#dismiss_library_warning": lambda library: library.request(
        "POST", "/account/library-warning/dismiss", json_body={"token": library.state["warning_token"]}),
    "py:routes/api_read_asgi_routes.py#library_custom_collections": _collections,
    "py:routes/api_read_asgi_routes.py#utilities_duplicate_copy_preview": _preview,
    "py:routes/api_wave_a_asgi_routes.py#utilities_remove_duplicate_copy": _remove_copy,
    "py:routes/api_wave_b_asgi_routes.py#album_rating_write": lambda library: library.request(
        "POST", "/album-ratings", json_body={"album_key": library.album_key, "rating": 8}),
    "py:routes/api_wave_b_asgi_routes.py#lastfm_listens_read": lambda library: library.request(
        "GET", "/lastfm-listens", query={"album": str(library.album_id), "artist": "Selected Artist"}),
    "py:routes/api_wave_b_asgi_routes.py#lastfm_visit_write": _visit,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_choose_match": _choose_match,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_match_songs": _match_songs,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_matches": lambda library: _match(library, "GET", "", query={"section": "need"})["items"][0],
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_matches_summary": _uncounted_total,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_no_count": _uncounted_page,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_take_match_back": lambda library: _match(
        library, "DELETE", f"/{library.state['name_id']}/choice")["item"],
    "py:routes/api_wave_b_asgi_routes.py#track_preference_read": lambda library: library.request(
        "GET", "/track-preferences", query={"media_ref": library.state["media_ref"]}),
    "py:routes/api_wave_b_asgi_routes.py#track_preferences_write": lambda library: library.request(
        "POST", "/track-preferences", json_body={
            "track_ref": library.track_paths[0], "track_preference": {"rating": 4, "love_tier": "Loved"}}),
    "py:routes/api_wave_b_asgi_routes.py#utilities_cue_corrections": _cue_rename,
    "py:routes/api_wave_b_asgi_routes.py#utilities_cue_editor": _cue_editor,
    "py:routes/api_wave_d_asgi_routes.py#albums_selected_covers_read": _selected_covers,
    "py:routes/api_wave_d_asgi_routes.py#albums_selected_covers_save": _save_selected_covers,
    "py:routes/api_wave_d_asgi_routes.py#custom_collection_artwork_save": lambda library: library.request(
        "POST", "/api/custom-collections/artwork", json_body={
            "collection_name": COLLECTION, "data_url": _jpeg_data_url((200, 40, 40))}),
    "py:routes/api_wave_d_asgi_routes.py#custom_collection_artwork_remote_save": lambda library: library.request(
        "POST", "/api/custom-collections/artwork/remote", json_body={
            "collection_name": COLLECTION, "url": "https://covers.example/collection.jpg"}),
}

# Uncounted setup before each measured request.
SETUPS = {
    "py:routes/api_wave_b_asgi_routes.py#lastfm_listens_read": _counted_album,
    "py:routes/api_wave_b_asgi_routes.py#lastfm_visit_write": _unread_artist,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_choose_match": _played_name,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_match_songs": _played_name,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_matches": _played_name,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_matches_summary": _uncounted_song,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_no_count": _uncounted_song,
    "py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_take_match_back": _chosen_name,
    "py:routes/api_read_asgi_routes.py#dismiss_library_warning": lambda library: library.state.update(
        warning_token=_warned(library)),
    "py:routes/api_wave_a_asgi_routes.py#utilities_remove_duplicate_copy": _confirm_removal,
    "py:routes/api_wave_b_asgi_routes.py#track_preference_read": lambda library: library.state.update(
        media_ref=_media_ref(library)),
}


def _measure(library, interaction_id: str) -> OperationCounts:
    request, setup = REQUESTS[interaction_id], SETUPS.get(interaction_id, lambda _library: None)
    setup(library)
    request(library)  # uncounted: settles process-wide setup and caches
    settle_background_writes()
    setup(library)
    counts = OperationCounts()
    with counting_postgres(library.monkeypatch, counts):
        request(library)
    settle_background_writes()
    return counts


def test_more_routes_read_library_tables_by_key_at_production_library_size(library):
    """Each library size is seeded once and every route measured on it, in name order (the preview opens the
    copy the removal then takes). Each entry's registered contract is this test; it budgets scanned_rows only.
    The small library is checked by key reads instead of its row count, since there the
    planner rightly reads a few-page table whole: each statement, planned again with sequential scans off, may
    still read whole only a table of at most one page (read_by_key). Statements a function runs are not planned
    again, so they stay covered only by the production library's scanned_rows budget. A route that also has a
    proof on doubles keeps that proof's own budgets."""
    entries = {interaction_id: _checked_in_entries()[interaction_id] for interaction_id in REQUESTS}
    sizes = {(entry["cardinalities"]["small"], entry["cardinalities"]["production"]) for entry in entries.values()}
    assert len(sizes) == 1, sizes
    small, large = next(iter(sizes))
    results: dict[int, dict[str, OperationCounts]] = {}
    for album_count in (small, large):
        library.grow(album_count)
        results[album_count] = {}
        for interaction_id in sorted(REQUESTS):
            counts = results[album_count][interaction_id] = _measure(library, interaction_id)
            print(f"{interaction_id} at {album_count} albums: scanned_rows={counts.scanned_rows} "
                  f"sql_statements={counts.sql_statements} returned_rows={counts.returned_rows}")

    failures = []
    for interaction_id, entry in sorted(entries.items()):
        try:
            measure_scale_pair(
                interaction_id=interaction_id, small=small, large=large,
                run=lambda size, interaction_id=interaction_id: results[size][interaction_id],
                budgets=entry["budgets"],
                growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
                small_reads_by_key=True,
            )
        except AssertionError as error:
            failures.append(str(error))
    assert not failures, "\n".join(failures)
