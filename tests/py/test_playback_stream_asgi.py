from __future__ import annotations

import asyncio
import threading
from contextlib import AsyncExitStack
from dataclasses import replace
import json
from urllib.parse import urlencode
import math
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

from music_app.routes import playback_stream_asgi
from music_app.services import playback_encoded
from music_app.services.playback_encoded import EncodedStream
from music_app.services.playback_pcm import PcmChunk, PcmStreamMetadata
from tests.py.asgi_testing import create_test_asgi_app
from tests.py.asgi_testing import decode_json
from tests.py.asgi_testing import run_asgi_request
from tests.py.asgi_websocket_testing import websocket_session
from tests.py.selector_loop_testing import child_threads_left


class DecoderDouble(EncodedStream):
    """An encoded stream read one byte at a time, each byte its stream id; a file name says how it
    fails, and `size` ends it after that many bytes."""

    def __init__(self, command, *, size: int | None = None) -> None:
        end_frame = command.end_frame or round(command.provisional_duration_seconds * command.sample_rate)
        super().__init__(command, codec="flac", skip_frames=0, total_frames=end_frame - command.start_frame)
        self.size = size
        self.sent_bytes = 0
        self.cancel_calls = 0
        self.read_calls = 0
        self.delivery_roles: list[str | None] = []
        self.finish_calls = 0

    async def read_credited_frames(self, *, max_frames: int, delivery_role: str | None = None) -> PcmChunk:
        self.read_calls += 1
        self.delivery_roles.append(delivery_role)
        return await super().read_credited_frames(max_frames=max_frames, delivery_role=delivery_role)

    async def _read(self, byte_count: int) -> bytes:
        if "decoder-truncated-diagnostic" in self.command.path.name:
            raise RuntimeError("ffmpeg exited with code 1: input packet was truncated")
        if "decoder-failed" in self.command.path.name:
            raise RuntimeError("ffmpeg exited with code 1: decoder fixture failed")
        count = min(byte_count, 1, *(() if self.size is None else (self.size - self.sent_bytes,)))
        self.sent_bytes += count
        return bytes([self.command.stream_id % 256]) * count

    async def finish(self) -> PcmStreamMetadata:
        self.finish_calls += 1
        return await super().finish()

    async def cancel(self) -> None:
        self.cancel_calls += 1


class DecoderFactoryDouble:
    def __init__(self) -> None:
        self.instances: list[DecoderDouble] = []

    async def start(self, command) -> DecoderDouble:
        decoder = DecoderDouble(command)
        self.instances.append(decoder)
        return decoder


# The fake track the tests play and probe: bytes no decoder reads as audio.
FAKE_TRACK = b"decoder-boundary-fixture"


def _failed_ffmpeg_probe():
    raise RuntimeError("ffmpeg did not report an audio sample rate")


# Each ffmpeg probe the route and the encoded opener make, and what it gives for the fake track: the rate and
# audio probes fail (sampleRate 0, decoder_failed); the codec read answers "", as it does on a failed probe.
_FAKE_TRACK_PROBES = (
    (playback_stream_asgi, "read_native_sample_rate", _failed_ffmpeg_probe),
    (playback_stream_asgi, "read_native_codec", lambda: ""),
    (playback_encoded, "read_native_audio", _failed_ffmpeg_probe),
)


def _without_ffmpeg_for_the_fake_track(real, answer):
    """`real`, but the fake track gets `answer()` without an ffmpeg start: a process start under load could
    miss the 2 s receive guard. Real files still go to ffmpeg (test_selector_loop_media_processes,
    test_playback_timing)."""

    def probe(path, *args, **kwargs):
        if Path(path).stat().st_size == len(FAKE_TRACK) and Path(path).read_bytes() == FAKE_TRACK:
            return answer()
        return real(path, *args, **kwargs)

    return probe


@pytest.fixture
def playback_app(tmp_path, monkeypatch, request):
    from tests.py.runtime_testing import stub_targeted_reconciliation_repository
    from music_app.services import library_roots

    resolve_roots = library_roots.get_library_roots
    stub_targeted_reconciliation_repository(monkeypatch)
    root_settings = {}
    if getattr(request, "param", None):
        # The unrelated watcher stub defaults to Main-only roots; this case
        # exercises the real root resolver against the configured fake store.
        monkeypatch.setattr(library_roots, "get_library_roots", resolve_roots)
        added_root = tmp_path / request.param
        added_root.mkdir()
        root_settings[request.param] = [{"id": "added-source", "path": str(added_root)}]
    class FakePostgresLibraryRootSettingsStore:
        def __init__(self, config):
            self._config = config

        def load_settings(self):
            from music_app.services.library_roots import normalize_library_root_settings

            return normalize_library_root_settings(
                root_settings,
                fallback_main_root=Path(self._config["MUSIC_DIR"]).resolve(),
            )

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )
    monkeypatch.setattr(
        "music_app.services.exception_overrides.load_exception_overrides",
        lambda _config: {},
    )
    monkeypatch.setattr(
        "music_app.services.state.hydrate_runtime_library_state_on_startup",
        lambda _runtime: True,
    )
    monkeypatch.setattr(
        "music_app.services.state.ensure_runtime_relation_projection_ready",
        lambda _runtime: None,
    )
    monkeypatch.setattr(
        "music_app.services.lastfm_retry.start_lastfm_retry_worker",
        lambda _runtime: None,
    )
    monkeypatch.setattr(
        "music_app.services.lastfm_retry.stop_lastfm_retry_worker",
        lambda _runtime: None,
    )
    monkeypatch.setattr(
        "music_app.services.runtime_shutdown.request_runtime_shutdown",
        lambda _runtime: None,
    )
    # This fixture owns playback lifecycle behavior, not background database I/O.
    # Keep the real backfill thread lifecycle, but give it no covers to process.
    monkeypatch.setattr(
        "music_app.services.cover_preview_backfill.CoverPreviewBackfill._load_cover_paths",
        lambda _self: [],
    )
    monkeypatch.setattr(
        "music_app.services.postgres_connections.prewarm_connection_pool",
        lambda _database_url, **_kwargs: None,
    )
    for module, name, answer in _FAKE_TRACK_PROBES:
        monkeypatch.setattr(module, name, _without_ffmpeg_for_the_fake_track(getattr(module, name), answer))
    app = create_test_asgi_app(tmp_path, monkeypatch)
    app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/app"
    )
    before = set(threading.enumerate())
    yield app
    # A player socket starts a warm encoder, a real ffmpeg waiting for input, which only the registry's
    # shutdown stops; this app runs no lifespan, so without this each socket's encoder outlived its test.
    # The shutdown kills an encoder started on the test's own, closed loop without waiting for it.
    asyncio.run(app.state.playback_pcm_registry.shutdown())
    alive = child_threads_left(before, 10)
    if alive:
        pytest.fail(f"the playback test app's child process threads outlived its shutdown: {alive}")


@pytest.fixture
def media_path(playback_app) -> Path:
    path = Path(playback_app.state.config["MUSIC_DIR"]) / "Artist" / "Album" / "track.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(FAKE_TRACK)
    return path.resolve()


def opening_with(start):
    """The route's stream opener, answered by a double's `start(command)`."""

    async def open_stream(command, *, codecs, quality, encoders=None, decoded_lengths=None):
        return await start(command)

    return open_stream


@pytest.fixture
def decoder_factory(monkeypatch) -> DecoderFactoryDouble:
    factory = DecoderFactoryDouble()
    # These tests count every credited byte, so a stream starts with none; the route's own first
    # grant has its test (`..._grants_an_opened_stream_its_initial_credit`).
    monkeypatch.setattr(playback_stream_asgi, "INITIAL_ENCODED_CREDIT_BYTES", 0)
    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", opening_with(factory.start))
    return factory


def open_command(media_path: Path, **changes) -> dict[str, object]:
    command: dict[str, object] = {
        "type": "open",
        "generation": 1,
        "streamId": 1,
        "role": "current",
        "path": str(media_path),
        "startFrame": 0,
        "sampleRate": 48_000,
        "durationSeconds": 60,
    }
    command.update(changes)
    return command


def configure_authenticated_request_double(websocket: object) -> None:
    websocket.scope = {"type": "websocket", "path": "/playback/pcm", "headers": []}
    websocket.headers = {}
    websocket.cookies = {}
    websocket.state = SimpleNamespace()
    websocket.client = SimpleNamespace(host="testclient")


def test_pcm_socket_rejects_missing_authentication_before_admission(playback_app):
    from music_app.services.current_actor import CurrentActor

    class AnonymousResolver:
        def resolve(self, _token):
            return CurrentActor.anonymous()

    playback_app.state.current_actor_resolver = AnonymousResolver()

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            assert socket.accepted is False
            assert socket.close_code == 4401

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("capability_keys", "accepted"),
    [
        (("library.media.read",), True),
        ((), False),
    ],
    ids=["admin-assigned-playback-grant", "missing-playback-grant"],
)
def test_pcm_socket_uses_managed_account_playback_permission(
    playback_app,
    capability_keys,
    accepted,
):
    from music_app.services.admin_account_creation import MANAGED_CAPABILITY_KEYS
    from music_app.services.current_actor import (
        ActorState,
        CapabilityGrant,
        CurrentActor,
        LibraryRelationship,
    )

    assert "library.media.read" in MANAGED_CAPABILITY_KEYS

    class ManagedAccountResolver:
        def resolve(self, _token):
            return CurrentActor(
                state=ActorState.ACTIVE,
                account_id=41,
                session_id=73,
                username_display="Listener",
                current_library_id=23,
                library_relationships=(LibraryRelationship(23, "member", False),),
                capability_grants=tuple(
                    CapabilityGrant(key, "library", 23) for key in capability_keys
                ),
            )

    playback_app.state.current_actor_resolver = ManagedAccountResolver()

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            assert socket.accepted is accepted
            if not accepted:
                assert socket.close_code == 4403

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("revoked_actor", "expected_close_code"),
    [
        ("anonymous", 4401),
        ("missing-capability", 4403),
    ],
)
@pytest.mark.parametrize("control", ["open", "refresh-only probe"])
def test_pcm_socket_revalidates_durable_authority_before_each_open(
    playback_app,
    media_path,
    decoder_factory,
    control,
    revoked_actor,
    expected_close_code,
):
    from music_app.services.current_actor import (
        ActorState,
        CapabilityGrant,
        CurrentActor,
        LibraryRelationship,
    )

    class RevocableResolver:
        revoked = False

        def resolve(self, _token):
            if self.revoked and revoked_actor == "anonymous":
                return CurrentActor.anonymous()
            return CurrentActor(
                state=ActorState.ACTIVE,
                account_id=41,
                session_id=73,
                username_display="Listener",
                current_library_id=23,
                library_relationships=(LibraryRelationship(23, "member", False),),
                capability_grants=(
                    ()
                    if self.revoked
                    else (CapabilityGrant("library.media.read", "library", 23),)
                ),
            )

    resolver = RevocableResolver()
    playback_app.state.current_actor_resolver = resolver

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            assert socket.accepted is True
            resolver.revoked = True
            await socket.send_json(
                open_command(media_path)
                if control == "open"
                else {"type": "probe", "requestId": 1, "path": str(media_path), "authorityOnly": True}
            )
            assert await socket.receive_close() == expected_close_code

    asyncio.run(scenario())
    assert decoder_factory.instances == []


def test_pcm_socket_opens_an_mp3_from_its_head_while_a_frame_scan_of_it_runs(
    playback_app,
    monkeypatch,
):
    """A press on an MP3 whose frames a queue's preparation is still scanning starts at once: the
    open reads the file's head, never every frame, and never waits for that scan."""
    import threading

    from music_app.services import mp3_stream_map as maps

    path = _generated_mp3(playback_app)

    def no_scan(_path):
        raise AssertionError("an open from the head never scans every frame")

    maps.forget_stream_maps()
    monkeypatch.setattr(maps, "read_mp3_stream_map", no_scan)
    key = maps._stat_key(path)
    running_scan = threading.Lock()
    running_scan.acquire()
    maps._scans[key] = running_scan

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(open_command(path, sampleRate=44_100, durationSeconds=4, codecs=["mp3"]))
            return await asyncio.wait_for(socket.receive_json(), 5)

    try:
        metadata = asyncio.run(scenario())
    finally:
        maps._scans.pop(key, None)
        running_scan.release()
        maps.forget_stream_maps()
    assert (metadata["type"], metadata["codec"]) == ("metadata", "mp3")


# Owner decision (2026-12-08): raw, uncompressed audio is never sent, under any circumstances.
@pytest.mark.parametrize("codecs", [None, [], ["mp3"], ["flac"], ["opus"]])
def test_pcm_socket_answers_a_file_it_cannot_encode_with_a_decoder_error_never_raw_audio(
    playback_app, media_path, codecs,
):
    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(open_command(media_path, **({} if codecs is None else {"codecs": codecs})))
            return await asyncio.wait_for(socket.receive_json(), 10)

    event = asyncio.run(scenario())
    assert (event["type"], event["code"]) == ("error", "decoder_failed")


def test_pcm_socket_opens_never_reread_the_library_root_settings(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    import threading

    from music_app.services import library_roots

    store_type = library_roots.PostgresLibraryRootSettingsStore
    # Each read names its thread, so a failure says which work read the roots.
    loads: list[str] = []
    original_load = store_type.load_settings

    def counted_load(self, *args, **kwargs):
        loads.append(f"store on {threading.current_thread().name}")
        return original_load(self, *args, **kwargs)

    monkeypatch.setattr(store_type, "load_settings", counted_load)
    # The test runtime stubs the roots reader; a start must use neither it nor the store.
    stubbed_roots = library_roots.get_library_roots

    def counted_roots(config):
        loads.append(f"roots on {threading.current_thread().name}")
        return stubbed_roots(config)

    monkeypatch.setattr(library_roots, "get_library_roots", counted_roots)

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(open_command(media_path))
            assert (await socket.receive_json())["type"] == "metadata"
            loads_after_first_open = len(loads)
            await socket.send_json(open_command(media_path, generation=2, streamId=2))
            assert (await socket.receive_json())["type"] == "metadata"
            await socket.send_json({"type": "probe", "requestId": 1, "path": str(media_path)})
            await socket.receive_json()
            return loads_after_first_open

    loads_after_first_open = asyncio.run(scenario())
    assert loads_after_first_open <= 1, loads
    assert len(loads) == loads_after_first_open, loads
    assert len(decoder_factory.instances) == 2


def test_waveform_route_resolves_configured_media_path_and_returns_compact_fixed_bins(
    playback_app,
    media_path,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    class RegistryDouble:
        def __init__(self) -> None:
            self.calls: list[tuple[Path, int]] = []

        async def run(self, path: Path, *, bins: int, current: bool = False) -> WaveformPeaks:
            self.calls.append((path, bins))
            return WaveformPeaks(
                left=tuple(index / 280 for index in range(280)),
                right=tuple((280 - index) / 280 for index in range(280)),
                sample_count=280,
            )

    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry

    status, headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path)},
    )

    expected = {
        "left": [index / 280 for index in range(280)],
        "right": [(280 - index) / 280 for index in range(280)],
        "sampleCount": 280,
    }
    assert status == 200
    assert registry.calls == [(media_path, 280)]
    assert decode_json(body) == expected
    assert body == json.dumps(expected, separators=(",", ":")).encode("utf-8")
    assert headers["content-type"] == "application/json"
    assert int(headers["content-length"]) == len(body)


def test_waveform_route_resolves_a_bounded_playback_reference(
    playback_app,
    media_path,
    monkeypatch,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    resolved = []

    class ReferenceServiceDouble:
        def __init__(self, _config):
            pass

        def resolve_segment(self, _actor, _token):
            raise playback_stream_asgi.PlaybackContractError(403)

        def resolve(self, actor, token):
            resolved.append((actor, token))
            return media_path

    class RegistryDouble:
        async def run(self, path: Path, *, bins: int, current: bool = False) -> WaveformPeaks:
            assert path == media_path
            return WaveformPeaks(
                left=(0.25,) * bins,
                right=(0.5,) * bins,
                sample_count=bins,
            )

    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(
        playback_stream_asgi,
        "PlaybackReferenceService",
        ReferenceServiceDouble,
    )

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"playbackRef": "opaque-playback-ref"},
    )

    assert status == 200
    assert resolved[0][1] == "opaque-playback-ref"
    assert decode_json(body)["sampleCount"] == 280


def test_waveform_route_propagates_cue_segment_bounds_without_whole_file_cache(
    playback_app,
    media_path,
    monkeypatch,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    class ReferenceServiceDouble:
        def __init__(self, _config):
            pass

        def resolve_segment(self, _actor, token):
            assert token == "opaque-segment"
            return {
                "source_path": media_path,
                "start_frame": 44_100,
                "end_frame": 132_300,
                "sample_rate": 44_100,
                "revision_sha256": "a" * 64,
                "track_id": 41,
            }

        def resolve(self, *_args):
            raise AssertionError("CUE waveform fell back to whole-file resolution")

    class RegistryDouble:
        async def get_cached(self, *_args, **_kwargs):
            raise AssertionError("CUE segment reused the whole-file cache")

        async def run(self, path: Path, *, bins: int, current: bool = False, **segment):
            assert path == media_path
            assert bins == 280
            assert segment == {
                "start_frame": 44_100,
                "end_frame": 132_300,
                "sample_rate": 44_100,
            }
            return WaveformPeaks(left=(0.25,) * bins, right=(0.5,) * bins, sample_count=bins)

    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(playback_stream_asgi, "PlaybackReferenceService", ReferenceServiceDouble)

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"playbackRef": "opaque-segment"},
    )

    assert status == 200
    assert decode_json(body)["sampleCount"] == 280


def test_a_restored_cue_track_waveform_named_by_its_cue_key_is_built_for_its_segment(
    playback_app,
    media_path,
    monkeypatch,
):
    # Owner, Sandbox1 2026-12-07: after a reload the restored CUE track's bar stayed empty. A restored player
    # holds no playback reference, so it names the track by its `cue:` key, and that was resolved as a file
    # path, which names no file (404).
    from music_app.services.waveform_peaks import WaveformPeaks

    track_key = "cue:" + "3f" * 32

    class ReferenceServiceDouble:
        def __init__(self, _config):
            pass

        def resolve_cue_track_segment(self, _actor, key):
            assert key == track_key
            return {"source_path": media_path, "start_frame": 44_100, "end_frame": 132_300, "sample_rate": 44_100}

    calls = []

    class RegistryDouble:
        async def run(self, path: Path, *, bins: int, current: bool = False, **segment):
            calls.append((path, bins, current, segment))
            return WaveformPeaks(left=(0.25,) * bins, right=(0.5,) * bins, sample_count=bins)

    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(playback_stream_asgi, "PlaybackReferenceService", ReferenceServiceDouble)

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": track_key, "bins": "720", "priority": "current", "progressive": "1", "client_id": "c"},
    )

    assert status == 200
    assert decode_json(body)["sampleCount"] == 720
    assert calls == [(media_path, 720, True, {"start_frame": 44_100, "end_frame": 132_300, "sample_rate": 44_100})]


def test_playing_cue_segment_waveform_is_built_for_its_bounds_at_playback_priority(
    playback_app,
    media_path,
    monkeypatch,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    class ReferenceServiceDouble:
        def __init__(self, _config):
            pass

        def resolve_segment(self, _actor, _token):
            return {
                "source_path": media_path,
                "start_frame": 44_100,
                "end_frame": 132_300,
                "sample_rate": 44_100,
                "revision_sha256": "a" * 64,
                "track_id": 41,
            }

    calls = []

    class RegistryDouble:
        async def run(self, path: Path, *, bins: int, current: bool = False, **segment):
            calls.append((path, bins, current, segment))
            return WaveformPeaks(left=(0.25,) * bins, right=(0.5,) * bins, sample_count=bins)

    async def whole_file_progressive(*_args, **_kwargs):
        raise AssertionError("a CUE segment's waveform was built progressively from the whole file")

    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(playback_stream_asgi, "PlaybackReferenceService", ReferenceServiceDouble)
    monkeypatch.setattr(playback_stream_asgi, "_progressive_waveform_response", whole_file_progressive)

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"playbackRef": "opaque-segment", "bins": "720", "priority": "current", "progressive": "1"},
    )

    assert status == 200
    assert decode_json(body)["sampleCount"] == 720
    assert calls == [(
        media_path,
        720,
        True,
        {"start_frame": 44_100, "end_frame": 132_300, "sample_rate": 44_100},
    )]
@pytest.mark.parametrize(
    ("priority", "expected_current"),
    [("current", True), ("", False), ("prefetch", False), ("CURRENT", False)],
)
def test_waveform_route_marks_only_the_playing_song_request_as_current(
    playback_app,
    media_path,
    priority,
    expected_current,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    class RegistryDouble:
        def __init__(self) -> None:
            self.calls: list[tuple[Path, int, bool]] = []

        async def run(self, path: Path, *, bins: int, current: bool = False) -> WaveformPeaks:
            self.calls.append((path, bins, current))
            return WaveformPeaks(left=(0.25,) * bins, right=(0.5,) * bins, sample_count=bins)

    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry
    query = {"path": str(media_path), "bins": "720"}
    if priority:
        query["priority"] = priority

    status, _headers, _body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query=query,
    )

    assert status == 200
    assert registry.calls == [(media_path, 720, expected_current)]


def test_waveform_route_allows_the_bounded_higher_detail_player_density(
    playback_app,
    media_path,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    class RegistryDouble:
        def __init__(self) -> None:
            self.calls: list[tuple[Path, int]] = []

        async def run(self, path: Path, *, bins: int, current: bool = False) -> WaveformPeaks:
            self.calls.append((path, bins))
            return WaveformPeaks(
                left=(0.25,) * bins,
                right=(0.5,) * bins,
                sample_count=bins,
            )

    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path), "bins": "720"},
    )

    assert status == 200
    assert registry.calls == [(media_path, 720)]
    assert decode_json(body)["sampleCount"] == 720


def test_waveform_route_resolves_saved_loop_id_through_media_authority_and_bounded_registry(
    playback_app,
    tmp_path,
    monkeypatch,
):
    _authorize_loop_fixture(monkeypatch)
    from music_app.services.waveform_peaks import WaveformPeaks

    saved_loop_path = (tmp_path / "loops" / "saved-loop.wav").resolve()
    saved_loop_path.parent.mkdir(parents=True, exist_ok=True)
    saved_loop_path.write_bytes(b"saved-loop-waveform-fixture")
    resolved_ids: list[str] = []

    def resolve_saved_loop(_config, loop_id: str, **scope):
        resolved_ids.append(loop_id)
        return saved_loop_path if loop_id == "saved-loop-42" else None

    class RegistryDouble:
        def __init__(self) -> None:
            self.calls: list[tuple[Path, int]] = []

        async def run(self, path: Path, *, bins: int, current: bool = False) -> WaveformPeaks:
            self.calls.append((path, bins))
            return WaveformPeaks(
                left=(0.25,) * bins,
                right=(0.5,) * bins,
                sample_count=bins,
            )

    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry
    monkeypatch.setattr(
        playback_stream_asgi,
        "resolve_loop_media_path",
        resolve_saved_loop,
        raising=False,
    )

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"loop_id": "saved-loop-42"},
    )

    assert status == 200
    assert resolved_ids == ["saved-loop-42"]
    assert registry.calls == [(saved_loop_path, 280)]
    assert decode_json(body) == {
        "left": [0.25] * 280,
        "right": [0.5] * 280,
        "sampleCount": 280,
    }


def test_waveform_route_returns_scoped_saved_loop_cache_hit_without_rebuilding(
    playback_app,
    tmp_path,
    monkeypatch,
):
    _authorize_loop_fixture(monkeypatch)
    from music_app.services.waveform_peaks import WaveformPeaks

    saved_loop_path = (tmp_path / "loops" / "cached-loop.wav").resolve()
    saved_loop_path.parent.mkdir(parents=True, exist_ok=True)
    saved_loop_path.write_bytes(b"cached-saved-loop-waveform")
    cached = WaveformPeaks(left=(0.2,) * 280, right=(0.4,) * 280, sample_count=280)

    class CacheDouble:
        def __init__(self):
            self.calls = []

        def get_for_loop(self, **identity):
            self.calls.append(identity)
            return cached

        def put_for_loop(self, **_kwargs):
            raise AssertionError("cache hit must not be rewritten")

    class RegistryDouble:
        async def run(self, *_args, **_kwargs):
            raise AssertionError("cache hit must not rebuild peaks")

    cache = CacheDouble()
    playback_app.state.saved_loop_waveform_peak_cache_repository = cache
    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(
        playback_stream_asgi,
        "resolve_loop_media_path",
        lambda *_args, **_kwargs: saved_loop_path,
    )

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"loop_id": "cached-loop", "cachedOnly": "1"},
    )

    assert status == 200
    assert decode_json(body)["left"] == [0.2] * 280
    assert cache.calls == [
        {
            "account_id": 7,
            "library_id": 9,
            "loop_id": "cached-loop",
            "file_size_bytes": saved_loop_path.stat().st_size,
            "modified_at_ns": saved_loop_path.stat().st_mtime_ns,
            "sample_count": 280,
            "analyzer_version": "waveform-peaks-v3",
        }
    ]


def test_waveform_route_persists_generated_saved_loop_peaks_when_file_is_unchanged(
    playback_app,
    tmp_path,
    monkeypatch,
):
    _authorize_loop_fixture(monkeypatch)
    from music_app.services.waveform_peaks import WaveformPeaks

    saved_loop_path = (tmp_path / "loops" / "uncached-loop.wav").resolve()
    saved_loop_path.parent.mkdir(parents=True, exist_ok=True)
    saved_loop_path.write_bytes(b"uncached-saved-loop-waveform")
    generated = WaveformPeaks(left=(0.3,) * 280, right=(0.6,) * 280, sample_count=280)

    class CacheDouble:
        def __init__(self):
            self.get_calls = []
            self.put_calls = []

        def get_for_loop(self, **identity):
            self.get_calls.append(identity)
            return None

        def put_for_loop(self, **payload):
            self.put_calls.append(payload)
            return True

    class RegistryDouble:
        async def run(self, path, *, bins, current=False):
            assert path == saved_loop_path and bins == 280
            return generated

    cache = CacheDouble()
    playback_app.state.saved_loop_waveform_peak_cache_repository = cache
    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(
        playback_stream_asgi,
        "resolve_loop_media_path",
        lambda *_args, **_kwargs: saved_loop_path,
    )

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"loop_id": "uncached-loop"},
    )

    assert status == 200
    assert decode_json(body)["right"] == [0.6] * 280
    assert len(cache.get_calls) == 1
    assert cache.put_calls == [{**cache.get_calls[0], "peaks": generated}]


def test_waveform_route_treats_saved_loop_cache_failure_as_rebuildable(
    playback_app,
    tmp_path,
    monkeypatch,
):
    _authorize_loop_fixture(monkeypatch)
    from music_app.services.waveform_peaks import WaveformPeaks

    saved_loop_path = (tmp_path / "loops" / "cache-error-loop.wav").resolve()
    saved_loop_path.parent.mkdir(parents=True, exist_ok=True)
    saved_loop_path.write_bytes(b"saved-loop-cache-error")

    class CacheDouble:
        def get_for_loop(self, **_identity):
            raise RuntimeError("cache read unavailable")

        def put_for_loop(self, **_payload):
            raise RuntimeError("cache write unavailable")

    class RegistryDouble:
        async def run(self, path, *, bins, current=False):
            assert path == saved_loop_path and bins == 280
            return WaveformPeaks(left=(0.1,) * bins, right=(0.2,) * bins, sample_count=bins)

    playback_app.state.saved_loop_waveform_peak_cache_repository = CacheDouble()
    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(
        playback_stream_asgi,
        "resolve_loop_media_path",
        lambda *_args, **_kwargs: saved_loop_path,
    )

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"loop_id": "cache-error-loop"},
    )

    assert status == 200
    assert decode_json(body)["sampleCount"] == 280


def test_waveform_route_returns_not_found_when_saved_loop_disappears_before_cache_lookup(
    playback_app, tmp_path, monkeypatch,
):
    _authorize_loop_fixture(monkeypatch)
    saved_loop_path = (tmp_path / "loops" / "vanished-loop.wav").resolve()
    saved_loop_path.parent.mkdir(parents=True, exist_ok=True)
    saved_loop_path.write_bytes(b"saved-loop-waveform")

    class CacheDouble:
        def get_for_loop(self, **_identity):
            raise AssertionError("a vanished file must not probe the waveform cache")

    original_stat = type(saved_loop_path).stat

    def disappearing_stat(path, *args, **kwargs):
        if path == saved_loop_path:
            raise FileNotFoundError(path)
        return original_stat(path, *args, **kwargs)

    playback_app.state.saved_loop_waveform_peak_cache_repository = CacheDouble()
    monkeypatch.setattr(type(saved_loop_path), "stat", disappearing_stat)
    monkeypatch.setattr(
        playback_stream_asgi,
        "resolve_loop_media_path",
        lambda *_args, **_kwargs: saved_loop_path,
    )

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"loop_id": "vanished-loop"},
    )

    assert status == 404
    assert decode_json(body) == {"error": "Media file not found"}


def test_waveform_route_skips_cache_write_when_saved_loop_disappears_after_build(
    playback_app, tmp_path, monkeypatch,
):
    _authorize_loop_fixture(monkeypatch)
    from music_app.services.waveform_peaks import WaveformPeaks

    saved_loop_path = (tmp_path / "loops" / "vanishing-loop.wav").resolve()
    saved_loop_path.parent.mkdir(parents=True, exist_ok=True)
    saved_loop_path.write_bytes(b"saved-loop-waveform")

    class CacheDouble:
        def get_for_loop(self, **_identity):
            return None

        def put_for_loop(self, **_payload):
            raise AssertionError("a vanished file must not be cached")

    class RegistryDouble:
        async def get_cached(self, *_args, **_kwargs):
            return None

        async def run(self, _path, *, bins, current=False):
            return WaveformPeaks(
                left=(0.2,) * bins,
                right=(0.4,) * bins,
                sample_count=bins,
            )

    original_stat = type(saved_loop_path).stat
    saved_loop_stat_calls = 0

    def disappearing_stat(path, *args, **kwargs):
        nonlocal saved_loop_stat_calls
        if path == saved_loop_path:
            saved_loop_stat_calls += 1
            if saved_loop_stat_calls > 1:
                raise FileNotFoundError(path)
        return original_stat(path, *args, **kwargs)

    playback_app.state.saved_loop_waveform_peak_cache_repository = CacheDouble()
    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(type(saved_loop_path), "stat", disappearing_stat)
    monkeypatch.setattr(
        playback_stream_asgi,
        "resolve_loop_media_path",
        lambda *_args, **_kwargs: saved_loop_path,
    )

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"loop_id": "vanishing-loop"},
    )

    assert status == 200
    assert decode_json(body) == {
        "left": [0.2] * 280,
        "right": [0.4] * 280,
        "sampleCount": 280,
    }


def test_waveform_route_rejects_simultaneous_path_and_loop_id_before_resolution(
    playback_app,
    media_path,
    monkeypatch,
):
    resolver_calls: list[str] = []

    def reject_resolver(_config, identity):
        resolver_calls.append(str(identity))
        raise AssertionError("mutually exclusive waveform identities must not be resolved")

    class RegistryDouble:
        async def get_cached(self, *_args, **_kwargs):
            raise AssertionError("mutually exclusive waveform identities must not probe cache")

        async def run(self, *_args, **_kwargs):
            raise AssertionError("mutually exclusive waveform identities must not start a job")

    playback_app.state.waveform_peaks_registry = RegistryDouble()
    monkeypatch.setattr(
        playback_stream_asgi,
        "resolve_configured_media_path",
        reject_resolver,
    )
    monkeypatch.setattr(
        playback_stream_asgi,
        "resolve_loop_media_path",
        reject_resolver,
    )

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path), "loop_id": "saved-loop-42"},
    )

    assert status == 400
    assert decode_json(body) == {"error": "Provide one of path, track or loop_id"}
    assert resolver_calls == []


def test_waveform_route_finds_a_track_by_its_reference_and_refuses_an_unknown_one(playback_app, media_path):
    from music_app.services.waveform_peaks import WaveformPeaks
    from tests.py.asgi_testing import name_track_file

    class RegistryDouble:
        def __init__(self) -> None:
            self.calls: list[Path] = []

        async def run(self, path: Path, *, bins: int, current: bool = False) -> WaveformPeaks:
            self.calls.append(path)
            return WaveformPeaks(left=(0.5,) * bins, right=(0.5,) * bins, sample_count=bins)

    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry
    reference = name_track_file(playback_app, media_path)
    foreign = name_track_file(playback_app, media_path, library_id=2)

    status, _headers, _body = run_asgi_request(playback_app, "GET", "/playback/waveform", query={"track": reference})
    unknown = [run_asgi_request(playback_app, "GET", "/playback/waveform", query={"track": value})[0]
               for value in (foreign, "TrackReference00000404", "../../../../etc/passwd")]
    both = run_asgi_request(playback_app, "GET", "/playback/waveform",
                            query={"track": reference, "path": str(media_path)})[0]

    assert status == 200
    assert registry.calls == [media_path]
    assert unknown == [404, 404, 404]
    assert both == 400


@pytest.mark.parametrize("loop_id", ["missing-loop", "../outside"])
def test_waveform_route_rejects_missing_or_invalid_saved_loop_id_without_starting_job(
    playback_app,
    monkeypatch,
    loop_id,
):
    _authorize_loop_fixture(monkeypatch)
    class RegistryDouble:
        def __init__(self) -> None:
            self.run_calls = 0

        async def run(self, _path: Path, *, bins: int, current: bool = False):
            self.run_calls += 1
            raise AssertionError(f"unexpected peak job for {bins} bins")

    resolved_ids: list[str] = []

    def reject_saved_loop(_config, requested_id: str, **scope):
        resolved_ids.append(requested_id)
        return None

    monkeypatch.setattr(playback_stream_asgi, "resolve_loop_media_path", reject_saved_loop)
    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"loop_id": loop_id},
    )

    assert status == 404
    assert decode_json(body)["error"]
    assert resolved_ids == [loop_id]
    assert registry.run_calls == 0


def test_waveform_route_cache_only_probe_returns_hit_or_204_without_starting_job(
    playback_app,
    media_path,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    cached = WaveformPeaks(
        left=tuple(index / 280 for index in range(280)),
        right=tuple((280 - index) / 280 for index in range(280)),
        sample_count=280,
    )

    class RegistryDouble:
        def __init__(self) -> None:
            self.calls: list[tuple[Path, int]] = []

        async def get_cached(self, path: Path, *, bins: int) -> WaveformPeaks | None:
            self.calls.append((path, bins))
            return cached if len(self.calls) == 1 else None

        async def run(self, _path: Path, *, bins: int, current: bool = False):
            raise AssertionError(f"cache-only probe must not start peak job for {bins} bins")

    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry

    hit_status, hit_headers, hit_body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path), "cachedOnly": "1"},
    )
    miss_status, miss_headers, miss_body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path), "cachedOnly": "1"},
    )

    assert hit_status == 200
    assert decode_json(hit_body) == {
        "left": list(cached.left),
        "right": list(cached.right),
        "sampleCount": 280,
    }
    assert hit_headers["content-type"] == "application/json"
    assert miss_status == 204
    assert miss_body == b""
    assert "content-type" not in miss_headers
    assert registry.calls == [(media_path, 280), (media_path, 280)]


@pytest.mark.parametrize("cached_only", ["true", "yes"])
def test_waveform_route_only_literal_one_selects_cache_only_mode(
    playback_app,
    media_path,
    cached_only,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    expected = WaveformPeaks(
        left=(0.25,) * 280,
        right=(0.5,) * 280,
        sample_count=280,
    )

    class RegistryDouble:
        def __init__(self) -> None:
            self.run_calls: list[tuple[Path, int]] = []

        async def get_cached(self, _path: Path, *, bins: int):
            raise AssertionError(f"cachedOnly={cached_only} must not probe cache for {bins} bins")

        async def run(self, path: Path, *, bins: int, current: bool = False) -> WaveformPeaks:
            self.run_calls.append((path, bins))
            return expected

    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path), "cachedOnly": cached_only},
    )

    assert status == 200
    assert decode_json(body)["sampleCount"] == 280
    assert registry.run_calls == [(media_path, 280)]


@pytest.mark.parametrize("playback_app,category", [
    (category, category) for category in ("hoarding_library_roots", "new_arrivals_roots")
], indirect=["playback_app"])
def test_waveform_route_accepts_media_from_additional_library_categories(
    playback_app, tmp_path, category,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    added_root = tmp_path / category
    added_track = added_root / "Artist" / "Album" / "track.flac"
    added_track.parent.mkdir(parents=True)
    added_track.write_bytes(b"generated-media")
    calls = []

    class RegistryDouble:
        async def run(self, path, *, bins, current=False):
            calls.append(path)
            return WaveformPeaks(left=(0.25,) * bins, right=(0.5,) * bins, sample_count=bins)

    playback_app.state.waveform_peaks_registry = RegistryDouble()
    status, _headers, body = run_asgi_request(
        playback_app, "GET", "/playback/waveform", query={"path": str(added_track)},
    )
    assert status == 200
    assert decode_json(body)["sampleCount"] == 280
    assert calls == [added_track.resolve()]


def test_waveform_route_rejects_unconfigured_or_missing_media_without_starting_job(
    playback_app,
    tmp_path,
):
    class RegistryDouble:
        def __init__(self) -> None:
            self.run_calls = 0

        async def run(self, _path: Path, *, bins: int, current: bool = False):
            self.run_calls += 1
            raise AssertionError(f"unexpected peak job for {bins} bins")

    configured_root = Path(playback_app.state.config["MUSIC_DIR"]).resolve()
    outside_path = (tmp_path / "outside-library.flac").resolve()
    outside_path.write_bytes(b"existing-outside-configured-root")
    missing_configured_path = configured_root / "Artist" / "missing-track.flac"
    assert outside_path.exists()
    assert not outside_path.is_relative_to(configured_root)
    assert not missing_configured_path.exists()
    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry

    outside_status, _headers, outside_body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(outside_path)},
    )
    assert outside_status == 404
    assert decode_json(outside_body)["error"]
    assert registry.run_calls == 0

    missing_status, _headers, missing_body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(missing_configured_path)},
    )

    assert missing_status == 404
    assert decode_json(missing_body)["error"]
    assert registry.run_calls == 0


def test_waveform_route_returns_429_when_application_wide_peak_job_is_occupied(
    playback_app,
    media_path,
):
    from music_app.services.waveform_peaks import WaveformPeaksBusyError

    class BusyRegistryDouble:
        async def run(self, _path: Path, *, bins: int, current: bool = False):
            assert bins == 280
            raise WaveformPeaksBusyError("waveform peak job already active")

    playback_app.state.waveform_peaks_registry = BusyRegistryDouble()

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path)},
    )

    assert status == 429
    assert decode_json(body) == {"error": "waveform peak job already active"}


def test_waveform_route_cache_only_probe_returns_429_when_registry_is_shutting_down(
    playback_app,
    media_path,
):
    from music_app.services.waveform_peaks import WaveformPeaksBusyError

    class BusyRegistryDouble:
        def __init__(self) -> None:
            self.run_calls = 0

        async def get_cached(self, path: Path, *, bins: int):
            assert path == media_path
            assert bins == 280
            raise WaveformPeaksBusyError("waveform peak job already active")

        async def run(self, _path: Path, *, bins: int, current: bool = False):
            self.run_calls += 1
            raise AssertionError(f"cache-only probe must not start peak job for {bins} bins")

    registry = BusyRegistryDouble()
    playback_app.state.waveform_peaks_registry = registry

    status, _headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path), "cachedOnly": "1"},
    )

    assert status == 429
    assert decode_json(body) == {"error": "waveform peak job already active"}
    assert registry.run_calls == 0


def test_waveform_busy_response_does_not_wait_for_disconnect_monitor_cancellation(
    playback_app,
    media_path,
):
    from music_app.services.waveform_peaks import WaveformPeaksBusyError

    async def scenario() -> None:
        monitor_started = asyncio.Event()
        monitor_cancelled = asyncio.Event()
        release_monitor = asyncio.Event()
        response_started = asyncio.Event()
        messages: list[dict[str, object]] = []
        request_delivered = False

        class BusyRegistryDouble:
            async def run(self, _path: Path, *, bins: int, current: bool = False):
                assert bins == 280
                # Reach the cancellation scenario before returning the busy result.
                await monitor_started.wait()
                raise WaveformPeaksBusyError("waveform peak job already active")

        playback_app.state.waveform_peaks_registry = BusyRegistryDouble()

        async def receive() -> dict[str, object]:
            nonlocal request_delivered
            if not request_delivered:
                request_delivered = True
                return {"type": "http.request", "body": b"", "more_body": False}
            monitor_started.set()
            try:
                await release_monitor.wait()
            except asyncio.CancelledError:
                monitor_cancelled.set()
                await release_monitor.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, object]) -> None:
            messages.append(message)
            if message["type"] == "http.response.start":
                response_started.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/playback/waveform",
            "raw_path": b"/playback/waveform",
            "query_string": f"path={media_path}".encode("ascii"),
            "headers": [(b"host", b"testserver")],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }
        request_task = asyncio.create_task(playback_app(scope, receive, send))
        try:
            # An instant failure may finish before the monitor's first receive.
            monitor_wait = asyncio.create_task(monitor_started.wait())
            response_wait = asyncio.create_task(response_started.wait())
            await asyncio.wait(
                {monitor_wait, response_wait},
                timeout=10,
                return_when=asyncio.FIRST_COMPLETED,
            )
            monitor_wait.cancel()
            completed, _pending = await asyncio.wait({response_wait}, timeout=0.1)
            assert response_wait in completed, (
                "the 429 response was held behind disconnect-monitor cancellation"
            )
            if monitor_started.is_set():
                await asyncio.wait_for(monitor_cancelled.wait(), timeout=1)
            status = next(
                int(message["status"])
                for message in messages
                if message["type"] == "http.response.start"
            )
            assert status == 429
        finally:
            release_monitor.set()
            await asyncio.wait_for(request_task, timeout=1)

    asyncio.run(scenario())


def test_waveform_disconnect_waits_for_exact_peak_cleanup_before_returning_204(
    playback_app,
    media_path,
):
    async def scenario() -> None:
        started = asyncio.Event()
        cleanup_started = asyncio.Event()
        allow_cleanup = asyncio.Event()
        incoming: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        await incoming.put({"type": "http.request", "body": b"", "more_body": False})
        messages: list[dict[str, object]] = []

        class CleanupGatedRegistryDouble:
            async def run(self, _path: Path, *, bins: int, current: bool = False):
                assert bins == 280
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cleanup_started.set()
                    await allow_cleanup.wait()
                    raise

        playback_app.state.waveform_peaks_registry = CleanupGatedRegistryDouble()

        async def receive() -> dict[str, object]:
            return await incoming.get()

        async def send(message: dict[str, object]) -> None:
            messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/playback/waveform",
            "raw_path": b"/playback/waveform",
            "query_string": f"path={media_path}".encode("ascii"),
            "headers": [(b"host", b"testserver")],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }
        request_task = asyncio.create_task(playback_app(scope, receive, send))
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            await incoming.put({"type": "http.disconnect"})
            await asyncio.wait_for(cleanup_started.wait(), timeout=1)
            await asyncio.sleep(0)
            assert request_task.done() is False
            assert not any(message["type"] == "http.response.start" for message in messages)

            allow_cleanup.set()
            await asyncio.wait_for(request_task, timeout=1)
            status = next(
                int(message["status"])
                for message in messages
                if message["type"] == "http.response.start"
            )
            assert status == 204
        finally:
            allow_cleanup.set()
            if not request_task.done():
                request_task.cancel()
                await asyncio.gather(request_task, return_exceptions=True)

    asyncio.run(scenario())


def test_waveform_http_disconnect_cancels_active_job_releases_slot_and_admits_next_request(
    playback_app,
    media_path,
):
    from music_app.services.waveform_peaks import WaveformPeaks, WaveformPeaksRegistry

    async def scenario() -> None:
        started = asyncio.Event()
        ffmpeg_cancelled = asyncio.Event()
        calls = 0

        async def builder(_path: Path, *, bins: int, cancel_event: asyncio.Event, current: bool = False):
            nonlocal calls
            calls += 1
            assert bins == 280
            if calls == 1:
                started.set()
                await cancel_event.wait()
                ffmpeg_cancelled.set()
                raise asyncio.CancelledError()
            return WaveformPeaks(
                left=(0.25,) * bins,
                right=(0.5,) * bins,
                sample_count=bins,
            )

        registry = WaveformPeaksRegistry(builder=builder)
        playback_app.state.waveform_peaks_registry = registry
        incoming: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        await incoming.put({"type": "http.request", "body": b"", "more_body": False})
        messages: list[dict[str, object]] = []

        async def receive() -> dict[str, object]:
            return await incoming.get()

        async def send(message: dict[str, object]) -> None:
            messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/playback/waveform",
            "raw_path": b"/playback/waveform",
            "query_string": f"path={media_path}".encode("ascii"),
            "headers": [(b"host", b"testserver")],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
        }
        disconnected_request = asyncio.create_task(
            playback_app(scope, receive, send)
        )
        await asyncio.wait_for(started.wait(), timeout=1)

        second_status = 0
        active_after_disconnect = -1
        try:
            await incoming.put({"type": "http.disconnect"})
            await asyncio.wait_for(disconnected_request, timeout=1)
            assert disconnected_request.done() is True
            first_status = next(
                int(message["status"])
                for message in messages
                if message["type"] == "http.response.start"
            )
            assert first_status == 204
            await asyncio.wait_for(ffmpeg_cancelled.wait(), timeout=1)
            active_after_disconnect = registry.active_job_count
            next_incoming: asyncio.Queue[dict[str, object]] = asyncio.Queue()
            await next_incoming.put(
                {"type": "http.request", "body": b"", "more_body": False}
            )
            next_messages: list[dict[str, object]] = []

            async def receive_next() -> dict[str, object]:
                return await next_incoming.get()

            async def send_next(message: dict[str, object]) -> None:
                next_messages.append(message)

            await playback_app(scope, receive_next, send_next)
            second_status = next(
                int(message["status"])
                for message in next_messages
                if message["type"] == "http.response.start"
            )
        finally:
            await registry.shutdown()

        assert active_after_disconnect == 0
        assert second_status == 200
        assert calls == 2

    asyncio.run(scenario())


async def open_stream(socket, media_path: Path, **changes) -> dict[str, object]:
    await socket.send_json(open_command(media_path, **changes))
    event = await socket.receive_json()
    assert event["type"] == "metadata"
    return event


def assert_encoded_message(
    payload: bytes,
    *,
    generation: int,
    stream_id: int,
    role: str,
    sequence: int,
    byte_count: int,
) -> bytes:
    assert payload[:4] == b"AHPC"
    assert len(payload) == 24 + byte_count
    role_code = 0 if role == "current" else 1
    assert struct.unpack(">BBHIIII", payload[4:24]) == (
        2,
        role_code,
        0,
        generation,
        stream_id,
        sequence,
        byte_count,
    )
    assert payload[24:] == bytes([stream_id % 256]) * byte_count, "the bytes of this stream"
    return payload[24:]


def test_pcm_socket_opens_same_origin_authorized_current_role_with_exact_metadata(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            assert socket.accepted is True
            metadata = await open_stream(
                socket,
                media_path,
                generation=7,
                streamId=41,
                startFrame=240,
                durationSeconds=2.5,
            )

            assert metadata == {
                "type": "metadata",
                "generation": 7,
                "streamId": 41,
                "role": "current",
                "sampleRate": 48_000,
                "channels": 2,
                "provisionalTotalFrames": 120_000,
                "requestedStartFrame": 240,
                "timelineStartFrame": 240,
                "codec": "flac",
                "skipFrames": 0,
                "totalFrames": 120_000 - 240,
                "initialCreditBytes": 0,
            }

        assert len(decoder_factory.instances) == 1
        assert decoder_factory.instances[0].cancel_calls == 1

    asyncio.run(scenario())


def test_pcm_socket_grants_an_opened_stream_its_initial_credit(playback_app, media_path, monkeypatch):
    # The client sends no credit before its first bytes: the server grants the stream's first credit.
    opened: list[DecoderDouble] = []

    async def start(command):
        opened.append(DecoderDouble(command, size=3))
        opened[-1].total_frames = 3
        return opened[-1]

    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", opening_with(start))

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            metadata = await open_stream(socket, media_path, generation=3, streamId=9)
            assert metadata["initialCreditBytes"] == playback_stream_asgi.INITIAL_ENCODED_CREDIT_BYTES
            for sequence in range(3):
                assert_encoded_message(
                    await socket.receive_bytes(),
                    generation=3, stream_id=9, role="current", sequence=sequence, byte_count=1,
                )
            assert await socket.receive_json() == {
                "type": "eos",
                "generation": 3,
                "streamId": 9,
                "role": "current",
                "emittedFrames": 3,
                "authoritativeTotalFrames": 3,
            }

    asyncio.run(scenario())
    assert opened[0].outstanding_credit_frames == playback_stream_asgi.INITIAL_ENCODED_CREDIT_BYTES - 3


def test_pcm_socket_opens_cue_segment_with_relative_seek_and_exclusive_end(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    segment = {
        "source_path": media_path,
        "start_frame": 44_100,
        "end_frame": 132_300,
        "sample_rate": 44_100,
        "revision_sha256": "a" * 64,
        "track_id": 41,
    }
    reference_calls = []

    class SegmentReferenceService:
        def __init__(self, _config):
            pass

        def resolve_segment(self, _actor, playback_ref):
            assert playback_ref == "opaque-segment"
            reference_calls.append("segment")
            return segment

        def resolve(self, _actor, playback_ref):
            assert playback_ref == "opaque-segment"
            reference_calls.append("file")
            return media_path

    encoded_codecs = []

    async def no_encoded_segment(command, *, codecs, quality, encoders=None, decoded_lengths=None):
        encoded_codecs.append((codecs, quality))
        return await decoder_factory.start(command)

    monkeypatch.setattr(playback_stream_asgi, "PlaybackReferenceService", SegmentReferenceService)
    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", no_encoded_segment)

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            command = open_command(
                media_path,
                playbackRef="opaque-segment",
                startFrame=22_050,
                sampleRate=44_100,
                durationSeconds=99,
                codecs=["mp3"],
                quality="320",
            )
            command.pop("path")
            await socket.send_json(command)

            assert await socket.receive_json() == {
                "type": "metadata",
                "generation": 1,
                "streamId": 1,
                "role": "current",
                "sampleRate": 44_100,
                "channels": 2,
                "provisionalTotalFrames": 88_200,
                "requestedStartFrame": 22_050,
                "timelineStartFrame": 22_050,
                "codec": "flac",
                "skipFrames": 0,
                "totalFrames": 88_200 - 22_050,
                "initialCreditBytes": 0,
            }

        decoder_command = decoder_factory.instances[0].command
        assert decoder_command.path == media_path
        assert decoder_command.sample_rate == 44_100
        assert decoder_command.start_frame == 66_150
        assert decoder_command.end_frame == 132_300
        assert decoder_command.provisional_duration_seconds == 2
        assert encoded_codecs == [(frozenset({"mp3"}), "320")], "a CUE track streams compressed, as any track"
        assert reference_calls == ["segment"]

    asyncio.run(scenario())


@pytest.mark.parametrize("native, requested, quality, expected", [
    (44_100, 48_000, "original", None),
    (96_000, 96_000, "320", None),
    (96_000, 48_000, "320", (48_000, 144_000)),
])
def test_cue_segment_uses_the_rate_the_player_can_accept(
    playback_app, media_path, decoder_factory, monkeypatch, native, requested, quality, expected,
):
    source = media_path.with_suffix(".flac")
    source.write_bytes(FAKE_TRACK)

    class SegmentReferenceService:
        def __init__(self, _config):
            pass

        def resolve_segment(self, _actor, _playback_ref):
            return {
                "source_path": source, "start_frame": native, "end_frame": native * 3, "sample_rate": native,
                "revision_sha256": "a" * 64, "track_id": 41,
            }

    commands = []

    async def no_encoded_segment(command, *, codecs, quality, encoders=None, decoded_lengths=None):
        commands.append(command)
        return await decoder_factory.start(command)

    monkeypatch.setattr(playback_stream_asgi, "PlaybackReferenceService", SegmentReferenceService)
    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", no_encoded_segment)

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            command = open_command(
                source, playbackRef="opaque-segment", startFrame=0, sampleRate=requested,
                codecs=["mp3", "flac"], quality=quality,
            )
            command.pop("path")
            await socket.send_json(command)
            answer = await socket.receive_json()
            if expected is None:
                # The player refuses metadata at another rate, so it is told which rate to reopen at.
                assert (answer["type"], answer["sampleRate"]) == ("rate-mismatch", native)
                assert commands == []
            else:
                assert (answer["type"], answer["sampleRate"], answer["timelineStartFrame"]) == ("metadata", requested, 0)
                assert (commands[0].start_frame, commands[0].end_frame) == expected

    asyncio.run(scenario())


def test_pcm_socket_rejects_seek_at_cue_segment_end(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    class SegmentReferenceService:
        def __init__(self, _config):
            pass

        def resolve_segment(self, _actor, _playback_ref):
            return {
                "source_path": media_path,
                "start_frame": 44_100,
                "end_frame": 132_300,
                "sample_rate": 44_100,
                "revision_sha256": "a" * 64,
                "track_id": 41,
            }

    monkeypatch.setattr(playback_stream_asgi, "PlaybackReferenceService", SegmentReferenceService)

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            command = open_command(
                media_path,
                playbackRef="opaque-segment",
                startFrame=88_200,
                sampleRate=44_100,
            )
            command.pop("path")
            await socket.send_json(command)
            assert await socket.receive_close() == 4400

        assert decoder_factory.instances == []

    asyncio.run(scenario())


def test_cue_segment_eos_uses_track_relative_authoritative_total(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    class SegmentReferenceService:
        def __init__(self, _config):
            pass

        def resolve_segment(self, _actor, _playback_ref):
            return {
                "source_path": media_path,
                "start_frame": 10,
                "end_frame": 12,
                "sample_rate": 44_100,
                "revision_sha256": "a" * 64,
                "track_id": 41,
            }

    monkeypatch.setattr(playback_stream_asgi, "PlaybackReferenceService", SegmentReferenceService)

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            command = open_command(
                media_path,
                playbackRef="opaque-segment",
                startFrame=1,
                sampleRate=44_100,
            )
            command.pop("path")
            await socket.send_json(command)
            assert (await socket.receive_json())["timelineStartFrame"] == 1

            decoder = decoder_factory.instances[0]
            decoder.total_frames = 1
            chunks = iter((
                PcmChunk(frame_count=1, pcm=bytes([1])),
                PcmChunk(frame_count=0, pcm=b""),
            ))

            async def read_to_segment_end(*, max_frames, delivery_role=None):
                chunk = next(chunks)
                decoder.outstanding_credit_frames -= chunk.frame_count
                return chunk

            decoder.read_credited_frames = read_to_segment_end
            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 1, "frames": 2}
            )
            assert_encoded_message(
                await socket.receive_bytes(),
                generation=1,
                stream_id=1,
                role="current",
                sequence=0,
                byte_count=1,
            )
            assert await socket.receive_json() == {
                "type": "eos",
                "generation": 1,
                "streamId": 1,
                "role": "current",
                "emittedFrames": 1,
                "authoritativeTotalFrames": 2,
            }

    asyncio.run(scenario())


@pytest.mark.parametrize("origin", [None, "http://foreign.test"], ids=["missing", "foreign"])
def test_pcm_socket_rejects_missing_or_foreign_origin_with_4403(playback_app, origin):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm", origin=origin) as socket:
            assert socket.accepted is False
            assert await socket.receive_close() == 4403

    asyncio.run(scenario())


@pytest.mark.parametrize("path_kind", ["missing", "nonexistent", "outside-root"])
def test_pcm_socket_rejects_unauthorized_or_missing_media_with_4404(
    playback_app,
    media_path,
    decoder_factory,
    tmp_path,
    path_kind,
):
    paths = {
        "missing": None,
        "nonexistent": media_path.with_name("does-not-exist.wav"),
        "outside-root": tmp_path / "outside.wav",
    }
    if path_kind == "outside-root":
        paths[path_kind].write_bytes(b"outside")

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            command = open_command(media_path)
            if path_kind == "missing":
                command.pop("path")
            else:
                command["path"] = str(paths[path_kind])
            await socket.send_json(command)
            assert await socket.receive_close() == 4404

    asyncio.run(scenario())
    assert decoder_factory.instances == []


@pytest.mark.parametrize(
    ("changes", "case"),
    [
        ({"generation": 0}, "zero-generation"),
        ({"generation": 2_147_483_648}, "oversized-generation"),
        ({"generation": True}, "boolean-generation"),
        ({"streamId": 0}, "zero-stream"),
        ({"streamId": "1"}, "string-stream"),
        ({"role": "next"}, "unknown-role"),
        ({"startFrame": -1}, "negative-offset"),
        ({"startFrame": 1.5}, "fractional-offset"),
        ({"sampleRate": 7_999}, "low-rate"),
        ({"sampleRate": 192_001}, "high-rate"),
        ({"sampleRate": 48_000.0}, "fractional-type-rate"),
        ({"durationSeconds": -1}, "negative-duration"),
        ({"durationSeconds": math.inf}, "infinite-duration"),
        ({"durationSeconds": 86_401}, "oversized-duration"),
    ],
)
def test_pcm_socket_rejects_malformed_open_control_with_4400(
    playback_app,
    media_path,
    decoder_factory,
    changes,
    case,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(open_command(media_path, **changes))
            assert await socket.receive_close() == 4400, case

    asyncio.run(scenario())
    assert decoder_factory.instances == []


def test_pcm_socket_rejects_oversized_track_path_with_4400_before_starting_decoder(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(
                open_command(
                    media_path,
                    path="x" * (playback_stream_asgi.MAX_TRACK_PATH_CHARACTERS + 1),
                )
            )
            assert await socket.receive_close() == 4400

    asyncio.run(scenario())
    assert decoder_factory.instances == []


@pytest.mark.parametrize(
    "payload",
    [
        b"binary-control-is-invalid",
        "{not-json",
        {"type": "unknown"},
        {"type": "credit", "generation": 99, "streamId": 1, "frames": 1},
        {"type": "credit", "generation": 1, "streamId": 99, "frames": 1},
        {"type": "credit", "generation": 1, "streamId": 1, "frames": -1},
        {"type": "credit", "generation": 1, "streamId": 1, "frames": "1"},
    ],
    ids=[
        "binary",
        "invalid-json",
        "unknown-command",
        "unknown-generation",
        "unknown-stream",
        "negative-credit",
        "string-credit",
    ],
)
def test_pcm_socket_rejects_malformed_or_unknown_control_with_4400(
    playback_app,
    media_path,
    decoder_factory,
    payload,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            if isinstance(payload, bytes):
                await socket.send_bytes(payload)
            elif isinstance(payload, str):
                await socket.send_text(payload)
            else:
                await socket.send_json(payload)
            assert await socket.receive_close() == 4400

    asyncio.run(scenario())


def test_pcm_socket_rejects_oversized_control_message_with_4400(playback_app):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_text('{"type":"unknown","padding":"' + "x" * 16_384 + '"}')
            assert await socket.receive_close() == 4400

    asyncio.run(scenario())


def test_pcm_socket_rejects_credit_beyond_per_message_capacity_with_4408(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            await socket.send_json(
                {
                    "type": "credit",
                    "generation": 1,
                    "streamId": 1,
                    "frames": EncodedStream.max_outstanding_credit + 1,
                }
            )
            assert await socket.receive_close() == 4408

    asyncio.run(scenario())


def test_pcm_socket_reports_the_native_sample_rate_of_a_probed_track(
    playback_app,
    media_path,
    monkeypatch,
):
    monkeypatch.setattr(
        "music_app.routes.playback_stream_asgi.read_native_sample_rate",
        lambda path: 44_100 if path == media_path else 0,
    )
    monkeypatch.setattr(
        "music_app.routes.playback_stream_asgi.read_native_codec",
        lambda path: "pcm_s16le" if path == media_path else "",
    )

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(
                {"type": "probe", "requestId": 7, "path": str(media_path)}
            )
            assert await socket.receive_json() == {
                "type": "probe-result",
                "requestId": 7,
                "sampleRate": 44_100,
                "fallbackSampleRate": 44_100,
                "sizeBytes": media_path.stat().st_size,
                # The client streams the file's own audio only when it decodes this codec.
                "codec": "pcm_s16le",
            }

    asyncio.run(scenario())


@pytest.mark.parametrize("codecs", [[["mp3"]], ["ogg"], "mp3", [{}]])
def test_pcm_socket_rejects_malformed_codec_lists_with_4400(
    playback_app,
    media_path,
    decoder_factory,
    codecs,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(
                {
                    "type": "open",
                    "generation": 1,
                    "streamId": 1,
                    "role": "current",
                    "path": str(media_path),
                    "startFrame": 0,
                    "sampleRate": 48_000,
                    "durationSeconds": 1,
                    "codecs": codecs,
                }
            )
            assert await socket.receive_close() == 4400

    asyncio.run(scenario())


# Owner decision (2026-12-08): every format steps down original → 320k → 192k → 128k MP3.
@pytest.mark.parametrize("quality, accepted", [
    ("original", True), ("320", True), ("192", True), ("128", True),
    ("256", False), ("64", False), (128, False), ("", False),
])
def test_pcm_socket_accepts_only_the_quality_ladder(
    playback_app, media_path, decoder_factory, monkeypatch, quality, accepted,
):
    qualities = []

    async def no_encoded_stream(command, *, codecs, quality, encoders=None, decoded_lengths=None):
        qualities.append(quality)
        return await decoder_factory.start(command)

    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", no_encoded_stream)

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(open_command(media_path, codecs=["mp3", "flac"], quality=quality))
            if accepted:
                assert (await socket.receive_json())["type"] == "metadata"
                assert qualities == [quality]
            else:
                assert await socket.receive_close() == 4400

    asyncio.run(scenario())


def test_pcm_socket_passes_on_every_codec_a_client_may_decode(
    playback_app, media_path, decoder_factory, monkeypatch,
):
    # Owner decisions (2026-12-08, 2026-12-09): a client lists the codecs it decodes; OGG, Opus, AAC,
    # WavPack and TTA travel as their own audio to one that lists them.
    offered = []

    async def no_encoded_stream(command, *, codecs, quality, encoders=None, decoded_lengths=None):
        offered.append(codecs)
        return await decoder_factory.start(command)

    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", no_encoded_stream)

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            codecs = ["mp3", "flac", "opus", "vorbis", "aac", "wavpack", "tta"]
            await socket.send_json(open_command(media_path, codecs=codecs))
            assert (await socket.receive_json())["type"] == "metadata"
            assert offered == [frozenset(codecs)]

    asyncio.run(scenario())


def test_pcm_socket_refuses_a_wrong_rate_without_closing_the_connection(
    playback_app,
    media_path,
    monkeypatch,
):
    async def refuse(_command):
        raise playback_stream_asgi.SampleRateMismatch(96_000)

    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", opening_with(refuse))

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(
                {
                    "type": "open",
                    "generation": 1,
                    "streamId": 1,
                    "role": "continuity",
                    "path": str(media_path),
                    "startFrame": 0,
                    "sampleRate": 44_100,
                    "durationSeconds": 1,
                }
            )
            assert await socket.receive_json() == {
                "type": "rate-mismatch",
                "generation": 1,
                "streamId": 1,
                "sampleRate": 96_000,
                "fallbackSampleRate": 48_000,
            }
            await socket.send_json({"type": "probe", "requestId": 1, "path": ""})
            assert await socket.receive_close() == 4404

    asyncio.run(scenario())


def test_pcm_socket_logs_audio_output_report(playback_app, caplog):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            with caplog.at_level("WARNING", logger="music_app.routes.playback_stream_asgi"):
                await socket.send_json(
                    {
                        "type": "output-report",
                        "sampleRate": 44_100,
                        "baseLatencyMs": 50,
                        "outputLatencyMs": 120,
                        "underruns": 3,
                        "underrunMs": 90,
                        "statsAvailable": True,
                    }
                )
                await socket.send_json({"type": "output-report"})
                assert await socket.receive_close() == 4400

    asyncio.run(scenario())

    assert "underruns=3 underrun_ms=90" in caplog.text


def test_pcm_socket_logs_client_stall_report_without_closing_the_stream(
    playback_app,
    media_path,
    decoder_factory,
    caplog,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            with caplog.at_level("WARNING", logger="music_app.routes.playback_stream_asgi"):
                await socket.send_json(
                    {
                        "type": "stall-report",
                        "generation": 1,
                        "streamId": 1,
                        "durationMs": 3600,
                        "targetBufferFrames": 576_000,
                        "pageVisible": False,
                    }
                )
                await socket.send_json({"type": "credit", "generation": 1, "streamId": 1, "frames": 2})
                assert (await socket.receive_bytes())[:4] == b"AHPC"

    asyncio.run(scenario())

    assert "Playback client stall 3.60s generation=1 stream=1" in caplog.text
    assert "target_buffer_frames=576000 page_visible=False" in caplog.text


def test_pcm_socket_rejects_malformed_client_stall_report_with_4400(playback_app):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(
                {
                    "type": "stall-report",
                    "generation": 1,
                    "streamId": 1,
                    "durationMs": "3600\nforged log line",
                    "targetBufferFrames": 0,
                    "pageVisible": True,
                }
            )
            assert await socket.receive_close() == 4400

    asyncio.run(scenario())


def test_pcm_socket_rejects_zero_credit_with_4400_without_reading_or_finishing(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            decoder = decoder_factory.instances[0]

            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 1, "frames": 0}
            )

            assert await socket.receive_close() == 4400
            assert decoder.read_calls == 0
            assert decoder.finish_calls == 0

    asyncio.run(scenario())


def test_pcm_socket_drains_one_bounded_credit_across_partial_decoder_chunks(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            decoder = decoder_factory.instances[0]
            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 1, "frames": 3}
            )

            for sequence in range(3):
                assert_encoded_message(
                    await socket.receive_bytes(),
                    generation=1,
                    stream_id=1,
                    role="current",
                    sequence=sequence,
                    byte_count=1,
                )
            assert decoder.read_calls == 3
            assert decoder.outstanding_credit_frames == 0
            assert socket.close_code is None

    asyncio.run(scenario())


def test_pcm_socket_processes_replacement_while_partial_credit_drain_is_waiting(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            decoder = decoder_factory.instances[0]
            original_read = decoder.read_credited_frames
            blocked = asyncio.Event()
            release_cancel = asyncio.Event()

            async def read_one_then_wait(
                *, max_frames: int, delivery_role: str | None = None
            ) -> PcmChunk:
                if decoder.read_calls >= 1:
                    await blocked.wait()
                return await original_read(
                    max_frames=max_frames,
                    delivery_role=delivery_role,
                )

            decoder.read_credited_frames = read_one_then_wait

            async def cancel_after_replacement_is_live() -> None:
                decoder.cancel_calls += 1
                await release_cancel.wait()

            decoder.cancel = cancel_after_replacement_is_live
            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 1, "frames": 3}
            )
            assert_encoded_message(
                await socket.receive_bytes(),
                generation=1,
                stream_id=1,
                role="current",
                sequence=0,
                byte_count=1,
            )

            await socket.send_json(
                {
                    "type": "close",
                    "generation": 1,
                    "streamId": 1,
                    "reason": "seek-replaced",
                }
            )
            await socket.send_json(open_command(media_path, streamId=2))

            assert await socket.receive_json() == {
                "type": "metadata",
                "generation": 1,
                "streamId": 2,
                "role": "current",
                "sampleRate": 48_000,
                "channels": 2,
                "provisionalTotalFrames": 2_880_000,
                "requestedStartFrame": 0,
                "timelineStartFrame": 0,
                "codec": "flac",
                "skipFrames": 0,
                "totalFrames": 2_880_000,
                "initialCreditBytes": 0,
            }
            assert decoder.cancel_calls == 1
            release_cancel.set()

    asyncio.run(scenario())


def _hold_opens_of(decoder_factory, monkeypatch, name: str) -> list[asyncio.Event]:
    """Decoder starts for [name] wait until the returned event, created in the test's loop, is set."""
    release: list[asyncio.Event] = []
    start = decoder_factory.start

    async def held_start(command):
        decoder = await start(command)
        if command.path.name == name:
            await release[0].wait()
        return decoder

    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", opening_with(held_start))
    return release


# With the CPU at 100%, a switch right after a song started first closed the next
# track's open, still pending on the server, and its own open waited for that stale one
# (1.8-2.3 s). The control loop no longer awaits an open: a close cancels it.
def test_pcm_socket_answers_a_switch_without_waiting_for_the_open_it_closes(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    stale_path = media_path.with_name("stale.wav")
    stale_path.write_bytes(FAKE_TRACK)
    release = _hold_opens_of(decoder_factory, monkeypatch, stale_path.name)

    async def scenario() -> None:
        release.append(asyncio.Event())
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            await socket.send_json(open_command(stale_path, streamId=2, role="continuity"))
            await socket.send_json(
                {"type": "close", "generation": 1, "streamId": 2, "reason": "replaced"}
            )
            await socket.send_json(open_command(media_path, streamId=3, role="continuity"))
            metadata = await asyncio.wait_for(socket.receive_json(), timeout=5)
            assert (metadata["type"], metadata["streamId"]) == ("metadata", 3)
            # Nothing of the cancelled open follows: the next message answers a later control.
            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 3, "frames": 1}
            )
            assert_encoded_message(
                await asyncio.wait_for(socket.receive_bytes(), timeout=5),
                generation=1, stream_id=3, role="continuity", sequence=0, byte_count=1,
            )
            # The stale decoder, once started, is cancelled and its open sends nothing.
            release[0].set()
            for _ in range(50):
                await asyncio.sleep(0.01)
            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 1, "frames": 1}
            )
            assert_encoded_message(
                await asyncio.wait_for(socket.receive_bytes(), timeout=5),
                generation=1, stream_id=1, role="current", sequence=0, byte_count=1,
            )

    asyncio.run(scenario())
    # Closed before or after its decoder started: a started one is cancelled, never left running.
    stale = [decoder for decoder in decoder_factory.instances if decoder.command.stream_id == 2]
    assert all(decoder.cancel_calls == 1 for decoder in stale)


def test_pcm_socket_bounds_the_opens_it_runs_beside_its_control_loop(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    import threading

    held_path = media_path.with_name("held.wav")
    held_path.write_bytes(FAKE_TRACK)
    release = threading.Event()
    resolve = playback_stream_asgi._resolve_socket_media_path

    def held_resolve(config, raw_path):
        if raw_path.endswith(held_path.name):
            release.wait(10)
        return resolve(config, raw_path)

    monkeypatch.setattr(playback_stream_asgi, "_resolve_socket_media_path", held_resolve)
    limit = playback_stream_asgi.MAX_PENDING_CONTROLS_PER_CONNECTION

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            for stream_id in range(2, 2 + limit):
                await socket.send_json(open_command(held_path, streamId=stream_id, role="continuity"))
                await socket.send_json(
                    {"type": "close", "generation": 1, "streamId": stream_id, "reason": "replaced"}
                )
            await socket.send_json(open_command(held_path, streamId=2 + limit, role="continuity"))
            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 1, "frames": 1}
            )
            async def first_audio() -> bytes:
                # Released, the pending open may answer its metadata before the credited audio.
                while True:
                    message = await socket.receive_message()
                    if message.get("bytes") is not None:
                        return message["bytes"]

            answer = asyncio.ensure_future(first_audio())
            done, _pending = await asyncio.wait({answer}, timeout=0.5)
            assert not done, "past the bound, the credit waits for a pending open to finish"
            release.set()
            assert_encoded_message(
                await asyncio.wait_for(answer, timeout=5),
                generation=1, stream_id=1, role="current", sequence=0, byte_count=1,
            )

    asyncio.run(scenario())


def test_pcm_socket_feeds_the_playing_song_while_another_open_is_pending(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    pending_path = media_path.with_name("pending.wav")
    pending_path.write_bytes(FAKE_TRACK)
    release = _hold_opens_of(decoder_factory, monkeypatch, pending_path.name)

    async def scenario() -> None:
        release.append(asyncio.Event())
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            await socket.send_json(open_command(pending_path, streamId=2, role="continuity"))
            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 1, "frames": 1}
            )
            assert_encoded_message(
                await asyncio.wait_for(socket.receive_bytes(), timeout=5),
                generation=1, stream_id=1, role="current", sequence=0, byte_count=1,
            )
            release[0].set()

    asyncio.run(scenario())


def test_pcm_socket_refreshes_authority_for_a_prepared_track_without_reading_its_rate(
    playback_app,
    media_path,
    monkeypatch,
):
    rate_reads = []
    monkeypatch.setattr(
        playback_stream_asgi,
        "read_native_sample_rate",
        lambda path: rate_reads.append(path) or 44_100,
    )
    refreshes = []
    authorize = playback_stream_asgi._PlaybackPcmConnection._authorize_media_read

    async def counted_authorize(connection):
        refreshes.append(1)
        return await authorize(connection)

    monkeypatch.setattr(
        playback_stream_asgi._PlaybackPcmConnection, "_authorize_media_read", counted_authorize
    )

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(
                {"type": "probe", "requestId": 9, "path": str(media_path), "authorityOnly": True}
            )
            assert await socket.receive_json() == {"type": "probe-result", "requestId": 9}

    asyncio.run(scenario())
    assert refreshes == [1]
    # A press on a decoded track must not wait for an ffmpeg rate read.
    assert rate_reads == []


def test_pcm_socket_refresh_only_probe_still_refuses_media_outside_the_library(
    playback_app,
    tmp_path,
):
    outside = tmp_path / "outside.wav"
    outside.write_bytes(FAKE_TRACK)

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(
                {"type": "probe", "requestId": 9, "path": str(outside), "authorityOnly": True}
            )
            assert await socket.receive_close() == 4404

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "second_open",
    [
        {"streamId": 2, "role": "current"},
        {"streamId": 1, "role": "continuity"},
    ],
    ids=["occupied-role", "conflicting-stream-role"],
)
def test_pcm_socket_rejects_role_or_stream_identity_conflict_with_4409(
    playback_app,
    media_path,
    decoder_factory,
    second_open,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path)
            await socket.send_json(open_command(media_path, **second_open))
            assert await socket.receive_close() == 4409

    asyncio.run(scenario())


def test_pcm_registry_rejects_seventh_connection_with_4429(playback_app):
    async def scenario() -> None:
        async with AsyncExitStack() as stack:
            accepted = [
                await stack.enter_async_context(websocket_session(playback_app, "/playback/pcm"))
                for _ in range(6)
            ]
            assert all(socket.accepted for socket in accepted)
            seventh = await stack.enter_async_context(
                websocket_session(playback_app, "/playback/pcm")
            )
            assert seventh.accepted is False
            assert await seventh.receive_close() == 4429

    asyncio.run(scenario())


def test_pcm_registry_rejects_ninth_global_decoder_with_4429(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with AsyncExitStack() as stack:
            sockets = [
                await stack.enter_async_context(websocket_session(playback_app, "/playback/pcm"))
                for _ in range(5)
            ]
            stream_id = 1
            for socket in sockets[:4]:
                await open_stream(socket, media_path, streamId=stream_id, role="current")
                stream_id += 1
                await open_stream(socket, media_path, streamId=stream_id, role="continuity")
                stream_id += 1
            await sockets[4].send_json(open_command(media_path, streamId=stream_id))
            assert await sockets[4].receive_close() == 4429

    asyncio.run(scenario())
    assert len(decoder_factory.instances) == 8


def test_pcm_socket_promotes_stable_continuity_decoder_and_acknowledges_before_reuse(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path, generation=7, streamId=41, role="current")
            await open_stream(socket, media_path, generation=7, streamId=42, role="continuity")
            continuity_decoder = decoder_factory.instances[1]

            await socket.send_json(
                {
                    "type": "promote",
                    "generation": 7,
                    "streamId": 42,
                    "fromRole": "continuity",
                    "toRole": "current",
                }
            )
            assert await socket.receive_json() == {
                "type": "promoted",
                "generation": 7,
                "streamId": 42,
                "role": "current",
            }
            assert decoder_factory.instances[1] is continuity_decoder
            assert decoder_factory.instances[0].cancel_calls == 1

            await socket.send_json(
                {"type": "credit", "generation": 7, "streamId": 42, "frames": 1}
            )
            assert_encoded_message(
                await socket.receive_bytes(),
                generation=7,
                stream_id=42,
                role="current",
                sequence=0,
                byte_count=1,
            )
            assert continuity_decoder.delivery_roles == ["current"]

            metadata = await open_stream(
                socket,
                media_path,
                generation=7,
                streamId=43,
                role="continuity",
            )
            assert metadata["streamId"] == 43
            assert len(decoder_factory.instances) == 3

    asyncio.run(scenario())


def test_pcm_promotion_ack_does_not_wait_for_outgoing_credit_task_cleanup(playback_app):
    class DecoderDouble:
        def __init__(self) -> None:
            self.cancel_calls = 0

        async def cancel(self) -> None:
            self.cancel_calls += 1

    class RecordingWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.app = playback_app
            self.events: list[dict[str, object]] = []

        async def send_json(self, event: dict[str, object]) -> None:
            self.events.append(event)

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        websocket = RecordingWebSocketDouble()
        connection = await registry.acquire_connection(websocket)
        assert connection is not None
        outgoing_decoder = DecoderDouble()
        incoming_decoder = DecoderDouble()
        current = playback_stream_asgi._PlaybackStream(
            decoder=outgoing_decoder,
            generation=7,
            stream_id=41,
            role="current",
        )
        continuity = playback_stream_asgi._PlaybackStream(
            decoder=incoming_decoder,
            generation=7,
            stream_id=42,
            role="continuity",
        )
        cancellation_started = asyncio.Event()
        allow_cancellation_cleanup = asyncio.Event()

        async def blocked_outgoing_credit() -> None:
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancellation_started.set()
                await allow_cancellation_cleanup.wait()
                raise

        current.credit_task = asyncio.create_task(blocked_outgoing_credit())
        await asyncio.sleep(0)
        connection._streams_by_id = {41: current, 42: continuity}
        connection._streams_by_role = {
            "current": current,
            "continuity": continuity,
        }

        promotion = asyncio.create_task(
            connection._promote(
                {
                    "type": "promote",
                    "generation": 7,
                    "streamId": 42,
                    "fromRole": "continuity",
                    "toRole": "current",
                }
            )
        )
        await cancellation_started.wait()
        for _ in range(10):
            await asyncio.sleep(0)
        promotion_returned_before_cleanup = promotion.done()
        events_before_cleanup = list(websocket.events)

        allow_cancellation_cleanup.set()
        assert await promotion is True
        await connection.cleanup()

        assert promotion_returned_before_cleanup is True
        assert events_before_cleanup == [
            {
                "type": "promoted",
                "generation": 7,
                "streamId": 42,
                "role": "current",
            }
        ]
        assert outgoing_decoder.cancel_calls == 1
        assert incoming_decoder.cancel_calls == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("frame_count", [1, 0], ids=["pcm", "eos"])
def test_pcm_promotion_drops_outgoing_read_that_completes_after_retirement(
    playback_app,
    frame_count,
):
    class GatedSendLock:
        def __init__(self) -> None:
            self._lock = asyncio.Lock()
            self.blocked_task: asyncio.Task[None] | None = None
            self.blocked = asyncio.Event()
            self.allow = asyncio.Event()

        async def __aenter__(self) -> None:
            if asyncio.current_task() is self.blocked_task:
                self.blocked.set()
                try:
                    await self.allow.wait()
                except asyncio.CancelledError:
                    await self.allow.wait()
            await self._lock.acquire()

        async def __aexit__(self, *_args) -> None:
            self._lock.release()

    class DecoderDouble:
        def __init__(self) -> None:
            self.outstanding_credit_frames = 1
            self.emitted_frames = 0
            self.cancel_calls = 0
            self.metadata = PcmStreamMetadata(
                generation=7,
                stream_id=41,
                role="current",
                sample_rate=48_000,
                channels=2,
                provisional_total_frames=1,
                requested_start_frame=0,
                timeline_start_frame=0,
            )

        async def cancel(self) -> None:
            self.cancel_calls += 1

    class RecordingWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.app = playback_app
            self.events: list[dict[str, object] | bytes] = []

        async def send_json(self, event: dict[str, object]) -> None:
            self.events.append(event)

        async def send_bytes(self, payload: bytes) -> None:
            self.events.append(payload)

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        websocket = RecordingWebSocketDouble()
        connection = await registry.acquire_connection(websocket)
        assert connection is not None
        assert await registry.acquire_decoder() is True
        assert await registry.acquire_decoder() is True
        outgoing_decoder = DecoderDouble()
        incoming_decoder = DecoderDouble()
        current = playback_stream_asgi._PlaybackStream(
            decoder=outgoing_decoder,
            generation=7,
            stream_id=41,
            role="current",
        )
        continuity = playback_stream_asgi._PlaybackStream(
            decoder=incoming_decoder,
            generation=7,
            stream_id=42,
            role="continuity",
        )
        async def complete_read_before_retirement(
            *, max_frames: int, delivery_role: str | None = None
        ) -> PcmChunk:
            del max_frames, delivery_role
            outgoing_decoder.outstanding_credit_frames = 0
            outgoing_decoder.emitted_frames = frame_count
            return PcmChunk(
                frame_count=frame_count,
                pcm=struct.pack("<ff", 0.25, -0.25) * frame_count,
            )

        async def finish() -> PcmStreamMetadata:
            return replace(
                outgoing_decoder.metadata,
                authoritative_total_frames=outgoing_decoder.emitted_frames,
            )

        outgoing_decoder.read_credited_frames = complete_read_before_retirement
        outgoing_decoder.finish = finish
        connection._streams_by_id = {41: current, 42: continuity}
        connection._streams_by_role = {
            "current": current,
            "continuity": continuity,
        }
        send_lock = GatedSendLock()
        connection._send_lock = send_lock
        current.credit_task = asyncio.create_task(connection._drain_stream_credit(current))
        send_lock.blocked_task = current.credit_task
        await send_lock.blocked.wait()

        assert await connection._promote(
            {
                "type": "promote",
                "generation": 7,
                "streamId": 42,
                "fromRole": "continuity",
                "toRole": "current",
            }
        ) is True
        send_lock.allow.set()
        await current.credit_task
        await connection.cleanup()

        assert websocket.events == [
            {
                "type": "promoted",
                "generation": 7,
                "streamId": 42,
                "role": "current",
            }
        ]

    asyncio.run(scenario())


def test_pcm_socket_keeps_one_connection_and_stable_ids_across_three_tracks(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path, generation=7, streamId=41, role="current")
            await open_stream(socket, media_path, generation=7, streamId=42, role="continuity")

            for promoted_id, replacement_id in ((42, 43), (43, 44)):
                await socket.send_json(
                    {
                        "type": "promote",
                        "generation": 7,
                        "streamId": promoted_id,
                        "fromRole": "continuity",
                        "toRole": "current",
                    }
                )
                assert await socket.receive_json() == {
                    "type": "promoted",
                    "generation": 7,
                    "streamId": promoted_id,
                    "role": "current",
                }
                metadata = await open_stream(
                    socket,
                    media_path,
                    generation=7,
                    streamId=replacement_id,
                    role="continuity",
                )
                assert metadata["streamId"] == replacement_id
                assert socket.close_code is None

            assert [decoder.command.stream_id for decoder in decoder_factory.instances] == [
                41,
                42,
                43,
                44,
            ]
            assert decoder_factory.instances[0].cancel_calls == 1
            assert decoder_factory.instances[1].cancel_calls == 1

    asyncio.run(scenario())


def test_pcm_socket_ignores_late_credit_after_current_eos_before_promoting_continuity(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(
                socket,
                media_path,
                generation=7,
                streamId=41,
                role="current",
            )
            await open_stream(
                socket,
                media_path,
                generation=7,
                streamId=42,
                role="continuity",
            )
            current_decoder = decoder_factory.instances[0]
            current_decoder.total_frames = 1
            current_chunks = iter(
                [
                    PcmChunk(frame_count=1, pcm=bytes([41])),
                    PcmChunk(frame_count=0, pcm=b""),
                ]
            )

            async def read_finite_current(
                *, max_frames: int, delivery_role: str | None = None
            ) -> PcmChunk:
                assert delivery_role == "current"
                current_decoder.read_calls += 1
                chunk = next(current_chunks)
                assert chunk.frame_count <= max_frames
                current_decoder.outstanding_credit_frames -= chunk.frame_count
                return chunk

            current_decoder.read_credited_frames = read_finite_current

            await socket.send_json(
                {"type": "credit", "generation": 7, "streamId": 41, "frames": 1}
            )
            assert_encoded_message(
                await socket.receive_bytes(),
                generation=7,
                stream_id=41,
                role="current",
                sequence=0,
                byte_count=1,
            )
            await socket.send_json(
                {"type": "credit", "generation": 7, "streamId": 41, "frames": 1}
            )
            assert await socket.receive_json() == {
                "type": "eos",
                "generation": 7,
                "streamId": 41,
                "role": "current",
                "emittedFrames": 1,
                "authoritativeTotalFrames": 1,
            }

            await socket.send_json(
                {"type": "credit", "generation": 7, "streamId": 41, "frames": 128}
            )
            await socket.send_json(
                {
                    "type": "promote",
                    "generation": 7,
                    "streamId": 42,
                    "fromRole": "continuity",
                    "toRole": "current",
                }
            )

            assert await socket.receive_json() == {
                "type": "promoted",
                "generation": 7,
                "streamId": 42,
                "role": "current",
            }
            assert socket.close_code is None

    asyncio.run(scenario())


def test_pcm_socket_promotes_an_exact_completed_continuity_head_for_whole_track_repeat(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(
                socket, media_path, generation=7, streamId=41, role="current"
            )
            await open_stream(
                socket, media_path, generation=7, streamId=42, role="continuity"
            )
            continuity_decoder = decoder_factory.instances[1]
            continuity_chunks = iter(
                [
                    PcmChunk(frame_count=1, pcm=bytes([42])),
                    PcmChunk(frame_count=0, pcm=b""),
                ]
            )

            async def read_finite_continuity(
                *, max_frames: int, delivery_role: str | None = None
            ) -> PcmChunk:
                assert delivery_role == "continuity"
                continuity_decoder.read_calls += 1
                chunk = next(continuity_chunks)
                assert chunk.frame_count <= max_frames
                continuity_decoder.outstanding_credit_frames -= chunk.frame_count
                return chunk

            continuity_decoder.read_credited_frames = read_finite_continuity
            await socket.send_json(
                {"type": "credit", "generation": 7, "streamId": 42, "frames": 1}
            )
            assert_encoded_message(
                await socket.receive_bytes(),
                generation=7,
                stream_id=42,
                role="continuity",
                sequence=0,
                byte_count=1,
            )
            await socket.send_json(
                {"type": "credit", "generation": 7, "streamId": 42, "frames": 1}
            )
            assert (await socket.receive_json())["type"] == "eos"

            await socket.send_json(
                {
                    "type": "promote",
                    "generation": 7,
                    "streamId": 42,
                    "fromRole": "continuity",
                    "toRole": "current",
                }
            )
            assert await socket.receive_json() == {
                "type": "promoted",
                "generation": 7,
                "streamId": 42,
                "role": "current",
            }
            replacement = await open_stream(
                socket,
                media_path,
                generation=7,
                streamId=43,
                role="continuity",
            )
            assert replacement["streamId"] == 43
            assert socket.close_code is None

    asyncio.run(scenario())


def test_pcm_socket_accepts_exact_late_close_after_continuity_eos_and_opens_new_generation(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(
                socket,
                media_path,
                generation=1,
                streamId=2,
                role="current",
            )
            await open_stream(
                socket,
                media_path,
                generation=1,
                streamId=3,
                role="continuity",
            )
            continuity_decoder = decoder_factory.instances[1]
            continuity_decoder.total_frames = 0

            async def read_continuity_eos(
                *, max_frames: int, delivery_role: str | None = None
            ) -> PcmChunk:
                assert delivery_role == "continuity"
                continuity_decoder.read_calls += 1
                assert max_frames == 1
                return PcmChunk(frame_count=0, pcm=b"")

            continuity_decoder.read_credited_frames = read_continuity_eos

            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 3, "frames": 1}
            )
            assert await socket.receive_json() == {
                "type": "eos",
                "generation": 1,
                "streamId": 3,
                "role": "continuity",
                "emittedFrames": 0,
                "authoritativeTotalFrames": 0,
            }

            await socket.send_json(
                {
                    "type": "close",
                    "generation": 1,
                    "streamId": 2,
                    "reason": "replacement",
                }
            )
            await socket.send_json(
                {
                    "type": "close",
                    "generation": 1,
                    "streamId": 3,
                    "reason": "replacement",
                }
            )

            metadata = await open_stream(
                socket,
                media_path,
                generation=2,
                streamId=4,
                role="current",
            )
            assert metadata["generation"] == 2
            assert metadata["streamId"] == 4
            assert socket.close_code is None

            await socket.send_json(
                {"type": "credit", "generation": 2, "streamId": 4, "frames": 1}
            )
            assert_encoded_message(
                await socket.receive_bytes(),
                generation=2,
                stream_id=4,
                role="current",
                sequence=0,
                byte_count=1,
            )

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("generation", "stream_id"),
    [(2, 3), (1, 99)],
    ids=["mismatched-generation", "unknown-stream"],
)
def test_pcm_socket_rejects_nonmatching_close_after_continuity_eos_with_4400(
    playback_app,
    media_path,
    decoder_factory,
    generation,
    stream_id,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(
                socket,
                media_path,
                generation=1,
                streamId=3,
                role="continuity",
            )
            continuity_decoder = decoder_factory.instances[0]
            continuity_decoder.total_frames = 0

            async def read_continuity_eos(
                *, max_frames: int, delivery_role: str | None = None
            ) -> PcmChunk:
                assert delivery_role == "continuity"
                assert max_frames == 1
                return PcmChunk(frame_count=0, pcm=b"")

            continuity_decoder.read_credited_frames = read_continuity_eos
            await socket.send_json(
                {"type": "credit", "generation": 1, "streamId": 3, "frames": 1}
            )
            assert (await socket.receive_json())["type"] == "eos"

            await socket.send_json(
                {
                    "type": "close",
                    "generation": generation,
                    "streamId": stream_id,
                    "reason": "replacement",
                }
            )
            assert await socket.receive_close() == 4400

    asyncio.run(scenario())


def test_opening_new_generation_replaces_both_old_roles_without_closing_socket(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path, generation=7, streamId=41, role="current")
            await open_stream(
                socket,
                media_path,
                generation=7,
                streamId=42,
                role="continuity",
            )
            old_current, old_continuity = decoder_factory.instances

            metadata = await open_stream(
                socket,
                media_path,
                generation=8,
                streamId=43,
                role="current",
            )

            assert metadata["generation"] == 8
            assert metadata["streamId"] == 43
            assert old_current.cancel_calls == 1
            assert old_continuity.cancel_calls == 1
            assert len(decoder_factory.instances) == 3
            assert decoder_factory.instances[2].cancel_calls == 0
            assert playback_app.state.playback_pcm_registry.active_decoder_count == 1
            assert socket.close_code is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("filename", "error_code"),
    [
        ("decoder-failed.wav", "decoder_failed"),
        ("decoder-truncated-diagnostic.wav", "decoder_failed"),
    ],
)
def test_decoder_failure_is_stream_scoped_and_socket_accepts_new_generation(
    playback_app,
    media_path,
    decoder_factory,
    filename,
    error_code,
):
    failing_path = media_path.with_name(filename)
    failing_path.write_bytes(b"failure-fixture")

    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, failing_path, generation=7, streamId=41)
            await socket.send_json(
                {"type": "credit", "generation": 7, "streamId": 41, "frames": 1}
            )
            error = await socket.receive_json()
            assert error["type"] == "error"
            assert error["generation"] == 7
            assert error["streamId"] == 41
            assert error["role"] == "current"
            assert error["code"] == error_code
            assert error["recoverable"] is False
            assert socket.close_code is None

            metadata = await open_stream(socket, media_path, generation=8, streamId=42)
            assert metadata["generation"] == 8
            assert metadata["streamId"] == 42

    asyncio.run(scenario())


def test_pcm_socket_serializes_current_and_continuity_websocket_sends():
    class ReadBarrier:
        def __init__(self) -> None:
            self.arrival_count = 0
            self.ready = asyncio.Event()

        async def arrive(self) -> None:
            self.arrival_count += 1
            if self.arrival_count == 2:
                self.ready.set()
            await self.ready.wait()

    class CreditedDecoderDouble:
        def __init__(self, read_barrier: ReadBarrier, stream_id: int) -> None:
            self.read_barrier = read_barrier
            self.stream_id = stream_id
            self.outstanding_credit_frames = 1
            self.emitted_frames = 0
            self.cancel_calls = 0

        async def read_credited_frames(
            self,
            *,
            max_frames: int,
            delivery_role: str | None = None,
        ) -> PcmChunk:
            assert max_frames == 1
            assert delivery_role in {"current", "continuity"}
            await self.read_barrier.arrive()
            self.outstanding_credit_frames = 0
            self.emitted_frames = 1
            return PcmChunk(frame_count=1, pcm=bytes([self.stream_id]))

        async def cancel(self) -> None:
            self.cancel_calls += 1

    class ConcurrentSendRejectingWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.send_in_progress = False
            self.overlapping_send_count = 0
            self.pcm_payloads: list[bytes] = []
            self.json_events: list[dict[str, object]] = []

        async def _send(self, collection: list, payload) -> None:
            if self.send_in_progress:
                self.overlapping_send_count += 1
                raise AssertionError("overlapping WebSocket sends")
            self.send_in_progress = True
            try:
                await asyncio.sleep(0)
                collection.append(payload)
            finally:
                self.send_in_progress = False

        async def send_bytes(self, payload: bytes) -> None:
            await self._send(self.pcm_payloads, payload)

        async def send_json(self, event: dict[str, object]) -> None:
            await self._send(self.json_events, event)

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        websocket = ConcurrentSendRejectingWebSocketDouble()
        connection = await registry.acquire_connection(websocket)
        assert connection is not None
        read_barrier = ReadBarrier()
        current = playback_stream_asgi._PlaybackStream(
            decoder=CreditedDecoderDouble(read_barrier, 1),
            generation=1,
            stream_id=1,
            role="current",
        )
        continuity = playback_stream_asgi._PlaybackStream(
            decoder=CreditedDecoderDouble(read_barrier, 2),
            generation=1,
            stream_id=2,
            role="continuity",
        )
        connection._streams_by_id = {1: current, 2: continuity}
        connection._streams_by_role = {
            "current": current,
            "continuity": continuity,
        }

        try:
            drain_results = await asyncio.gather(
                connection._drain_stream_credit(current),
                connection._drain_stream_credit(continuity),
                return_exceptions=True,
            )

            assert drain_results == [None, None]
            assert websocket.overlapping_send_count == 0
            assert len(websocket.pcm_payloads) == 2
            payloads_by_stream = {
                struct.unpack(">BBHIIII", payload[4:24])[4]: payload
                for payload in websocket.pcm_payloads
            }
            assert_encoded_message(
                payloads_by_stream[1],
                generation=1,
                stream_id=1,
                role="current",
                sequence=0,
                byte_count=1,
            )
            assert_encoded_message(
                payloads_by_stream[2],
                generation=1,
                stream_id=2,
                role="continuity",
                sequence=0,
                byte_count=1,
            )
            assert [
                event for event in websocket.json_events if event.get("type") == "error"
            ] == []
            assert connection._closed is False
            assert connection._streams_by_id == {1: current, 2: continuity}
            assert connection._streams_by_role == {
                "current": current,
                "continuity": continuity,
            }
        finally:
            await connection.cleanup()

    asyncio.run(scenario())


def test_pcm_credit_drain_yields_without_timer_delay_amplification(monkeypatch):
    class ImmediatelyBufferedDecoderDouble:
        def __init__(self, frame_count: int) -> None:
            self.outstanding_credit_frames = frame_count

        async def read_credited_frames(
            self,
            *,
            max_frames: int,
            delivery_role: str | None = None,
        ) -> PcmChunk:
            assert max_frames == self.outstanding_credit_frames
            assert delivery_role == "current"
            self.outstanding_credit_frames -= 1
            return PcmChunk(frame_count=1, pcm=struct.pack("<ff", 0.25, -0.25))

    class ImmediatelyWritableWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.send_count = 0

        async def send_bytes(self, _payload: bytes) -> None:
            self.send_count += 1

    async def scenario() -> None:
        original_sleep = asyncio.sleep
        cooperative_pauses: list[float] = []

        async def recording_sleep(delay: float) -> None:
            cooperative_pauses.append(delay)
            await original_sleep(0)

        monkeypatch.setattr(playback_stream_asgi.asyncio, "sleep", recording_sleep)
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        websocket = ImmediatelyWritableWebSocketDouble()
        connection = playback_stream_asgi._PlaybackPcmConnection(registry, websocket)
        decoder = ImmediatelyBufferedDecoderDouble(frame_count=64)
        stream = playback_stream_asgi._PlaybackStream(
            decoder=decoder,
            generation=1,
            stream_id=1,
            role="current",
        )
        connection._streams_by_id = {1: stream}
        connection._streams_by_role = {"current": stream}
        observed_send_counts: list[int] = []

        async def unrelated_app_work() -> None:
            await original_sleep(0)
            observed_send_counts.append(websocket.send_count)

        await asyncio.gather(
            connection._drain_stream_credit(stream),
            unrelated_app_work(),
        )

        assert observed_send_counts
        assert observed_send_counts[0] < 64
        assert websocket.send_count == 64
        assert len(cooperative_pauses) == 64
        assert cooperative_pauses == [0] * 64

    asyncio.run(scenario())


def test_disconnect_cancels_each_exact_decoder_once_and_releases_registry_counts(
    playback_app,
    media_path,
    decoder_factory,
):
    async def scenario() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await open_stream(socket, media_path, streamId=1, role="current")
            await open_stream(socket, media_path, streamId=2, role="continuity")
            assert playback_app.state.playback_pcm_registry.active_decoder_count == 2

        assert [decoder.cancel_calls for decoder in decoder_factory.instances] == [1, 1]
        assert playback_app.state.playback_pcm_registry.active_connection_count == 0
        assert playback_app.state.playback_pcm_registry.active_decoder_count == 0

    asyncio.run(scenario())


def test_disconnect_while_decoder_open_is_pending_does_not_raise_on_metadata_send(
    playback_app,
    media_path,
    monkeypatch,
):
    class DisconnectingDuringOpenWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.app = playback_app
            self.client_closed = False
            self.receive_calls = 0
            configure_authenticated_request_double(self)

        async def accept(self) -> None:
            pass

        async def receive(self) -> dict[str, object]:
            self.receive_calls += 1
            if self.receive_calls == 1:
                return {
                    "type": "websocket.receive",
                    "text": json.dumps(open_command(media_path)),
                }
            # The open runs beside the control loop: the client leaves once it is under way.
            await self.open_under_way.wait()
            return {"type": "websocket.disconnect", "code": 1000}

        async def send_json(self, _event: dict[str, object]) -> None:
            if self.client_closed:
                raise RuntimeError('Cannot call "send" once a close message has been sent.')

    async def scenario() -> None:
        start_entered = asyncio.Event()
        allow_start = asyncio.Event()
        decoders: list[DecoderDouble] = []

        async def blocked_start(command) -> DecoderDouble:
            decoder = DecoderDouble(command)
            decoders.append(decoder)
            start_entered.set()
            await allow_start.wait()
            return decoder

        monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", opening_with(blocked_start))
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        websocket = DisconnectingDuringOpenWebSocketDouble()
        websocket.open_under_way = start_entered
        connection = await registry.acquire_connection(websocket)
        assert connection is not None

        run_task = asyncio.create_task(connection.run())
        await asyncio.wait_for(start_entered.wait(), timeout=1)
        websocket.client_closed = True
        allow_start.set()

        await run_task

        assert len(decoders) == 1
        assert decoders[0].cancel_calls == 1
        assert registry.active_connection_count == 0
        assert registry.active_decoder_count == 0

    asyncio.run(scenario())


def test_unrelated_metadata_send_runtime_error_still_propagates(
    playback_app,
    media_path,
    decoder_factory,
):
    class FailingMetadataWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.app = playback_app
            configure_authenticated_request_double(self)

        async def accept(self) -> None:
            pass

        async def receive(self) -> dict[str, object]:
            return {
                "type": "websocket.receive",
                "text": json.dumps(open_command(media_path)),
            }

        async def send_json(self, _event: dict[str, object]) -> None:
            raise RuntimeError("metadata send failed")

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        websocket = FailingMetadataWebSocketDouble()
        connection = await registry.acquire_connection(websocket)
        assert connection is not None

        with pytest.raises(RuntimeError, match="metadata send failed"):
            await connection.run()

        assert len(decoder_factory.instances) == 1
        assert decoder_factory.instances[0].cancel_calls == 1
        assert registry.active_connection_count == 0
        assert registry.active_decoder_count == 0

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("disconnect_send", "expected_cancel_calls", "expected_finish_calls"),
    [
        ("pcm", 1, 0),
        ("eos", 0, 1),
    ],
    ids=["pcm-bytes", "clean-eos-json"],
)
def test_disconnect_during_stream_send_does_not_emit_decoder_error_and_releases_resources(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
    disconnect_send,
    expected_cancel_calls,
    expected_finish_calls,
):
    class DisconnectingPcmWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.app = playback_app
            self.controls = [
                open_command(media_path),
                {"type": "credit", "generation": 1, "streamId": 1, "frames": 1},
            ]
            self.decoder_error_send_calls = 0
            self.metadata_sent = asyncio.Event()
            configure_authenticated_request_double(self)

        async def accept(self) -> None:
            pass

        async def receive(self) -> dict[str, object]:
            if len(self.controls) == 1:
                # Clients credit a stream once its metadata arrived; the open runs beside the loop.
                await self.metadata_sent.wait()
            return {
                "type": "websocket.receive",
                "text": json.dumps(self.controls.pop(0)),
            }

        async def send_json(self, event: dict[str, object]) -> None:
            if event.get("type") == "metadata":
                self.metadata_sent.set()
            if event.get("type") == "error":
                self.decoder_error_send_calls += 1
                raise RuntimeError("Cannot call send once a close message has been sent")
            if disconnect_send == "eos" and event.get("type") == "eos":
                raise playback_stream_asgi.WebSocketDisconnect(code=1006)

        async def send_bytes(self, _payload: bytes) -> None:
            if disconnect_send == "pcm":
                raise playback_stream_asgi.WebSocketDisconnect(code=1006)

    original_start = decoder_factory.start

    async def start_decoder(command):
        decoder = await original_start(command)
        if disconnect_send == "eos":
            async def read_clean_eos(
                *, max_frames: int, delivery_role: str | None = None
            ) -> PcmChunk:
                assert delivery_role == command.role
                decoder.read_calls += 1
                decoder.outstanding_credit_frames = 0
                decoder.total_frames = 0
                return PcmChunk(frame_count=0, pcm=b"")

            decoder.read_credited_frames = read_clean_eos
        return decoder

    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", opening_with(start_decoder))

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        websocket = DisconnectingPcmWebSocketDouble()
        connection = await registry.acquire_connection(websocket)
        assert connection is not None

        await connection.run()

        assert websocket.decoder_error_send_calls == 0
        assert len(decoder_factory.instances) == 1
        assert decoder_factory.instances[0].cancel_calls == expected_cancel_calls
        assert decoder_factory.instances[0].finish_calls == expected_finish_calls
        assert registry.active_connection_count == 0
        assert registry.active_decoder_count == 0

    asyncio.run(scenario())


def test_lifespan_shutdown_closes_live_socket_with_1001_and_leaves_zero_decoders(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    from tests.py.runtime_testing import stub_migrated_empty_library, stub_targeted_reconciliation_repository

    stub_targeted_reconciliation_repository(monkeypatch)
    stub_migrated_empty_library(monkeypatch)

    async def scenario() -> None:
        manager = websocket_session(playback_app, "/playback/pcm")
        socket = await manager.__aenter__()
        try:
            async with playback_app.router.lifespan_context(playback_app):
                await open_stream(socket, media_path)
                assert playback_app.state.playback_pcm_registry.active_decoder_count == 1

            assert await socket.receive_close() == 1001
            assert decoder_factory.instances[0].cancel_calls == 1
            assert playback_app.state.playback_pcm_registry.active_connection_count == 0
            assert playback_app.state.playback_pcm_registry.active_decoder_count == 0
            # The app's database for MP3 maps goes with it: a later app in this process (another test's)
            # never reads or writes maps through it (it once made the seek-table contracts connect).
            assert mp3_stream_map._store is None
        finally:
            await manager.__aexit__(None, None, None)

    from music_app.services import mp3_stream_map

    asyncio.run(scenario())


def test_decoder_start_that_finishes_after_shutdown_is_cancelled_without_registration(
    playback_app,
    media_path,
    monkeypatch,
):
    class ObservedRegistry(playback_stream_asgi.PlaybackPcmRegistry):
        def __init__(self) -> None:
            super().__init__()
            self.shutdown_started = asyncio.Event()
            self.shutdown_finished = asyncio.Event()

        async def shutdown(self) -> None:
            self.shutdown_started.set()
            try:
                await super().shutdown()
            finally:
                self.shutdown_finished.set()

    class RecordingWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.app = playback_app
            self.events: list[dict[str, object]] = []
            configure_authenticated_request_double(self)

        async def send_json(self, event: dict[str, object]) -> None:
            self.events.append(event)

        async def close(self, *, code: int) -> None:
            assert code == 1001

    async def scenario() -> None:
        start_entered = asyncio.Event()
        allow_start = asyncio.Event()
        decoders: list[DecoderDouble] = []

        async def blocked_start(command) -> DecoderDouble:
            decoder = DecoderDouble(command)
            decoders.append(decoder)
            start_entered.set()
            await allow_start.wait()
            return decoder

        monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", opening_with(blocked_start))
        registry = ObservedRegistry()
        websocket = RecordingWebSocketDouble()
        connection = await registry.acquire_connection(websocket)
        assert connection is not None

        open_task = connection._start_open(open_command(media_path))
        await start_entered.wait()
        shutdown_task = asyncio.create_task(registry.shutdown())
        await registry.shutdown_started.wait()
        shutdown_returned_while_start_was_blocked = registry.shutdown_finished.is_set()

        allow_start.set()
        await asyncio.gather(open_task, shutdown_task)

        assert shutdown_returned_while_start_was_blocked is False
        assert websocket.events == []
        assert len(decoders) == 1
        assert decoders[0].cancel_calls == 1
        assert connection._streams_by_id == {}
        assert connection._streams_by_role == {}
        assert registry.active_decoder_count == 0
        assert registry.active_connection_count == 0

    asyncio.run(scenario())


def test_connection_accept_failure_releases_admitted_registry_slot():
    class AcceptFailureWebSocketDouble:
        query_params: dict[str, str] = {}
        async def accept(self) -> None:
            raise RuntimeError("accept failed")

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        connection = await registry.acquire_connection(AcceptFailureWebSocketDouble())
        assert connection is not None

        with pytest.raises(RuntimeError, match="accept failed"):
            await connection.run()

        assert registry.active_connection_count == 0

    asyncio.run(scenario())


def test_registry_shutdown_waits_for_racing_reject_cleanup_when_close_raises():
    class ObservedRegistry(playback_stream_asgi.PlaybackPcmRegistry):
        def __init__(self) -> None:
            super().__init__()
            self.shutdown_started = asyncio.Event()
            self.shutdown_finished = asyncio.Event()

        async def shutdown(self) -> None:
            self.shutdown_started.set()
            try:
                await super().shutdown()
            finally:
                self.shutdown_finished.set()

    class BlockingRejectWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.close_entered = asyncio.Event()
            self.allow_close = asyncio.Event()

        async def accept(self) -> None:
            pass

        async def receive(self) -> dict[str, object]:
            return {"type": "unexpected-message"}

        async def close(self, *, code: int) -> None:
            assert code == playback_stream_asgi.CLOSE_INVALID_CONTROL
            self.close_entered.set()
            await self.allow_close.wait()
            raise RuntimeError("reject close failed")

    async def scenario() -> None:
        registry = ObservedRegistry()
        websocket = BlockingRejectWebSocketDouble()
        connection = await registry.acquire_connection(websocket)
        assert connection is not None
        connection_shutdown_entered = asyncio.Event()
        connection_shutdown_returned = asyncio.Event()
        original_connection_shutdown = connection.shutdown

        async def observed_connection_shutdown() -> None:
            connection_shutdown_entered.set()
            try:
                await original_connection_shutdown()
            finally:
                connection_shutdown_returned.set()

        connection.shutdown = observed_connection_shutdown

        run_task = asyncio.create_task(connection.run())
        await websocket.close_entered.wait()
        shutdown_task = asyncio.create_task(registry.shutdown())
        await connection_shutdown_entered.wait()
        connection_shutdown_returned_while_close_was_blocked = (
            connection_shutdown_returned.is_set()
        )

        websocket.allow_close.set()
        results = await asyncio.gather(run_task, shutdown_task, return_exceptions=True)

        assert connection_shutdown_returned_while_close_was_blocked is False
        assert isinstance(results[0], RuntimeError)
        assert registry.active_connection_count == 0

    asyncio.run(scenario())


@pytest.mark.parametrize("private_detail", ["", r"C:\private\music\track.flac Bearer secret-playback-token"])
def test_registry_shutdown_raises_cleanup_failures_after_releasing_healthy_resources(private_detail, caplog):
    class ShutdownWebSocketDouble:
        query_params: dict[str, str] = {}
        async def close(self, *, code: int) -> None:
            assert code == 1001
            raise RuntimeError("socket close failed")

    class ShutdownDecoderDouble:
        def __init__(self, *, cancel_error: bool = False) -> None:
            self.cancel_calls = 0
            self.cancel_error = cancel_error

        async def cancel(self) -> None:
            self.cancel_calls += 1
            if self.cancel_error:
                raise RuntimeError("decoder cancel failed " + private_detail)

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        connection = await registry.acquire_connection(ShutdownWebSocketDouble())
        assert connection is not None
        assert await registry.acquire_decoder() is True
        assert await registry.acquire_decoder() is True

        failing_decoder = ShutdownDecoderDouble(cancel_error=True)
        healthy_decoder = ShutdownDecoderDouble()
        current = playback_stream_asgi._PlaybackStream(
            decoder=failing_decoder,
            generation=1,
            stream_id=1,
            role="current",
        )
        continuity = playback_stream_asgi._PlaybackStream(
            decoder=healthy_decoder,
            generation=1,
            stream_id=2,
            role="continuity",
        )
        connection._streams_by_id = {1: current, 2: continuity}
        connection._streams_by_role = {
            "current": current,
            "continuity": continuity,
        }

        with pytest.raises(RuntimeError, match="decoder cancel failed") as failure:
            await registry.shutdown()

        assert "RuntimeError" in str(failure.value)
        if private_detail:
            for secret in (r"C:\private\music\track.flac", "secret-playback-token"):
                assert secret not in str(failure.value)
                assert secret not in caplog.text

        assert failing_decoder.cancel_calls == 1
        assert healthy_decoder.cancel_calls == 1
        assert registry.active_decoder_count == 1
        assert registry.active_connection_count == 0
        assert connection._streams_by_id == {1: current}
        assert connection._streams_by_role == {"current": current}

    asyncio.run(scenario())


def test_registry_shutdown_reports_cancelled_decoder_and_releases_healthy_resources():
    class ShutdownWebSocketDouble:
        query_params: dict[str, str] = {}
        def __init__(self) -> None:
            self.close_calls = 0

        async def close(self, *, code: int) -> None:
            assert code == 1001
            self.close_calls += 1

    class ShutdownDecoderDouble:
        def __init__(self, *, cancel_with_cancelled_error: bool = False) -> None:
            self.cancel_calls = 0
            self.cancel_with_cancelled_error = cancel_with_cancelled_error

        async def cancel(self) -> None:
            self.cancel_calls += 1
            if self.cancel_with_cancelled_error:
                raise asyncio.CancelledError()

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        websocket = ShutdownWebSocketDouble()
        connection = await registry.acquire_connection(websocket)
        assert connection is not None
        assert await registry.acquire_decoder() is True
        assert await registry.acquire_decoder() is True

        cancelled_decoder = ShutdownDecoderDouble(cancel_with_cancelled_error=True)
        healthy_decoder = ShutdownDecoderDouble()
        current = playback_stream_asgi._PlaybackStream(
            decoder=cancelled_decoder,
            generation=1,
            stream_id=1,
            role="current",
        )
        continuity = playback_stream_asgi._PlaybackStream(
            decoder=healthy_decoder,
            generation=1,
            stream_id=2,
            role="continuity",
        )
        connection._streams_by_id = {1: current, 2: continuity}
        connection._streams_by_role = {
            "current": current,
            "continuity": continuity,
        }

        with pytest.raises(RuntimeError, match="CancelledError"):
            await registry.shutdown()

        assert cancelled_decoder.cancel_calls == 1
        assert healthy_decoder.cancel_calls == 1
        assert websocket.close_calls == 1
        assert registry.active_decoder_count == 1
        assert registry.active_connection_count == 0
        assert connection._streams_by_id == {1: current}
        assert connection._streams_by_role == {"current": current}

    asyncio.run(scenario())


def test_registry_shutdown_reports_cancelled_connection_shutdown_task():
    class ShutdownWebSocketDouble:
        query_params: dict[str, str] = {}
        pass

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        connection = await registry.acquire_connection(ShutdownWebSocketDouble())
        assert connection is not None
        shutdown_calls = 0

        async def cancelled_shutdown() -> None:
            nonlocal shutdown_calls
            shutdown_calls += 1
            raise asyncio.CancelledError()

        connection.shutdown = cancelled_shutdown

        with pytest.raises(RuntimeError, match="CancelledError"):
            await registry.shutdown()

        assert shutdown_calls == 1

    asyncio.run(scenario())

def _authorize_loop_fixture(monkeypatch):
    from music_app.services import current_actor_asgi
    from types import SimpleNamespace
    actor = SimpleNamespace(account_id=7, current_library_id=9, is_authenticated=True,
        library_relationships=(SimpleNamespace(library_id=9, membership_role="owner", is_primary_owner=True),))
    async def resolve_actor(_request): return actor
    monkeypatch.setattr(current_actor_asgi, "current_actor_from_request", resolve_actor)


def _generated_mp3(playback_app, seconds: int = 4) -> Path:
    import shutil
    import subprocess

    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

    ffmpeg = resolve_ffmpeg_executable() or shutil.which("ffmpeg")
    assert ffmpeg, "the seek-table socket tests generate an MP3 with ffmpeg"
    path = Path(playback_app.state.config["MUSIC_DIR"]) / "Artist" / "Album" / "seekable.mp3"
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
         f"sine=frequency=440:duration={seconds}:sample_rate=44100", "-ac", "2",
         "-c:a", "libmp3lame", "-b:a", "128k", str(path)],
        check=True,
    )
    return path.resolve()


async def _texts_until_eos(socket) -> list[dict[str, object]]:
    texts = []
    while True:
        message = await socket.receive_message()
        if "text" in message:
            texts.append(json.loads(message["text"]))
            if texts[-1]["type"] == "eos":
                return texts
        else:
            # Each encoded frame is credited again so the whole short track arrives.
            await socket.send_json({"type": "credit", "generation": 1, "streamId": 1, "frames": 65_536})


@pytest.mark.parametrize("asked", [True, False])
def test_an_encoded_stream_carries_its_seek_table_only_when_the_client_asks(playback_app, asked):
    path = _generated_mp3(playback_app)

    async def scenario() -> list[dict[str, object]]:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(open_command(
                path, sampleRate=44_100, durationSeconds=4, codecs=["mp3"],
                **({"seekTable": True} if asked else {}),
            ))
            return await _texts_until_eos(socket)

    texts = asyncio.run(scenario())
    assert texts[0]["type"] == "metadata" and texts[0]["codec"] == "mp3"
    tables = [text for text in texts if text["type"] == "seek-table"]
    if not asked:
        assert tables == []
        return
    (table,) = tables
    assert (table["generation"], table["streamId"], table["prefixBytes"]) == (1, 1, 0)
    assert table["prerollFrames"] == 8 * 1152
    assert table["offsets"][0] == 0 and table["samples"][0] == 0
    assert len(table["offsets"]) == len(table["samples"]) > 100


def test_a_keepalive_keeps_the_socket_and_any_other_field_is_refused(playback_app, media_path):
    async def scenario() -> int:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json({"type": "keepalive"})
            await socket.send_json({"type": "probe", "requestId": 1, "path": str(media_path)})
            assert (await socket.receive_json())["type"] == "probe-result"
            await socket.send_json({"type": "keepalive", "path": "C:/x"})
            return await socket.receive_close()

    assert asyncio.run(scenario()) == 4400


def test_a_client_that_asks_hears_a_heartbeat_however_long_answers_take(playback_app, media_path):
    async def scenario() -> list[str]:
        heard = []
        async with websocket_session(playback_app, "/playback/pcm?heartbeat=100") as socket:
            for _ in range(2):
                heard.append((await asyncio.wait_for(socket.receive_json(), 2))["type"])
            await socket.send_json({"type": "probe", "requestId": 1, "path": str(media_path)})
            while (event := await asyncio.wait_for(socket.receive_json(), 2))["type"] == "heartbeat":
                pass
            heard.append(event["type"])
        return heard

    assert asyncio.run(scenario()) == ["heartbeat", "heartbeat", "probe-result"]


def test_no_heartbeat_unless_asked_or_outside_its_bounds(playback_app, media_path):
    async def scenario(path: str) -> str:
        async with websocket_session(playback_app, path) as socket:
            await asyncio.sleep(0.3)
            await socket.send_json({"type": "probe", "requestId": 1, "path": str(media_path)})
            return (await asyncio.wait_for(socket.receive_json(), 2))["type"]

    for path in ("/playback/pcm", "/playback/pcm?heartbeat=50", "/playback/pcm?heartbeat=x"):
        assert asyncio.run(scenario(path)) == "probe-result", path


def test_a_probe_or_open_of_the_fake_track_starts_no_process_and_fails_as_ffmpeg_would(
    playback_app, media_path, monkeypatch,
):
    # The fake track is no audio: its probe answers sampleRate 0, as ffmpeg's failed probe does, but no test's
    # answer may wait for a real ffmpeg start behind the 2 s receive guard (a loaded machine missed it).
    import subprocess

    started: list[tuple[str, ...]] = []
    real_popen = subprocess.Popen

    class CountingPopen(real_popen):
        def __init__(self, args, *rest, **kwargs):
            started.append(tuple(str(arg) for arg in args))
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", CountingPopen)

    async def scenario() -> tuple[dict, dict]:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json({"type": "probe", "requestId": 1, "path": str(media_path)})
            probed = await socket.receive_json()
            await socket.send_json(open_command(media_path))
            return probed, await socket.receive_json()

    probed, opened = asyncio.run(scenario())
    assert (probed["type"], probed["sampleRate"]) == ("probe-result", 0)
    assert (opened["type"], opened["code"]) == ("error", "decoder_failed")
    assert [args for args in started if str(media_path) in args] == []


def test_a_seek_table_request_must_be_a_boolean(playback_app, media_path, decoder_factory):
    async def scenario() -> int:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(open_command(media_path, seekTable="yes"))
            return await socket.receive_close()

    assert asyncio.run(scenario()) == 4400


def _playing_song_waveform_while_connected(playback_app, media_path):
    """The playing song's progressive waveform request from a browser that stays connected while it streams."""
    messages: list[dict[str, object]] = []
    requested = False

    async def receive() -> dict[str, object]:
        nonlocal requested
        if requested:
            await asyncio.Event().wait()
        requested = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, object]) -> None:
        messages.append(message)

    query = urlencode(
        {"path": str(media_path), "bins": "720", "priority": "current", "progressive": "1"}
    )
    asyncio.run(
        playback_app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/playback/waveform",
                "raw_path": b"/playback/waveform",
                "query_string": query.encode("ascii"),
                "headers": [(b"host", b"testserver")],
                "client": ("testclient", 50000),
                "server": ("testserver", 80),
            },
            receive,
            send,
        )
    )
    start = next(message for message in messages if message["type"] == "http.response.start")
    headers = {key.decode("latin1"): value.decode("latin1") for key, value in start["headers"]}
    body = b"".join(
        message.get("body", b"") for message in messages if message["type"] == "http.response.body"
    )
    return start["status"], headers, body


def test_waveform_route_streams_the_playing_song_waveform_as_it_builds(
    playback_app,
    media_path,
):
    from music_app.services.waveform_peaks import WaveformPeaks

    class RegistryDouble:
        def __init__(self) -> None:
            self.calls: list[tuple[Path, int, bool]] = []

        async def run(self, path, *, bins, current=False, on_progress=None, client=None):
            self.calls.append((path, bins, current))
            await asyncio.sleep(0)
            on_progress(WaveformPeaks(left=(0.25,) * bins, right=(0.0,) * bins, sample_count=bins))
            await asyncio.sleep(0.05)
            on_progress(WaveformPeaks(left=(0.5,) * bins, right=(0.0,) * bins, sample_count=bins))
            await asyncio.sleep(0.05)
            return WaveformPeaks(left=(0.75,) * bins, right=(0.5,) * bins, sample_count=bins)

    registry = RegistryDouble()
    playback_app.state.waveform_peaks_registry = registry

    status, headers, body = _playing_song_waveform_while_connected(playback_app, media_path)

    assert status == 200
    assert headers["content-type"] == "application/x-ndjson"
    lines = [json.loads(line) for line in body.decode("utf-8").splitlines()]
    assert [line["complete"] for line in lines] == [False, False, True]
    assert [line["left"][0] for line in lines] == [0.25, 0.5, 0.75]
    assert all(line["sampleCount"] == 720 and len(line["right"]) == 720 for line in lines)
    assert registry.calls == [(media_path, 720, True)]


def test_waveform_route_knows_the_asking_account_and_playback_client(playback_app, media_path):
    from music_app.services.waveform_peaks import WaveformPeaks

    asked = []

    class RegistryDouble:
        async def run(self, path, *, bins, current=False, on_progress=None, client=None):
            asked.append(client)
            return WaveformPeaks(left=(0.5,) * bins, right=(0.5,) * bins, sample_count=bins)

    playback_app.state.waveform_peaks_registry = RegistryDouble()
    client_id = "4f7c0b62-2b55-4e0e-9a43-3f0c6f1d2a10"
    for extra in ({"client_id": client_id}, {"client_id": "x" * 500}):
        status, _headers, _body = run_asgi_request(
            playback_app,
            "GET",
            "/playback/waveform",
            query={"path": str(media_path), "bins": "720", "priority": "current", "progressive": "1", **extra},
        )
        assert status == 200

    (account_id, named), (_same_account, oversized) = asked
    assert account_id is not None
    assert named == client_id
    assert len(oversized) <= 64


def test_waveform_progressive_request_left_before_any_progress_frees_its_build(
    playback_app,
    media_path,
):
    """A press cancels the previous song's request, often before its build has shown anything."""
    from music_app.services.waveform_peaks import WaveformPeaksRegistry

    async def scenario() -> None:
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def builder(path: Path, *, bins: int, cancel_event: asyncio.Event, current: bool = False):
            if path.name == "pressed.mp3":
                return "peaks"
            started.set()
            await cancel_event.wait()
            stopped.set()
            raise asyncio.CancelledError()

        registry = WaveformPeaksRegistry(builder=builder)
        playback_app.state.waveform_peaks_registry = registry
        incoming: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        await incoming.put({"type": "http.request", "body": b"", "more_body": False})
        messages: list[dict[str, object]] = []

        async def send(message: dict[str, object]) -> None:
            messages.append(message)

        query = urlencode({"path": str(media_path), "bins": "720", "priority": "current", "progressive": "1"})
        left = asyncio.create_task(
            playback_app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": "/playback/waveform",
                    "raw_path": b"/playback/waveform",
                    "query_string": query.encode("ascii"),
                    "headers": [(b"host", b"testserver")],
                    "client": ("testclient", 50000),
                    "server": ("testserver", 80),
                },
                incoming.get,
                send,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=2)
        try:
            await incoming.put({"type": "http.disconnect"})
            await asyncio.wait_for(left, timeout=1)
            assert stopped.is_set() is False  # a seek may still rejoin it

            # The same account and player press another song.
            pressed = registry.run(Path("pressed.mp3"), bins=720, current=True, client=(1, ""))
            assert await pressed == "peaks"
            await asyncio.wait_for(stopped.wait(), timeout=1)
        finally:
            left.cancel()
            await asyncio.gather(left, return_exceptions=True)
            await registry.shutdown()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("outcome", "expected_status"),
    [("cached", 200), ("busy", 429)],
)
def test_waveform_route_answers_a_finished_playing_song_build_without_streaming(
    playback_app,
    media_path,
    outcome,
    expected_status,
):
    from music_app.services.waveform_peaks import WaveformPeaks, WaveformPeaksBusyError

    class RegistryDouble:
        async def run(self, path, *, bins, current=False, on_progress=None, client=None):
            if outcome == "busy":
                raise WaveformPeaksBusyError("waveform peak job already active")
            return WaveformPeaks(left=(0.75,) * bins, right=(0.5,) * bins, sample_count=bins)

    playback_app.state.waveform_peaks_registry = RegistryDouble()

    status, headers, body = run_asgi_request(
        playback_app,
        "GET",
        "/playback/waveform",
        query={"path": str(media_path), "bins": "720", "priority": "current", "progressive": "1"},
    )

    assert status == expected_status
    assert headers["content-type"] == "application/json"
    payload = decode_json(body)
    if outcome == "cached":
        assert payload == {"left": [0.75] * 720, "right": [0.5] * 720, "sampleCount": 720}
    else:
        assert payload == {"error": "waveform peak job already active"}


def test_pcm_socket_opens_and_probes_a_track_by_its_reference_and_refuses_unknown_ones(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    from tests.py.asgi_testing import name_track_file

    monkeypatch.setattr(
        "music_app.routes.playback_stream_asgi.read_native_sample_rate",
        lambda path: 44_100 if path == media_path else 0,
    )
    reference = name_track_file(playback_app, media_path)
    foreign = name_track_file(playback_app, media_path, library_id=2)
    by_reference = {key: value for key, value in open_command(media_path).items() if key != "path"}

    async def opened() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json({"type": "probe", "requestId": 7, "track": reference})
            assert (await socket.receive_json())["sampleRate"] == 44_100
            await socket.send_json({**by_reference, "track": reference})
            assert (await socket.receive_json())["type"] == "metadata"

    async def refused(control: dict[str, object], code: int) -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(control)
            assert await socket.receive_close() == code

    asyncio.run(opened())
    assert [decoder.command.path for decoder in decoder_factory.instances] == [media_path]
    asyncio.run(refused({**by_reference, "track": foreign}, 4404))
    asyncio.run(refused({"type": "probe", "requestId": 8, "track": "TrackReference00000404"}, 4404))
    asyncio.run(refused({"type": "probe", "requestId": 9, "track": "../outside.wav"}, 4400))
    asyncio.run(refused({**by_reference, "track": "../outside.wav"}, 4400))
    asyncio.run(refused({"type": "probe", "requestId": 10, "track": reference, "path": str(media_path)}, 4400))
    asyncio.run(refused({**by_reference, "track": reference, "path": str(media_path)}, 4400))


def test_pcm_socket_first_after_start_up_plays_a_members_track_by_the_references_it_received(
    playback_app,
    media_path,
    decoder_factory,
    monkeypatch,
):
    """COL-07: a Listener (no library.paths.read) names its track by the `track` reference it received; it
    resolves through the store's database on a cold start (empty caches), only for the Listener's own library.
    The HTTP boundary never sees socket frames: `_control_media_path` resolves them."""
    from music_app.services.current_actor import ActorState, CapabilityGrant, CurrentActor, LibraryRelationship
    from music_app.services.track_references import TrackReferenceStore
    from tests.py.asgi_testing import configure_test_bootstrap_actor

    class ListenerResolver:
        def resolve(self, _token):
            return CurrentActor(
                state=ActorState.ACTIVE, account_id=41, session_id=73, username_display="Listener",
                current_library_id=1, library_relationships=(LibraryRelationship(1, "member", False),),
                capability_grants=(CapabilityGrant("library.media.read", "library", 1),),
            )

    monkeypatch.setattr(
        "music_app.routes.playback_stream_asgi.read_native_sample_rate",
        lambda path: 44_100 if path == media_path else 0,
    )
    reference, foreign = "TrackReference00000001", "TrackReference00000002"
    rows = [{"library_id": 1, "private_path": str(media_path), "reference": reference},
            {"library_id": 2, "private_path": str(media_path), "reference": foreign}]
    leases = []

    class Database:
        def __call__(self, _url, **_kwargs):
            leases.append(1)
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, _sql, params):
            found = [row for row in rows if row["reference"] in params[0]]
            return SimpleNamespace(fetchall=lambda: found)

    playback_app.state.current_actor_resolver = ListenerResolver()
    configure_test_bootstrap_actor(playback_app)
    playback_app.state.track_reference_store = TrackReferenceStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=Database())
    by_reference = {key: value for key, value in open_command(media_path).items() if key != "path"}

    async def played() -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json({"type": "probe", "requestId": 7, "track": reference})
            assert (await socket.receive_json())["sampleRate"] == 44_100
            await socket.send_json({**by_reference, "track": reference})
            assert (await socket.receive_json())["type"] == "metadata"

    async def refused(control: dict[str, object]) -> None:
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(control)
            assert await socket.receive_close() == 4404

    asyncio.run(played())
    assert [decoder.command.path for decoder in decoder_factory.instances] == [media_path]
    assert len(leases) == 1, "the cold store asked the database once, then answered from memory"
    asyncio.run(refused({**by_reference, "track": foreign}))
    asyncio.run(refused({"type": "probe", "requestId": 8, "track": "TrackReference00000404"}))


def test_pcm_socket_refuses_a_track_reference_when_the_actor_switched_library_while_it_resolved(
    playback_app,
    media_path,
    decoder_factory,
):
    from music_app.services.current_actor import ActorState, CapabilityGrant, CurrentActor, LibraryRelationship
    from tests.py.asgi_testing import name_track_file

    class SwitchingResolver:
        library_id = 1

        def resolve(self, _token):
            return CurrentActor(
                state=ActorState.ACTIVE, account_id=41, session_id=73, username_display="Listener",
                current_library_id=self.library_id,
                library_relationships=(LibraryRelationship(1, "member", False), LibraryRelationship(2, "member", False)),
                capability_grants=(CapabilityGrant("library.media.read", "library", 1),
                                   CapabilityGrant("library.media.read", "library", 2)),
            )

    resolver = SwitchingResolver()
    playback_app.state.current_actor_resolver = resolver
    reference = name_track_file(playback_app, media_path)
    by_reference = {key: value for key, value in open_command(media_path).items() if key != "path"}

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            # The socket's actor names library 1's track; the open's refresh finds library 2.
            resolver.library_id = 2
            await socket.send_json({**by_reference, "track": reference})
            assert await socket.receive_close() == 4404

    asyncio.run(scenario())
    assert decoder_factory.instances == []


@pytest.mark.parametrize("finder", ["build", "warm-decoder refill"])
def test_a_waveform_request_finds_ffmpeg_off_the_event_loop(playback_app, media_path, monkeypatch, finder):
    # Finding ffmpeg can wait on a child process: imageio-ffmpeg runs `ffmpeg -version` on the binary it finds.
    # The stand-in waits as long as that child can on a busy host. The request ends normally either way, so only
    # the ASGI client's 250 ms loop check can fail it: it does when the wait runs on the event loop (BI-08).
    # The build finds ffmpeg for itself (the stand-in then ends it as a busy build, answered 429); after a build
    # the warm-decoder pool refills, finding ffmpeg again (the stand-in then finds none, so it stops quietly).
    import time

    from music_app.services import waveform_peaks
    from tests.py.asgi_testing import EVENT_LOOP_STALL_LIMIT_SECONDS

    def find_ffmpeg_slowly():
        time.sleep(EVENT_LOOP_STALL_LIMIT_SECONDS * 2)
        if finder == "build":
            raise waveform_peaks.WaveformPeaksBusyError("busy")
        return None

    async def built_at_once(path, **_options):
        return waveform_peaks.WaveformPeaks(left=(0.5,) * 280, right=(0.5,) * 280, sample_count=280)

    monkeypatch.setattr(waveform_peaks, "resolve_ffmpeg_executable", find_ffmpeg_slowly)
    playback_app.state.waveform_peaks_registry = (
        waveform_peaks.WaveformPeaksRegistry()
        if finder == "build"
        else waveform_peaks.WaveformPeaksRegistry(
            builder=built_at_once, decoder_pool=waveform_peaks.WaveformDecoderPool(size=1)))

    status, _headers, body = run_asgi_request(
        playback_app, "GET", "/playback/waveform", query={"path": str(media_path)}, stays_connected=True)

    assert status == (429 if finder == "build" else 200), body


def _unavailable_waveform_registry(progress_first=False):
    from music_app.services.waveform_peaks import WaveformPeaks, WaveformUnavailableError

    class RegistryDouble:
        async def run(self, path, *, bins, current=False, on_progress=None, client=None):
            if progress_first:
                await asyncio.sleep(0)
                on_progress(WaveformPeaks(left=(0.25,) * bins, right=(0.25,) * bins, sample_count=bins))
                await asyncio.sleep(0.05)
            raise WaveformUnavailableError()

    return RegistryDouble()


@pytest.mark.parametrize("playing", [False, True])
def test_waveform_route_answers_a_song_whose_decoder_output_passed_its_bound_as_no_waveform(
    playback_app, media_path, caplog, playing,
):
    """Playback-media, 2026-12-24: the build's RuntimeError left the route unhandled (500 and a traceback). The
    player treats any answer that is not OK, 429 or 503 as "no peaks" and asks no more: the answer is now a
    plain 422, with one warning that names the track by its reference and never by its file."""
    from tests.py.asgi_testing import name_track_file

    playback_app.state.waveform_peaks_registry = _unavailable_waveform_registry()
    reference = name_track_file(playback_app, media_path)
    query = {"track": reference, "bins": "720"}
    if playing:
        query.update({"priority": "current", "progressive": "1"})

    with caplog.at_level("WARNING"):
        status, headers, body = run_asgi_request(playback_app, "GET", "/playback/waveform", query=query)

    assert status == 422
    assert headers["content-type"] == "application/json"
    assert decode_json(body) == {"error": "Waveform unavailable"}
    warnings = [record.getMessage() for record in caplog.records if "aveform unavailable" in record.getMessage()]
    assert len(warnings) == 1
    assert reference in warnings[0]
    assert media_path.name not in warnings[0] and str(media_path.parent) not in warnings[0]


def test_waveform_route_names_no_file_when_the_request_named_the_song_by_its_path(playback_app, media_path, caplog):
    playback_app.state.waveform_peaks_registry = _unavailable_waveform_registry()

    with caplog.at_level("WARNING"):
        status, _headers, body = run_asgi_request(
            playback_app, "GET", "/playback/waveform", query={"path": str(media_path)},
        )

    assert status == 422 and decode_json(body) == {"error": "Waveform unavailable"}
    warnings = [record.getMessage() for record in caplog.records if "aveform unavailable" in record.getMessage()]
    assert len(warnings) == 1
    assert media_path.name not in warnings[0] and str(media_path.parent) not in warnings[0]


def test_waveform_stream_ends_a_build_whose_decoder_output_passed_its_bound_with_a_line_without_peaks(
    playback_app, media_path, caplog,
):
    """The stream had begun, so its status is sent: it ends with a line holding neither peaks nor `error`, which
    the player reads as "no peaks" and does not ask again (`error` means busy and is asked again)."""
    playback_app.state.waveform_peaks_registry = _unavailable_waveform_registry(progress_first=True)

    with caplog.at_level("WARNING"):
        status, headers, body = _playing_song_waveform_while_connected(playback_app, media_path)

    assert status == 200
    assert headers["content-type"] == "application/x-ndjson"
    lines = [json.loads(line) for line in body.decode("utf-8").splitlines()]
    assert lines[-1] == {"unavailable": True}
    assert all(line["complete"] is False for line in lines[:-1]) and lines[:-1]
    assert len([record for record in caplog.records if "aveform unavailable" in record.getMessage()]) == 1


def test_waveform_route_still_fails_on_any_other_build_error(playback_app, media_path):
    class RegistryDouble:
        async def run(self, path, *, bins, current=False):
            raise RuntimeError("ffmpeg exited with code 1")

    playback_app.state.waveform_peaks_registry = RegistryDouble()

    with pytest.raises(RuntimeError, match="ffmpeg exited with code 1"):
        run_asgi_request(playback_app, "GET", "/playback/waveform", query={"path": str(media_path)})


@pytest.mark.parametrize("close_error, reported", [
    ("disconnect", False),
    ("runtime", True),
])
def test_closing_a_socket_the_client_already_dropped_is_not_a_cleanup_failure(playback_app, close_error, reported):
    """Playback-media, 2026-12-24: rejecting a stream on a socket the client had dropped raised
    `_PlaybackCleanupError ... WebSocketDisconnect` from the close itself. There is nothing left to close;
    any other failure of the close is still reported."""
    class DroppedWebSocketDouble:
        query_params: dict[str, str] = {}

        def __init__(self) -> None:
            self.app = playback_app
            configure_authenticated_request_double(self)

        async def close(self, *, code: int) -> None:
            if close_error == "disconnect":
                raise playback_stream_asgi.WebSocketDisconnect(code=1006)
            raise RuntimeError("Unexpected ASGI message")

    async def scenario() -> None:
        registry = playback_stream_asgi.PlaybackPcmRegistry()
        connection = await registry.acquire_connection(DroppedWebSocketDouble())
        assert connection is not None
        if reported:
            with pytest.raises(playback_stream_asgi._PlaybackCleanupError, match="RuntimeError"):
                await connection.reject(1008)
        else:
            await connection.reject(1008)
        assert connection._finalized is True

    asyncio.run(scenario())
