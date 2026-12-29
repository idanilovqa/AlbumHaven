"""Routes that read library tables read them by key (BI-20, audit 2026-12-09).

Each route below reaches SQL naming a library table. Its contract opens it through the real middleware stack on
a real migrated database, in a small and in a production-size library (the selected album and its loops stay
the same), and counts the table rows Postgres read to answer it (`scanned_rows`): a read of every album, track
or file fails the budget. Provider network work and ffmpeg are doubles; Postgres, the routes, the files and
the reference stores are real.
"""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services.generated_preview_relocation import GeneratedPreviewRelocationWorker
from music_app.services.generated_preview_storage_postgres import PostgresGeneratedPreviewStorageRepository
from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import decode_json, run_asgi_request
from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, largest_reads, measure_scale_pair
from tests.py.live_route_scans import counting_postgres, live_asgi_app, settle_background_writes
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

SELECTED = ("Selected Artist/Selected Album/01.flac", "Selected Artist/Selected Album/02.flac")


def _owner_actor(fixture):
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        row = connection.execute(
            "select b.account_id, l.id as library_id from app.bootstrap_owners b join library.libraries l "
            "on l.owner_account_id = b.account_id and l.name = 'Local Library' and l.library_kind = 'local' "
            "where b.owner_key = 'local-bootstrap-owner'"
        ).fetchone()
        connection.execute(
            "insert into library.library_memberships (library_id, account_id, membership_role) "
            "values (%s, %s, 'owner') on conflict (library_id, account_id) do nothing",
            (row["library_id"], row["account_id"]),
        )
    return CurrentActor(
        state=ActorState.ACTIVE, account_id=row["account_id"], session_id=1, username_display="Route scans",
        is_bootstrap_owner=True, current_library_id=row["library_id"],
        library_relationships=(LibraryRelationship(row["library_id"], "owner", True),),
    )


class _Library:
    """The live library: one selected two-track album with a cover, and `album_count` sibling albums."""

    def __init__(self, fixture, tmp_path, monkeypatch):
        from music_app.services.cover_references import CoverReferenceStore
        from music_app.services.track_references import TrackReferenceStore

        fixture.config["hmac"] = {"secret": "route-scans-reference-secret-at-least-32-bytes", "key_version": 1}
        self.fixture = SimpleNamespace(**vars(fixture), actor=_owner_actor(fixture))
        self.actor = self.fixture.actor
        self.app = live_asgi_app(self.fixture, tmp_path, monkeypatch)
        self.app.state.cover_reference_store = CoverReferenceStore(self.app.state.config, connect=_connect)
        self.app.state.track_reference_store = TrackReferenceStore(self.app.state.config, connect=_connect)
        self.app.state.library_state["hydration_settled"] = True
        # Preview storage is wired at startup; the relocation worker is built as there, and never started.
        storage = PostgresGeneratedPreviewStorageRepository(self.app.state.config)
        self.app.state.generated_preview_storage_repository = storage
        self.app.state.generated_preview_relocation = GeneratedPreviewRelocationWorker(storage)
        self.monkeypatch = monkeypatch
        self.album_count = 0
        self.loop_ids: list[str] = []
        self.state: dict[str, object] = {}
        _loop_doubles(self)
        _cover_lookup_doubles(self)

    def grow(self, album_count: int) -> None:
        fixture = self.fixture
        entries = [fixture.entry(path, artist="Selected Artist", album="Selected Album") for path in SELECTED]
        entries += [fixture.entry(f"Artist {index:04d}/Album {index:04d}/01.flac", artist=f"Artist {index:04d}",
                                  album=f"Album {index:04d}") for index in range(album_count)]
        for item in entries:
            item["album_artist"] = item["artist"]
        fixture.seed(*entries)
        self.track_paths = [entry["path"] for entry in entries[:2]]
        self.folder = Path(self.track_paths[0]).parent
        self.cover = self.folder / "cover.jpg"
        Image.new("RGB", (64, 64), (30, 120, 90)).save(self.cover, format="JPEG")
        Image.new("RGB", (64, 64), (90, 30, 120)).save(self.folder / "front.jpg", format="JPEG")
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            row = connection.execute(
                "select a.id, a.album_key, t.id as track_id from library.local_albums a "
                "join library.local_tracks t on t.album_id = a.id "
                "join library.local_track_files f on f.track_id = t.id where f.private_path = %s",
                (self.track_paths[0],),
            ).fetchone()
            connection.execute("update library.local_albums set cover_path = %s where id = %s", (str(self.cover), row["id"]))
            # One scrobbled play of the selected album, for Home's recently played albums.
            connection.execute(
                "insert into integration.listen_history (library_id, account_id, track_id, track_key, played_at, "
                "source_family, source_entry_id, scrobble_status) values (%s, %s, %s, %s, now(), "
                "'runtime_listen_history_adapter', %s, 'scrobbled') on conflict do nothing",
                (self.actor.current_library_id, self.actor.account_id, row["track_id"], self.track_paths[0],
                 f"route-scans-{album_count}"),
            )
        isolatedPostgres.settle_maintenance(fixture.setup_url)
        self.album_id, self.album_key, self.track_id = row["id"], row["album_key"], row["track_id"]
        self.album_count = album_count

    def album_payload(self) -> dict[str, object]:
        return {"id": self.album_id, "key": self.album_key, "name": "Selected Album",
                "album_artist": "Selected Artist", "tracks": [{"path": path} for path in self.track_paths]}

    def request(self, method: str, path: str, *, expect=(200,), **kwargs):
        status, headers, body = run_asgi_request(self.app, method, path, **kwargs)
        assert status in expect, (method, path, status, body[:400])
        return status, headers, body


def _connect(url, **_kwargs):
    return isolatedPostgres._connect(url)


@pytest.fixture
def library(watcher_repair_inventory, tmp_path, monkeypatch):
    return _Library(watcher_repair_inventory, tmp_path, monkeypatch)


# Loops ---------------------------------------------------------------------------------------------------------

def _loop_doubles(library):
    """ffmpeg is a double: a loop's audio is a copy of its source, previews are made ahead."""
    from music_app.routes import api_wave_b_asgi_routes as loop_routes
    from music_app.services.loops import loops_dir

    def create_loop_file(config, source, start, end, loop_id, **scope):
        output = loops_dir(config, **scope) / f"{loop_id}.mp3"
        output.write_bytes(Path(source).read_bytes())
        return output

    library.monkeypatch.setattr(loop_routes, "probe_loop_source_duration", lambda _path: 100.0)
    library.monkeypatch.setattr(loop_routes, "create_loop_file", create_loop_file)


def _create_loop(library) -> str:
    _status, _headers, body = library.request("POST", "/loops/create", json_body={
        "name": "Chorus", "source_path": library.track_paths[0], "start_seconds": 1.5, "end_seconds": 4.5,
    })
    return decode_json(body)["loop"]["id"]


def _loop_scope(library):
    return {"account_id": library.actor.account_id, "library_id": library.actor.current_library_id}


def _song_order(library) -> dict[str, object]:
    _status, _headers, body = library.request("GET", "/utilities/loops")
    loops = decode_json(body)["loops"]
    song = next(item for item in loops if item.get("song_key"))
    return {"song_key": song["song_key"], "expected_revision": song["order_revision"],
            "ordered_ids": [item["id"] for item in loops if item.get("song_key") == song["song_key"]]}


def _pitch_preview(library) -> str:
    from music_app.services.loops import _preview_id, loop_previews_dir

    loop_id = library.loop_ids[0]
    preview = _preview_id(loop_id, 2)
    (loop_previews_dir(library.app.state.config, **_loop_scope(library)) / f"{preview}.mp3").write_bytes(b"preview")
    return preview


def _prepare_loops(library) -> None:
    # Three loops of the selected song, the same at both library sizes.
    while len(library.loop_ids) < 3:
        library.loop_ids.append(_create_loop(library))


def _reorder(library):
    order = _song_order(library)
    order["ordered_ids"] = list(reversed(order["ordered_ids"]))
    library.request("POST", "/loops/reorder", json_body=order)


def _delete_and_recreate(library):
    """Deletes a loop; the uncounted setup of the next measurement makes another, so each size has three."""
    loop_id = library.loop_ids.pop()
    library.request("POST", "/loops/delete", json_body={"loop_id": loop_id})


REQUESTS = {
    "py:routes/api_read_asgi_routes.py#utilities_loops": lambda library: library.request("GET", "/utilities/loops"),
    "py:routes/api_wave_b_asgi_routes.py#create_saved_loop": lambda library: library.loop_ids.append(_create_loop(library)),
    "py:routes/api_wave_b_asgi_routes.py#delete_saved_loop": _delete_and_recreate,
    "py:routes/api_wave_b_asgi_routes.py#reorder_saved_loops": _reorder,
    "py:routes/api_wave_b_asgi_routes.py#create_loop_pitch_preview": lambda library: library.request(
        "POST", "/loops/pitch-preview", json_body={"loop_id": library.loop_ids[0], "semitones": 2})
    if _pitch_preview(library) else None,
    "py:routes/web_asgi.py#saved_loop_media": lambda library: library.request(
        "GET", f"/loops/media/{library.loop_ids[0]}"),
    "py:routes/web_asgi.py#saved_loop_pitch_preview": lambda library: library.request(
        "GET", f"/loops/pitch-preview/{_pitch_preview(library)}"),
    "py:routes/web_asgi.py#cover": lambda library: library.request(
        "GET", "/cover", query={"loop_id": library.loop_ids[0], "size": "480"}),
    "py:routes/web_asgi.py#track": lambda library: library.request(
        "GET", "/track", query={"path": library.track_paths[0]}),
    "py:routes/playback_stream_asgi.py#playback_waveform": lambda library: library.request(
        "GET", "/playback/waveform", query={"path": library.track_paths[0], "cachedOnly": "1"}, expect=(200, 202, 204)),
    "py:routes/api_read_asgi_routes.py#status": lambda library: library.request("GET", "/status"),
    "py:routes/client_layout_asgi.py#recent_albums": lambda library: library.request("GET", "/home/recent-albums"),
    "py:routes/client_layout_asgi.py#refresh_recent_from_lastfm": lambda library: library.request(
        "POST", "/home/recent-albums/lastfm"),
    "py:routes/home_releases_asgi.py#home_reviews": lambda library: _home_lists_the_local_album(library, "/home/reviews", "reviews"),
    "py:routes/home_releases_asgi.py#home_shop_editions": lambda library: _home_lists_the_local_album(
        library, "/home/shop-editions", "albums"),
    "py:routes/admin_asgi.py#get_preview_storage": lambda library: library.request("GET", "/admin/server/preview-storage"),
    "py:routes/admin_asgi.py#update_preview_storage": lambda library: library.request(
        "PUT", "/admin/server/preview-storage", expect=(200, 202), json_body={
            "mode": "album_folders", "path": "", "confirmed": True,
            "expected_revision": library.state["preview_storage_revision"]}),
    # No relocation is running: each answers that from the stored state, as it does for the owner.
    "py:routes/admin_asgi.py#cancel_preview_storage": lambda library: library.request(
        "POST", "/admin/server/preview-storage/cancel", json_body={}, expect=(409,)),
    "py:routes/admin_asgi.py#retry_preview_storage": lambda library: library.request(
        "POST", "/admin/server/preview-storage/retry", json_body={}, expect=(409,)),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_tasks": lambda library: library.request(
        "GET", "/utilities/cover-lookup/tasks", query={"limit": "50"}),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_task_counts": lambda library: library.request(
        "GET", "/utilities/cover-lookup/tasks/counts"),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_gallery_mark_seen": lambda library: library.request(
        "POST", "/utilities/cover-lookup/gallery/mark-seen", json_body={"album": library.album_payload()}),
}


# Cover Look Up -------------------------------------------------------------------------------------------------

_REMOTE_MATCH = {"id": "pasted-1", "image_url": "https://covers.example/front.jpg", "source": "manual",
                 "width": 64, "height": 64}


def _jpeg_bytes(color=(200, 40, 40)) -> bytes:
    from io import BytesIO

    buffer = BytesIO()
    Image.new("RGB", (64, 64), color).save(buffer, format="JPEG")
    return buffer.getvalue()


def _candidate_ref(library, path: Path) -> str:
    """The reference a lookup gallery names a local image by."""
    store = library.app.state.cover_reference_store
    return store.references_for(library.actor.current_library_id, {str(path): "candidate"})[str(path)]


def _cover_lookup_doubles(library) -> None:
    """Provider network work is a double; lookups and saves run inline so their reads are the request's."""
    from concurrent.futures import Future
    from datetime import datetime, timezone

    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import cover_lookup_runtime
    from music_app.services.cover_lookup_tasks import reset_cover_lookup_runtime_state

    # Tasks are held in process memory and reconciled into the database at most every 30 s: an earlier test's
    # tasks reached this library's tables on some runs only, and changed its task reads' counts.
    reset_cover_lookup_runtime_state()

    class InlineExecutor:
        def submit(self, function, *args, **kwargs):
            future = Future()
            try:
                future.set_result(function(*args, **kwargs))
            except BaseException as error:  # noqa: BLE001 - the future carries it, as a pool's does
                future.set_exception(error)
            return future

    def provider_search(runtime_job):
        cover_lookup_runtime._update_candidate_lookup_task(
            runtime_job.task_id, config=runtime_job.config, expected_search_generation=runtime_job.search_generation,
            status="failed", progress=100, progress_label="Failed", message="No provider in this test",
            finished_at=datetime.now(timezone.utc).isoformat(),
        )

    patch = library.monkeypatch
    patch.setattr(cover_lookup_runtime, "_COVER_LOOKUP_EXECUTOR", InlineExecutor())
    patch.setattr(cover_lookup_runtime, "_run_cover_lookup_job", provider_search)
    patch.setattr(cover_lookup_runtime, "fetch_remote_cover_bytes", lambda *_args, **_kwargs: (_jpeg_bytes(), "image/jpeg"))
    patch.setattr(api_wave_d_asgi_routes, "add_manual_cover_candidates_from_urls", lambda urls, **_kwargs: [dict(_REMOTE_MATCH)])


def _add_remote(library) -> str:
    _status, _headers, body = library.request("POST", "/utilities/cover-lookup/add-remote", json_body={
        "album": library.album_payload(), "urls": ["https://covers.example/album"]})
    return decode_json(body)["task"]["id"]


def _local_delete(library):
    extra = library.folder / "extra.jpg"
    extra.write_bytes(_jpeg_bytes((10, 10, 200)))
    library.request("POST", "/utilities/cover-lookup/local-delete", json_body={
        "album": library.album_payload(), "source_cover_ref": _candidate_ref(library, extra)})


def _pasted_image(library) -> str:
    import base64

    return "data:image/jpeg;base64," + base64.b64encode(_jpeg_bytes((40, 200, 40))).decode("ascii")


REQUESTS.update({
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_start": lambda library: library.request(
        "POST", "/utilities/cover-lookup/start", json_body={"album": library.album_payload()}),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_gallery": lambda library: library.request(
        "POST", "/utilities/cover-lookup/gallery", json_body={"album": library.album_payload()}),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_local_select": lambda library: library.request(
        "POST", "/utilities/cover-lookup/local-select", json_body={
            "album": library.album_payload(), "source_cover_ref": _candidate_ref(library, library.folder / "front.jpg")}),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_local_delete": _local_delete,
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_pasted_image_save": lambda library: library.request(
        "POST", "/utilities/cover-lookup/pasted-image-save", json_body={
            "album": library.album_payload(), "data_url": _pasted_image(library)}),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_additional_artwork": lambda library: library.request(
        "POST", "/utilities/cover-lookup/additional-artwork", json_body={
            "album": library.album_payload(), "slot": 1,
            "covers": [{"source_kind": "local", "source_path": str(library.folder / "front.jpg")}]}),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_additional_artwork_remove": lambda library: library.request(
        "POST", "/utilities/cover-lookup/additional-artwork/remove", json_body={
            "album": library.album_payload(), "slot": 1}),
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_add_remote": _add_remote,
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_save_remote": lambda library: library.request(
        "POST", "/utilities/cover-lookup/save-remote", json_body={
            "album": library.album_payload(), "task_id": library.state["task_id"], "candidate_id": _REMOTE_MATCH["id"]}),
})

def _restricted_loop_artwork(library):
    """A member who may browse and play loops but not read raw media: the boundary answers their loop's
    artwork itself, from the loop's stored cover."""
    from dataclasses import replace

    from music_app.services.current_actor import CapabilityGrant, LibraryRelationship

    library_id = library.actor.current_library_id
    viewer = replace(
        library.actor, is_bootstrap_owner=False,
        library_relationships=(LibraryRelationship(library_id, "member", False),),
        capability_grants=tuple(CapabilityGrant(action, "library", library_id)
                                for action in ("capability.view", "library.browse.read", "library.loops.read")),
    )
    resolver = library.app.state.current_actor_resolver
    library.app.state.current_actor_resolver = type("Resolver", (), {"resolve": lambda _self, _token: viewer})()
    try:
        _status, headers, _body = library.request("GET", "/cover", query={"loop_id": library.loop_ids[0]})
        assert dict(headers).get("x-content-type-options") == "nosniff", "the boundary's browse rendition"
    finally:
        library.app.state.current_actor_resolver = resolver


REQUESTS[
    "py:services/private_route_boundary.py#install_private_route_boundary.<locals>.require_private_authentication"
] = _restricted_loop_artwork

# Repair Album -------------------------------------------------------------------------------------------------

# The inventory keeps a track's title repaired for display, and its artist as tagged.
_MIS_DECODED_ARTIST, _REPAIRED_ARTIST = "Ã‰tÃ©", "Été"


def _mis_decoded_first_track(library) -> None:
    """The selected album's first track is a real FLAC whose artist is mis-decoded, in its file and in the
    inventory (through the app's own targeted write) and in the runtime mirror an earlier repair filled, as a
    watcher publishes an outside change."""
    import struct

    from mutagen import flac

    from music_app.services.cache import save_cache_updates_to_disk_for_config

    path = Path(library.track_paths[0])
    streaminfo = struct.pack(">HH", 4096, 4096) + bytes(6)
    # 44.1 kHz, 2 channels, 16 bits, 441000 samples.
    streaminfo += ((44100 << 44) | (1 << 41) | (15 << 36) | 441000).to_bytes(8, "big") + bytes(16)
    path.write_bytes(b"fLaC" + bytes((0x80,)) + len(streaminfo).to_bytes(3, "big") + streaminfo + bytes(4096))
    audio = flac.FLAC(path)
    audio["title"], audio["album"], audio["artist"] = ["01"], ["Selected Album"], [_MIS_DECODED_ARTIST]
    audio.save()
    current = library.fixture.adapter.load_file_entries({str(path)})[str(path)]
    save_cache_updates_to_disk_for_config(library.app.state.config, {str(path): {
        **current, "artist": _MIS_DECODED_ARTIST, "mtime": path.stat().st_mtime, "size": path.stat().st_size}})
    settle_background_writes()
    mirror = library.app.state.library_state.get("file_cache")
    if isinstance(mirror, dict) and str(path) in mirror:
        mirror[str(path)] = library.fixture.adapter.load_file_entries({str(path)})[str(path)]


def _repair_artist(library) -> None:
    from mutagen import flac

    path = library.track_paths[0]
    _status, _headers, body = library.request("POST", "/utilities/repair-album", json_body={
        "confirmed": True, "album": library.album_payload(), "selected_rows": [f"{path}::artist"]})
    result = decode_json(body)
    assert result["ok"] is True and result["changed_count"] == 1, result
    assert result["save_task_id"], "the media write finalizes as a save task"
    assert flac.FLAC(path)["artist"] == [_REPAIRED_ARTIST], "the file's tag is repaired"


def _repaired_artist_persisted(library) -> None:
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    path = library.track_paths[0]
    entry = PostgresLibraryBrowseRepository(library.app.state.config).build_track_file_entries_by_paths({path})[path]
    assert entry["artist"] == _REPAIRED_ARTIST, "the repaired artist is persisted"


REQUESTS["py:routes/api_wave_a_asgi_routes.py#utilities_repair_album"] = _repair_artist


def _new_scrobbles(library) -> None:
    """Last.fm answers with one play of the selected song, spelled its own way, and one of a song not here."""
    from music_app.services import recent_lastfm
    from music_app.services.lastfm import LastfmScrobble

    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute("delete from integration.recent_lastfm_plays")
        connection.execute("delete from integration.recent_lastfm_reads")
        title = connection.execute("select title from library.local_tracks where id = %s", (library.track_id,)).fetchone()["title"]
    now = int(time.time())
    plays = [LastfmScrobble(now - 60, "SELECTED ARTIST", title.upper(), "Selected Album"),
             LastfmScrobble(now - 400, "Nobody Here", "No Song", "")]
    library.monkeypatch.setattr(recent_lastfm, "lastfm_api_enabled", lambda _config: True)
    library.monkeypatch.setattr(recent_lastfm, "get_saved_lastfm_session", lambda _config, **_scope: object())
    library.monkeypatch.setattr(recent_lastfm, "get_lastfm_scrobbles_between", lambda *_args, **_kwargs: (plays, 1))


def _scrobble_is_recent(library) -> None:
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        rows = connection.execute("select track_id from integration.recent_lastfm_plays").fetchall()
    assert [row["track_id"] for row in rows] == [library.track_id], "the library's own song is kept, the other play is not"


def _home_lists_the_local_album(library, address: str, field: str) -> None:
    """A review or a shop's edition of an album the library holds names the library's own album."""
    _status, _headers, body = library.request("GET", address)
    [listed] = [album for album in decode_json(body)[field] if album["title"] == "Selected Album"]
    assert listed["album_key"] == library.album_key


def _selected_album_in_the_news(library) -> None:
    from datetime import date

    from music_app.services.release_catalog import PostgresReleaseCatalog
    from music_app.services.release_identity import release_identity_key
    from music_app.services.release_reviews import Review

    catalog = PostgresReleaseCatalog(library.app.state.auth_policy_config, connect=_connect)
    library.app.state.release_catalog = catalog
    catalog.upsert_reviews([Review("feed:Scans", "Scans", "https://scans.example/1", "Selected Artist", "Selected Album", "4 / 5", "", date.today())])
    identity = release_identity_key("Selected Artist", "Selected Album")
    catalog.upsert_shop_links([{
        "edition_key": f"{identity}|scans", "shop": "Scans", "url": "https://scans.example/2", "identity_key": identity,
        "artist": "Selected Artist", "title": "Selected Album", "format": "CD", "edition_name": "", "release_date": date.today(),
        "listed_date": date.today(), "image_url": "", "preorder": False, "site_id": None}])


# Uncounted setup before each measured request.
SETUPS = {
    "py:routes/home_releases_asgi.py#home_reviews": _selected_album_in_the_news,
    "py:routes/home_releases_asgi.py#home_shop_editions": _selected_album_in_the_news,
    "py:routes/client_layout_asgi.py#refresh_recent_from_lastfm": _new_scrobbles,
    "py:routes/api_wave_a_asgi_routes.py#utilities_repair_album": _mis_decoded_first_track,
    "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_save_remote": lambda library: library.state.update(
        task_id=_add_remote(library)),
    "py:routes/admin_asgi.py#update_preview_storage": lambda library: library.state.update(
        preview_storage_revision=_preview_storage_revision(library)),
}


# Uncounted checks after each measured request.
CHECKS = {
    "py:routes/client_layout_asgi.py#refresh_recent_from_lastfm": _scrobble_is_recent,
    "py:routes/api_wave_a_asgi_routes.py#utilities_repair_album": _repaired_artist_persisted,
}


def _preview_storage_revision(library) -> int:
    _status, _headers, body = library.request("GET", "/admin/server/preview-storage")
    return int(decode_json(body)["revision"])


def _measure(library, interaction_id: str) -> OperationCounts:
    request, setup = REQUESTS[interaction_id], SETUPS.get(interaction_id, lambda _library: None)
    setup(library)
    request(library)  # uncounted: settles process-wide setup and caches
    settle_background_writes()
    setup(library)
    counts = OperationCounts()
    with counting_postgres(library.monkeypatch, counts):
        request(library)
    # The relation drain the request queued is its own entry (queue_journaled_relation_drain); it finishes
    # here, outside the route's count, before the next measurement.
    settle_background_writes()
    CHECKS.get(interaction_id, lambda _library: None)(library)
    return counts


@pytest.mark.parametrize("interaction_id", sorted(REQUESTS))
def test_route_reads_library_tables_by_key_at_production_library_size(library, interaction_id):
    # The entry's registered contract is this test; it budgets scanned_rows only. A route
    # that also has a proof on doubles keeps that proof's own budgets there.
    entry = _checked_in_entries()[interaction_id]

    def run(album_count: int) -> OperationCounts:
        library.grow(album_count)
        _prepare_loops(library)
        counts = _measure(library, interaction_id)
        print(f"{interaction_id} at {album_count} albums: scanned_rows={counts.scanned_rows} "
              f"sql_statements={counts.sql_statements} returned_rows={counts.returned_rows}; "
              f"largest reads: {largest_reads(counts)}")
        return counts

    measure_scale_pair(
        interaction_id=interaction_id,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )
