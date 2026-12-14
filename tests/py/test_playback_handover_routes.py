"""Play here end to end through the real routes: the taker's press, the holder's socket and its answer."""

import asyncio

import pytest

from music_app.services.playback_references import PlaybackContractError
from tests.py.asgi_testing import decode_json, run_asgi_request_async
from tests.py.asgi_websocket_testing import websocket_session
from tests.py.test_playback_stream_asgi import playback_app  # noqa: F401

HOLDER = "0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70"
TAKER = "6b1f2e0a-9c4d-4e53-8a77-2f0d9e8c1b22"
SOUNDING = {"playbackRef": "sounding", "title": "Old", "artist": "A", "album": "B", "artworkUrl": None}
PLACE = {"ms": 117_600, "durationMs": 195_000}
SAVED = {"track": {**SOUNDING, "playbackRef": "saved"}, "position": {"ms": 5_000, "durationMs": 195_000}}


class Claims:
    """The claim service as the routes use it: one live claim of the holder."""

    replaced: list = []
    started: list = []

    def __init__(self, _config):
        pass

    def acquire(self, actor, *, client_id, client_surface, track, claim_token=None, handoff=None,
                takeover=False, position=None, silences_itself=False, yielded_digest=None, paused=False,
                reference_issued=False):
        # The holder's claim is replaced only over its own token, once it said nothing of it sounds.
        if yielded_digest != b"held":
            raise PlaybackContractError(409)
        Claims.started.append({"client_id": client_id, "yielded_digest": yielded_digest})
        return {"protocol": 1, "claimToken": "taker-token", "expiresAt": "later", "leaseMs": 30_000,
                "playbackState": {"is_playing_here": True}}

    def holder(self, actor):
        return {"account_id": actor.account_id, "library_id": 1, "client_id": HOLDER, "digest": b"held",
                "silent": False, "fresh": False}

    def get(self, actor, client_id, **_kwargs):
        return {"protocol": 1, "is_playing_elsewhere": False}

    def holds(self, holder, token):
        return token == "holder-token" and holder["digest"] == b"held"

    def hand_over(self, actor, *, client_id, client_surface, observed, answer, silences_itself=False, gone=False):
        Claims.replaced.append({"client_id": client_id, "observed": observed, "answer": answer, "gone": gone})
        chosen = answer if answer and answer["track"] else SAVED
        return {"protocol": 1, "claimToken": "taker-token", "confirmed": chosen is not SAVED,
                "track": chosen["track"], "position": chosen["position"], "path": "opened-as-the-browse-names-it"}


@pytest.fixture
def handover_app(playback_app, monkeypatch):  # noqa: F811
    from music_app.routes import playback_control_asgi, playback_stream_asgi

    async def no_scrobbling(_request):
        return {}

    Claims.replaced = []
    Claims.started = []
    monkeypatch.setattr(playback_control_asgi, "PostgresPlaybackClaims", Claims)
    monkeypatch.setattr(playback_control_asgi, "_scrobbling_status", no_scrobbling)
    monkeypatch.setattr(playback_control_asgi, "HANDOVER_ANSWER_SECONDS", 0.8)
    assert playback_stream_asgi
    return playback_app


def press(app, *, stays_connected=True):
    return run_asgi_request_async(app, "PUT", "/playback/state", json_body={
        "protocol": 1, "state": "playing", "clientId": TAKER, "clientSurface": "private_web",
        "takeover": True, "confirm": True,
    }, stays_connected=stays_connected)


def test_play_here_starts_where_the_holder_says_not_where_it_last_saved(handover_app):
    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            pressing = asyncio.create_task(press(handover_app))
            asked = await holder.receive_json()
            assert set(asked) == {"type", "requestId"} and asked["type"] == "handover"
            await holder.send_json({"type": "handover-wanted", "requestId": asked["requestId"]})
            assert await holder.receive_json() == {"type": "handover-stop", "requestId": asked["requestId"]}
            await holder.send_json({"type": "handover-answer", "requestId": asked["requestId"],
                                    "claimToken": "holder-token", "track": SOUNDING, "position": PLACE})
            status, _, body = await pressing
            assert status == 200
            answer = decode_json(body)
            assert (answer["confirmed"], answer["track"], answer["position"]) == (True, SOUNDING, PLACE)
            assert answer["previousClientId"] == HOLDER, "whom the taker may silence in its own browser"
            assert Claims.replaced[0]["observed"]["digest"] == b"held"
            assert await holder.receive_json() == {"type": "handover-done", "requestId": asked["requestId"],
                                                   "takenOver": True}

    asyncio.run(scenario())


# Hosted FTC-PLAYBACK-TAKEOVER-006 under full CPU load: Play here was read after the browser had stopped
# waiting; its late grant silenced the holder for a taker that never sounded.
def test_a_play_here_whose_browser_stopped_waiting_is_refused_and_the_holder_plays_on(handover_app):
    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            pressing = asyncio.create_task(press(handover_app, stays_connected=False))
            asked = await holder.receive_json()
            await holder.send_json({"type": "handover-wanted", "requestId": asked["requestId"]})
            assert await holder.receive_json() == {"type": "handover-stop", "requestId": asked["requestId"]}
            await holder.send_json({"type": "handover-answer", "requestId": asked["requestId"],
                                    "claimToken": "holder-token", "track": SOUNDING, "position": PLACE})
            status, _, _ = await pressing
            assert status == 409
            assert Claims.replaced == []
            assert await holder.receive_json() == {"type": "handover-done", "requestId": asked["requestId"],
                                                   "takenOver": False}

    asyncio.run(scenario())


# PR Gates 48780667851 and 48802778387, Python 3/5: on a loaded runner the server read the browser's going later
# than its last short look for it, and Play here still took the claim (200 for 409). Here the going reaches the
# server after that look would give up, but before the holder answers.
def test_a_play_here_whose_going_reaches_the_server_late_is_still_refused(handover_app):
    from music_app.routes import playback_control_asgi

    read_late = playback_control_asgi.CLIENT_LEFT_READ_SECONDS + 0.03

    async def scenario():
        going_read = asyncio.Event()

        async def leaving():
            await asyncio.sleep(read_late)
            going_read.set()

        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            pressing = asyncio.create_task(run_asgi_request_async(handover_app, "PUT", "/playback/state", json_body={
                "protocol": 1, "state": "playing", "clientId": TAKER, "clientSurface": "private_web",
                "takeover": True, "confirm": True,
            }, leaving=leaving))
            asked = await holder.receive_json()
            await holder.send_json({"type": "handover-wanted", "requestId": asked["requestId"]})
            assert await holder.receive_json() == {"type": "handover-stop", "requestId": asked["requestId"]}
            # The holder answers once the server has read that the browser left, or after a bounded wait when
            # the server has not looked for it yet.
            try:
                await asyncio.wait_for(going_read.wait(), 0.3)
            except asyncio.TimeoutError:
                pass
            await holder.send_json({"type": "handover-answer", "requestId": asked["requestId"],
                                    "claimToken": "holder-token", "track": SOUNDING, "position": PLACE})
            status, _, _ = await pressing
            assert status == 409
            assert Claims.replaced == []
            assert await holder.receive_json() == {"type": "handover-done", "requestId": asked["requestId"],
                                                   "takenOver": False}

    asyncio.run(scenario())


def test_a_disconnect_that_came_during_the_ask_is_seen_however_slow_its_read(handover_app, monkeypatch):
    # The disconnect arrives while the holder is asked. A read begun only at the check, through the
    # @app.middleware("http") layers, outlasted its window on a loaded loop and the press was granted (200).
    # A window of 0 makes every read slower than its window: only a read begun earlier can see the disconnect.
    from music_app.routes import playback_control_asgi

    monkeypatch.setattr(playback_control_asgi, "CLIENT_LEFT_READ_SECONDS", 0)
    test_a_play_here_whose_browser_stopped_waiting_is_refused_and_the_holder_plays_on(handover_app)


def test_play_here_with_no_socket_of_the_holder_takes_over_at_once_at_the_saved_place(handover_app, monkeypatch):
    # A dead or unreachable device blocks nobody: its song goes on here from where it last said.
    from music_app.routes import playback_control_asgi

    monkeypatch.setattr(playback_control_asgi, "HANDOVER_ANSWER_SECONDS", 30)

    async def scenario():
        status, _, body = await asyncio.wait_for(press(handover_app), 5)
        assert status == 200
        assert decode_json(body)["position"] == SAVED["position"]
        assert [entry["gone"] for entry in Claims.replaced] == [True]

    asyncio.run(scenario())


def test_an_answer_with_another_token_is_no_proof(handover_app):
    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            pressing = asyncio.create_task(press(handover_app))
            asked = await holder.receive_json()
            await holder.send_json({"type": "handover-answer", "requestId": asked["requestId"],
                                    "claimToken": "stale", "track": SOUNDING, "position": PLACE})
            status, _, _ = await pressing
            assert status == 409
            assert Claims.replaced == []

    asyncio.run(scenario())


def test_a_holder_that_says_nothing_is_gone_taken_over_and_told_so(handover_app):
    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            pressing = asyncio.create_task(press(handover_app))
            asked = await holder.receive_json()
            status, _, _ = await pressing
            assert status == 200
            assert [entry["gone"] for entry in Claims.replaced] == [True]
            assert await holder.receive_json() == {"type": "handover-done", "requestId": asked["requestId"],
                                                   "takenOver": True}

    asyncio.run(scenario())


def test_a_page_that_said_it_left_gives_way_without_being_asked(handover_app, monkeypatch):
    def left(self, actor):
        return {"account_id": actor.account_id, "library_id": 1, "client_id": HOLDER, "digest": b"held", "silent": True,
                "fresh": False}

    monkeypatch.setattr(Claims, "holder", left)

    async def scenario():
        status, _, body = await press(handover_app)
        assert status == 200
        assert decode_json(body)["position"] == SAVED["position"]

    asyncio.run(scenario())


def test_a_holder_with_nothing_sounding_gives_way_at_the_saved_place(handover_app):
    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            pressing = asyncio.create_task(press(handover_app))
            asked = await holder.receive_json()
            await holder.send_json({"type": "handover-silent", "requestId": asked["requestId"]})
            status, _, body = await pressing
            assert status == 200
            assert (decode_json(body)["confirmed"], decode_json(body)["position"]) == (False, SAVED["position"])

    asyncio.run(scenario())


def test_a_claim_taken_by_a_third_client_meanwhile_is_refused(handover_app, monkeypatch):
    def lost(self, *_args, **_kwargs):
        raise PlaybackContractError(409)

    monkeypatch.setattr(Claims, "hand_over", lost)

    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            pressing = asyncio.create_task(press(handover_app))
            asked = await holder.receive_json()
            await holder.send_json({"type": "handover-answer", "requestId": asked["requestId"],
                                    "claimToken": "holder-token", "track": SOUNDING, "position": PLACE})
            status, _, _ = await pressing
            assert status == 409

    asyncio.run(scenario())


def test_a_socket_naming_no_valid_client_still_plays_and_is_never_asked(handover_app):
    async def scenario():
        async with websocket_session(handover_app, "/playback/pcm?client_id=not-a-uuid") as socket:
            assert socket.accepted
            status, _, _ = await press(handover_app)
            assert status == 200, "the holder has no socket of its own: it is gone"

    asyncio.run(scenario())


def test_play_here_on_a_tab_that_just_paused_starts_at_its_paused_place(handover_app, monkeypatch):
    def nobody(self, actor):
        return {"account_id": actor.account_id, "library_id": 1, "client_id": None, "digest": None, "silent": False,
                "fresh": False}

    def release(self, actor, *, client_id, claim_token):
        return {"account_id": actor.account_id, "library_id": 1, "client_id": client_id, "digest": b"held"}

    monkeypatch.setattr(Claims, "holder", nobody)
    monkeypatch.setattr(Claims, "release", release, raising=False)

    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            status, _, _ = await run_asgi_request_async(handover_app, "DELETE", "/playback/state", json_body={
                "protocol": 1, "clientId": HOLDER, "claimToken": "holder-token"})
            assert status == 200
            pressing = asyncio.create_task(press(handover_app))
            asked = await holder.receive_json()
            await holder.send_json({"type": "handover-answer", "requestId": asked["requestId"],
                                    "claimToken": "holder-token", "track": SOUNDING, "position": PLACE})
            status, _, body = await pressing
            assert status == 200
            answer = decode_json(body)
            assert (answer["confirmed"], answer["position"]) == (True, PLACE)
            assert Claims.replaced[0]["observed"]["client_id"] == HOLDER

    asyncio.run(scenario())


def test_a_malformed_press_is_refused_before_the_playing_tab_is_asked_to_stop(handover_app):
    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            status, _, _ = await run_asgi_request_async(handover_app, "PUT", "/playback/state", json_body={
                "protocol": 1, "state": "playing", "clientId": "not-a-uuid", "clientSurface": "private_web",
                "takeover": True, "confirm": True,
            })
            assert status == 400
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(holder.receive_json(), 0.2)

    asyncio.run(scenario())


# The shortened wait. One request, and Last.fm is looked up afterwards.
@pytest.fixture
def claim_app(handover_app, monkeypatch):
    from types import SimpleNamespace

    from music_app.routes import playback_control_asgi as routes

    from music_app.services import postgres_connections

    seen = SimpleNamespace(acquired=[], issued=[], prepared=[], looked_up=[], lanes=[], app=handover_app)

    class References:
        def __init__(self, _config):
            pass

        def issue_batch(self, _actor, tracks, *, on_media):
            seen.issued.append(tracks)
            seen.lanes.append(("issue", postgres_connections._playback.get()))
            on_media("media")
            return {"protocol": 1, "expiresAt": "2099-01-01T00:00:00+00:00",
                    "tracks": [{"clientKey": tracks[0]["clientKey"], "playbackRef": "issued", "sampleRate": 44_100,
                                "resumeToken": "resume"}]}

    async def scrobbling(_request):
        seen.looked_up.append(True)
        return {"scrobbling": {"available": True}}

    def acquire(self, _actor, **kwargs):
        seen.acquired.append(kwargs)
        seen.lanes.append(("acquire", postgres_connections._playback.get()))
        return {"protocol": 1, "claimToken": "taker-token"}

    monkeypatch.setattr(Claims, "acquire", acquire, raising=False)
    monkeypatch.setattr(routes, "PlaybackReferenceService", References)
    monkeypatch.setattr(routes, "_scrobbling_status", scrobbling)
    monkeypatch.setattr(routes, "_prepare_streams", seen.prepared.extend)
    return seen


def claim(seen, track, **fields):
    async def scenario():
        status, _, body = await run_asgi_request_async(seen.app, "PUT", "/playback/state", json_body={
            "protocol": 1, "state": "playing", "clientId": TAKER, "clientSurface": "private_web", "track": track,
            **fields})
        return status, decode_json(body) if status == 200 else None

    return asyncio.run(scenario())


NAMED_BY_PATH = {"path": "as-the-browse-names-it", "title": "Old", "artist": "A", "album": "B", "artworkUrl": None}


def test_a_start_claims_in_one_request_and_is_answered_before_lastfm_is_looked_up(claim_app):
    status, answer = claim(claim_app, NAMED_BY_PATH, silencesItself=True)

    assert status == 200
    claimed = claim_app.acquired[0]
    assert claimed["track"] == {**SOUNDING, "playbackRef": "issued"}, "no path is stored"
    assert claimed["silences_itself"] is True
    assert (answer["playbackRef"], answer["referenceExpiresAt"]) == ("issued", "2099-01-01T00:00:00+00:00")
    assert answer["resumeToken"] == "resume", "the saved player names the song by it from the start (FTC-PLAYER-015)"
    assert claim_app.prepared == ["media"], "its stream is prepared as by the reference request"
    assert claim_app.looked_up == []
    assert "scrobbling" not in answer, "not said, so writes use their own answer until the renewal says"


def test_a_start_issues_and_claims_in_one_playback_lane_call_and_names_the_rate(claim_app):
    # Sandbox1, 2026-12-08: a start waited on the shared thread and connection pools behind
    # cover look-ups and browse work; its reference and claim now run once, on playback's lane.
    status, answer = claim(claim_app, NAMED_BY_PATH)

    assert status == 200
    assert claim_app.lanes == [("issue", True), ("acquire", True)]
    assert claim_app.acquired[0]["reference_issued"] is True, "the claim does not read the row again"
    assert answer["sampleRate"] == 44_100, "its stream opens at its own rate the first time"


def test_a_renewal_never_waits_for_a_slow_lastfm_lookup(claim_app, monkeypatch):
    import time

    from music_app.routes import playback_control_asgi as routes

    async def slow_scrobbling(_request):
        await asyncio.sleep(2)
        return {"scrobbling": {"available": True}}

    monkeypatch.setattr(routes, "_scrobbling_status", slow_scrobbling)
    started = time.perf_counter()
    status, answer = claim(claim_app, SOUNDING, claimToken="held")

    assert status == 200
    assert time.perf_counter() - started < 0.5, "Sandbox1 renewals took 1.2 s behind a 0.5-0.9 s lookup"
    assert "scrobbling" not in answer, "a late lookup says nothing; listen writes use the server's own answer"


def test_a_renewal_looks_lastfm_up_and_issues_nothing_for_a_reference_it_has(claim_app):
    status, answer = claim(claim_app, SOUNDING, claimToken="held")

    assert status == 200
    assert answer["scrobbling"] == {"available": True}
    assert claim_app.issued == []
    assert claim_app.acquired[0]["silences_itself"] is False, "an old page makes no promise"


def test_a_renewal_kept_through_a_pause_says_so_with_the_shared_contracts_state(claim_app):
    import json
    from pathlib import Path

    contract = json.loads((Path(__file__).parents[1] / "fixtures" / "playback-handover-yield-v1.json").read_text())
    status, _ = claim(claim_app, SOUNDING, claimToken="held", state=contract["pausedRenewalState"])

    assert status == 200
    assert claim_app.acquired[0]["paused"] is True
    assert claim(claim_app, SOUNDING, claimToken="held")[0] == 200
    assert claim_app.acquired[1]["paused"] is False


def test_only_a_browser_names_its_song_by_a_path(claim_app):
    status, _ = claim(claim_app, NAMED_BY_PATH, clientSurface="mobile")

    assert status == 400
    assert claim_app.issued == [] and claim_app.acquired == []


def test_a_confirmed_play_here_is_answered_before_lastfm_is_looked_up(claim_app):
    async def scenario():
        async with websocket_session(claim_app.app, f"/playback/pcm?client_id={HOLDER}") as holder:
            pressing = asyncio.create_task(press(claim_app.app))
            asked = await holder.receive_json()
            await holder.send_json({"type": "handover-answer", "requestId": asked["requestId"],
                                    "claimToken": "holder-token", "track": SOUNDING, "position": PLACE})
            status, _, _ = await pressing
            assert status == 200
            assert claim_app.looked_up == []

    asyncio.run(scenario())


def test_a_malformed_promise_is_refused_before_the_playing_tab_is_asked_to_stop(handover_app):
    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as holder:
            status, _, _ = await run_asgi_request_async(handover_app, "PUT", "/playback/state", json_body={
                "protocol": 1, "state": "playing", "clientId": TAKER, "clientSurface": "private_web",
                "takeover": True, "confirm": True, "silencesItself": "yes",
            })
            assert status == 400
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(holder.receive_json(), 0.2)

    asyncio.run(scenario())


# A holder that paused keeps its claim a few seconds so its own Play sounds at once. A plain press on another
# device meanwhile asks it over its socket, and starts within that round trip only on its word of silence.
def start_song(app):
    return run_asgi_request_async(app, "PUT", "/playback/state", json_body={
        "protocol": 1, "state": "playing", "clientId": TAKER, "clientSurface": "private_web",
        "track": {**SOUNDING, "playbackRef": "pressed"}, "silencesItself": True,
    })


def test_a_press_while_another_client_is_paused_starts_on_its_word_that_nothing_sounds(handover_app):
    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}&yields=1") as holder:
            pressing = asyncio.create_task(start_song(handover_app))
            asked = await holder.receive_json()
            assert set(asked) == {"type", "requestId"} and asked["type"] == "handover-yield"
            await holder.send_json({"type": "handover-silent", "requestId": asked["requestId"]})
            status, _, body = await pressing
            assert (status, decode_json(body)["claimToken"]) == (200, "taker-token")
            assert Claims.started == [{"client_id": TAKER, "yielded_digest": b"held"}], "over that holder only"
            assert Claims.replaced == [], "the press starts its own song: nothing is taken over"
            assert await holder.receive_json() == {"type": "handover-done", "requestId": asked["requestId"],
                                                   "takenOver": True}

    asyncio.run(scenario())


def test_a_press_while_another_client_plays_is_refused_as_soon_as_it_declines(handover_app, monkeypatch):
    from music_app.routes import playback_control_asgi

    monkeypatch.setattr(playback_control_asgi, "YIELD_ANSWER_SECONDS", 30)

    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}&yields=1") as holder:
            pressing = asyncio.create_task(start_song(handover_app))
            asked = await holder.receive_json()
            await holder.send_json({"type": "handover-declined", "requestId": asked["requestId"]})
            status, _, _ = await asyncio.wait_for(pressing, 5)
            assert status == 409
            assert Claims.started == []
            assert await holder.receive_json() == {"type": "handover-done", "requestId": asked["requestId"],
                                                   "takenOver": False}

    asyncio.run(scenario())


def test_an_older_app_that_does_not_know_the_question_is_never_taken_as_silent(handover_app, monkeypatch):
    # An installed app of an older build does not know the question and is never asked: refused as before.
    from music_app.routes import playback_control_asgi

    monkeypatch.setattr(playback_control_asgi, "YIELD_ANSWER_SECONDS", 30)

    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}") as old_app:
            status, _, _ = await asyncio.wait_for(start_song(handover_app), 5)
            assert status == 409
            assert old_app._outgoing.empty(), "asked nothing"
        assert Claims.started == []

    asyncio.run(scenario())


def test_a_holder_with_no_socket_is_gone_and_a_press_starts_at_once(handover_app, monkeypatch):
    # A dead or unreachable device blocks nobody.
    from music_app.routes import playback_control_asgi

    monkeypatch.setattr(playback_control_asgi, "YIELD_ANSWER_SECONDS", 30)

    async def scenario():
        status, _, _ = await asyncio.wait_for(start_song(handover_app), 5)
        assert status == 200
        assert len(Claims.started) == 1

    asyncio.run(scenario())


def test_a_holder_that_says_nothing_in_time_is_gone_and_the_press_starts(handover_app, monkeypatch):
    from music_app.routes import playback_control_asgi

    monkeypatch.setattr(playback_control_asgi, "YIELD_ANSWER_SECONDS", 0.2)

    async def scenario():
        async with websocket_session(handover_app, f"/playback/pcm?client_id={HOLDER}&yields=1") as holder:
            pressing = asyncio.create_task(start_song(handover_app))
            asked = await holder.receive_json()
            assert asked["type"] == "handover-yield"
            status, _, _ = await pressing
            assert status == 200
            assert len(Claims.started) == 1

    asyncio.run(scenario())


def test_a_holder_that_has_just_claimed_is_not_gone_while_its_socket_opens(handover_app, monkeypatch):
    # Play here elsewhere has just handed it the claim: a press here must not start over it.
    from music_app.routes import playback_control_asgi

    monkeypatch.setattr(playback_control_asgi, "YIELD_ANSWER_SECONDS", 30)
    monkeypatch.setattr(Claims, "holder", lambda self, actor: {"account_id": actor.account_id, "library_id": 1,
                        "client_id": HOLDER, "digest": b"held", "silent": False, "fresh": True})

    async def scenario():
        status, _, _ = await asyncio.wait_for(start_song(handover_app), 5)
        assert status == 409
        assert Claims.started == []
        status, _, _ = await asyncio.wait_for(press(handover_app), 5)
        assert status == 409
        assert Claims.replaced == []

    asyncio.run(scenario())
