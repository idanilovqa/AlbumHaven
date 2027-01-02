from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs
import xml.etree.ElementTree as ET

import pytest

from music_app.services import lastfm
from music_app.services.lastfm import LastfmError, LastfmSession


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_missing_server_credentials_are_safe_to_retry_after_configuration_repair(
    allow_lastfm_loopback_transport,
):
    with pytest.raises(LastfmError) as caught:
        lastfm._post_lastfm({}, "track.scrobble", {})

    assert caught.value.retryable is True
    assert caught.value.error_kind == "configuration_error"


@pytest.fixture
def fixture_owned_lastfm_provider():
    responses: list[tuple[int, bytes]] = []
    requests: list[dict[str, list[str]]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - stdlib handler API
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            requests.append(parse_qs(body.decode("utf-8")))
            status, response, *headers = responses.pop(0)
            self.send_response(status)
            self.send_header("Content-Type", "application/xml")
            for name, value in (headers[0] if headers else {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, _format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    provider = {
        "api_root": f"http://127.0.0.1:{server.server_port}/2.0/",
        "api_key": "fixture-api-key",
        "api_secret": "fixture-api-secret",
        "responses": responses,
        "requests": requests,
    }
    try:
        yield provider
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _config(api_root: str) -> dict[str, object]:
    return {
        "LASTFM_API_KEY": "fake-key",
        "LASTFM_API_SECRET": "fake-secret",
        "LASTFM_API_ROOT": api_root,
    }


def _payload() -> dict[str, object]:
    return {"artist": "Artist", "track": "Song", "timestamp": 12345}


@pytest.mark.parametrize("place, names", [("title", ("Band", "Song (feat. Ada)")), ("artist", ("Band feat. Ada", "Song"))])
def test_now_playing_a_scrobble_and_a_batch_name_the_guest_in_the_chosen_place(monkeypatch, place, names):
    sent = []

    def post(_config, method, params):
        sent.append((method, params))
        return ET.fromstring("<lfm><scrobbles accepted='1'><scrobble/></scrobbles></lfm>")

    monkeypatch.setattr(lastfm, "_post_lastfm", post)
    session = LastfmSession("listener", "fake-session", "now", place)
    payload = {"artist": "Band feat. Ada", "track": "Song", "album_artist": "Band", "timestamp": 12345}
    lastfm.update_now_playing({}, payload, session=session)
    lastfm.scrobble_track({}, payload, session=session)
    lastfm.scrobble_tracks({}, [payload], session=session)

    assert [(params.get("artist", params.get("artist[0]")), params.get("track", params.get("track[0]")))
            for _method, params in sent] == [names] * 3
    assert sent[1][1]["albumArtist"] == "Band"


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_scrobble_uses_provider_outcome_and_rejects_status_ok_ignored(
    monkeypatch, fixture_owned_lastfm_provider, allow_lastfm_loopback_transport
):
    response = b"""<lfm status="ok"><scrobbles accepted="0" ignored="1"><scrobble>
        <ignoredmessage code="2">Track was filtered</ignoredmessage>
    </scrobble></scrobbles></lfm>"""
    fixture_owned_lastfm_provider["responses"].append((200, response))
    monkeypatch.setattr(
        lastfm,
        "get_saved_lastfm_session",
        lambda _config: LastfmSession("listener", "fake-session", "now"),
    )
    result = lastfm.scrobble_track(_config(allow_lastfm_loopback_transport), _payload())

    assert result.sent is True
    assert result.succeeded is False
    assert result.outcome == "ignored"
    assert result.accepted == 0
    assert result.ignored == 1
    assert result.ignored_code == 2
    assert fixture_owned_lastfm_provider["requests"][0]["method"] == ["track.scrobble"]


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_scrobble_accepts_only_positive_provider_accepted_count(
    monkeypatch, fixture_owned_lastfm_provider, allow_lastfm_loopback_transport
):
    response = b'<lfm status="ok"><scrobbles accepted="1" ignored="0" /></lfm>'
    fixture_owned_lastfm_provider["responses"].append((200, response))
    monkeypatch.setattr(lastfm, "get_saved_lastfm_session", lambda _config: LastfmSession("listener", "fake-session", "now"))
    result = lastfm.scrobble_track(_config(allow_lastfm_loopback_transport), _payload())

    assert result.succeeded is True
    assert result.accepted == 1


@pytest.mark.parametrize(
    ("code", "retryable", "reauthentication_required", "error_kind"),
    [
        (11, True, False, "provider_error"),
        (16, True, False, "provider_error"),
        (29, True, False, "provider_error"),
        (9, False, True, "provider_error"),
        (4, False, False, "invalid_credentials"),
    ],
)
@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_provider_error_codes_are_preserved_and_classified(
    monkeypatch,
    fixture_owned_lastfm_provider,
    allow_lastfm_loopback_transport,
    code,
    retryable,
    reauthentication_required,
    error_kind,
):
    response = f'<lfm status="failed"><error code="{code}">Provider failure</error></lfm>'.encode()
    fixture_owned_lastfm_provider["responses"].append((200, response))
    monkeypatch.setattr(lastfm, "get_saved_lastfm_session", lambda _config: LastfmSession("listener", "fake-session", "now"))
    with pytest.raises(LastfmError) as caught:
        lastfm.scrobble_track(_config(allow_lastfm_loopback_transport), _payload())

    assert caught.value.code == code
    assert caught.value.retryable is retryable
    assert caught.value.reauthentication_required is reauthentication_required
    assert caught.value.error_kind == error_kind


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_malformed_xml_is_wrapped_as_retryable_provider_error(
    monkeypatch, fixture_owned_lastfm_provider, allow_lastfm_loopback_transport
):
    fixture_owned_lastfm_provider["responses"].append((200, b"<lfm"))
    monkeypatch.setattr(lastfm, "get_saved_lastfm_session", lambda _config: LastfmSession("listener", "fake-session", "now"))
    with pytest.raises(LastfmError) as caught:
        lastfm.scrobble_track(_config(allow_lastfm_loopback_transport), _payload())

    assert caught.value.retryable is True
    assert caught.value.error_kind == "malformed_response"
    assert "Malformed XML" in str(caught.value)


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_a_character_no_xml_may_hold_does_not_lose_the_answer(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport
):
    fixture_owned_lastfm_provider["responses"].append(
        (200, b'<lfm status="ok"><track><name>Evening\x02 Lan\tterns\xef\xbf\xbe</name></track></lfm>'))
    answer = lastfm._post_lastfm(_config(allow_lastfm_loopback_transport), "track.getInfo", {"track": "Evening"})
    assert answer.findtext("track/name") == "Evening Lan\tterns"


@pytest.mark.parametrize(
    ("status", "body", "retryable"),
    [
        (400, b"", False),
        (401, b"not xml", False),
        (429, b"", True),
        (501, b"", False),
        (502, b"not xml", True),
        (503, b"", True),
        (504, b"not xml", True),
    ],
)
@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_http_error_without_provider_code_uses_bounded_status_retry_policy(
    monkeypatch,
    fixture_owned_lastfm_provider,
    allow_lastfm_loopback_transport,
    status,
    body,
    retryable,
):
    fixture_owned_lastfm_provider["responses"].append((status, body))
    monkeypatch.setattr(lastfm, "get_saved_lastfm_session", lambda _config: LastfmSession("listener", "fake-session", "now"))

    with pytest.raises(LastfmError) as caught:
        lastfm.scrobble_track(_config(allow_lastfm_loopback_transport), _payload())

    assert caught.value.retryable is retryable
    if body:
        assert caught.value.error_kind == "malformed_response"
        assert "Malformed XML response from Last.fm" in str(caught.value)
    else:
        assert f"HTTP {status}" in str(caught.value)


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_http_error_preserves_well_formed_provider_code_classification(
    monkeypatch, fixture_owned_lastfm_provider, allow_lastfm_loopback_transport
):
    fixture_owned_lastfm_provider["responses"].append(
        (503, b'<lfm status="failed"><error code="4">Invalid credentials</error></lfm>')
    )
    monkeypatch.setattr(lastfm, "get_saved_lastfm_session", lambda _config: LastfmSession("listener", "fake-session", "now"))

    with pytest.raises(LastfmError) as caught:
        lastfm.scrobble_track(_config(allow_lastfm_loopback_transport), _payload())

    assert caught.value.code == 4
    assert caught.value.retryable is False
    assert caught.value.error_kind == "invalid_credentials"


@pytest.mark.parametrize(
    ("status", "body", "headers", "retry_after"),
    [
        (200, b'<lfm status="failed"><error code="29">Rate limit exceeded</error></lfm>', {}, 60),
        (429, b"", {"Retry-After": "17"}, 17),
        (429, b"", {}, 60),
        (200, b'<lfm status="failed"><error code="16">Temporary error</error></lfm>', {}, None),
    ],
    ids=["code-29", "http-429-retry-after", "http-429", "code-16"],
)
@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_rate_limited_provider_errors_name_how_long_to_wait(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport, status, body, headers, retry_after
):
    fixture_owned_lastfm_provider["responses"].append((status, body, headers))

    with pytest.raises(LastfmError) as caught:
        lastfm.update_now_playing(_config(allow_lastfm_loopback_transport), _payload(),
                                  session=LastfmSession("listener", "fake-session", "now"))

    assert caught.value.retryable is True
    assert caught.value.retry_after_seconds == retry_after


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_a_read_timeout_is_a_retryable_network_error(monkeypatch, allow_lastfm_loopback_transport):
    class TimingOut:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(lastfm, "urlopen", lambda *_args, **_kwargs: TimingOut())

    with pytest.raises(LastfmError) as caught:
        lastfm.update_now_playing(_config(allow_lastfm_loopback_transport), _payload(),
                                  session=LastfmSession("listener", "fake-session", "now"))

    assert caught.value.retryable is True
    assert caught.value.error_kind == "network_error"
    assert caught.value.request_sent is True


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_an_unreachable_last_fm_is_a_request_that_was_never_sent(monkeypatch, allow_lastfm_loopback_transport):
    def refuse(*_args, **_kwargs):
        raise lastfm.URLError(ConnectionRefusedError("Connection refused"))

    monkeypatch.setattr(lastfm, "urlopen", refuse)

    with pytest.raises(LastfmError) as caught:
        lastfm.update_now_playing(_config(allow_lastfm_loopback_transport), _payload(),
                                  session=LastfmSession("listener", "fake-session", "now"))

    assert (caught.value.retryable, caught.value.request_sent) == (True, False)


def test_disconnected_scrobble_is_an_explicit_no_send(monkeypatch):
    monkeypatch.setattr(lastfm, "get_saved_lastfm_session", lambda _config: None)

    result = lastfm.scrobble_track(_config("http://127.0.0.1:1/"), _payload())

    assert result.sent is False
    assert result.succeeded is False
    assert result.outcome == "not_connected"


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_user_info_returns_nonnegative_provider_playcount(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport
):
    fixture_owned_lastfm_provider["responses"].append(
        (200, b'<lfm status="ok"><user><playcount>12345</playcount></user></lfm>')
    )

    total = lastfm.get_lastfm_total_scrobbles(
        _config(allow_lastfm_loopback_transport),
        session=LastfmSession("listener", "fixture-session", "now"),
    )

    assert total == 12345
    request = fixture_owned_lastfm_provider["requests"][0]
    assert request["method"] == ["user.getInfo"]
    assert request["user"] == ["listener"]
    assert "sk" not in request


@pytest.mark.parametrize(
    "body",
    [
        b'<lfm status="ok"><user /></lfm>',
        b'<lfm status="ok"><user><playcount>-1</playcount></user></lfm>',
        b'<lfm status="ok"><user><playcount>many</playcount></user></lfm>',
    ],
)
@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_user_info_rejects_invalid_provider_playcount(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport, body
):
    fixture_owned_lastfm_provider["responses"].append((200, body))

    with pytest.raises(LastfmError) as caught:
        lastfm.get_lastfm_total_scrobbles(
            _config(allow_lastfm_loopback_transport),
            session=LastfmSession("listener", "fixture-session", "now"),
        )

    assert caught.value.retryable is True
    assert caught.value.error_kind == "malformed_response"


def _batch_payloads(count: int) -> list[dict[str, object]]:
    return [
        # Every field is filled: the fixture provider's form parser drops blank values.
        {"artist": f"Artist {index}", "track": f"Song {index}", "album": "Album", "album_artist": "Album Artist",
         "timestamp": 1_700_000_000 + index, "duration": 200, "track_number": str(index + 1)}
        for index in range(count)
    ]


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_scrobble_batch_sends_one_signed_call_and_returns_each_listens_outcome(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport,
):
    import hashlib

    fixture_owned_lastfm_provider["responses"].append((200, b"""<lfm status="ok"><scrobbles accepted="2" ignored="1">
        <scrobble><track corrected="0">Song 0</track><ignoredMessage code="0"></ignoredMessage></scrobble>
        <scrobble><track corrected="0">Song 1</track><ignoredMessage code="3">Timestamp too old</ignoredMessage></scrobble>
        <scrobble><track corrected="0">Song 2</track><ignoredMessage code="0"></ignoredMessage></scrobble>
    </scrobbles></lfm>"""))

    outcomes = lastfm.scrobble_tracks(
        _config(allow_lastfm_loopback_transport), _batch_payloads(3),
        session=LastfmSession("listener", "fixture-session", "now"),
    )

    assert [(item.succeeded, item.outcome, item.ignored_code) for item in outcomes] == [
        (True, "accepted", None), (False, "ignored", 3), (True, "accepted", None),
    ]
    assert outcomes[1].sent is True and outcomes[1].message == "Timestamp too old"
    [request] = fixture_owned_lastfm_provider["requests"]
    params = {key: values[-1] for key, values in request.items()}
    assert params["method"] == "track.scrobble"
    assert params["sk"] == "fixture-session"
    assert [params[f"track[{index}]"] for index in range(3)] == ["Song 0", "Song 1", "Song 2"]
    assert [params[f"timestamp[{index}]"] for index in range(3)] == ["1700000000", "1700000001", "1700000002"]
    assert params["chosenByUser[2]"] == "1"
    signed = "".join(f"{key}{value}" for key, value in sorted(params.items()) if key not in {"api_sig", "format"})
    assert params["api_sig"] == hashlib.md5((signed + "fake-secret").encode("utf-8")).hexdigest()


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_scrobble_batch_without_an_outcome_per_listen_is_a_malformed_response(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport,
):
    fixture_owned_lastfm_provider["responses"].append((200, b"""<lfm status="ok"><scrobbles accepted="1" ignored="0">
        <scrobble><ignoredMessage code="0"></ignoredMessage></scrobble></scrobbles></lfm>"""))

    with pytest.raises(LastfmError) as caught:
        lastfm.scrobble_tracks(
            _config(allow_lastfm_loopback_transport), _batch_payloads(2),
            session=LastfmSession("listener", "fixture-session", "now"),
        )

    assert caught.value.retryable is True
    assert caught.value.error_kind == "malformed_response"


@pytest.mark.parametrize("count", [0, 51])
def test_scrobble_batch_holds_one_to_fifty_listens(count):
    with pytest.raises(ValueError):
        lastfm.scrobble_tracks({}, _batch_payloads(count), session=LastfmSession("listener", "fixture-session", "now"))


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_recent_scrobbles_read_one_signed_page_of_a_window_and_skip_the_track_playing_now(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport,
):
    fixture_owned_lastfm_provider["responses"].append((200, """<lfm status="ok">
        <recenttracks user="listener" page="2" perPage="200" totalPages="3" total="401">
            <track nowplaying="true"><artist mbid="">ДДТ</artist><name>Playing now</name></track>
            <track><artist mbid="">ДДТ</artist><name>Осень</name><mbid>ab-1</mbid><album mbid="">Актриса</album><date uts="1700000002">14 Nov 2023, 22:13</date></track>
            <track><artist mbid="">Artist</artist><name>Song 0</name><date uts="1700000000">14 Nov 2023, 22:13</date></track>
        </recenttracks></lfm>""".encode("utf-8")))

    scrobbles, pages = lastfm.get_lastfm_scrobbles_between(
        _config(allow_lastfm_loopback_transport), session=LastfmSession("listener", "fixture-session", "now"),
        after=1_699_999_999, before=1_700_000_003, page=2,
    )

    assert pages == 3
    assert scrobbles == [lastfm.LastfmScrobble(1_700_000_002, "ДДТ", "Осень", "Актриса", "ab-1"),
                         lastfm.LastfmScrobble(1_700_000_000, "Artist", "Song 0")]
    [request] = fixture_owned_lastfm_provider["requests"]
    params = {key: values[-1] for key, values in request.items()}
    assert {key: params[key] for key in ("method", "user", "sk", "from", "to", "limit", "page")} == {
        "method": "user.getRecentTracks", "user": "listener", "sk": "fixture-session",
        "from": "1699999999", "to": "1700000003", "limit": "200", "page": "2",
    }
    assert "api_sig" in params


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_loved_tracks_read_one_page_with_the_time_each_was_loved(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport,
):
    fixture_owned_lastfm_provider["responses"].append((200, """<lfm status="ok">
        <lovedtracks user="listener" page="2" perPage="200" totalPages="2" total="201">
            <track><name>Осень</name><mbid>ab-1</mbid><date uts="1700000002">14 Nov 2023, 22:13</date>
                <artist><name>ДДТ</name><mbid></mbid></artist></track>
        </lovedtracks></lfm>""".encode("utf-8")))

    loved, pages = lastfm.get_lastfm_loved_tracks(
        _config(allow_lastfm_loopback_transport), username="listener", page=2)

    assert (loved, pages) == ([lastfm.LastfmScrobble(1_700_000_002, "ДДТ", "Осень", "", "ab-1")], 2)
    [request] = fixture_owned_lastfm_provider["requests"]
    params = {key: values[-1] for key, values in request.items()}
    assert {key: params.get(key) for key in ("method", "user", "sk", "limit", "page")} == {
        "method": "user.getLovedTracks", "user": "listener", "sk": None, "limit": "200", "page": "2",
    }


@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_loved_tracks_without_a_page_count_are_a_malformed_response(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport,
):
    fixture_owned_lastfm_provider["responses"].append((200, b'<lfm status="ok"><lovedtracks/></lfm>'))
    with pytest.raises(LastfmError) as caught:
        lastfm.get_lastfm_loved_tracks(_config(allow_lastfm_loopback_transport), username="listener")
    assert (caught.value.error_kind, caught.value.retryable) == ("malformed_response", True)


@pytest.mark.parametrize("body", [
    b'<lfm status="ok"></lfm>',
    b'<lfm status="ok"><recenttracks user="listener" page="1"></recenttracks></lfm>',
    b'<lfm status="ok"><recenttracks user="listener" totalPages="many"></recenttracks></lfm>',
])
@pytest.mark.lastfm_loopback_transport(provider_fixture="fixture_owned_lastfm_provider")
def test_recent_scrobbles_without_a_page_count_are_a_malformed_response(
    fixture_owned_lastfm_provider, allow_lastfm_loopback_transport, body,
):
    fixture_owned_lastfm_provider["responses"].append((200, body))

    with pytest.raises(LastfmError) as caught:
        lastfm.get_lastfm_scrobbles_between(
            _config(allow_lastfm_loopback_transport), session=LastfmSession("listener", "fixture-session", "now"),
            after=1, before=3,
        )

    assert (caught.value.error_kind, caught.value.retryable) == ("malformed_response", True)
