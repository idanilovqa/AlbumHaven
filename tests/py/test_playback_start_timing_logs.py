"""Each playback start step logs one path-free timing line, so a slow first sound can be located."""

import asyncio
import re

import pytest

from music_app.routes import playback_control_asgi, playback_stream_asgi
from tests.py.asgi_testing import run_asgi_request
from tests.py.asgi_websocket_testing import websocket_session
from tests.py.test_playback_stream_asgi import (  # noqa: F401 - pytest fixtures
    decoder_factory,
    media_path,
    open_command,
    opening_with,
    open_stream,
    playback_app,
)

STREAM_LOGGER = "music_app.routes.playback_stream_asgi"
CONTROL_LOGGER = "music_app.routes.playback_control_asgi"
STREAM_OPEN_LINE = re.compile(
    r"Playback stream open generation=(?P<generation>\d+) stream=(?P<stream>\d+) role=(?P<role>\w+) "
    r"decoder=(?P<decoder>[\w-]+) outcome=(?P<outcome>\w+) resolve_ms=(?P<resolve>\d+|-) "
    r"decoder_start_ms=(?P<decoder_start>\d+|-) first_credit_ms=(?P<first_credit>\d+|-) "
    r"first_decoded_ms=(?P<first_decoded>\d+|-) first_sent_ms=(?P<first_sent>\d+|-)$"
)


def stream_open_lines(caplog):
    lines = [record.getMessage() for record in caplog.records if record.name == STREAM_LOGGER]
    return [match.groupdict() for line in lines if (match := STREAM_OPEN_LINE.match(line))]


def control_lines(caplog, step):
    return [record.getMessage() for record in caplog.records
            if record.name == CONTROL_LOGGER and record.getMessage().startswith(f"Playback {step} timing ")]


def test_a_stream_open_logs_each_milestone_once_when_its_first_frame_is_sent(
    playback_app, media_path, decoder_factory, caplog,
):
    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            with caplog.at_level("INFO", logger=STREAM_LOGGER):
                await open_stream(socket, media_path)
                await socket.send_json({"type": "credit", "generation": 1, "streamId": 1, "frames": 3})
                for _ in range(3):
                    assert (await socket.receive_bytes())[:4] == b"AHPC"

    asyncio.run(scenario())

    [line] = stream_open_lines(caplog)
    assert line["generation"] == "1" and line["stream"] == "1" and line["role"] == "current"
    assert line["decoder"] == "encoded-flac"
    assert line["outcome"] == "first_frame"
    milestones = [int(line[key]) for key in ("resolve", "decoder_start", "first_credit", "first_decoded", "first_sent")]
    assert milestones == sorted(milestones)
    assert str(media_path) not in caplog.text
    assert media_path.name not in caplog.text


def test_a_refused_rate_logs_how_long_the_decoder_took_to_say_so(playback_app, media_path, monkeypatch, caplog):
    async def refuse(_command):
        raise playback_stream_asgi.SampleRateMismatch(48_000)

    monkeypatch.setattr(playback_stream_asgi, "open_encoded_stream", opening_with(refuse))

    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            with caplog.at_level("INFO", logger=STREAM_LOGGER):
                await socket.send_json(open_command(media_path, sampleRate=44_100))
                assert (await socket.receive_json())["type"] == "rate-mismatch"

    asyncio.run(scenario())

    [line] = stream_open_lines(caplog)
    assert line["outcome"] == "rate_mismatch"
    assert line["decoder"] == "-"
    assert line["decoder_start"] != "-"
    assert (line["first_credit"], line["first_decoded"], line["first_sent"]) == ("-", "-", "-")


def test_a_stream_closed_before_its_first_frame_logs_how_far_it_got(
    playback_app, media_path, decoder_factory, caplog,
):
    async def scenario():
        async with websocket_session(playback_app, "/playback/pcm") as socket:
            with caplog.at_level("INFO", logger=STREAM_LOGGER):
                await open_stream(socket, media_path)
                await socket.send_json({"type": "close", "generation": 1, "streamId": 1, "reason": "replacement"})
                # Controls are handled in order, so this answer follows the close.
                await socket.send_json({"type": "probe", "requestId": 1, "path": ""})
                assert await socket.receive_close() == 4404

    asyncio.run(scenario())

    [line] = stream_open_lines(caplog)
    assert line["outcome"] == "closed"
    assert line["decoder_start"] != "-"
    # The server grants a stream its first credit as it opens; nothing was sent.
    assert line["first_credit"] != "-"
    assert line["first_sent"] == "-"


def test_a_first_claim_logs_its_time_and_a_fast_heartbeat_logs_nothing(playback_app, monkeypatch, caplog):
    class Claims:
        def __init__(self, _config):
            pass

        def acquire(self, _actor, **_kwargs):
            return {"protocol": 1, "claimToken": "c" * 43}

    async def no_scrobbling(_request):
        return {}

    monkeypatch.setattr(playback_control_asgi, "PostgresPlaybackClaims", Claims)
    monkeypatch.setattr(playback_control_asgi, "_scrobbling_status", no_scrobbling)
    body = {"protocol": 1, "clientId": "11111111-1111-4111-8111-111111111111", "state": "playing",
            "track": {"playbackRef": "opaque-reference"}}

    with caplog.at_level("INFO", logger=CONTROL_LOGGER):
        status, _, _ = run_asgi_request(playback_app, "PUT", "/playback/state", json_body=body)
        assert status == 200
        status, _, _ = run_asgi_request(playback_app, "PUT", "/playback/state",
                                        json_body={**body, "claimToken": "p" * 43})
        assert status == 200

    [line] = control_lines(caplog, "claim")
    # A start does not wait for the Last.fm lookup: the renewal says it.
    assert re.fullmatch(r"Playback claim timing status=200 elapsed_ms=\d+ renew=False scrobbling_ms=-", line)
    assert "c" * 43 not in caplog.text and "p" * 43 not in caplog.text
    assert "opaque-reference" not in caplog.text


@pytest.mark.parametrize("prepare,tokens_only", [(None, False), (True, False), (False, True)])
def test_only_a_player_that_keeps_songs_asks_for_tokens_of_unreachable_ones(playback_app, monkeypatch, prepare, tokens_only):
    asked = []

    class References:
        def __init__(self, _config):
            pass

        def issue_batch(self, _actor, _tracks, *, on_media, **options):
            asked.append(options.get("tokens_only", False))
            return {"protocol": 1, "tracks": []}

    monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService", References)
    body = {"protocol": 1, "tracks": [{"clientKey": "a", "path": "/private/library/song.flac"}],
            **({} if prepare is None else {"prepare": prepare})}
    assert run_asgi_request(playback_app, "POST", "/playback/refs", json_body=body)[0] == 200
    assert asked == [tokens_only]


def test_reference_batches_log_their_time_and_size_without_naming_a_track(playback_app, monkeypatch, caplog):
    from music_app.services.playback_references import PlaybackContractError

    class References:
        def __init__(self, _config):
            pass

        def issue_batch(self, _actor, tracks, on_media=None):
            if any(track.get("cueSegmentRef") == "gone-cue-track" for track in tracks):
                raise PlaybackContractError(404)
            return {"protocol": 1, "tracks": [{"clientKey": track["clientKey"], "playbackRef": "r", "resumeToken": "t"} for track in tracks]}

    monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService", References)
    track = {"clientKey": "queue-item", "path": "/private/library/song.flac"}
    cue_track = {"clientKey": "cue-item", "cueSegmentRef": "cue-track-key"}

    with caplog.at_level("INFO", logger=CONTROL_LOGGER):
        status, _, _ = run_asgi_request(playback_app, "POST", "/playback/refs",
                                        json_body={"protocol": 1, "tracks": [track, cue_track]})
        assert status == 200
        status, _, _ = run_asgi_request(playback_app, "POST", "/playback/refs", json_body={"protocol": 1, "tracks": []})
        assert status == 400
        # Sandbox1, 2026-12-09: a refusal (404) whose line could not say whether a CUE track was asked for.
        status, _, _ = run_asgi_request(playback_app, "POST", "/playback/refs", json_body={
            "protocol": 1, "tracks": [{"clientKey": "cue-item", "cueSegmentRef": "gone-cue-track"}]})
        assert status == 404

    issued, refused, missing = control_lines(caplog, "refs")
    assert re.fullmatch(r"Playback refs timing status=200 elapsed_ms=\d+ tracks=2 cue_tracks=1", issued)
    assert re.fullmatch(r"Playback refs timing status=400 elapsed_ms=\d+ tracks=- cue_tracks=-", refused)
    assert re.fullmatch(r"Playback refs timing status=404 elapsed_ms=\d+ tracks=1 cue_tracks=1", missing)
    assert "cue-track-key" not in caplog.text and "gone-cue-track" not in caplog.text
    assert "/private/library" not in caplog.text


ARTWORK_LINE = (
    r"Playback artwork timing status={status} elapsed_ms=\d+ lookup_wait_ms={n} lookup_ms={n} "
    r"image_wait_ms={image} read_ms={image} scale_ms={image}"
)


def artwork_references(cover):
    from music_app.services.playback_references import PlaybackContractError

    class References:
        def __init__(self, _config):
            pass

        def resolve_artwork(self, _actor, _token):
            if cover is None:
                raise PlaybackContractError(404)
            return cover

    return References


def test_a_slow_artwork_answer_logs_where_its_time_went_and_names_nothing(playback_app, tmp_path, monkeypatch, caplog):
    from PIL import Image

    cover = tmp_path / "made-up-album" / "cover.png"
    cover.parent.mkdir()
    Image.new("RGB", (1000, 600)).save(cover)
    monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService", artwork_references(cover))
    monkeypatch.setattr(playback_control_asgi, "_QUIET_STEP_LOG_MS", 0)

    with caplog.at_level("INFO", logger=CONTROL_LOGGER):
        status, headers, body = run_asgi_request(playback_app, "GET", "/playback/artwork/secret.token")
        assert status == 200 and headers["content-type"] == "image/jpeg" and body
        monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService", artwork_references(None))
        assert run_asgi_request(playback_app, "GET", "/playback/artwork/secret.token")[0] == 404

    answered, refused = control_lines(caplog, "artwork")
    assert re.fullmatch(ARTWORK_LINE.format(status=200, n=r"\d+", image=r"\d+"), answered)
    assert re.fullmatch(ARTWORK_LINE.format(status=404, n=r"\d+", image="-"), refused)
    assert "secret" not in caplog.text and "made-up-album" not in caplog.text


def test_an_artwork_look_up_that_fails_slowly_is_logged_as_a_failure(playback_app, monkeypatch, caplog):
    class References:
        def __init__(self, _config):
            pass

        def resolve_artwork(self, _actor, _token):
            raise RuntimeError("made up")

    monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService", References)
    monkeypatch.setattr(playback_control_asgi, "_QUIET_STEP_LOG_MS", 0)
    with caplog.at_level("INFO", logger=CONTROL_LOGGER):
        try:
            run_asgi_request(playback_app, "GET", "/playback/artwork/secret.token")
        except RuntimeError:
            pass  # the test client may pass an unhandled failure on

    [line] = control_lines(caplog, "artwork")
    assert re.fullmatch(ARTWORK_LINE.format(status=500, n=r"\d+", image="-"), line)


@pytest.mark.parametrize("failing, read_ms, scale_ms", [("read_artwork", "[0-9]+", "-"), ("scaled_artwork", "[0-9]+", "[0-9]+")])
def test_an_artwork_step_that_fails_slowly_is_named(playback_app, monkeypatch, caplog, failing, read_ms, scale_ms):
    class References:
        def __init__(self, _config):
            pass

        def resolve_artwork(self, _actor, _token):
            return "made-up-cover"

    def fail(*_args, **_kwargs):
        raise playback_control_asgi.HTTPException(404, "made up")

    monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService", References)
    monkeypatch.setattr(playback_control_asgi, "read_artwork", lambda _path: b"picture")
    monkeypatch.setattr(playback_control_asgi, failing, fail)
    monkeypatch.setattr(playback_control_asgi, "_QUIET_STEP_LOG_MS", 0)
    with caplog.at_level("INFO", logger=CONTROL_LOGGER):
        run_asgi_request(playback_app, "GET", "/playback/artwork/secret.token")

    [line] = control_lines(caplog, "artwork")
    assert re.search(f" read_ms={read_ms} scale_ms={scale_ms}$", line)


def test_an_artwork_answer_within_the_limit_logs_nothing(playback_app, tmp_path, monkeypatch, caplog):
    from PIL import Image

    cover = tmp_path / "cover.png"
    Image.new("RGB", (10, 10)).save(cover)
    monkeypatch.setattr(playback_control_asgi, "PlaybackReferenceService", artwork_references(cover))
    # A first image load or a busy computer must not decide this test.
    monkeypatch.setattr(playback_control_asgi, "_QUIET_STEP_LOG_MS", 60_000)

    with caplog.at_level("INFO", logger=CONTROL_LOGGER):
        assert run_asgi_request(playback_app, "GET", "/playback/artwork/secret.token")[0] == 200

    assert control_lines(caplog, "artwork") == []
