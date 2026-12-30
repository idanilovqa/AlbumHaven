"""Native playback mutations share the authenticated browser security boundary."""

import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from music_app.routes import playback_control_asgi
from music_app.services.auth_session_csrf import issue_session_csrf
from music_app.services.current_actor import CurrentActor
from tests.py.asgi_testing import decode_json, run_asgi_request
from tests.py.test_playback_stream_asgi import decoder_factory, media_path, open_command, playback_app
from tests.py.asgi_websocket_testing import websocket_session


@pytest.mark.parametrize("album_artist", ["Band", None])
def test_logical_playback_reference_becomes_track_identity_without_source_path(monkeypatch, album_artist):
    request = SimpleNamespace(state=SimpleNamespace(current_actor=object()))

    async def allowed(_request):
        return None

    async def call(_request, callback):
        class Service:
            def resolve_listen_identity(self, _actor, playback_ref):
                assert playback_ref == "opaque-segment"
                return {"library_track_id": "41", "album_artist": album_artist}

        return callback(Service())

    monkeypatch.setattr(playback_control_asgi, "require_action", lambda _action: allowed)
    monkeypatch.setattr(playback_control_asgi, "reference_call", call)

    resolved = asyncio.run(playback_control_asgi.resolve_listen_track(request, {
        "playbackRef": "opaque-segment",
        "title": "Logical track",
        "album_artist": "Guest",
    }))

    # The library names the album's artist; what a native player sent stays only for a song without an album.
    assert resolved == {
        "title": "Logical track",
        "album_artist": album_artist or "Guest",
        "canonical_match": {"library_track_id": "41"},
    }


def test_pathless_client_claim_without_playback_reference_is_rejected():
    request = SimpleNamespace(state=SimpleNamespace(current_actor=object()))

    with pytest.raises(HTTPException) as caught:
        asyncio.run(playback_control_asgi.resolve_listen_track(request, {
            "canonical_match": {"library_track_id": "41"},
            "title": "Forged logical track",
        }))

    assert getattr(caught.value, "status_code", None) == 400


@pytest.mark.parametrize("method,path", [
    ("POST", "/playback/refs"),
    ("POST", "/playback/refs/resume"),
    ("GET", "/playback/artwork/opaque.token"),
    ("GET", "/playback/state"),
    ("PUT", "/playback/state"),
    ("DELETE", "/playback/state"),
    ("POST", "/playback/state/handoff"),
])
def test_native_playback_contract_requires_authentication(playback_app, method, path):
    class AnonymousResolver:
        def resolve(self, _token):
            return CurrentActor.anonymous()

    playback_app.state.current_actor_resolver = AnonymousResolver()
    status, _, _ = run_asgi_request(playback_app, method, path, json_body={})
    assert status == 401


@pytest.mark.parametrize("method,path", [
    ("POST", "/playback/refs"),
    ("POST", "/playback/refs/resume"),
    ("PUT", "/playback/state"),
    ("DELETE", "/playback/state"),
])
def test_native_playback_mutation_rejects_foreign_origin(playback_app, method, path):
    status, _, _ = run_asgi_request(
        playback_app, method, path, json_body={},
        headers={"origin": "https://foreign.example"},
    )
    assert status == 403


def test_short_listen_stages_reload_handoff_without_completion(playback_app, monkeypatch):
    calls = []
    playback_app.state.auth_policy_config["trusted_origins"] = ["http://testserver"]

    class Claims:
        def __init__(self, _config):
            pass

        def stage_handoff(self, actor, **kwargs):
            calls.append((actor, kwargs))
            return {
                "protocol": 1,
                "staged": True,
                "expiresAt": "2026-10-25T12:00:15+00:00",
            }

    monkeypatch.setattr(playback_control_asgi, "PostgresPlaybackClaims", Claims)
    client_id = "11111111-1111-4111-8111-111111111111"
    handoff_id = "22222222-2222-4222-8222-222222222222"
    csrf = issue_session_csrf("s" * 43, playback_app.state.auth_policy_config)
    status, _, body = run_asgi_request(
        playback_app,
        "POST",
        "/playback/state/handoff",
        json_body={
            "protocol": 1,
            "clientId": client_id,
            "claimToken": "p" * 43,
            "handoff": {"id": handoff_id, "token": "h" * 43},
            "completion": None,
            "csrf_token": csrf,
        },
    )

    assert status == 200, decode_json(body)
    assert decode_json(body) == {
        "protocol": 1,
        "staged": True,
        "expiresAt": "2026-10-25T12:00:15+00:00",
    }
    assert len(calls) == 1
    _, kwargs = calls[0]
    assert kwargs == {
        "client_id": client_id,
        "claim_token": "p" * 43,
        "handoff_id": handoff_id,
        "handoff_token": "h" * 43,
        "completion_digest": hashlib.sha256(
            b"album-haven:playback-handoff-completion:v1:null"
        ).digest(),
        "persist_completion": None,
    }


def test_reload_handoff_of_a_cue_listen_saves_the_track_its_playback_reference_names(playback_app, monkeypatch):
    """A reload hands off the open listen as /playback/session/complete would save it: a CUE (logical) track,
    named by its playback reference, is resolved to its track, never stored by a client-claimed identity."""
    playback_app.state.auth_policy_config["trusted_origins"] = ["http://testserver"]
    prepared = []

    class Claims:
        def __init__(self, _config):
            pass

        def stage_handoff(self, actor, **kwargs):
            return {"protocol": 1, "staged": True, "expiresAt": "2026-10-25T12:00:15+00:00"}

    async def allowed(_request):
        return None

    async def call(_request, callback):
        class Service:
            def resolve_listen_identity(self, _actor, playback_ref):
                assert playback_ref == "opaque-segment"
                return {"library_track_id": "41"}

        return callback(Service())

    def prepare(payload, **_scope):
        prepared.append(payload)
        return None, hashlib.sha256(b"album-haven:playback-handoff-completion:v1:null").digest()

    monkeypatch.setattr(playback_control_asgi, "PostgresPlaybackClaims", Claims)
    monkeypatch.setattr(playback_control_asgi, "require_action", lambda _action: allowed)
    monkeypatch.setattr(playback_control_asgi, "reference_call", call)
    monkeypatch.setattr(playback_control_asgi, "prepare_handoff_completion", prepare)
    csrf = issue_session_csrf("s" * 43, playback_app.state.auth_policy_config)
    status, _, body = run_asgi_request(
        playback_app,
        "POST",
        "/playback/state/handoff",
        json_body={
            "protocol": 1,
            "clientId": "11111111-1111-4111-8111-111111111111",
            "claimToken": "p" * 43,
            "handoff": {"id": "22222222-2222-4222-8222-222222222222", "token": "h" * 43},
            "completion": {"playbackRef": "opaque-segment", "title": "Thin Low Sine", "finalized": True},
            "csrf_token": csrf,
        },
    )

    assert status == 200, decode_json(body)
    assert prepared == [{
        "title": "Thin Low Sine", "finalized": True, "canonical_match": {"library_track_id": "41"},
    }]


def test_reload_handoff_links_its_listen_to_the_handoff_and_scrobbles_the_listen_it_is_part_of(playback_app, monkeypatch):
    """The next page continues the handed-off listen by its handoff (owner decision 2026-12-11): the completion
    is stored linked to the handoff, and Last.fm is handed the listen it is stored as, which may be the one
    it continued, never the completion alone."""
    playback_app.state.auth_policy_config["trusted_origins"] = ["http://testserver"]
    handoff_id = "22222222-2222-4222-8222-222222222222"
    joined = {"id": "joined-listen", "device_id": "33333333-3333-4333-8333-333333333333",
              "session_id": "44444444-4444-4444-8444-444444444444"}
    persisted, submitted = [], []

    class Claims:
        def __init__(self, _config):
            pass

        def stage_handoff(self, actor, **kwargs):
            kwargs["persist_completion"](object(), 11, 43)
            return {"protocol": 1, "staged": True, "expiresAt": "2026-10-25T12:00:15+00:00"}

    async def allowed(_request):
        return None

    def persist(_config, entry, **kwargs):
        persisted.append((entry, kwargs["handoff_id"]))
        return joined

    async def scrobble(_config, completion, entry, _actor):
        submitted.append((completion["title"], entry))

    monkeypatch.setattr(playback_control_asgi, "PostgresPlaybackClaims", Claims)
    monkeypatch.setattr(playback_control_asgi, "require_action", lambda _action: allowed)
    monkeypatch.setattr(playback_control_asgi, "prepare_handoff_completion",
                        lambda payload, **_scope: ({"prepared": payload["title"]}, b"d" * 32))
    monkeypatch.setattr(playback_control_asgi, "persist_measured_playback_completion", persist)
    monkeypatch.setattr(playback_control_asgi, "_scrobble_staged_completion", scrobble)
    monkeypatch.setattr(playback_control_asgi, "allowed_actions_for_request",
                        lambda _request, _actions: SimpleNamespace(allows=lambda _action: True))
    csrf = issue_session_csrf("s" * 43, playback_app.state.auth_policy_config)
    status, _, body = run_asgi_request(
        playback_app,
        "POST",
        "/playback/state/handoff",
        json_body={
            "protocol": 1,
            "clientId": "11111111-1111-4111-8111-111111111111",
            "claimToken": "p" * 43,
            "handoff": {"id": handoff_id, "token": "h" * 43},
            "completion": {"path": "/private/library/song.flac", "title": "Maybe All a Dream", "finalized": True},
            "csrf_token": csrf,
        },
    )

    assert status == 200, decode_json(body)
    assert persisted == [({"prepared": "Maybe All a Dream"}, handoff_id)]
    assert submitted == [("Maybe All a Dream", joined)]


@pytest.mark.parametrize(
    ("csrf_case", "origin", "expected_status", "expected_calls"),
    [
        ("valid", "http://testserver", 200, 1),
        ("missing", "http://testserver", 400, 0),
        ("wrong", "http://testserver", 400, 0),
        ("valid", "https://foreign.example", 400, 0),
    ],
    ids=["matching-body-token", "missing-body-token", "wrong-body-token", "cross-origin"],
)
def test_handoff_beacon_uses_route_owned_body_csrf(
    playback_app, monkeypatch, csrf_case, origin, expected_status, expected_calls
):
    calls = []
    playback_app.state.auth_policy_config["trusted_origins"] = ["http://testserver"]

    class Claims:
        def __init__(self, _config):
            pass

        def stage_handoff(self, actor, **kwargs):
            calls.append((actor, kwargs))
            return {"protocol": 1, "staged": True, "expiresAt": "2026-10-25T12:00:15+00:00"}

    monkeypatch.setattr(playback_control_asgi, "PostgresPlaybackClaims", Claims)
    session = "s" * 43
    csrf = issue_session_csrf(session, playback_app.state.auth_policy_config)
    body = {
        "protocol": 1,
        "clientId": "11111111-1111-4111-8111-111111111111",
        "claimToken": "p" * 43,
        "handoff": {
            "id": "22222222-2222-4222-8222-222222222222",
            "token": "h" * 43,
        },
        "completion": None,
    }
    if csrf_case != "missing":
        body["csrf_token"] = csrf if csrf_case == "valid" else "wrong-token"

    status, _, _ = run_asgi_request(
        playback_app,
        "POST",
        "/playback/state/handoff",
        json_body=body,
        headers={
            "cookie": (
                f"__Host-album_haven_session={session}; "
                f"__Host-album_haven_csrf={csrf}"
            ),
            "origin": origin,
            "x-album-haven-csrf": "",
        },
    )

    assert status == expected_status
    assert len(calls) == expected_calls


@pytest.mark.parametrize("tracks", [[], [
    {"clientKey": str(index), "path": "/private/library/song.flac"}
    for index in range(101)
]])
def test_reference_batch_requires_one_to_one_hundred_tracks(playback_app, tracks):
    status, _, body = run_asgi_request(
        playback_app, "POST", "/playback/refs",
        json_body={"protocol": 1, "tracks": tracks},
    )
    assert status == 400
    assert "/private/library" not in body.decode()
    assert "tracks" not in decode_json(body)


@pytest.mark.parametrize("tracks", [None, [], [{"clientKey": "a", "resumeToken": "t"}] * 101,
                                    [{"clientKey": "a", "resumeToken": "t", "path": "/private/library/song.flac"}],
                                    [{"clientKey": "a", "path": "/private/library/song.flac"}]],
                         ids=["missing", "empty", "over-limit", "extra-path", "path-instead"])
def test_resume_exchange_accepts_only_bounded_resume_token_batches(playback_app, tracks):
    status, _, body = run_asgi_request(
        playback_app, "POST", "/playback/refs/resume",
        json_body={"protocol": 1, "tracks": tracks},
    )
    assert status == 400
    assert "/private/library" not in body.decode()


@pytest.mark.parametrize("token", ["not-a-token", "a.b", "a.b.c", "x" * 600])
def test_invalid_resume_tokens_are_refused_without_naming_anything(playback_app, token):
    status, headers, body = run_asgi_request(playback_app, "GET", "/playback/artwork/" + token)
    assert status == 403
    assert token not in body.decode()
    status, _, _ = run_asgi_request(
        playback_app, "POST", "/playback/refs/resume",
        json_body={"protocol": 1, "tracks": [{"clientKey": "a", "resumeToken": token}]},
    )
    assert status in {400, 403}


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/playback/refs", {"protocol": 1, "tracks": [{"clientKey": "a", "path": "/private/library/song.flac"}]}),
    ("POST", "/playback/refs/resume", {"protocol": 1, "tracks": [{"clientKey": "a", "resumeToken": "a.b"}]}),
    ("GET", "/playback/artwork/opaque.token", None),
], ids=["refs", "resume", "artwork"])
def test_a_misconfigured_reference_key_is_unavailable_not_an_error(playback_app, monkeypatch, method, path, body):
    configured = playback_control_asgi.playback_config
    monkeypatch.setattr(playback_control_asgi, "playback_config",
                        lambda request: {**configured(request), "hmac": {"secret": "too-short", "key_version": 1}})
    status, _, response = run_asgi_request(playback_app, method, path, json_body=body)
    assert status == 503
    assert "/private/library" not in response.decode()


@pytest.mark.parametrize("sample_rate,expected_status", [(48_000, 200), (None, 404)],
                         ids=["media-sample-rate-known", "media-sample-rate-missing"])
def test_a_cue_segment_ref_is_answered_with_a_segment_reference(
    playback_app, monkeypatch, tmp_path, sample_rate, expected_status,
):
    """The browser names a CUE track by its segment ref; its reference needs the media's sample rate.

    A media source persisted without one (as the targeted reconciler wrote them before the CUE
    persistence kept it) is refused, which the player shows as "Playback is unavailable."
    """
    from music_app.services import playback_references

    root = tmp_path / "cue-library"
    root.mkdir()
    media = root / "image.wav"
    media.touch()
    seen = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, sql, params):
            if "library.library_memberships" in sql:
                return SimpleNamespace(fetchone=lambda: {"library_id": params[1]})
            assert "cue_issue_segment" in sql
            seen.append(params[1])
            return SimpleNamespace(fetchone=lambda: {
                "track_id": 41, "program_id": 51, "media_source_id": 61,
                "private_path": str(media), "root_path": str(root),
                "start_frame": 750, "end_frame": 1500, "sample_rate": sample_rate,
                "revision_sha256": "a" * 64,
            })

    configured = playback_control_asgi.playback_config
    monkeypatch.setattr(playback_control_asgi, "playback_config",
                        lambda request: {**configured(request), "hmac": {"secret": "x" * 32, "key_version": 1}})
    monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService",
                        lambda config: playback_references.PlaybackReferenceService(
                            config, connect=lambda _url: Connection()))

    status, _, body = run_asgi_request(playback_app, "POST", "/playback/refs", json_body={
        "protocol": 1, "tracks": [{"clientKey": "tab", "cueSegmentRef": "cue:" + "b" * 64}],
    })

    assert status == expected_status
    assert seen == ["cue:" + "b" * 64]
    assert str(root) not in body.decode()
    if expected_status == 200:
        [issued] = decode_json(body)["tracks"]
        assert issued["clientKey"] == "tab" and issued["playbackRef"]
        assert "resumeToken" not in issued
        values = playback_references.PlaybackReferenceService(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused",
             "hmac": {"secret": "x" * 32, "key_version": 1}},
        )._verified(playback_references._REFERENCE_DOMAIN, issued["playbackRef"], 11)
        # A segment reference (kind 2): CUE frames 750..1500 are seconds 10..20 of the 48 kHz media.
        assert values[3] == 2 and values[7:10] == [480_000, 960_000, 48_000]


def test_access_logs_never_record_an_artwork_resume_token():
    import logging

    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("127.0.0.1:5", "GET", "/playback/artwork/secret.payload", "1.1", 200), None)
    for item in logging.getLogger("uvicorn.access").filters:
        assert item.filter(record)
    assert "secret" not in record.getMessage()
    assert "/playback/artwork/[redacted]" in record.getMessage()


@pytest.mark.parametrize("protocol", [None, 0, 2, True, "1"])
def test_reference_batch_rejects_unsupported_protocol(playback_app, protocol):
    status, _, _ = run_asgi_request(
        playback_app, "POST", "/playback/refs",
        json_body={"protocol": protocol, "tracks": [
            {"clientKey": "queue-item", "path": "/private/library/song.flac"},
        ]},
    )
    assert status == 400


@pytest.mark.parametrize("client_surface", [[], {}], ids=["array", "object"])
def test_claim_rejects_unhashable_client_surface(playback_app, client_surface):
    status, _, _ = run_asgi_request(
        playback_app, "PUT", "/playback/state",
        json_body={"protocol": 1, "clientId": "11111111-1111-4111-8111-111111111111", "clientSurface": client_surface,
                   "state": "playing", "track": {"playbackRef": "invalid-reference"}},
    )
    assert status == 400


@pytest.mark.parametrize("endpoint", ["now-playing", "scrobble", "complete"])
def test_playback_effect_requires_claim_before_provider_or_ledger_write(playback_app, monkeypatch, endpoint):
    from music_app.routes import api_wave_b_asgi_routes as routes

    calls = []
    monkeypatch.setattr(routes, "get_saved_lastfm_session", lambda *args, **kwargs: {"key": "test-session"})
    monkeypatch.setattr(routes, "update_now_playing", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(routes, "record_playback_session_complete", lambda *args, **kwargs: (calls.append(args) or {"ok": True}, 200))
    status, _, _ = run_asgi_request(
        playback_app, "POST", "/playback/session/" + endpoint,
        json_body={"artist": "Artist", "track": "Track", "album": "Album", "duration": 60,
                   "measurement_version": "rendered-pcm-v1"},
    )
    assert status == 403
    assert calls == []


@pytest.mark.parametrize("both", [True, False], ids=["both-identities", "neither-identity"])
def test_pcm_open_requires_exactly_one_media_identity(playback_app, media_path, decoder_factory, both):
    command = open_command(media_path)
    if both:
        command["playbackRef"] = "opaque-reference"
    else:
        command.pop("path")

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(command)
            assert await socket.receive_close() in {4400, 4404}

    asyncio.run(scenario())
    assert decoder_factory.instances == []


def test_pcm_invalid_reference_never_reaches_decoder_or_leaks_path(playback_app, media_path, decoder_factory, caplog):
    command = open_command(media_path)
    command.pop("path")
    command["playbackRef"] = str(media_path)

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(command)
            assert await socket.receive_close() == 4404

    asyncio.run(scenario())
    assert decoder_factory.instances == []
    assert str(media_path) not in caplog.text


def test_pcm_decoder_failure_does_not_echo_private_path(playback_app, media_path, decoder_factory, caplog):
    async def fail_read(**_kwargs):
        raise RuntimeError("decoder could not read " + str(media_path))

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            await socket.send_json(open_command(media_path))
            assert (await socket.receive_json())["type"] == "metadata"
            decoder_factory.instances[0].read_credited_frames = fail_read
            await socket.send_json({"type": "credit", "generation": 1, "streamId": 1, "frames": 1})
            error = await socket.receive_json()
            assert error["type"] == "error"
            assert str(media_path) not in str(error)

    asyncio.run(scenario())
    assert str(media_path) not in caplog.text
