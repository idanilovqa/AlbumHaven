from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
import re
from typing import Any
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from music_app.services.lastfm_postgres import LastfmPostgresAdapter, lastfm_session_key_box
from music_app.services.persistence_selection import select_runtime_persistence_adapter
from music_app.services.song_names import with_guest_in

_FALLBACK_IANA_TIMEZONE_PREFIXES = {
    "Africa",
    "America",
    "Antarctica",
    "Arctic",
    "Asia",
    "Atlantic",
    "Australia",
    "Brazil",
    "Canada",
    "Chile",
    "Etc",
    "Europe",
    "Indian",
    "Mexico",
    "Pacific",
    "US",
    "UTC",
}


class LastfmError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        retryable: bool = False,
        reauthentication_required: bool = False,
        error_kind: str = "provider_error",
        retry_after_seconds: int | None = None,
        http_status: int | None = None,
        request_sent: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = bool(retryable)
        self.reauthentication_required = bool(reauthentication_required)
        self.error_kind = error_kind
        # Set when Last.fm rate-limited the request: how long to wait before sending it again.
        self.retry_after_seconds = retry_after_seconds
        self.http_status = http_status
        # False only when the request failed before Last.fm could have received all of it.
        self.request_sent = bool(request_sent)


@dataclass(frozen=True)
class LastfmSession:
    username: str
    session_key: str
    connected_at: str
    # Where what is sent names a featured artist: one of FEATURED_PLACES.
    featured_artists: str = "title"


@dataclass(frozen=True)
class LastfmSubmissionOutcome:
    sent: bool
    accepted: int = 0
    ignored: int = 0
    outcome: str = "not_sent"
    ignored_code: int | None = None
    message: str = ""
    attempted: bool | None = None
    reauthentication_required: bool = False

    @property
    def succeeded(self) -> bool:
        return self.sent and self.accepted > 0


_RETRYABLE_ERROR_CODES = frozenset({11, 16, 29})
_REAUTHENTICATION_ERROR_CODES = frozenset({9})
_RETRYABLE_HTTP_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})
_RATE_LIMIT_ERROR_CODE = 29
# Last.fm names no wait for a rate limit (error 29), so a limited request waits a minute unless told otherwise.
_RATE_LIMIT_RETRY_AFTER_SECONDS = 60


def load_lastfm_settings(config: dict[str, Any], *, account_id=None) -> dict[str, Any]:
    return _lastfm_settings_adapter(config).load_settings(**({"account_id": account_id} if account_id is not None else {}))


def save_lastfm_settings(config: dict[str, Any], settings: dict[str, Any], *, account_id=None) -> dict[str, Any]:
    return _lastfm_settings_adapter(config).save_settings(settings, **({"account_id": account_id} if account_id is not None else {}))


def _lastfm_settings_adapter(config: dict[str, Any]) -> LastfmPostgresAdapter:
    selection = select_runtime_persistence_adapter("lastfm_settings", config)
    if selection.effective_backend != "postgres":
        raise ValueError(
            "File runtime persistence is not supported for lastfm_settings; "
            "Album Haven runtime persistence is Postgres-only."
        )
    return LastfmPostgresAdapter(config)


def normalize_lastfm_user_timezone(value: object) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        return ""
    try:
        ZoneInfo(normalized)
    except Exception as exc:
        area, _, location = normalized.partition("/")
        if area in _FALLBACK_IANA_TIMEZONE_PREFIXES and location:
            return normalized
        raise LastfmError(f"Unsupported timezone: {normalized}") from exc
    return normalized


def clear_lastfm_settings(config: dict[str, Any], *, account_id=None) -> None:
    settings = load_lastfm_settings(config, account_id=account_id)
    timezone_name = str(settings.get("user_timezone") or "").strip()
    next_settings: dict[str, Any] = {}
    if timezone_name:
        next_settings["user_timezone"] = timezone_name
    if "featured_artists" in settings:
        next_settings["featured_artists"] = settings["featured_artists"]
    save_lastfm_settings(config, next_settings, account_id=account_id)


def lastfm_api_enabled(config: dict[str, Any]) -> bool:
    return bool(config.get("LASTFM_API_ENABLED"))


def lastfm_scrobbling_available(config: dict[str, Any], *, account_id) -> bool:
    """Whether this account's listens can reach Last.fm: the API is configured and it holds a session."""
    return lastfm_api_enabled(config) and get_saved_lastfm_session(config, account_id=account_id) is not None


FEATURED_PLACES = ("title", "artist")


def _featured_place(settings: dict[str, Any]) -> str:
    place = settings.get("featured_artists")
    return place if place in FEATURED_PLACES else FEATURED_PLACES[0]


def save_lastfm_featured_place(config: dict[str, Any], place: object, *, account_id=None) -> dict[str, Any]:
    if place not in FEATURED_PLACES:
        raise LastfmError("Choose where to put featured artists.")
    settings = load_lastfm_settings(config, account_id=account_id)
    save_lastfm_settings(config, {**settings, "featured_artists": place}, account_id=account_id)
    return build_lastfm_status(config, account_id=account_id)


def get_saved_lastfm_session(config: dict[str, Any], *, account_id=None) -> LastfmSession | None:
    return _session_from_settings(load_lastfm_settings(config, account_id=account_id))


def load_saved_lastfm_sessions(config: Mapping[str, object], connection, account_ids) -> dict[int, LastfmSession]:
    """The connected session of each account, read in one query on the caller's connection."""
    from music_app.services.lastfm_account_settings import load_settings_for_accounts
    session_keys = lastfm_session_key_box(config)
    sessions = {
        account_id: _session_from_settings(settings)
        for account_id, settings in load_settings_for_accounts(connection, account_ids, session_keys).items()
    }
    return {account_id: session for account_id, session in sessions.items() if session is not None}


def _session_from_settings(settings: dict[str, Any]) -> LastfmSession | None:
    username = str(settings.get("username") or "").strip()
    session_key = str(settings.get("session_key") or "").strip()
    connected_at = str(settings.get("connected_at") or "").strip()
    if not username or not session_key:
        return None
    return LastfmSession(username=username, session_key=session_key, connected_at=connected_at,
                         featured_artists=_featured_place(settings))


def get_lastfm_user_timezone(config: dict[str, Any], *, account_id=None) -> str:
    return _user_timezone(load_lastfm_settings(config, account_id=account_id))


def _user_timezone(settings: dict[str, Any]) -> str:
    try:
        return normalize_lastfm_user_timezone(settings.get("user_timezone"))
    except LastfmError:
        return ""


def save_lastfm_user_timezone(config: dict[str, Any], timezone_name: object, *, account_id=None) -> dict[str, Any]:
    normalized_timezone = normalize_lastfm_user_timezone(timezone_name)
    settings = load_lastfm_settings(config, account_id=account_id)
    next_settings = dict(settings)
    next_settings["user_timezone"] = normalized_timezone
    save_lastfm_settings(config, next_settings, account_id=account_id)
    return build_lastfm_status(config, account_id=account_id)


def build_lastfm_status(config: dict[str, Any], *, account_id=None) -> dict[str, Any]:
    return _status_of(config, load_lastfm_settings(config, account_id=account_id))


def _status_of(config: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    username = str(settings.get("username") or "").strip()
    session_key = str(settings.get("session_key") or "").strip()
    connected = bool(username and session_key)
    return {
        "key": "lastfm",
        "title": "Last.FM",
        "description": "Connect your LastFM account to scrobble and import your listening history",
        "api_configured": lastfm_api_enabled(config),
        "connected": connected,
        "username": username if connected else "",
        "connected_at": str(settings.get("connected_at") or "").strip(),
        "user_timezone": _user_timezone(settings),
        "featured_artists": _featured_place(settings),
    }


def _build_signature(params: dict[str, Any], api_secret: str) -> str:
    signature_base = "".join(
        f"{key}{value}"
        for key, value in sorted(
            ((str(key), str(value)) for key, value in params.items() if value is not None and key != "format"),
            key=lambda item: item[0],
        )
    )
    signature_base += api_secret
    return hashlib.md5(signature_base.encode("utf-8")).hexdigest()


def _lastfm_error_from_body(
    body: bytes,
    *,
    fallback: str,
    http_status: int | None = None,
    retry_after: str | None = None,
) -> LastfmError:
    error = _lastfm_error_from_parsed_body(body, fallback=fallback, http_status=http_status)
    error.http_status = http_status
    if error.code == _RATE_LIMIT_ERROR_CODE or http_status == 429:
        text = str(retry_after or "").strip()
        error.retry_after_seconds = int(text) if text.isdigit() else _RATE_LIMIT_RETRY_AFTER_SECONDS
    return error


def _lastfm_error_from_parsed_body(body: bytes, *, fallback: str, http_status: int | None) -> LastfmError:
    retryable_http_error = int(http_status or 0) in _RETRYABLE_HTTP_STATUSES
    if not body:
        return LastfmError(fallback, retryable=retryable_http_error)
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        text = body.decode("utf-8", errors="replace").strip()
        return LastfmError(
            f"Malformed XML response from Last.fm: {text or fallback}",
            retryable=retryable_http_error if http_status is not None else True,
            error_kind="malformed_response",
        )
    error = root.find("error")
    if error is None:
        return LastfmError(fallback, retryable=retryable_http_error)
    message = (error.text or fallback).strip() or fallback
    raw_code = str(error.get("code") or "").strip()
    try:
        code = int(raw_code) if raw_code else None
    except ValueError:
        code = None
    if raw_code:
        return LastfmError(
            f"{message} (Last.fm error {raw_code})",
            code=code,
            retryable=code in _RETRYABLE_ERROR_CODES,
            reauthentication_required=code in _REAUTHENTICATION_ERROR_CODES,
            error_kind="invalid_credentials" if code == 4 else "provider_error",
        )
    return LastfmError(message, retryable=retryable_http_error)


# What no XML may hold (XML 1.0, 2.2).
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _post_lastfm(config: dict[str, Any], method: str, params: dict[str, Any]) -> ET.Element:
    api_key = str(config.get("LASTFM_API_KEY") or "").strip()
    api_secret = str(config.get("LASTFM_API_SECRET") or "").strip()
    api_root = str(config.get("LASTFM_API_ROOT") or "").strip()
    if not api_key or not api_secret or not api_root:
        raise LastfmError(
            "Last.fm API credentials are not configured on the server.",
            retryable=True,
            error_kind="configuration_error",
        )

    payload = {
        "method": method,
        "api_key": api_key,
        **params,
    }
    payload = {
        key: value
        for key, value in payload.items()
        if value is not None
    }
    payload["api_sig"] = _build_signature(payload, api_secret)

    request = Request(
        api_root,
        data=urlencode(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
            "Accept": "application/xml",
        },
        method="POST",
    )

    try:
        with urlopen(request, timeout=12.0) as response:
            body = response.read()
    except HTTPError as exc:
        raise _lastfm_error_from_body(
            exc.read(),
            fallback=f"Last.fm request failed with HTTP {exc.code}.",
            http_status=int(exc.code),
            retry_after=exc.headers.get("Retry-After") if exc.headers else None,
        ) from exc
    except URLError as exc:
        # urlopen raises URLError only while connecting or sending, so Last.fm never
        # received the complete request (a failure while reading the answer is below).
        reason = str(exc.reason or "Network error contacting Last.fm").strip()
        raise LastfmError(
            reason or "Network error contacting Last.fm",
            retryable=True,
            error_kind="network_error",
            request_sent=False,
        ) from exc
    except (OSError, HTTPException) as exc:
        # A timeout or dropped connection while the answer is read.
        raise LastfmError(
            "Network error contacting Last.fm",
            retryable=True,
            error_kind="network_error",
        ) from exc
    try:
        # Some names on Last.fm hold characters that no XML may: one would lose the whole answer. A search's
        # answer names elements by a prefix it does not declare.
        root = ET.fromstring(_NOT_XML.sub("", body.decode("utf-8", errors="replace")).replace(
            "<opensearch:", "<").replace("</opensearch:", "</"))
    except ET.ParseError as exc:
        raise _lastfm_error_from_body(
            body,
            fallback="Last.fm returned malformed XML.",
        ) from exc
    if root.get("status") == "failed":
        raise _lastfm_error_from_body(body, fallback="Last.fm request failed")
    return root


def authenticate_lastfm(
    config: dict[str, Any],
    username: str,
    password: str,
    *,
    connected_at: str,
    user_timezone: str = "",
    account_id=None,
) -> dict[str, Any]:
    normalized_username = str(username or "").strip()
    normalized_password = str(password or "")
    if not normalized_username or not normalized_password:
        raise LastfmError("Last.fm username and password are required.")

    root = _post_lastfm(
        config,
        "auth.getMobileSession",
        {
            "username": normalized_username,
            "password": normalized_password,
        },
    )
    session_node = root.find("session")
    session_username = (session_node.findtext("name", default="") if session_node is not None else "").strip()
    session_key = (session_node.findtext("key", default="") if session_node is not None else "").strip()
    if not session_username or not session_key:
        raise LastfmError("Last.fm did not return a valid session.")

    settings = {
        "username": session_username,
        "session_key": session_key,
        "connected_at": connected_at,
    }
    saved = load_lastfm_settings(config, account_id=account_id)
    if place := saved.get("featured_artists"):
        settings["featured_artists"] = place
    normalized_timezone = (normalize_lastfm_user_timezone(user_timezone) if str(user_timezone or "").strip()
                           else _user_timezone(saved))
    if normalized_timezone:
        settings["user_timezone"] = normalized_timezone
    save_lastfm_settings(config, settings, account_id=account_id)
    return _status_of(config, settings)


_UNSET_SESSION = object()


def _sent_names(payload: dict[str, Any], session: LastfmSession) -> tuple[str, str]:
    return with_guest_in(session.featured_artists, str(payload.get("artist") or "").strip(),
                         str(payload.get("track") or "").strip())


def update_now_playing(config: dict[str, Any], payload: dict[str, Any], *, session=_UNSET_SESSION) -> LastfmSubmissionOutcome:
    if session is _UNSET_SESSION:
        session = get_saved_lastfm_session(config)
    if session is None:
        return LastfmSubmissionOutcome(sent=False, outcome="not_connected", message="Last.fm account is not connected.")
    artist, track = _sent_names(payload, session)
    if not artist or not track:
        return LastfmSubmissionOutcome(sent=False, outcome="invalid_payload", message="Artist and track are required.")
    _post_lastfm(
        config,
        "track.updateNowPlaying",
        {
            "sk": session.session_key,
            "artist": artist,
            "track": track,
            "album": str(payload.get("album") or "").strip(),
            "albumArtist": str(payload.get("album_artist") or "").strip(),
            "duration": int(payload.get("duration") or 0) or None,
            "trackNumber": str(payload.get("track_number") or "").strip() or None,
        },
    )
    return LastfmSubmissionOutcome(sent=True, accepted=1, outcome="accepted")


def scrobble_track(config: dict[str, Any], payload: dict[str, Any], *, session=_UNSET_SESSION) -> LastfmSubmissionOutcome:
    if session is _UNSET_SESSION:
        session = get_saved_lastfm_session(config)
    if session is None:
        return LastfmSubmissionOutcome(sent=False, outcome="not_connected", message="Last.fm account is not connected.")
    artist, track = _sent_names(payload, session)
    timestamp = int(payload.get("timestamp") or 0)
    if not artist or not track or timestamp <= 0:
        return LastfmSubmissionOutcome(sent=False, outcome="invalid_payload", message="Artist, track, and timestamp are required.")
    root = _post_lastfm(
        config,
        "track.scrobble",
        {
            "sk": session.session_key,
            "artist": artist,
            "track": track,
            "timestamp": timestamp,
            "album": str(payload.get("album") or "").strip(),
            "albumArtist": str(payload.get("album_artist") or "").strip(),
            "duration": int(payload.get("duration") or 0) or None,
            "trackNumber": str(payload.get("track_number") or "").strip() or None,
            "chosenByUser": 1,
        },
    )
    scrobbles = root.find("scrobbles")
    if scrobbles is None:
        raise LastfmError(
            "Last.fm scrobble response did not include an outcome.",
            retryable=True,
            error_kind="malformed_response",
        )
    try:
        accepted = max(0, int(scrobbles.get("accepted") or 0))
        ignored = max(0, int(scrobbles.get("ignored") or 0))
    except (TypeError, ValueError) as exc:
        raise LastfmError(
            "Last.fm scrobble response contained invalid outcome counts.",
            retryable=True,
            error_kind="malformed_response",
        ) from exc
    ignored_message = scrobbles.find("./scrobble/ignoredmessage")
    if ignored_message is None:
        ignored_message = scrobbles.find("./scrobble/ignoredMessage")
    raw_ignored_code = str(ignored_message.get("code") or "").strip() if ignored_message is not None else ""
    try:
        ignored_code = int(raw_ignored_code) if raw_ignored_code else None
    except ValueError:
        ignored_code = None
    message = (ignored_message.text or "").strip() if ignored_message is not None else ""
    if accepted <= 0:
        return LastfmSubmissionOutcome(
            sent=True,
            accepted=0,
            ignored=ignored,
            outcome="ignored",
            ignored_code=ignored_code,
            message=message or "Last.fm ignored the scrobble.",
        )
    return LastfmSubmissionOutcome(
        sent=True,
        accepted=accepted,
        ignored=ignored,
        outcome="accepted",
        ignored_code=ignored_code,
        message=message,
    )


LASTFM_SCROBBLE_BATCH_LIMIT = 50


def scrobble_tracks(
    config: dict[str, Any], payloads: list[dict[str, Any]], *, session: LastfmSession,
) -> list[LastfmSubmissionOutcome]:
    """Sends up to 50 validated scrobbles in one signed `track.scrobble` call.

    Returns one outcome per payload, in order. Raises LastfmError when the call
    as a whole fails, so no item has an outcome."""
    if not 0 < len(payloads) <= LASTFM_SCROBBLE_BATCH_LIMIT:
        raise ValueError(f"A Last.fm scrobble batch holds 1 to {LASTFM_SCROBBLE_BATCH_LIMIT} listens.")
    params: dict[str, Any] = {"sk": session.session_key}
    for index, payload in enumerate(payloads):
        artist, track = _sent_names(payload, session)
        params.update({
            f"artist[{index}]": artist,
            f"track[{index}]": track,
            f"timestamp[{index}]": int(payload.get("timestamp") or 0),
            f"album[{index}]": str(payload.get("album") or "").strip(),
            f"albumArtist[{index}]": str(payload.get("album_artist") or "").strip(),
            f"duration[{index}]": int(payload.get("duration") or 0) or None,
            f"trackNumber[{index}]": str(payload.get("track_number") or "").strip() or None,
            f"chosenByUser[{index}]": 1,
        })
    root = _post_lastfm(config, "track.scrobble", params)
    items = root.findall("./scrobbles/scrobble")
    if len(items) != len(payloads):
        raise LastfmError(
            "Last.fm scrobble response did not include an outcome for every listen.",
            retryable=True,
            error_kind="malformed_response",
        )
    outcomes = []
    for item in items:
        ignored_message = item.find("ignoredmessage")
        if ignored_message is None:
            ignored_message = item.find("ignoredMessage")
        raw_code = str(ignored_message.get("code") or "").strip() if ignored_message is not None else ""
        try:
            ignored_code = int(raw_code) if raw_code else 0
        except ValueError as exc:
            raise LastfmError(
                "Last.fm scrobble response contained an invalid ignored code.",
                retryable=True,
                error_kind="malformed_response",
            ) from exc
        message = (ignored_message.text or "").strip() if ignored_message is not None else ""
        if ignored_code:
            outcomes.append(LastfmSubmissionOutcome(
                sent=True, ignored=1, outcome="ignored", ignored_code=ignored_code,
                message=message or "Last.fm ignored the scrobble.",
            ))
        else:
            outcomes.append(LastfmSubmissionOutcome(sent=True, accepted=1, outcome="accepted"))
    return outcomes


@dataclass(frozen=True)
class LastfmScrobble:
    timestamp: int
    artist: str
    track: str
    album: str = ""
    mbid: str = ""


LASTFM_RECENT_TRACKS_PAGE_LIMIT = 200


def get_lastfm_scrobbles_between(
    config: dict[str, Any], *, session: LastfmSession, after: int, before: int, page: int = 1,
) -> tuple[list[LastfmScrobble], int]:
    """One page, newest first, of the account's scrobbles timed strictly between ``after``
    and ``before`` (Unix seconds), and how many pages the range holds.

    Signed with the session, so an account that hides its recent listening is still read."""
    root = _post_lastfm(config, "user.getRecentTracks", {
        "sk": session.session_key,
        "user": session.username,
        "from": int(after),
        "to": int(before),
        "limit": LASTFM_RECENT_TRACKS_PAGE_LIMIT,
        "page": int(page),
    })
    recent = root.find("recenttracks")
    pages = str(recent.get("totalPages") or "").strip() if recent is not None else ""
    if not pages.isdigit():
        raise LastfmError(
            "Last.fm recent tracks response did not include its page count.",
            retryable=True,
            error_kind="malformed_response",
        )
    scrobbles = []
    for track in recent.findall("track"):
        date = track.find("date")
        uts = str(date.get("uts") or "").strip() if date is not None else ""
        # The track playing now has no scrobble time and is not a scrobble yet.
        if uts.isdigit():
            scrobbles.append(LastfmScrobble(
                timestamp=int(uts),
                artist=(track.findtext("artist") or "").strip(),
                track=(track.findtext("name") or "").strip(),
                album=(track.findtext("album") or "").strip(),
                mbid=(track.findtext("mbid") or "").strip(),
            ))
    return scrobbles, int(pages)


def get_lastfm_loved_tracks(
    config: dict[str, Any], *, username: str, page: int = 1,
) -> tuple[list[LastfmScrobble], int]:
    """One page, newest first, of the account's loved tracks, timed when each was loved, and how many pages
    there are. Last.fm gives no album for a love."""
    root = _post_lastfm(config, "user.getLovedTracks", {
        "user": username, "limit": LASTFM_RECENT_TRACKS_PAGE_LIMIT, "page": int(page),
    })
    loved = root.find("lovedtracks")
    pages = str(loved.get("totalPages") or "").strip() if loved is not None else ""
    if not pages.isdigit():
        raise LastfmError(
            "Last.fm loved tracks response did not include its page count.",
            retryable=True,
            error_kind="malformed_response",
        )
    tracks = []
    for track in loved.findall("track"):
        date = track.find("date")
        uts = str(date.get("uts") or "").strip() if date is not None else ""
        tracks.append(LastfmScrobble(
            timestamp=int(uts) if uts.isdigit() else 0,
            artist=(track.findtext("artist/name") or "").strip(),
            track=(track.findtext("name") or "").strip(),
            mbid=(track.findtext("mbid") or "").strip(),
        ))
    return tracks, int(pages)


def set_lastfm_love(config: dict[str, Any], *, session: LastfmSession, artist: str, title: str, loved: bool) -> None:
    """Loves a track on the account, or removes its love. Last.fm keeps one love per artist and title."""
    _post_lastfm(config, "track.love" if loved else "track.unlove", {
        "sk": session.session_key, "artist": artist, "track": title,
    })


def get_lastfm_total_scrobbles(
    config: dict[str, Any], *, session: LastfmSession,
) -> int:
    root = _post_lastfm(config, "user.getInfo", {"user": session.username})
    raw_playcount = root.findtext("./user/playcount")
    try:
        playcount = int(str(raw_playcount or "").strip())
    except (TypeError, ValueError) as exc:
        raise LastfmError(
            "Last.fm user response contained an invalid playcount.",
            retryable=True,
            error_kind="malformed_response",
        ) from exc
    if playcount < 0:
        raise LastfmError(
            "Last.fm user response contained an invalid playcount.",
            retryable=True,
            error_kind="malformed_response",
        )
    return playcount
