"""Looking up songs by their sound (0955), in the background, one song at a time and only the songs their names and
lengths found nothing certain for.

A step takes the look-up due longest (a loose track, or an album), makes the fingerprint of its next song or takes the
stored one while the file is the same, asks AcoustID, and stores the answer. An album stops at the song that settles
it (sound_suggestions.suggest_release_group); its other songs are asked a day later, while the suggestion stays open.
A release group approved in the Edits Queue is saved first, as MusicBrainz Info saves one chosen there (0955).
An answer is asked again after 30 days, or once the file changed. The worker waits for a moment without requests before
each step, and FFmpeg runs below normal priority. It looks songs up only with both AcoustID keys and an
FFmpeg that makes fingerprints.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from functools import partial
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

    def __init__(self, *, store, client, ffmpeg_executable: str | None, asks_discogs: bool,
                 save_release: Callable[..., str], compare: Callable[[], None],
                 make: Callable[..., str | None] = fingerprint,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._store, self._client, self._ffmpeg, self._asks_discogs = store, client, ffmpeg_executable, asks_discogs
        self._make, self._now, self._save_release, self._compare = make, now, save_release, compare
        self._not_before = datetime.min.replace(tzinfo=timezone.utc)
        self._refused = False

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        approved = self._store.claim_approved(now=self._now(), lease=_LEASE)
        if approved:
            return _done(self._save_approved(approved))
        if self._client is None or self._refused or self._now() < self._not_before:
            return {"processed": False}
        lookup = self._store.claim(now=self._now(), lease=_LEASE)
        if not lookup:
            return {"processed": self._store.find_due(now=self._now()) > 0, "state": "succeeded"}
        found = self._store.load(lookup)
        if not found or not found["songs"]:
            self._store.drop(lookup)
            self._compare_suggested(lookup)
            return _done("not_open")
        if found.get("discogs_waits") and self._asks_discogs and self._now() < lookup["created_at"] + DISCOGS_WAIT:
            self._store.again_at(lookup, self._now() + timedelta(days=1))
            return _done("discogs_waits")
        for each in found["songs"]:
            each["answered"] = self._stored_answer_holds(each)
        song = next((song for song in found["songs"] if not song["answered"]), None)
        try:
            if song is not None:
                self._ask(lookup, song)
        except _Later as later:
            self._store.again_at(lookup, self._now() + later.wait)
            return _done("later")
        return _done(self._settle(lookup, found))

    def _save_approved(self, lookup: Mapping[str, object]) -> str:
        # Known limit: until it is saved, the Edits Queue's filter lists it under "Applied", as every approved change that
        # writes no file (edits_queue_states.CHOICES).
        saved = self._save_release(library_id=lookup["library_id"], album_key=lookup["album_key"],
                                   actor_account_id=lookup["decided_by_account_id"],
                                   release_group_mbid=lookup["release_group_mbid"], now=self._now())
        if saved == "saved":
            self._store.drop(lookup)  # The album has a release a person chose.
        elif saved == "withdrawn":
            self._store.hold(lookup, self._now())  # Free at once, a suggestion again.
        elif saved == "not_open":
            self._store.give_up(lookup)
        elif saved == "refused":
            self._store.finish(lookup, {"result": "not_found"}, due_at=self._now() + ASKED_AGAIN_AFTER, now=self._now())
        else:
            self._store.hold(lookup, self._now() + _SERVICE_RETRY)
        if saved in ("saved", "refused", "not_open"):
            self._compare()
        return f"release_{saved}"

    def _compare_suggested(self, lookup: Mapping[str, object], group: object = None) -> None:
        """An album's suggestion that came, changed or went is an Edits Queue row only once the album is compared."""
        if lookup["release_group_mbid"] != group:
            self._compare()

    def _stored_answer_holds(self, song: Mapping[str, object]) -> bool:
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
            song.update(answer=answer, recordings=kept, answered=answer != "waiting")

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
                  "recordings": (song["recordings"] or []) if song["answered"] else None}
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
            self._compare_suggested(lookup, told.get("release_group_mbid"))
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


def save_release(config: Mapping[str, object], *, library_id: int, album_key: str, actor_account_id: int,
                 release_group_mbid: str, now: datetime, client=None, repository=None) -> str:
    """Save the approved release group as MusicBrainz Info does (musicbrainz_album_info_asgi): looked up again, stored as
    the approver's own choice, no file written. "saved", also where the album has that release group by now; "not_open"
    where it has another or needs none, which stays; "withdrawn" where the approval was taken back meanwhile; "refused"
    where it can never be; "later" otherwise."""
    from uuid import uuid4

    from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
    from music_app.services.musicbrainz_album_info import verify_reference
    from music_app.services.musicbrainz_album_info_postgres import MusicBrainzAlbumInfoPostgresRepository
    from music_app.services.musicbrainz_client import MusicBrainzClient
    from music_app.services.sound_lookups_postgres import approval_state

    client = client or MusicBrainzClient(base_url=str(config.get("MUSICBRAINZ_BASE_URL") or ""),
                                         user_agent=str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven"))
    repository = repository or MusicBrainzAlbumInfoPostgresRepository(config)
    named = {"album_key": album_key, "actor_account_id": actor_account_id}
    info = repository.read(**named)
    context = info and repository.verify_context(**named, with_band=False)
    if not context:
        return "refused"
    verified = verify_reference(f"https://musicbrainz.org/release-group/{release_group_mbid}", client=client,
                                album=context["album"])
    if verified.get("status") != "ok":
        return "later" if verified.get("status") == "unavailable" else "refused"
    first = next((credit["artist_mbid"] for credit in verified["credits"] if credit.get("artist_mbid")), None)
    if first is None:
        return "refused"
    artist = None
    if not repository.known_artist(first):
        found = client.lookup_artist(first)
        artist = found.get("artist") if found.get("classification") == "matched" else None
        if not artist:
            return "later"
    approval = {"library_id": library_id, "album_key": album_key, "release_group_mbid": release_group_mbid}
    state = "taken_back"

    def still_wanted(connection) -> bool:
        nonlocal state
        state = approval_state(connection, approval)
        return state == "open"

    outcome = repository.save(**named, revision=info["revision"], verified=verified, artist=artist, observed_at=now,
                              request_ref=uuid4().hex, still_wanted=still_wanted)
    if outcome == "saved":
        queue_journaled_relation_drain(config)
    if outcome == "withdrawn":
        return {"has_it": "saved", "waits": "later", "not_open": "not_open"}.get(state, "withdrawn")
    return {"saved": "saved", "unchanged": "saved", "changed": "later"}.get(outcome, "refused")


def build_sound_lookup_worker(*, config: Mapping[str, object]):
    """The lane. Without both keys, or on a computer that makes no fingerprints (said once), it looks nothing up and
    only saves what was approved."""
    import uuid

    from music_app.services.acoustid_client import AcoustIdClient
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
    from music_app.services.library_browse_postgres import schedule_musicbrainz_correction_refresh
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker
    from music_app.services.sound_fingerprint import carried_fpcalc
    from music_app.services.sound_lookups_postgres import SoundLookups

    keys = {name: str(config.get(key) or "").strip() for name, key in (
        ("app_key", "ACOUSTID_APP_KEY"), ("user_key", "ACOUSTID_USER_KEY"))}
    client = ffmpeg = None
    if all(keys.values()):
        ffmpeg = resolve_ffmpeg_executable()
        if ffmpeg and carried_fpcalc():
            client = AcoustIdClient(**keys)
        else:
            _logger.info("Songs are not looked up by sound: this computer has no FFmpeg, or no fingerprint program is carried for it.")
    asks_discogs = bool(config.get("DISCOGS_CONSUMER_KEY") and config.get("DISCOGS_CONSUMER_SECRET"))
    return MusicBrainzEnrichmentWorker(
        processor=SoundLookupProcessor(store=SoundLookups(config), client=client, ffmpeg_executable=ffmpeg,
                                       asks_discogs=asks_discogs, save_release=partial(save_release, config),
                                       compare=partial(schedule_musicbrainz_correction_refresh,
                                                       config.get("ALBUM_HAVEN_APP_DATABASE_URL"))),
        worker_id=f"sound-lookups-{uuid.uuid4().hex[:12]}", batch_size=1, poll_seconds=10, concurrency=1)


def start_sound_lookup_worker(app):
    """Start the lane beside the MusicBrainz enrichment, whose open matches it reads: same switch, same database."""
    config = app.state.config
    if (getattr(app.state, "sound_lookup_worker", None) is not None
            or config.get("MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED", config.get("MUSICBRAINZ_ENRICHMENT_ENABLED")) is not True
            or not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()):
        return
    worker = build_sound_lookup_worker(config=config)
    app.state.sound_lookup_worker = worker
    worker.start()


def wake_sound_lookup_worker(app) -> None:
    """A change of the Edits Queue was approved: a release among them is saved now, not at the lane's next pass."""
    worker = getattr(app.state, "sound_lookup_worker", None)
    if worker is not None:
        worker.wake()


async def stop_sound_lookup_worker(app) -> None:
    worker = getattr(app.state, "sound_lookup_worker", None)
    if worker is not None:
        app.state.sound_lookup_worker = None
        await worker.stop()
