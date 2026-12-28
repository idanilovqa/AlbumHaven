"""Looking up songs by their sound (0955), in the background, one song at a time and only the songs their names and
lengths found nothing certain for.

A step takes the look-up due longest (a loose track, or an album), makes the fingerprint of its next song or takes the
stored one while the file is the same, asks AcoustID, and stores the answer. An album stops at the song that settles
it (sound_suggestions.suggest_release_group); its other songs are asked a day later, while the suggestion stays open.
An answer is asked again after 30 days, or once the file changed. The worker waits for a moment without requests before
each step, and FFmpeg runs below normal priority. It runs only with both AcoustID keys and an FFmpeg that makes fingerprints.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path, PureWindowsPath

from music_app.services.one_file_levels_jobs import _readable
from music_app.services.one_file_levels_postgres import file_identity
from music_app.services.sound_fingerprint import fingerprint
from music_app.services.sound_lookups_postgres import ASKED_AGAIN_AFTER, DISCOGS_WAIT
from music_app.services.sound_suggestions import suggest_release_group, suggest_tags

_LEASE = timedelta(minutes=10)
_OFFLINE_RETRY = timedelta(minutes=30)
_SERVICE_RETRY = timedelta(minutes=5)
_REST_ASKED_AFTER = timedelta(days=1)
_JUST_ASKED = timedelta(hours=1)
_KEPT_RECORDINGS, _KEPT_GROUPS = 10, 100
_GONE = {"file_size_bytes": 0, "modified_at_ns": 0}
_logger = logging.getLogger(__name__)


class _Later(Exception):
    """The song has no answer now; the look-up is due again after ``wait``."""

    def __init__(self, wait: timedelta) -> None:
        super().__init__()
        self.wait = wait


class SoundLookupProcessor:
    """One song a step (MusicBrainzEnrichmentWorker drives the lane)."""

    def __init__(self, *, store, client, ffmpeg_executable: str, asks_discogs: bool,
                 make: Callable[..., str | None] = fingerprint,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._store, self._client, self._ffmpeg, self._asks_discogs = store, client, ffmpeg_executable, asks_discogs
        self._make, self._now = make, now
        self._not_before = datetime.min.replace(tzinfo=timezone.utc)
        self._refused = False

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        if self._refused or self._now() < self._not_before:
            return {"processed": False}
        lookup = self._store.claim(now=self._now(), lease=_LEASE)
        if not lookup:
            return {"processed": self._store.find_due(now=self._now()) > 0, "state": "succeeded"}
        found = self._store.load(lookup)
        if not found or not found["songs"]:
            self._store.drop(lookup)
            return _done("not_open")
        if found.get("discogs_waits") and self._asks_discogs and self._now() < lookup["created_at"] + DISCOGS_WAIT:
            self._store.again_at(lookup, self._now() + timedelta(days=1))
            return _done("discogs_waits")
        song = next((song for song in found["songs"] if not self._answered(song)), None)
        try:
            if song is not None:
                self._ask(lookup, song)
        except _Later as later:
            self._store.again_at(lookup, self._now() + later.wait)
            return _done("later")
        return _done(self._settle(lookup, found))

    def _answered(self, song: Mapping[str, object]) -> bool:
        """Whether the stored answer is of this file and place, and not a month old."""
        if song["answer"] in (None, "waiting") or song["asked_at"] <= self._now() - ASKED_AGAIN_AFTER:
            return False
        # An album is taken up again for each song: what was just asked is not looked at again.
        return song["asked_at"] > self._now() - _JUST_ASKED or _same_sound(song, _identity(song) or _GONE)

    def _ask(self, lookup: Mapping[str, object], song: dict[str, object]) -> None:
        def keep(answer: str, print_: str | None = None, recordings: list[Mapping[str, object]] = ()) -> None:
            # Albums before compilations and live albums, where a song is on more than are kept.
            kept = [{**recording, "release_groups": sorted(
                recording["release_groups"], key=lambda group: bool(group["secondary_types"]))[:_KEPT_GROUPS]}
                for recording in list(recordings)[:_KEPT_RECORDINGS]]
            self._store.store_sound(lookup, song, file, fingerprint=print_, answer=answer, recordings=kept,
                                    now=self._now())
            song.update(answer=answer, recordings=kept)

        file = _identity(song)
        if file is None:
            if not _readable(str(song.get("root_path") or Path(str(song["path"])).anchor)):
                raise _Later(_OFFLINE_RETRY)  # A drive that is away, not a gone file.
            file = _GONE
            return keep("not_readable")
        print_ = song["fingerprint"] if song["fingerprint"] and _same_sound(song, file) else None
        if print_ is None:
            try:
                print_ = self._make(Path(str(song["path"])), ffmpeg_executable=self._ffmpeg,
                                    start_seconds=float(song["start_seconds"]),
                                    length_seconds=float(song["seconds"]) if song["in_image"] else None)
            except RuntimeError:
                return keep("not_readable")
            if print_ is None:
                return keep("too_short")
            if _identity(song) != file:
                raise _Later(_SERVICE_RETRY)  # Still being copied, or saved meanwhile.
            keep("waiting", print_)
        answer = self._client.lookup(print_, float(song["seconds"]))
        classification = answer["classification"]
        if classification == "complete":
            return keep("named" if answer["recordings"] else "unknown", print_, answer["recordings"])
        if classification == "rejected":
            return keep("rejected", print_)
        if classification == "key_refused":
            self._refused = True  # Until the app starts again, with other keys.
            _logger.warning("AcoustID refused a key: nothing is looked up by sound.")
            raise _Later(_SERVICE_RETRY)
        wait = timedelta(seconds=float(answer["cooldown_seconds"])) if classification == "rate_limited" \
            else _SERVICE_RETRY
        self._not_before = self._now() + wait
        raise _Later(wait)

    def _settle(self, lookup: Mapping[str, object], found: Mapping[str, object]) -> str:
        now = self._now()
        if lookup["track_id"] is not None:
            [song] = found["songs"]
            track = {"title": found["compared_title"], "artist": found["compared_artist"],
                     "album": found["compared_album"], "year": found["compared_year"], "seconds": song["seconds"]}
            result, changes = suggest_tags(track, song["recordings"] or [])
            self._store.finish(lookup, {"result": result}, due_at=now + ASKED_AGAIN_AFTER, now=now, track=found,
                               changes=changes)
            return result
        songs = [{"title": song["title"], "seconds": song["seconds"],
                  "recordings": (song["recordings"] or []) if song["answer"] not in (None, "waiting") else None}
                 for song in found["songs"]]
        folder = PureWindowsPath(str(found["songs"][0]["path"])).parent.name
        told = suggest_release_group({**found, "folder": folder}, songs)
        if told["result"] == "asking":
            self._store.again_at(lookup, now)
        else:
            # The rest is asked a day after the suggestion, then song by song.
            rest = ASKED_AGAIN_AFTER if told["asked"] == told["songs"] \
                else timedelta(0) if lookup["result"] == "suggested" else _REST_ASKED_AFTER
            self._store.finish(lookup, told, due_at=now + rest, now=now)
        return str(told["result"])


def _done(classification: str) -> dict[str, object]:
    return {"processed": True, "state": "succeeded", "classification": classification}


def _same_sound(song: Mapping[str, object], file: Mapping[str, int]) -> bool:
    """Whether what is stored is of this file and of the song's place in it."""
    return (song["file_size_bytes"], song["modified_at_ns"]) == (file["file_size_bytes"], file["modified_at_ns"]) \
        and abs(float(song["asked_start"]) - float(song["start_seconds"])) < 0.01 \
        and abs(float(song["asked_seconds"]) - float(song["seconds"])) < 0.01


def _identity(song: Mapping[str, object]) -> dict[str, int] | None:
    path = Path(str(song["path"]))
    try:
        return file_identity(path) if path.is_file() else None
    except OSError:
        return None


def build_sound_lookup_worker(*, config: Mapping[str, object]):
    """The lane, or None where it cannot run: a key is missing, or this FFmpeg makes no fingerprints (said once)."""
    import uuid

    from music_app.services.acoustid_client import AcoustIdClient
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker
    from music_app.services.sound_fingerprint import makes_fingerprints
    from music_app.services.sound_lookups_postgres import SoundLookups

    keys = {name: str(config.get(key) or "").strip() for name, key in (
        ("app_key", "ACOUSTID_APP_KEY"), ("user_key", "ACOUSTID_USER_KEY"))}
    if not all(keys.values()):
        return None
    ffmpeg = resolve_ffmpeg_executable()
    if not ffmpeg or not makes_fingerprints(ffmpeg):
        _logger.info("Songs are not looked up by sound: this FFmpeg makes no fingerprints.")
        return None
    asks_discogs = bool(config.get("DISCOGS_CONSUMER_KEY") and config.get("DISCOGS_CONSUMER_SECRET"))
    return MusicBrainzEnrichmentWorker(
        processor=SoundLookupProcessor(store=SoundLookups(config), client=AcoustIdClient(**keys),
                                       ffmpeg_executable=ffmpeg, asks_discogs=asks_discogs),
        worker_id=f"sound-lookups-{uuid.uuid4().hex[:12]}", batch_size=1, poll_seconds=60, concurrency=1)


def start_sound_lookup_worker(app):
    """Start the lane beside the MusicBrainz enrichment, whose open matches it reads: same switch, same database."""
    config = app.state.config
    if (getattr(app.state, "sound_lookup_worker", None) is not None
            or config.get("MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED", config.get("MUSICBRAINZ_ENRICHMENT_ENABLED")) is not True
            or not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()):
        return
    worker = build_sound_lookup_worker(config=config)
    if worker is not None:
        app.state.sound_lookup_worker = worker
        worker.start()


async def stop_sound_lookup_worker(app) -> None:
    worker = getattr(app.state, "sound_lookup_worker", None)
    if worker is not None:
        app.state.sound_lookup_worker = None
        await worker.stop()
