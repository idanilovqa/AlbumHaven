"""One album's cover at a time, in the background: the cover of its release by id first, at once; then, with the
server's switch on, Claude's look at every cover found, and the better one or the second one put in place. An album no
free source has a cover for ends as one without: no search is paid for.

The front cover the Cover Art Archive has for the very release an album certainly is needs no look by Claude. It says
which picture is right; the largest copy of that picture the music services have is put in, or itself if none is larger.
Only where a picture at hand shows its artwork without a band is it looked at for a paper strip first.

The first model looks at every picture. The stronger one looks again at a shown cover that it called wrong, but not
clearly, and at what it left open while the album has no clean right cover, and decides whether two right covers are
two. Of an album that is certainly a release, the cover its Discogs release or its release group has needs no proof
either: for an album without a cover it is put in, and nobody is asked while it is the album's only candidate front and
no picture at hand shows its artwork without a band over it. Else it is looked at once for edition words, stickers and
banners. A proven front is the album's own also where it is small (``_small_but_own``), and gives way to a larger copy
of itself found later (``_by_its_release``).

Free checks come first: size, shape, and the picture's signature, so each picture is asked about once, however many
addresses, sizes and formats it was found in. A cover the library owner chose, or that came with the album, is left at
the first read, and again by the writers themselves. Only a user's own "Check cover" and the check of existing covers
look at one of the two, or at the cover of an album whose folder holds other albums too, and then what was seen is told.

A cover Claude finds clearly wrong gives way to a proven one, wherever it came from, and its picture is kept for Undo
(``instead_of_the_wrong_one``). So does a right one under a paper strip, to the same artwork without it
(``_without_its_strip``). One that is wrong without a second sign (``_is_clear``, ``_both_agree``), one the owner chose,
and one that cannot be changed for this album alone stays: the other cover is suggested and told in the notification
panel, once.

The cover of another recording gives way without a question where the album's own cover is a file of its folder already
(``_own_from_the_folder``): that file is selected as it is, and nothing is written. Where the folder has none, the front
of the release the album certainly is, which its id proves, is written in its place (``_own_from_its_release``). Both
are recorded (``cover_changes``), and both keep the old picture for Undo.
"""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from music_app.services.album_linked_pages import LinkedPages
from music_app.services.album_research_calls import KeysPaused, NoAnswer, ResearchCalls, TryLater
from music_app.services.album_research_pages import fetch
from music_app.services.album_main_cover import is_main
from music_app.services.album_research_providers import ResearchReply, ResearchRequest, ResearchStopped
from music_app.services.artbox_same_picture import path_key
from music_app.services.cover_changes import BETTER_COPY, OWN_FROM_FOLDER, OWN_FROM_RELEASE, PUT_IN, WRONG_BY_ANSWER
from music_app.services.cover_choice import user_chose_the_cover
from music_app.services.cover_judgment import (
    AGREES, ASK_TIMES, CHOSEN, CONFIRMED, COULD_AGREE, DIFFERS, KEPT_REASON, NOT_CHECKED, NOT_FOUND, NOT_SURE, ONE_COVER, QUESTIONS,
    RELEASED_WITHOUT, RIGHT, TWO_COVERS, WRONG,
    AlbumNames, Choice, KeptFromAI, Outcome, PairVerdict, Picture, Verdict, as_read, check_request, check_verdict, choose,
    could_be_another_releases, groups_of, hint_key, is_another_releases, is_clearly_wrong, kept_pair, pair_request,
    pair_verdict, problem_of, problem_of_an_own_cover_in_the_folder, read_picture, same_or_none, sent_picture,
    without_kept_pictures)
from music_app.services.cover_judgment_apply import AlbumFiles, AlbumFolderUnavailable, CoverWriter, NewCover
from music_app.services.cover_judgment_postgres import CoverJudgmentPostgresRepository
from music_app.services.cover_provider_candidates import DISPLAY_ONLY_REMOTE_SOURCES, SERVICE_SOURCE_LABELS, CoverCandidate
from music_app.services.cover_provider_deadline import AutomaticCoverSearchFailed
from music_app.services.cover_provider_musicbrainz_caa import CoverArtUnavailable
from music_app.services.cover_paper_strip import has_a_strip_over, may_have_a_strip
from music_app.services.cover_other_recordings import ReadGroups, dated_like_another, described, read_others, shown_on
from music_app.services.cover_release_fit import MUSICBRAINZ, ReadTracks, is_another_release, release_of
from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge
from music_app.services.cover_web_pages import ReadBytes, covers_on, read_web_page, search_signature, stored_page_covers
from music_app.services.picture_signature import may_be_one_design, same_picture
from music_app.services.pictures_kept_from_ai import kept_from_ai

_LOGGER = logging.getLogger(__name__)
_IDLE = {"processed": False}
_DONE = {"processed": True, "state": "succeeded"}
_WAITS = {"processed": True, "state": "retry_wait"}
_LONGEST_REST = timedelta(hours=1)
REFUSED_AGAIN = timedelta(hours=1)
# Doubled with each outage in a row.
_ARCHIVE_AGAIN, _ARCHIVE_AGAIN_AT_MOST = timedelta(minutes=10), timedelta(hours=6)
_UNAVAILABLE_AGAIN = timedelta(hours=6)
_FOLDER_AGAIN = ASK_AGAIN = MATCHING_AGAIN = timedelta(days=1)
_REFUSED = "A cover was found, but it could not be put in this album's folder."
_NOTHING_FOUND = "None of the places looked at has a cover for this album."
_OWN_FROM_FOLDER = "Replaced with this album's own cover from its folder."
_OWN_FROM_RELEASE = "Replaced with this album's own cover."
# Said of a cover an id proves, which the app put in for an album that had none; and of the larger copy of it found later.
_PUT_IN = "Put in this album's own cover."
_LARGER_COPY = "Replaced with a larger copy of this album's cover."
# "No cover" is said after the free sources had their turn, or this long after the album began to wait.
_MATCHING_FOR = timedelta(days=7)
# A search that found nothing leaves no trace, so an album without one is not waited for long.
_SEARCHED_WITHIN = timedelta(days=1)
_FRONTS_GOOD_FOR = timedelta(days=30)
_OTHERS_GOOD_FOR = timedelta(days=180)
_OTHERS_IN_PART_GOOD_FOR = timedelta(days=7)
# Of the covers a search found, best first.
_CANDIDATES = 8
# Of the pictures on the pages that prove the album; they take their places from those a new search may find.
_PROVEN_ON_PAGES = 2
# Pictures laid over one with a paper strip, and what a clean one must have of the size of the other's shorter side.
_LAID_OVER, _NOT_CLEARLY_SMALLER = 6, 0.8
_JAPAN = "JP"
_WITHOUT_A_STRIP = "It is the album's cover without the paper strip."
# Begins the id of a cover listed for another edition of the album: no search by name found it.
_EDITION = "edition"
# An entry's priority: the user asked for this album, and an administrator had every existing cover looked at.
_ASKED, _EXISTING = 0, 3
# Stands for the address of the picture inside the music files.
_INSIDE = "embedded"


# The look's end for an album that is back where it was before it was asked for (``as_before_asked``): nothing more is written.
_AS_BEFORE = Outcome(NOT_CHECKED)


class CoverJudgmentProcessor:
    """``calls`` is None without a Claude key: covers by id still come, and the judgments wait. ``find_copy``: the best
    copy of the picture with that signature the free search finds under the album's names. ``find_covers``: every cover it
    finds. ``tell`` puts a suggestion in the notification panel. ``replace_when_both_agree``: see ``_AlbumStep._both_agree``."""

    def __init__(self, *, repository: CoverJudgmentPostgresRepository, writer: CoverWriter, calls: ResearchCalls | None,
                 read_fronts: Callable[[str, str], list[dict[str, str]]], download: Callable[[str], bytes | None],
                 find_copy: Callable[[Mapping[str, object], str], CoverCandidate | None] = lambda _album, _signature: None,
                 find_covers: Callable[[Mapping[str, object]], Sequence[CoverCandidate]] = lambda _album: (),
                 tell: Callable[..., None] = lambda *_what, **_more: None,
                 read_page: ReadBytes | None = None, read_tracks: ReadTracks | None = None, read_groups: ReadGroups | None = None,
                 should_stop: Callable[[], bool] = lambda: False, replace_when_both_agree: bool = False,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._repository = repository
        self._writer = writer
        self._calls = calls
        self._read_fronts = read_fronts
        # Each picture is marked where it is read, by its address, when it is one that is kept from AI.
        self._download = lambda url: as_read(download(url), url)
        self._find_copy = find_copy
        self._find_covers = find_covers
        self._tell = tell
        self._read_page = lambda url, kinds: (opened[0], opened[1], as_read(opened[2], url)) if (
            opened := (read_page or _read_page)(url, kinds)) else None
        self._read_tracks = read_tracks
        self._read_groups = read_groups
        self._should_stop = should_stop
        self.replace_when_both_agree = replace_when_both_agree
        self._now = now
        self._rest_until: datetime | None = None
        self._archive_rests_until: datetime | None = None
        self._outages = 0

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        now = self._now()
        judging = self._calls is not None and (self._rest_until is None or now >= self._rest_until)
        entry = self._repository.claim(worker_id=worker_id, now=now, judging=judging, fetching=self._fetches(now))
        if entry is None:
            return dict(_IDLE)

        def put_back(after: timedelta, **how: bool) -> dict[str, object]:
            now = self._now()
            self._repository.put_back(entry, at=now + after, now=now, **how)
            return dict(_WAITS)

        try:
            outcome = self._look(entry)
            # Inside: an outcome the table refuses puts the album back like any other failure, and leaves no lease.
            if outcome is not None and outcome is not _AS_BEFORE:
                self._repository.finish(entry, outcome, now=self._now())
        except (KeysPaused, TryLater, ResearchStopped) as pause:
            put_back(pause.after if isinstance(pause, TryLater) else timedelta(0))
            now = self._now()
            if isinstance(pause, TryLater):
                self._rest_until = now + pause.after
            elif isinstance(pause, KeysPaused):
                self._rest_until = min(pause.until or now + _LONGEST_REST, now + _LONGEST_REST)
            return dict(_IDLE)
        except LookAgain as later:
            return put_back(later.after, counted=later.counted)
        except AlbumFolderUnavailable:
            return put_back(_FOLDER_AGAIN)
        except Exception as error:
            if isinstance(error, CoverArtUnavailable):
                # It is likely down for the next album too; the judgments go on. An outage uses up no try of this one.
                put_back(_UNAVAILABLE_AGAIN)
                self._rest_the_archive(timedelta(seconds=error.after))
                return dict(_WAITS)
            put_back(timedelta(hours=min(2 ** min(int(entry["attempt_count"]), 8), 24 * 7)), counted=True)
            # The type only: a message can carry a path or a provider's text.
            _LOGGER.warning("A cover check failed safely (%s).", type(error).__name__)
            return dict(_WAITS)
        self._outages = 0
        if outcome is None:
            put_back(timedelta(0), by_id_done=True)
        return dict(_DONE)

    def _fetches(self, now: datetime) -> bool:
        return self._archive_rests_until is None or now >= self._archive_rests_until

    def _rest_the_archive(self, asked: timedelta) -> None:
        now = self._now()
        if self._fetches(now):  # Else another reader has just met the same outage.
            self._archive_rests_until = now + max(asked, min(_ARCHIVE_AGAIN * 2 ** self._outages, _ARCHIVE_AGAIN_AT_MOST))
            self._outages = min(self._outages + 1, 8)

    def _look(self, entry: Mapping[str, object]) -> Outcome | None:
        """None: the release's own covers were fetched, and the rest is Claude's."""
        album = self._repository.album(entry["album_id"])
        if album is None or album["chosen"] and entry["priority"] not in (_ASKED, _EXISTING):
            return Outcome(CHOSEN)
        outcome = self._look_at(entry, album)
        if outcome is None and (entry["priority"] == _ASKED or entry.get("free_look")) and (
                self._calls is None or not album["checks_on"]):
            # Asked for, and nothing new to say: the album knows what it knew, where it was.
            if entry["priority"] == _ASKED and self._repository.as_before_asked(entry):
                return _AS_BEFORE
            outcome = self._without_a_question(entry, album)
        # What is suggested for a chosen cover is kept beside its state.
        return Outcome(CHOSEN) if album["chosen"] and outcome is not None else outcome

    def _without_a_question(self, entry: Mapping[str, object], album: Mapping[str, object]) -> Outcome | None:
        """The end of a free look while nobody may be asked about covers, and that found nothing to say, for an album
        whose place before it was not kept (a look a changed release brought): the album is where one nobody asked about is. A cover that came with it, or a settled one, is not checked;
        one without a cover, or with one the app put in, waits in its own line as before the request."""
        if album["settled"] or album["cover_path"] and not album["app_wrote"] or album["linked_url"]:
            return Outcome(NOT_CHECKED)
        self._repository.wait_unasked(entry)
        return None

    def _look_at(self, entry: Mapping[str, object], album: Mapping[str, object]) -> Outcome | None:
        asked, existing = entry["priority"] == _ASKED, entry["priority"] == _EXISTING
        told = asked or existing
        if album.get("replacement_unrecorded"):
            # Every cover the app put in for another one has its record (cover_changes): one made before records were
            # kept, or by a look that stopped before its record, gets it here, by the album's key.
            self._repository.record_replacement_later(album)
        if not asked and album["undecided"]:
            # Which album it is comes first: its release, its track list and its corrected names are what covers are
            # looked for by. Its first decision, also one that found nothing, brings it back at once.
            raise LookAgain(MATCHING_AGAIN)
        if not told and album.get("own_from_folder"):
            return Outcome(CONFIRMED, _OWN_FROM_FOLDER)  # Selected in a look that did not end: it is said, and Undo stays.
        if not told and (album["settled"] or album["cover_path"] and not album["app_wrote"]):
            return Outcome(NOT_CHECKED)
        files = self._writer.files(album)
        shared = files is None
        linked = told and album["linked_url"] is not None
        if shared and told:
            files = self._writer.shown(album) or (AlbumFiles(None, frozenset(), None) if linked else None)
        if files is None:
            return Outcome(NOT_CHECKED if album["cover_path"] else NOT_SURE,
                           "This album has no folder of its own, so no cover is put in for it.")
        linked = linked and files.cover is None
        raw = self._writer.read(files.cover) if files.cover else self._download(album["linked_url"]) if linked else None
        if files.cover and raw is None and album["app_wrote"] and not asked:
            raise AlbumFolderUnavailable  # Held by another program, say: no reason to give the album up.
        # The file itself tells: one put in its place, or in the folder, since the last scan is not the app's either.
        replaceable = not shared and not linked and (files.cover is None or album["app_wrote"] and raw is not None
                                      and hashlib.sha256(raw).hexdigest() == album["cover_revision"])
        if not replaceable and not told:
            return Outcome(NOT_CHECKED)
        step = _AlbumStep(self, entry, album, files, raw, may_write=replaceable and not album["settled"] and not existing,
                          may_replace=not shared and not has_users_choice(album) and not album["has_artbox"], linked=linked)
        if existing and step.current is None:
            return Outcome(NOT_CHECKED)  # Its cover is gone or unreadable: there is nothing to tell about.
        if step.current is None and (files.cover is not None or linked or album["settled"]):
            return Outcome(NOT_SURE, "The album's cover file could not be read.")
        return step.look()

    def fronts(self, entity: str, mbid: str) -> list[dict[str, object]]:
        """The archive's front covers of a release (group), asked once and kept."""
        now = self._now()
        stored = self._repository.fronts(entity, mbid, since=now - _FRONTS_GOOD_FOR)
        if stored is None:
            stored = self._read_fronts(entity, mbid)
            self._repository.save_fronts(entity, mbid, stored, now=now)
        return stored

    def other_recordings(self, album: Mapping[str, object], *, last_try: bool) -> list[dict[str, object]] | None:
        """The other release groups the album's one could be mistaken for, read once and kept. None: unread to the last."""
        group = album["release_group_mbid"]
        if not group or self._read_groups is None:
            return []
        now = self._now()
        stored = self._repository.other_recordings(group, since=now - _OTHERS_GOOD_FOR)
        if stored is not None:
            return stored
        unread = []

        def front(other: str) -> bytes | None:
            listed = self.fronts("release-group", other)[:1]
            raw = self._download(str(listed[0].get("thumbnail_url") or listed[0]["url"])) if listed else None
            if listed and raw is None:
                unread.append(other)
            return raw

        found = read_others(album, self._read_groups, front)
        if (found is None or unread) and not last_try:
            raise LookAgain(ASK_AGAIN, counted=True)
        if found is not None:  # A front that cannot be had is tried again after a week.
            self._repository.save_other_recordings(group, found, now=now - _OTHERS_GOOD_FOR + _OTHERS_IN_PART_GOOD_FOR if unread else now)
        return found

    def ask_paid(self, entry: Mapping[str, object], request: ResearchRequest, read: Callable[[ResearchReply], object]) -> tuple:
        """The answer with its provider and model. None for no usable one once the album has had its tries: the caller
        keeps that as "not sure", so the same question is not paid for again at the next look."""
        without_kept_pictures(request)
        if not self._repository.may_ask(entry):
            raise ResearchStopped()
        try:
            key, reply = self._calls.ask_providers(request)
            provider, model, answer, final = key.provider, reply.model, read(reply), False
        except NoAnswer as nothing:
            provider, model, answer, final = nothing.provider, nothing.model, None, nothing.final
        if answer is None and not final and int(entry["attempt_count"]) < ASK_TIMES:
            raise LookAgain(ASK_AGAIN, counted=True)
        return answer, provider, model


class _AlbumStep:
    """What one look at an album keeps in memory: its pictures' bytes, dropped with it."""

    def __init__(self, owner: CoverJudgmentProcessor, entry: Mapping[str, object], album: Mapping[str, object],
                 files: AlbumFiles, cover: bytes | None, *, may_write: bool, may_replace: bool, linked: bool) -> None:
        """``may_replace``: a cover found wrong, also one that is not the app's. ``linked``: the cover is shown from its address."""
        self._owner = owner
        self._repository = owner._repository
        self._writer = owner._writer
        self._entry = entry
        self._asked = entry["priority"] == _ASKED
        self._existing = entry["priority"] == _EXISTING
        self._last_try = int(entry["attempt_count"]) >= ASK_TIMES
        self._tracks: dict[tuple[str, str], tuple[list[dict[str, object]], str | None] | None] = {}
        self._pictures_asked_about = 0
        self._album = album
        self._files = files
        self._may_write = may_write
        self._may_replace = may_replace
        self._linked = linked
        self._current_places = (album["linked_url"], album["linked_source"], album["linked_album_url"]) if linked else (album["cover_source"],)
        self._raw: dict[str, bytes] = {}
        self._found: dict[str, Mapping[str, object]] = {}
        self._unreached = False
        known = self._repository.pictures(album)
        self._seen_elsewhere = {url: seen for url, seen in known.items() if seen.get("only_compared")}
        self._known = {url: seen for url, seen in known.items() if url not in self._seen_elsewhere}
        self._names = AlbumNames.of(album)
        self.current = self._read_current(cover)
        # The album has one candidate front, no picture shows it without a band over it, and nobody asked for a look: one an
        # id proves is asked about by nobody.
        self._lone_front = False
        self._others: Sequence[Mapping[str, object]] | None = None
        self._on_pages: list[dict[str, object]] | None = None
        self._on_proving: list[Picture] | None = None
        self._proving_unread = False

    def look(self) -> Outcome | None:
        by_id_done = self._entry["by_id_done"]
        try:
            return self.judge() if by_id_done else self.cover_by_id()
        except _Gone as gone:
            # The album has other covers to go by, or none: it is looked at again without this one.
            self._repository.save_picture(self._album, {**self._known[gone.url], "problem": "gone"})
            if by_id_done:
                raise LookAgain(timedelta(0)) from None
            return None

    # --- By id ---

    def cover_by_id(self) -> Outcome | None:
        """Fetches the release's own covers. The front of the release the album certainly is ends it (``_by_its_release``).
        A certain Discogs release's is shown at once too; where covers are checked, the look for what was added to it
        follows (``judge``). A release group's is any edition's: suggested, and judged."""
        if self._existing and self._seen_elsewhere and (outcome := self._settled_unread()) is not None:
            return outcome
        if self.current is None and not self._asked and self._album.get("main_read") is False \
                and self._owner._now() - self._entry["waiting_since"] < _SEARCHED_WITHIN:
            raise LookAgain(MATCHING_AGAIN)  # The fronts of its editions are being read: they tell the album's main cover.
        pictures = self._pictures_by_id()
        trusted = next((picture for picture in pictures if picture.trusted), None)
        if self._existing:
            kept = self._answer()
            self._keep_for_the_estimate(kept and _kept(kept), pictures)
        if (other := self._recording_shown(pictures)) is not None:
            fixed = self._own_from_the_folder(pictures)
            if fixed is None:
                fixed = self._own_from_its_release(pictures)
            if fixed:
                return fixed
            if self._can_be_asked_about():
                return None
            if not self._album["chosen"]:
                return self._told_of_another_recording(other, pictures)
        if not self._existing and not self._own(pictures):
            self._other_recordings()  # Its release has no cover to go by, so the search by name must know them.
        if trusted is None:
            if self._unreached and not self._last_try:
                raise LookAgain(ASK_AGAIN, counted=True)
            if self._existing:
                return self._said_before()
            if self.current is not None or pictures or self._candidates():
                return None
            self._wait_for_free_sources()
            # Nothing to judge: said at once, also where covers are not checked.
            return None if self._page_covers() else self._without_a_cover([], [])
        if self._existing:
            # The same picture as its release's own, or as the album's main one, is settled here, free of charge. Nothing is put
            # in its place.
            same = next((picture for picture in pictures if picture.trusted and same_picture(self.current.signature, picture.signature)), None)
            if same is None:
                return self._said_before()
            return None if self._strip_is_open() else Outcome(CONFIRMED, _by_id_reason(self._found[str(same.url)]))
        if (outcome := self._by_its_release(pictures)) is not None:
            return outcome
        if self.current is None:
            if self._writer.contradicts_embedded(self._files, self._bytes(trusted)):
                return None
        elif self._asked or not same_picture(self.current.signature, trusted.signature):
            return None
        if (self.current is None or self.current.edge < trusted.edge) and not self._write(trusted):
            return Outcome(NOT_SURE, _REFUSED)
        # Its id proves it, so nobody is asked whether it is the album's. Only beside another candidate front is it
        # looked at for what was added to it (``judge``, which knows the pictures: ``_lone_front``).
        another = any(not same_picture(picture.signature, trusted.signature) for picture in pictures) or bool(self._candidates()) \
            or self._may_have_a_strip(trusted)
        return None if self._owner._calls and another else Outcome(CONFIRMED, _PUT_IN)

    def _by_its_release(self, by_id: Sequence[Picture]) -> Outcome | None:
        """The end for an album that is certainly a release the archive has a front cover of, and that has no cover or this
        one: the largest copy of it, or of the album's main cover. None for any other, and when the user asked for a look.
        Where the app shows the edition's own, the look at the editions puts the main one before it."""
        certain = [picture for picture in by_id if self._is_certain_front(picture)]
        if not certain or self._asked or not self._may_write:
            return None
        own = next((picture for picture in certain if self.current is not None and same_picture(self.current.signature, picture.signature)),
                   certain[0])
        front = self._front(own, by_id) if self.current is None or self._may_replace else own
        if self.current is not None and not any(same_picture(self.current.signature, one.signature) for one in (own, front)):
            return None
        if self.current is None and all(self._writer.contradicts_embedded(self._files, self._bytes(one)) for one in {own, front}):
            return None
        if self.current is not None and not same_picture(self.current.signature, front.signature):
            return self._put_in(front, Verdict(RIGHT, _WITHOUT_A_STRIP), wrong=True)
        if self._strip_goes_first(front):
            return None  # ``judge`` looks at it once, and puts in the same artwork without the strip.
        found = self._candidates()
        if not self._album["searched"] and (copy := self._owner._find_copy(self._album, front.signature)) is not None:
            found.append(_searched(copy))
        largest = max(self.current.edge if self.current else 0, front.edge)
        best = self._largest_copy(front, found, larger_than=largest)
        if self.current is not None and self.current.edge < best.edge and self._may_replace:
            # A larger copy of the cover the app put in: the smaller one is kept for Undo, and the change is recorded.
            return Outcome(CONFIRMED, _LARGER_COPY) if self._replace(best, kind=BETTER_COPY, reason=_LARGER_COPY) \
                else Outcome(NOT_SURE, _REFUSED)
        if (self.current is None or self.current.edge < best.edge) and not self._write(best):
            return Outcome(NOT_SURE, _REFUSED)
        # A cover put in for another one keeps what is said of it by its source.
        return Outcome(CONFIRMED, _by_id_reason(self._found[str(own.url)]) if self._album.get("replaced") else _PUT_IN)

    def _largest_copy(self, own: Picture, covers: Sequence[Mapping[str, object]], *, larger_than: int) -> Picture:
        copies = [picture for cover in covers if min(int(cover.get(side) or 0) for side in ("width", "height")) > larger_than
                  and (picture := self._picture(cover)) is not None and same_picture(own.signature, picture.signature)]
        return max([own, *copies], key=lambda picture: picture.edge)

    def _settled_unread(self) -> Outcome | None:
        """An existing cover that needs no download: what its release's covers look like is known from another copy of the
        library (``only_compared``), and it is one of them, or was found right."""
        main = self._main_cover()
        covers = [*main, *self._covers_by_id()]
        known = [*({"signature": cover["signature"]} for cover in main),
                 *(self._seen_elsewhere.get(str(cover["url"])) or self._known.get(str(cover["url"])) for cover in covers[len(main):])]
        same = [cover for cover, seen in zip(covers, known)
                if seen and seen["signature"] and same_picture(self.current.signature, str(seen["signature"]))]
        if all(cover["by_id"] == "discogs_release" for cover in same) and (
                shown_on(self.current.signature, self._other_recordings()) is not None or self._others_unread):
            return None  # Only the look at the pictures themselves tells it from the other recording's.
        if same and self._strip_is_open():
            return None
        if trusted := next((cover for cover in same if cover["trusted"]), None):
            return Outcome(CONFIRMED, _by_id_reason(trusted))
        kept = self._answer()
        if kept is None or kept["verdict"] != RIGHT or kept["second_opinion_due"] or not all(known) or self._strip_is_open():
            return None
        self._keep_for_the_estimate(_kept(kept), [])
        return _told(_kept(kept))

    def _is_certain_front(self, picture: Picture) -> bool:
        """The cover of the release the album certainly is, or the main one of its release group."""
        found = self._found[str(picture.url)]
        return picture.trusted and (found["by_id"] == "release" or bool(found.get("main")))

    def _own(self, by_id: Sequence[Picture]) -> list[Picture]:
        """Of the covers fetched by id, those of the matched MusicBrainz release and its group."""
        return [picture for picture in by_id if self._found[str(picture.url)]["by_id"] in ("release", "release_group")]

    def _other_recordings(self) -> Sequence[Mapping[str, object]]:
        if self._others is None:
            found = self._owner.other_recordings(self._album, last_try=self._last_try)
            self._others = found or ()
            self._others_unread = found is None
        return self._others

    def _is_another_recordings(self, picture: Picture) -> bool:
        """Also when the others could not be read: nothing found by name is taken on trust then."""
        others = self._other_recordings()
        return self._others_unread or shown_on(picture.signature, others) is not None

    def _asked_names(self) -> AlbumNames:
        return replace(self._names, others_named_so=tuple(self._other_recordings()))

    def _recording_shown(self, by_id: Sequence[Picture]) -> Mapping[str, object] | None:
        """For an album that shows the cover of another release group of its name, a re-recording that of its original
        say, while its own has another one: that group."""
        own = self._own(by_id)
        if self.current is None or not own or any(same_picture(picture.signature, self.current.signature) for picture in by_id):
            return None
        other = shown_on(self.current.signature, self._other_recordings())
        if other is None or any(may_be_one_design(picture.signature, self.current.signature) for picture in own):
            return None  # Both releases may show one design in two scans. Only the look at it can tell.
        return other

    def _can_be_asked_about(self) -> bool:
        """Whether Claude may judge the shown cover now: covers are checked, and it is not a picture kept from AI."""
        if self._owner._calls is None or not self._album["checks_on"] or self._kept_from_ai(self.current):
            return False
        # A file the app wrote whose source was not recorded may be the album's Discogs picture.
        return not self._album["app_wrote"] or bool(self._album.get("cover_source")) or not any(
            same_picture(picture.signature, self.current.signature) for cover in self._covers_by_id()
            if cover["source"] == "discogs" and (picture := self._picture(cover)) is not None)

    def _judge_another_recordings(self, other: Mapping[str, object], by_id: Sequence[Picture]) -> Outcome:
        """The shown cover is that of another recording. One question, which says so: "wrong" has it replaced as any wrong
        cover. Whatever else is answered, and where it cannot be asked about, it is told and stays."""
        if self._can_be_asked_about():
            verdict, close = self._verdict([self.current], by_id, cover_of=other)
            verdict = close(False) if close else verdict
            if self._existing:
                self._keep_for_the_estimate(verdict, by_id)
            if verdict.verdict == WRONG:
                # The pictures are the second sign, not the words: both recordings carry the same ones.
                outcome = self.instead_of_the_wrong_one(replace(verdict, clear=True, seen=None), by_id)
                # It stays: named in Cover Look Up with both pages, and nothing on the album's card doubts it.
                return outcome if outcome.state == CONFIRMED else replace(self._another_recordings(other), nothing_against=True)
        return self._another_recordings(other) if self._album["chosen"] else self._told_of_another_recording(other, by_id)

    def _told_of_another_recording(self, other: Mapping[str, object], by_id: Sequence[Picture]) -> Outcome:
        """Free of charge: the album's own cover is suggested, and nothing is changed."""
        own = self._own(by_id)[0]
        if self._may_be_offered(own):
            self._repository.suggest_cover(self._album, str(own.url))
        return self._another_recordings(other)

    def _own_from_the_folder(self, by_id: Sequence[Picture]) -> Outcome | bool | None:
        """For a shown cover that is another recording's (``_recording_shown``), free of charge and without a question: an
        image file of the album's own folder that is the same picture as the front of the release the album certainly is
        becomes its cover, as the file it is. Nothing is written into the folder; the old cover is kept for Undo, which
        makes it the user's choice. None: the folder has no such file. False: it has one, and it could not be selected,
        so nothing else is tried for the album in this look. Only while the library's "Fix certain cover problems
        automatically" is on, which it is unless turned off; it needs no key and no approval. Never for a cover chosen or
        saved in the app, one in an artbox, or one of an album without a folder of its own."""
        album, files = self._album, self._files
        if not (album.get("fixes_covers") and self._may_replace and not self._linked and files.folder is not None
                and album["cover_path"]):
            return None
        own = [picture for picture in by_id if picture.trusted and self._found[str(picture.url)]["by_id"] == "release"]

        def is_own(signature: object) -> bool:
            return any(same_picture(signature, picture.signature) for picture in own)

        # What the folder's listing says of its pictures; what the other files show is no evidence.
        listed = [picture for picture in self._repository.folder_pictures(album, files.folder, files.track_paths)
                  if path_key(picture["path"]) != path_key(files.cover) and is_own(picture["picture_signature"])] if own else []
        if not listed:
            return None
        path = Path(str(max(listed, key=lambda picture: (
            min(int(picture.get("width") or 0), int(picture.get("height") or 0)), str(picture["path"])))["path"]))
        # The file as it is now: a listing can be older than its folder.
        raw = self._writer.read(path)
        read = read_picture(raw) if raw else None
        if read is None or not is_own(read[0]) or problem_of_an_own_cover_in_the_folder(read[1], read[2]) is not None:
            return None
        key = self._pair_key(Picture(*read, path=str(path)))
        change = {"kind": OWN_FROM_FOLDER, "reason": _OWN_FROM_FOLDER, "path": str(path), "width": read[1], "height": read[2]}
        try:
            selected = self._writer.write_covers(
                album, files, [path], over=self._over(), instead=True,
                noted=lambda connection, _selected: self._repository.remember_replaced(
                    album, str(album["cover_path"]), key=key, connection=connection, change=change))
        except (ValueError, OSError) as error:
            # Not a file the album can show as it is: all stays, and the look goes on. The type only, as for any failure.
            _LOGGER.warning("An album's own cover in its folder could not be selected (%s).", type(error).__name__)
            return False
        # Refused: it is another cover by now, or the user's. Told as before.
        return Outcome(CONFIRMED, _OWN_FROM_FOLDER) if selected else False

    def _own_from_its_release(self, by_id: Sequence[Picture]) -> Outcome | None:
        """For a shown cover that is another recording's, with no file of the album's folder that is its own cover
        (``_own_from_the_folder``): the front of the release the album certainly is, which its id proves, is written as
        the album's cover by the writer every replaced cover goes through (``_replace``): the old picture is kept, and
        Undo makes it the user's choice. Free of charge and without a question, under the same setting and for the same
        albums as a file of the folder. The largest copy at hand is taken. It may be smaller than a cover the app puts
        in from elsewhere, since it is the album's own: from 300 on its shorter side and square within 3 %; what is
        shorter than the app wants of a cover stays known as poor art by its saved size, as for any cover. None: nothing
        was changed."""
        album = self._album
        if not (album.get("fixes_covers") and self._may_replace and self._files.folder is not None):
            return None
        own = [picture for picture in by_id if picture.trusted and self._found[str(picture.url)]["by_id"] == "release"]
        if not own:
            return None
        at_hand = self._candidates()
        best = max((self._largest_copy(picture, at_hand, larger_than=picture.edge) for picture in own), key=lambda picture: picture.edge)
        if problem_of_an_own_cover_in_the_folder(best.width, best.height) is not None:
            return None
        return Outcome(CONFIRMED, _OWN_FROM_RELEASE) if self._replace(best, kind=OWN_FROM_RELEASE, reason=_OWN_FROM_RELEASE) else None

    def _another_recordings(self, other: Mapping[str, object]) -> Outcome:
        album = self._album
        matched = {"title": album["release_title"] or album["title"], "year": album["group_year"]}
        group = "https://musicbrainz.org/release-group/"
        return Outcome(
            NOT_SURE, f"This is the cover of {described(other)}, another recording. This album is matched to {described(matched)},"
            " which has a cover of its own.",
            other_recording={"title": other["title"], "year": other["year"], "url": f"{group}{other['id']}",
                             "own_url": f"{group}{album['release_group_mbid']}"})

    def _is_not_this_albums(self, picture: Picture, by_id: Sequence[Picture], year: object = None) -> bool:
        """Whether a cover that was found by name is left out. An album that is certainly a release with a cover of its
        own takes no other; for any matched one, that of another recording is never offered."""
        if not self._album["release_group_mbid"]:
            return False
        own = self._own(by_id)
        if any(same_picture(mine.signature, picture.signature) for mine in own):
            return False
        if own and self._album["release_certain"]:
            return True
        return self._is_another_recordings(picture) or dated_like_another(year, self._album["group_year"], self._other_recordings())

    def _said_before(self) -> Outcome | None:
        """An existing cover with a final verdict, given here or brought from another copy of the library, costs nothing. A
        wrong one, or one with a paper strip, is left to ``judge``: this step runs while cover checks are off too, and then
        nothing is replaced."""
        kept = self._answer()
        if kept is None or kept["second_opinion_due"] or kept["verdict"] == WRONG or self._strip_is_open():
            return None
        return self.check_existing()

    def _answer(self) -> Mapping[str, object] | None:
        """The kept answer about the shown cover."""
        kept = same_or_none(self._repository.verdicts(self._album, self._names), self.current.signature)
        return None if kept is not None and self._is_older_than(self._album["cover_hint"], kept) else kept

    @staticmethod
    def _is_older_than(hint: Mapping[str, object] | None, kept: Mapping[str, object]) -> bool:
        """Whether an answer that let the shown cover stand was given without this hint of album research."""
        return bool(hint) and kept["verdict"] != WRONG and kept["weighed_hint"] != hint_key(hint)

    def _keep_for_the_estimate(self, said: Verdict | None, by_id: Sequence[Picture]) -> None:
        """What was said about an existing cover, and whether a wrong one would give way without a question."""
        self._repository.keep_for_the_estimate(self._album, None if said is None or said.kept_from_ai else said.verdict,
                                               own_cover_proven=self._certain_own(by_id) is not None)

    def _pictures_by_id(self) -> list[Picture]:
        covers = self._covers_by_id()
        own = self._listed([cover for cover in covers if cover["by_id"] != "discogs_release"])
        if not any(self._is_certain_front(picture) and self._is_main(picture) for picture in own):
            own = self._listed(self._main_cover()) + own
        # A Discogs release is matched by names, songs and year: it can be the other recording's.
        return own + self._listed([cover for cover in covers if cover["by_id"] == "discogs_release"], leave_out=lambda picture: (
            not any(same_picture(mine.signature, picture.signature) for mine in own) and self._is_another_recordings(picture)))

    def _listed(self, covers: Sequence[Mapping[str, object]], *, leave_out: Callable[[Picture], bool] = lambda _picture: False) -> list[Picture]:
        """The usable ones, shown in Cover Look Up too: a search that ended since may have put its own list there."""
        pictures = [picture for cover in covers if (picture := self._picture(cover)) is not None and not leave_out(picture)]
        self._repository.list_covers(self._album, [self._candidate(self._found[str(picture.url)], picture) for picture in pictures
                                                   if self._may_be_offered(picture)])
        return pictures

    def _main_cover(self) -> list[dict[str, object]]:
        """The album's main cover, where the fronts of its editions tell it for certain (``album_main_cover``). An album's
        page is about the album: it goes before the cover of the edition the files are from, where that is another one."""
        main, album = self._album.get("main_cover"), self._album
        return [{**main, "by_id": "release_group", "entity_id": album["release_group_mbid"], "trusted": album["release_certain"],
                 "main": True}] if main else []

    def _is_main(self, picture: Picture) -> bool:
        return is_main(self._album.get("main_cover"), picture.signature)

    def _covers_by_id(self) -> list[dict[str, object]]:
        """Best evidence first: the release, its release group, then the album's Discogs release."""
        album = self._album
        covers = []
        for by_id, entity, mbid, year in (("release", "release", album["release_mbid"], album["release_year"]),
                                          ("release_group", "release-group", album["release_group_mbid"], album["group_year"])):
            if mbid and not covers:
                covers += self._fronts_by_id(by_id, entity, mbid, year, trusted=album["release_certain"])
        if album["discogs_url"]:
            covers.append({"url": album["discogs_url"], "thumbnail_url": album["discogs_thumbnail_url"], "source": "discogs",
                           "by_id": "discogs_release", "entity_id": str(album["discogs_release_id"]), "year": album["discogs_year"],
                           "trusted": album["discogs_certain"],
                           "album_url": f"https://www.discogs.com/release/{album['discogs_release_id']}"})
        return covers

    def _fronts_by_id(self, by_id: str, entity: str, mbid: object, year: object, *, trusted: object) -> list[dict[str, object]]:
        return [{**front, "source": "cover_art_archive", "by_id": by_id, "entity_id": mbid, "year": year, "trusted": trusted,
                 "album_url": f"https://musicbrainz.org/{entity}/{mbid}"} for front in self._owner.fronts(entity, str(mbid))[:1]]

    def _candidates(self) -> list[dict[str, object]]:
        """The covers a search found and kept, as it ranked them. Nothing is searched for here."""
        found = [candidate for candidate in self._album["candidates"] or []
                 if candidate.get("url") and candidate.get("art_kind") in ("cover", "", None) and not candidate.get("display_only")
                 and candidate.get("source") not in DISPLAY_ONLY_REMOTE_SOURCES and candidate.get("source") != "web"
                 and not (candidate.get("width") and candidate.get("height")
                          and problem_of(int(candidate["width"]), int(candidate["height"])))]
        return found[:_CANDIDATES]

    def _of_another_release(self, page: object, *, kept: bool = False) -> bool:
        """Whether a cover found by name comes from a release that is not this album: the audio play, the single or the
        other language's edition of the same name. Its track list tells, free of charge; such a cover is not judged.
        The album's own matched release was compared when it was matched. ``kept``: the cover comes from a page kept for
        the album, so an unread track list leaves it out now and the album is not begun anew."""
        album = self._album
        release = release_of(page)
        if release is None or self._owner._read_tracks is None or not album.get("tracks") \
                or release[1] in (album["release_mbid"], str(album["discogs_release_id"])):
            return False
        if release not in self._tracks:
            self._tracks[release] = self._owner._read_tracks(*release)
        read = self._tracks[release]
        if read is None:
            if not (kept or self._last_try):
                raise LookAgain(ASK_AGAIN, counted=True)
            return True  # Unread to the last: not offered as this album's.
        tracks, work = read
        own = album["release_group_mbid"] if release[0] == MUSICBRAINZ else album.get("discogs_master_id") if album["discogs_certain"] else None
        # A re-recording has the same songs: what it is a release of tells it apart.
        return bool(own and work and str(own) != work) or is_another_release(album, tracks)

    def _candidate(self, cover: Mapping[str, object], picture: Picture) -> dict[str, object]:
        """The cover as Cover Look Up lists the ones a search found."""
        if cover.get("main"):
            return edition_cover(cover, self._names, picture.width, picture.height)
        by_id = cover.get("by_id")
        kind = "web" if cover["source"] == "web" else by_id or "found"
        return listed_cover(cover, f"{kind}:{cover['entity_id'] if by_id else _address(cover['url'])}", self._names, picture.width, picture.height)

    # --- Pictures ---

    def _picture(self, cover: Mapping[str, object]) -> Picture | None:
        """The cover looked at: downloaded once, then known by its address."""
        url = str(cover["url"])
        self._found.setdefault(url, cover)
        seen = self._known.get(url)
        if seen is None:
            if self._owner._should_stop():
                raise ResearchStopped()
            raw = self._download(url)
            if raw is None:
                self._unreached = True
                return None
            read = read_picture(raw)
            signature, width, height = read or (None, None, None)
            seen = {"url": url, "source": str(cover.get("source") or "unknown")[:64], "by_id": cover.get("by_id"),
                    "entity_id": cover.get("entity_id"), "album_url": cover.get("album_url") or None,
                    "width": width, "height": height, "signature": signature,
                    "problem": problem_of(width, height, on_web=cover.get("source") == "web") if read else "unreadable"}
            self._repository.save_picture(self._album, seen)
            self._known[url] = seen
            self._raw[url] = raw
        if seen["problem"] and not (self._only_compared(seen) or self._small_but_own(seen, cover)):
            return None
        # Another shop's year is often that of its own digital edition.
        year = cover.get("year") if cover.get("source") in ("cover_art_archive", "discogs") else None
        return Picture(str(seen["signature"]), int(seen["width"]), int(seen["height"]), url=url,
                       trusted=bool(cover.get("trusted")), year=year if isinstance(year, int) else None,
                       site=cover.get("site") if cover.get("named")
                       else f"{SERVICE_SOURCE_LABELS[str(cover['source'])]}, for this album" if cover.get("trusted") else None)

    def _only_compared(self, seen: Mapping[str, object]) -> bool:
        """A release's own cover that is too small to be put in: the cover that is there is still compared with it."""
        return self._existing and seen["problem"] == "too_small" and seen["by_id"] is not None \
            and problem_of(int(seen["width"]), int(seen["height"]), only_compared=True) is None

    def _small_but_own(self, seen: Mapping[str, object], cover: Mapping[str, object]) -> bool:
        """For an album without a cover, or with one the app put in: the front an id proves is the album's own, from 300
        on its shorter side and square within 3 %. It is put in while no larger copy is at hand, and never offered or
        compared as a cover found by name is (``_may_be_offered``); what is shorter than the app wants of a cover stays
        known as poor art by its saved size."""
        return not self._existing and (self.current is None or bool(self._album["app_wrote"])) and seen["problem"] == "too_small" \
            and bool(cover.get("trusted")) and seen["by_id"] is not None \
            and problem_of_an_own_cover_in_the_folder(int(seen["width"]), int(seen["height"])) is None

    def _may_be_offered(self, picture: Picture) -> bool:
        return self._known[str(picture.url)]["problem"] is None

    def _download(self, url: str) -> bytes | None:
        """An address a web page gave is read by the reader that opens public addresses alone."""
        cover = self._found[url]
        if cover.get("source") != "web":
            return as_read(self._owner._download(url), cover.get("source"), cover.get("album_url"))
        opened = self._owner._read_page(url, ("image/",))
        return as_read(opened[2], cover.get("album_url")) if opened else None

    def _kept_from_ai(self, picture: Picture) -> bool:
        """Told before anything is downloaded for a question, and by what a download was marked as."""
        if isinstance(self._raw.get(str(picture.path or picture.url)), KeptFromAI):
            return True
        if picture.path:
            return kept_from_ai(*self._current_places)
        cover = self._found[str(picture.url)]
        return kept_from_ai(picture.url, cover.get("source"), cover.get("album_url"))

    def _read_current(self, raw: bytes | None) -> Picture | None:
        read = read_picture(raw) if raw else None
        if read is None:
            return None
        path = str(self._album["linked_url"] if self._linked else self._files.cover)
        self._raw[path] = as_read(raw, *self._current_places)
        return Picture(*read, path=path)

    def _bytes(self, picture: Picture) -> bytes:
        key = str(picture.path or picture.url)
        if key not in self._raw:
            raw = self._download(key)
            if raw is None:
                raise _Gone(key) if self._last_try else LookAgain(ASK_AGAIN, counted=True)
            self._raw[key] = raw
        return self._raw[key]

    def _new(self, picture: Picture) -> NewCover:
        cover = self._found[str(picture.url)]
        # Saved under the name of the source its terms come from, so the file is known by it at the next look.
        source = "discogs" if self._kept_from_ai(picture) else str(cover.get("source") or "unknown")
        return NewCover(self._bytes(picture), source, str(cover.get("album_url") or "") or None, str(cover.get("site") or "") or None)

    def _over(self) -> bytes | None:
        """The cover's file as it was looked at."""
        return self._raw[str(self.current.path)] if self.current and not self._linked else None

    def _write(self, picture: Picture, *, reason: str | None = None) -> bool:
        """False when it was refused and the album has had its tries. A cover put in where there was none is recorded
        (``cover_changes``), with ``reason``, what is said of it."""
        if self._writer.write_cover(self._album, self._files, self._new(picture), over=self._over()):
            if self.current is None:
                self._repository.remember_put_in(self._album, {
                    "kind": PUT_IN, "reason": (reason or _PUT_IN)[:600], "path": str(self._files.folder / "cover.jpg"),
                    "width": picture.width, "height": picture.height})
            return True
        if not self._last_try:
            raise LookAgain(REFUSED_AGAIN, counted=True)  # The album changed meanwhile: it is read anew.
        self._repository.suggest_cover(self._album, str(picture.url))
        return False

    # --- The judgment ---

    def check_existing(self) -> Outcome:
        """For a cover that came with its album: the first model's look at that one picture, beside the covers of the
        album's matched release, and the stronger one's when that calls it wrong. A doubt stays a doubt: it
        gets its certain release's own as a suggestion, and the owner decides."""
        by_id = self._pictures_by_id()
        if (other := self._recording_shown(by_id)) is not None:
            return self._judge_another_recordings(other, by_id)
        own = [picture for picture in by_id if picture.trusted and same_picture(picture.signature, self.current.signature)]
        verdict, close = self._verdict([self.current, *own], by_id)
        verdict = close(verdict.verdict == WRONG) if close else verdict
        self._keep_for_the_estimate(verdict, by_id)
        if verdict.verdict == WRONG:
            return self.instead_of_the_wrong_one(verdict, by_id)
        if (outcome := self._without_its_strip(self.current, verdict, by_id)) is not None:
            return outcome
        better = next((picture for picture in by_id if picture.trusted and self._may_be_offered(picture)), None)
        if verdict.verdict != RIGHT and better is not None and not self._album["chosen"]:
            self._repository.suggest_cover(self._album, str(better.url))
        return _told(verdict)

    def judge(self) -> Outcome:
        if self._existing:
            return self.check_existing()
        by_id = self._pictures_by_id()
        if (other := self._recording_shown(by_id)) is not None:
            return self._judge_another_recordings(other, by_id)
        if (outcome := self._by_its_release(by_id)) is not None:
            return outcome
        groups = groups_of([*([self.current] if self.current else []), *self._online(by_id)])
        self._lone_front = len(groups) == 1 and not self._asked and not self._may_have_a_strip(groups[0][0])
        judged = self._judged(groups[:QUESTIONS], by_id)
        choice = choose(judged, self._is_main)
        wrong = judged[0][1] if self.current is not None and judged[0][1].verdict == WRONG else None
        if wrong is not None and not (self._may_write and choice.cover and self._is_clear(wrong)):
            return self.instead_of_the_wrong_one(wrong, by_id, judged)
        if self.current is not None and (outcome := self._without_its_strip(self.current, judged[0][1], by_id)) is not None:
            return outcome
        if not self._may_write:
            return self._only_told(judged, choice.cover)
        if choice.second is not None:
            choice = self._compared(choice)
            if choice is None:
                return Outcome(CONFIRMED, "This album was released with two covers, and both are in its artbox.")
        cover = choice.cover
        if cover is None and self.current is None:
            return self._without_a_cover(judged, by_id)
        if cover is None or cover.path and cover.edge < automatic_cover_repair_minimum_edge():
            self._leave_to_owner(judged)
        # The current cover's group is the first.
        verdict = next(verdict for group, verdict in judged if cover in group) if cover else judged[0][1]
        if cover is not None and cover.path is None:
            return self._without_its_strip(cover, verdict, by_id) or self._put_in(cover, verdict, wrong=wrong is not None)
        if verdict.verdict != RIGHT and self._unreached and not self._last_try:
            raise LookAgain(ASK_AGAIN, counted=True)
        return _told(verdict)

    def _only_told(self, judged: list[tuple[list[Picture], Verdict]], cover: Picture | None) -> Outcome:
        """For a cover that is not the app's to change. Its group is the first."""
        if not self._album["chosen"]:  # Nothing is said against a choice that is not clearly wrong.
            if cover is None:
                self._leave_to_owner(judged)
            elif cover.path is None:
                self._repository.suggest_cover(self._album, str(cover.url))
        return _told(judged[0][1])

    def _put_in(self, cover: Picture, verdict: Verdict, *, wrong: bool = False) -> Outcome:
        """``wrong``: it takes the place of a wrong cover, which Undo brings back."""
        if self.current is None and self._writer.contradicts_embedded(self._files, self._bytes(cover)):
            self._repository.suggest_cover(self._album, str(cover.url))
            return Outcome(NOT_SURE, "A cover was found, but the album's files carry a different one inside.")
        if self._replace(cover) if wrong else self._write(cover, reason=_told(verdict).reason):
            return _told(verdict)
        if wrong:  # ``_write`` has suggested it.
            self._repository.suggest_cover(self._album, str(cover.url))
        return Outcome(NOT_SURE, _REFUSED)

    def _online(self, by_id: Sequence[Picture]) -> list[Picture]:
        """The covers fetched by id and those saved for the album."""
        return [*filter(self._may_be_offered, by_id), *self._found_by_name(self._candidates(), by_id)]

    def _found_by_name(self, covers: Sequence[Mapping[str, object]], by_id: Sequence[Picture]) -> list[Picture]:
        """Of covers found by name, the ones that can be this album's."""
        online = {picture.url: picture for cover in covers if not self._of_another_release(cover.get("album_url"))
                  and (picture := self._picture(cover)) is not None and not self._is_not_this_albums(picture, by_id, cover.get("year"))}
        return [picture for url, picture in online.items() if url not in {known.url for known in by_id}]

    # --- Without a paper strip ---

    def _strip_is_open(self) -> bool:
        """Whether the shown cover, right as far as is known, is to be looked at for a paper strip or freed of one, and may be."""
        if not self._can_be_asked_about():
            return False
        kept = self._answer()
        if kept is not None and kept["verdict"] != RIGHT:
            return False
        told = kept["paper_strip"] if kept is not None else None
        return self._may_have_a_strip(self.current) if told is None else bool(told)

    def _strip_goes_first(self, front: Picture) -> bool:
        """Whether a front an id proves is looked at for a paper strip before it is settled: a picture at hand shows the
        same artwork without a band. Of the covers saved for the album, those clearly smaller are not read for it."""
        if self.current is not None:
            asks = self._can_be_asked_about()
        else:
            asks = self._owner._calls is not None and self._album["checks_on"] and not self._kept_from_ai(front)
        if not asks:
            return False
        for cover in self._candidates():
            if min(int(cover.get(side) or 0) for side in ("width", "height")) >= _NOT_CLEARLY_SMALLER * front.edge:
                self._picture(cover)
        return self._may_have_a_strip(front) if self.current is None else self._strip_is_open()

    def _may_have_a_strip(self, cover: Picture) -> bool:
        """Whether a picture at hand shows the artwork of ``cover`` whole, where that has a band over one edge."""
        others = [*self._known.values(), *self._seen_elsewhere.values(), *self._repository.edition_pictures(self._album),
                  *({"signature": picture.signature} for cover in self._groups_front() if (picture := self._picture(cover)) is not None)]
        return any(other["signature"] and may_have_a_strip(cover.signature, other["signature"]) for other in others)

    def _groups_front(self) -> list[dict[str, object]]:
        """For a Japanese release: the front of any edition, which is often the first one's, elsewhere."""
        album = self._album
        if album["release_country"] != _JAPAN or not album["release_group_mbid"]:
            return []
        return self._fronts_by_id("release_group", "release-group", album["release_group_mbid"], album["group_year"], trusted=False)

    def _front(self, own: Picture, by_id: Sequence[Picture]) -> Picture:
        """The certain release's own cover. The archive's front of a Japanese release is often a scan with its paper strip:
        then the same artwork without it, where there is one."""
        japanese = self._album["release_country"] == _JAPAN and self._is_certain_front(own)
        return japanese and self._clean_copy(own, by_id) or own

    def _without_its_strip(self, cover: Picture, verdict: Verdict, by_id: Sequence[Picture]) -> Outcome | None:
        """For a right cover with a paper strip: the same artwork without it is put in and a shown picture kept, or, where the
        shown cover was chosen in the app or cannot be changed for this album alone, marked in Cover Look Up. Nothing says
        that the shown cover is wrong. None: it stays, or goes in as it is."""
        if self.current is not None and not self._can_be_asked_about():
            return None  # What is there is changed only while covers are checked.
        clean = self._clean_copy(cover, by_id) if verdict.verdict == RIGHT and verdict.paper_strip else None
        if clean is None:
            return None
        without = replace(verdict, reason=_WITHOUT_A_STRIP, paper_strip=False)
        if self.current is None:
            return self._put_in(clean, without)
        if self._may_replace and self._replace(clean):
            return _told(without)
        if self._repository.suggest_instead(self._album, self._listed_as(clean), because=None) is None and not self._last_try:
            raise LookAgain(REFUSED_AGAIN, counted=True)
        return None

    def _clean_copy(self, covered: Picture, by_id: Sequence[Picture]) -> Picture | None:
        """The largest picture that is surely the artwork of ``covered`` without the band over it, and not clearly smaller:
        from the album's releases, its other editions, the covers saved for it, else one new free search."""
        at_hand = [*(self._found[str(picture.url)] for picture in by_id), *self._groups_front(), *self._candidates(),
                   *({**row, "by_id": None} for row in self._repository.edition_pictures(self._album)
                     if row["signature"] and not row["problem"] and may_have_a_strip(covered.signature, row["signature"]))]
        clean = self._cleanest(covered, at_hand)
        if clean is None and self._album["searched_for_another"] != self._names.signature:
            clean = self._cleanest(covered, self._search_again())
        if clean is not None:
            self._saw_a_strip(covered)
        return clean

    def _cleanest(self, covered: Picture, covers: Sequence[Mapping[str, object]]) -> Picture | None:
        # Only the album's own Discogs release may give a picture of that source.
        allowed = [cover for cover in covers if cover.get("trusted") or not kept_from_ai(cover["url"], cover.get("source"), cover.get("album_url"))]
        pictures = {picture.url: picture for cover in allowed if (picture := self._picture(cover)) is not None
                    and self._may_be_offered(picture) and picture.edge >= _NOT_CLEARLY_SMALLER * covered.edge
                    and may_have_a_strip(covered.signature, picture.signature)}
        largest = sorted(pictures.values(), key=lambda picture: -picture.edge)[:_LAID_OVER]
        return next((picture for picture in largest if has_a_strip_over(self._bytes(covered), self._bytes(picture))), None)

    def _saw_a_strip(self, picture: Picture) -> None:
        """Cover Look Up lists this picture, from wherever it was read, after one without the strip."""
        urls = [url for url, seen in self._known.items() if seen["signature"] and same_picture(seen["signature"], picture.signature)]
        if urls:
            self._repository.saw_a_strip(self._album, urls)

    # --- In place of a wrong cover ---

    def instead_of_the_wrong_one(self, wrong: Verdict, by_id: Sequence[Picture],
                                 judged: Sequence[tuple[Sequence[Picture], Verdict]] = ()) -> Outcome:
        """For a shown cover that is wrong: a proven one is put in and the old picture kept, or, for a cover that is not clearly
        wrong, was chosen in the app or cannot be changed for this album alone, suggested. With none proven, the old one stays."""
        found = self._proven_cover(by_id)
        if found is None:
            if not self._album["chosen"]:
                self._leave_to_owner(judged)
            return _told(wrong)
        cover, verdict = found
        if same_picture(cover.signature, self.current.signature):
            return _told(verdict)  # Its release's id proves the very picture the answer spoke against.
        if self._may_replace and self._acts_on(wrong, by_id) and not self._files_carry_a_third(cover, by_id) \
                and self._replace(cover, kind=WRONG_BY_ANSWER, reason=f"Replaced a cover that looked wrong. {wrong.reason}"[:600]):
            return _told(verdict)
        self._suggest_instead(cover, wrong)
        return _told(wrong)

    def _acts_on(self, wrong: Verdict, by_id: Sequence[Picture]) -> bool:
        """Whether a cover the paid look calls wrong gives way by itself. The library lets the app fix certain cover
        problems, which it does unless that is turned off. The answer was read under the rule about a cover's own words
        (``Verdict.under_guard``): an old stored one only once the pass over stored doubts left it standing. And it has
        its second sign: what the answer says it saw or a hint of album research (``_is_clear``), or a second answer
        that shows another release's front as well (``_both_agree``). An answer whose second question is still owed
        has neither, and is asked first."""
        return self._album.get("fixes_covers") is not False and wrong.under_guard \
            and (self._is_clear(wrong) or self._both_agree(wrong, by_id))

    def _is_clear(self, wrong: Verdict) -> bool:
        """One answer can be mistaken or argued about, so replacing takes a second sign, also for a cover the app put there itself:
        what the answer says it saw, or a hint of album research. What it saw is held against the titles the album is
        known by today: one read after the answer was given may be the very title on the cover."""
        return bool(self._album["cover_hint"]) or wrong.clear and (
            wrong.seen is None or is_clearly_wrong(wrong.seen, **self._its_titles()))

    def _both_agree(self, wrong: Verdict, by_id: Sequence[Picture]) -> bool:
        """Whether two answers are enough: both show another release's front, and the album's main cover or its certain
        release's own takes its place. On with the library's "Fix certain cover problems automatically"; the server
        setting that once turned it on alone still does, for a library that says nothing."""
        return bool(self._owner.replace_when_both_agree or self._album.get("fixes_covers")) \
            and wrong.second_look == AGREES and self._certain_own(by_id) is not None \
            and (wrong.seen is None or is_another_releases(wrong.seen, **self._its_titles()))

    def _its_titles(self) -> dict[str, object]:
        """Every title the album is known by, also those the question has no room for, and its songs'."""
        return {"titles": (self._names.title, self._album["release_title"], *self._names.known_titles, *(self._album.get("known_titles") or ())),
                "tracks": [track.get("title") for track in self._album["tracks"] or ()]}

    def _proven_cover(self, by_id: Sequence[Picture]) -> tuple[Picture, Verdict] | None:
        """The album's main cover or its certain release's own, which an id proves; else a right one from the pages that prove
        the album; else one of those saved for it; else one of one new free search, made once under the album's names."""
        if (own := self._certain_own(by_id)) is not None:
            return self._front(own, by_id), Verdict(RIGHT, _by_id_reason(self._found[str(own.url)]))
        on_pages = self._on_proving_pages(by_id)
        found = self._right_one(on_pages, by_id) or self._right_one(self._online(by_id), by_id)
        if found is None and self._unreached and not self._last_try:
            raise LookAgain(ASK_AGAIN, counted=True)
        if found is None and self._album["searched_for_another"] != self._names.signature:
            found = self._newly_found(by_id, most=QUESTIONS - 1 - len(on_pages))
        if found is None and self._proving_unread and not self._last_try:
            raise LookAgain(ASK_AGAIN, counted=True)  # Its page may open another day.
        return found

    def _newly_found(self, by_id: Sequence[Picture], *, most: int) -> tuple[Picture, Verdict] | None:
        return self._right_one(self._found_by_name(self._search_again(), by_id), by_id, most=most)

    def _search_again(self) -> list[dict[str, object]]:
        """What one new free search under the album's names finds."""
        try:
            covers = self._owner._find_covers(self._album)
        except AutomaticCoverSearchFailed:
            if not self._last_try:
                raise LookAgain(REFUSED_AGAIN, counted=True) from None
            return []  # Not kept as a search that found nothing: the album's next look searches again.
        found = [_searched(cover) for cover in covers if cover.source not in DISPLAY_ONLY_REMOTE_SOURCES]
        self._repository.searched_for_another(self._album, self._names)
        return found

    def _certain_own(self, by_id: Sequence[Picture]) -> Picture | None:
        """The album's main cover, else that of the release the album certainly is."""
        return next((picture for picture in by_id if picture.trusted and self._may_be_offered(picture)
                     and (self._is_certain_front(picture) or self._found[str(picture.url)]["by_id"] == "discogs_release")), None)

    def _right_one(self, pictures: Sequence[Picture], by_id: Sequence[Picture], *, most: int = QUESTIONS - 1) -> tuple[Picture, Verdict] | None:
        others = [group for group in groups_of(pictures) if not same_picture(group[0].signature, self.current.signature)]
        judged = self._judged(others[:most], by_id)
        cover = choose(judged, self._is_main).cover
        if cover is None:
            return None
        verdict = next(verdict for group, verdict in judged if cover in group)
        return verdict.paper_strip and self._clean_copy(cover, by_id) or cover, verdict

    def _files_carry_a_third(self, cover: Picture, by_id: Sequence[Picture]) -> bool:
        """Whether the music files carry a picture that is neither the wrong cover nor the new one, and is not wrong itself."""
        raw = self._writer.embedded(self._files)
        read = read_picture(raw) if raw else None
        if read is None or any(same_picture(read[0], known.signature) for known in (cover, self.current)):
            return False
        inside = Picture(*read, url=_INSIDE)
        self._raw[_INSIDE], self._found[_INSIDE] = raw, {"url": _INSIDE, "source": _INSIDE}
        return self._judged([[inside]], by_id)[0][1].verdict != WRONG

    def _pair_key(self, cover: Picture) -> str:
        """The wrong picture and the one for it: this pair is told, or put in, once."""
        return _address(f"{self.current.signature}|{cover.signature}")

    def _replace(self, cover: Picture, *, kind: str | None = None, reason: str | None = None) -> bool:
        """Puts the largest copy at hand in. False when it was refused and the album has had its tries. ``kind`` and
        ``reason``: what is recorded of a cover the app changes by itself for a certain problem (``cover_changes``)."""
        old = self._raw[str(self.current.path)]
        linked = NewCover(old, "discogs" if isinstance(old, KeptFromAI) else str(self._album["linked_source"] or "unknown"),
                          self._album["linked_album_url"]) if self._linked else None
        best = self._largest_copy(cover, self._candidates(), larger_than=cover.edge)
        kept = self._writer.replace_cover(self._album, self._files, self._new(best), over=self._over(), linked=linked)
        if kept is not None:
            change = {"kind": kind, "reason": reason, "path": str(self._files.folder / "cover.jpg"), "width": best.width,
                      "height": best.height} if kind else None
            self._repository.remember_replaced(self._album, str(kept), key=self._pair_key(cover), change=change)
            return True
        if not self._last_try:
            raise LookAgain(REFUSED_AGAIN, counted=True)  # The album changed meanwhile: it is read anew.
        return False

    def _listed_as(self, cover: Picture) -> Mapping[str, object]:
        found = self._found[str(cover.url)]
        if found.get("edition"):
            return edition_cover(found, self._names, cover.width, cover.height)
        return found if found.get("id") else self._candidate(found, cover)

    def _suggest_instead(self, cover: Picture, wrong: Verdict) -> None:
        key = self._pair_key(cover)
        suggested = self._repository.suggest_instead(self._album, self._listed_as(cover), because=wrong.reason, key=key)
        if suggested is None:
            if not self._last_try:
                raise LookAgain(REFUSED_AGAIN, counted=True)
        elif self._album["chosen"] and not suggested["told"]:  # All others share one entry (``covers_that_look_wrong``).
            self._owner._tell(self._album, suggested["cover"], because=wrong.reason, key=key, generation=suggested["generation"])
            self._repository.suggestion_told(self._album, key)

    # --- No cover in any database ---

    def _wait_for_free_sources(self) -> None:
        album = self._album
        waited = self._owner._now() - self._entry["waiting_since"]
        if not self._asked and (album["still_matching"] and waited < _MATCHING_FOR
                                or not album["searched"] and waited < _SEARCHED_WITHIN):
            raise LookAgain(MATCHING_AGAIN)

    def _found_earlier(self) -> Mapping[str, object]:
        """The kept answer of a web search paid for in an earlier version. None is asked for any more."""
        found, names = self._entry["web_search"] or {}, self._names
        return found if found.get("signature") == search_signature(names.artist, names.title, names.release) else {}

    def _page_covers(self) -> list[dict[str, object]]:
        """The covers on the pages album research kept for the album, and those of ``_found_earlier``."""
        if self._on_pages is None:
            names, proving = self._names, {kept["url"] for kept in self._album["proving_pages"]}
            others = [url for url in self._album["web_pages"] if url not in proving]
            self._on_pages = [*self._proving_covers(), *stored_page_covers(others, names.artist, names.title, self._owner._read_page),
                              *self._found_earlier().get("covers", ())]
        return self._on_pages

    def _proving_covers(self) -> list[dict[str, object]]:
        """The covers on the pages that say which album this is. Such a page may write the names otherwise than the tags do."""
        covers = []
        for kept in self._album["proving_pages"]:
            if kept_from_ai(kept["url"]):
                continue  # Its release's cover comes by its id.
            page = read_web_page(kept["url"], self._owner._read_page)
            self._proving_unread |= page is None
            covers += covers_on(page, self._names.artist, self._names.title) or covers_on(page, kept["artist"], kept["title"])
        return covers

    def _on_proving_pages(self, by_id: Sequence[Picture]) -> list[Picture]:
        """Their pictures, read once a look."""
        if self._on_proving is None:
            self._on_proving = self._of_pages(self._proving_covers(), by_id)[:_PROVEN_ON_PAGES]
        return self._on_proving

    def _without_a_cover(self, judged: list[tuple[list[Picture], Verdict]], by_id: Sequence[Picture]) -> Outcome:
        """For an album no database has a proven cover of: the pages, and then that none was found. No search is paid for."""
        album, found = self._album, self._found_earlier()
        self._wait_for_free_sources()
        if outcome := self._web_covers(self._page_covers(), judged, by_id):
            return outcome
        if self._unreached and not self._last_try:
            raise LookAgain(ASK_AGAIN, counted=True)
        places = tuple(place for place, looked in (
            ("Cover Art Archive", album["release_mbid"] or album["release_group_mbid"]), ("Discogs", album["discogs_release_id"]),
            ("the cover search's sources", album["searched"]), ("pages kept for this album", album["web_pages"]),
            ("the web", found)) if looked)
        doubtful = next((verdict for _group, verdict in judged if verdict.verdict == NOT_SURE), None)
        if doubtful is not None:
            self._leave_to_owner(judged)
            return Outcome(NOT_SURE, doubtful.reason, places=places)
        # No cover of the album itself: what may stand in for one, such as its box set's, is shown and suggested unjudged.
        stand_ins = self._listed([{**picture, "url": picture["image"], "source": "web", "album_url": picture["page"]}
                                  for picture in found.get("related") or []],
                                 leave_out=self._is_another_recordings)
        if stand_ins:
            self._repository.suggest_cover(self._album, str(stand_ins[0].url))
        return Outcome(RELEASED_WITHOUT if found.get("page") else NOT_FOUND, found.get("reason") or _NOTHING_FOUND,
                       places=places, page_url=found.get("page"))

    def _web_covers(self, covers: Sequence[Mapping[str, object]], judged: list[tuple[list[Picture], Verdict]],
                    by_id: Sequence[Picture]) -> Outcome | None:
        """Judges the pictures of web pages like any other, and puts the best right one in."""
        # Six different pictures an album, wherever they were found.
        looked = self._judged(groups_of(self._of_pages(covers, by_id))[:max(0, QUESTIONS - self._pictures_asked_about)], by_id)
        judged += looked
        cover = choose(looked).cover
        if cover is None:
            return None
        return self._put_in(cover, next(verdict for group, verdict in looked if cover in group))

    def _of_pages(self, covers: Sequence[Mapping[str, object]], by_id: Sequence[Picture]) -> list[Picture]:
        return self._listed([{**cover, "url": cover["image"], "source": "web", "album_url": cover["page"]} for cover in covers
                             if not self._of_another_release(cover["page"], kept=True)],
                            leave_out=lambda picture: self._is_not_this_albums(picture, by_id))

    # --- Verdicts ---

    def _leave_to_owner(self, judged: Sequence[tuple[Sequence[Picture], Verdict]]) -> None:
        """No proven cover, or only a small one: Cover Look Up suggests the largest cover in doubt, if it would be an improvement."""
        doubtful = [group[0] for group, verdict in judged if verdict.verdict == NOT_SURE and group[0].url
                    and (self.current is None or group[0].edge > self.current.edge)]
        if doubtful:
            self._repository.suggest_cover(self._album, str(max(doubtful, key=lambda picture: picture.edge).url))

    def _judged(self, groups: Sequence[list[Picture]], by_id: Sequence[Picture]) -> list[tuple[list[Picture], Verdict]]:
        """Each picture's verdict. The stronger model looks again at what the first left open only while no clean cover
        is right: after that nothing it could say changes the album. A shown cover that was called wrong is looked at again
        always (``_verdict``), and a check the user asked for is answered in full."""
        first = [self._verdict(group, by_id) for group in groups]
        settled = not self._asked and any(verdict.verdict == RIGHT and not (verdict.marked or verdict.paper_strip) for verdict, _close in first)
        return [(group, close(not settled or verdict.verdict == WRONG) if close else verdict) for group, (verdict, close) in zip(groups, first)]

    def _agreed(self, group: Sequence[Picture]) -> str | None:
        """Two ways to one picture prove it, also without text: the release the album was matched to, though not for
        certain, has it, and a search by the album's names found it elsewhere."""
        covers = [self._found[str(picture.url)] for picture in group if picture.url]
        matched = next((cover for cover in covers if cover.get("by_id")), None)
        # A cover Cover Look Up lists for an earlier match (``_candidate``) was not searched for by name.
        found = next((cover for cover in covers if not cover.get("by_id")
                      and str(cover.get("id") or "").split(":")[0] not in ("release", "release_group", "discogs_release", _EDITION)), None)
        if matched is None or found is None:
            return None
        return f"{_place(matched)}, for the release this album was matched to, and {_place(found)}, under its artist and title"

    def _verdict(self, group: Sequence[Picture], by_id: Sequence[Picture], *, cover_of: Mapping[str, object] | None = None,
                 ) -> tuple[Verdict, Callable[[bool], Verdict] | None]:
        """The first model's verdict, or the one kept. With it, for a verdict left open or a shown cover called wrong, what
        closes it: the stronger model's look when asked for, else the first one's own. ``cover_of``: the other recording
        whose cover it is."""
        shown = group[0]
        hint = self._album["cover_hint"] if cover_of is None and any(picture.path for picture in group) else None
        stored = same_or_none(self._repository.verdicts(self._album, self._names), shown.signature)
        signature = str(stored["signature"]) if stored else shown.signature
        if stored is not None and self._is_older_than(hint, stored):
            stored = None
        # Its strip is all that is asked about a cover found right before the question named one: that answer stands. While
        # nobody may be asked it is the whole answer.
        found_right = _kept(stored) if stored is not None and stored["verdict"] == RIGHT and stored["paper_strip"] is None \
            and any(picture.path for picture in group) and self._can_be_asked_about() and self._may_have_a_strip(self.current) else None
        if found_right is not None:
            stored = None
        if stored is not None and not stored["second_opinion_due"]:
            return _kept(stored), None
        certain = next((picture for picture in group if picture.trusted), None)
        if certain is not None and self._lone_front:
            # Its id proves it, and the album has no other front to compare it with: free of charge, and kept nowhere.
            return Verdict(RIGHT, _by_id_reason(self._found[str(certain.url)])), None
        # The same picture from another place is the one that is asked about.
        # A file the app wrote whose source was not recorded may be the kept picture of its group.
        unknown = self._album["app_wrote"] and not self._album.get("cover_source") and any(
            self._kept_from_ai(picture) for picture in group if not picture.path)
        asked_about = next((picture for picture in group if not (self._kept_from_ai(picture) or unknown and picture.path)), None)
        if asked_about is None:
            # Its release's id proves it without a question; only the look for what was added to it is left out.
            return (Verdict(RIGHT, _by_id_reason(self._found[str(certain.url)])) if certain is not None
                    else Verdict(NOT_SURE, KEPT_REASON, kept_from_ai=True)), None
        sent = self._sent(asked_about)
        if sent is None:
            return Verdict(NOT_SURE, "The picture could not be read."), None
        # A picture is not proof of itself: only another one the matched release's id gave counts as a reference.
        on_pages = [picture for picture in self._on_proving_pages(by_id) if picture.site] if hint else []
        others = [other for other in (*by_id, *on_pages) if not same_picture(other.signature, shown.signature) and not self._kept_from_ai(other)]
        references = [reference for other in others[:2] if (reference := self._sent(other))]
        copies = [picture for picture in on_pages if same_picture(picture.signature, shown.signature)]
        site = next((picture.site for picture in (*group, *copies) if picture.site), None) or self._agreed(group)
        trusted = site is not None or certain is not None
        unusable = Verdict(NOT_SURE, "Claude gave no usable answer about this picture.", paper_strip=False)

        def ask(again: bool, wrong: Verdict | None = None) -> tuple[Verdict | None, str, str]:
            self._pictures_asked_about += not again
            return self._ask(check_request(self._asked_names(), sent, references, found_on=site, again=again, cover_of=cover_of, hint=hint),
                             lambda reply: read(reply) if wrong is None else read_again(reply, wrong))

        def read_again(reply: ResearchReply, wrong: Verdict) -> Verdict | None:
            """The second answer about a cover called wrong. Only the two together say that it may be replaced."""
            said = read(reply)
            if said is None:
                return None
            own = self._certain_own(by_id)
            agree = (said.verdict == WRONG and wrong.second_look == COULD_AGREE and is_another_releases(reply.answer, **self._its_titles())
                     and own is not None and any(other.url == own.url for other in others[:2]))
            return replace(said, clear=False, second_look=AGREES if agree else DIFFERS)

        def read(reply: ResearchReply) -> Verdict | None:
            # Beside a known other recording or a hint, the names on the cover alone prove nothing.
            # Nor are they excused there: the app or research has a reason of its own to take it for another release.
            own = {"own_reference": all(other.trusted for other in others[:2]), "known": (self._names.title, self._album["release_title"], *self._names.known_titles),
                   "artists": (self._names.artist, self._album["release_artist"])} if cover_of is None and hint is None else {}
            said = check_verdict(reply.answer or {}, references=len(references), trusted=trusted, **own,
                                 shown=self._existing and cover_of is None and hint is None and any(picture.path for picture in group))
            if said and said.verdict == WRONG:
                return replace(said, clear=is_clearly_wrong(reply.answer, **self._its_titles()),
                               second_look=COULD_AGREE if could_be_another_releases(reply.answer) else None)
            # A hint is no reason to call the cover doubtful on the album's card.
            return replace(said, nothing_against=True) if said and hint and said.verdict == NOT_SURE else said

        def save(verdict: Verdict, provider: str, model: str, *, due: bool = False) -> Verdict:
            self._repository.save_verdict(self._album, signature, verdict, names=self._names,
                                          provider=provider, model=model, now=self._owner._now(), second_opinion_due=due,
                                          weighed_hint=hint_key(hint) if hint else None)
            if verdict.paper_strip:
                self._saw_a_strip(shown)
            return verdict

        def second(first: Verdict) -> Verdict:
            # Without a usable second answer, the first one stands and is final.
            verdict, provider, model = ask(True, first if first.verdict == WRONG else None)
            return save(verdict or first, provider, model)

        if stored is not None:
            kept = _kept(stored)
            return kept, lambda again: second(kept) if again else kept
        verdict, provider, model = ask(False)
        if found_right is not None:
            return save(replace(found_right, paper_strip=bool(verdict and verdict.paper_strip)), provider, model), None
        if certain is not None and (verdict is None or verdict.verdict != RIGHT):
            # Its release's id proves it; the look was for what was added to it, also when no answer came.
            verdict = Verdict(RIGHT, _by_id_reason(self._found[str(certain.url)]), bool(verdict and verdict.marked),
                              paper_strip=bool(verdict and verdict.paper_strip))
        if verdict is None:
            return save(unusable, provider, model), None
        called_wrong = verdict.verdict == WRONG and shown.path and cover_of is None and not self._is_clear(verdict)
        if verdict.verdict != NOT_SURE and not called_wrong:
            return save(verdict, provider, model), None
        # Kept before the second question: that one may have to wait, and the first is paid for.
        save(verdict, provider, model, due=True)
        return verdict, lambda again: second(verdict) if again else save(verdict, provider, model)

    def _sent(self, picture: Picture) -> bytes | None:
        """None for a picture that cannot be read."""
        return sent_picture(self._bytes(picture))

    def _ask(self, request: ResearchRequest, read: Callable[[ResearchReply], object]) -> tuple:
        return self._owner.ask_paid(self._entry, request, read)

    def _compared(self, choice: Choice) -> Choice | None:
        """Settles whether the album has both covers. None: both were put in its artbox."""
        first, second = choice.cover, choice.second
        if self.current is None and self._writer.contradicts_embedded(self._files, self._bytes(first)):
            return Choice(first)  # Neither goes in.
        answer = self._pair(first, second)
        main = next((place for place, picture in (("first", first), ("second", second)) if self._is_main(picture)), None)
        if answer.verdict == TWO_COVERS and (main or answer.original):  # Which goes first must be clear.
            ordered = (first, second) if (main or answer.original) == "first" else (second, first)
            covers = [self._files.cover if picture.path else self._new(picture) for picture in ordered]
            if self._writer.write_covers(self._album, self._files, covers, over=self._over()):
                return None
            if not self._last_try:
                raise LookAgain(REFUSED_AGAIN, counted=True)
            return Choice(first)
        return Choice(second if answer.verdict == ONE_COVER and second.edge > first.edge else first)

    def _pair(self, first: Picture, second: Picture) -> PairVerdict:
        years = (first.year, second.year)
        kept = kept_pair(self._repository.pair_verdicts(self._album, self._names), first.signature, second.signature)
        if kept is not None and not kept["second_opinion_due"]:
            if kept["verdict"] == TWO_COVERS and kept["original"] is None:
                return pair_verdict(kept, years=years)  # The years may tell it by now.
            return PairVerdict(str(kept["verdict"]), kept["original"], str(kept["reason"]))
        if self._kept_from_ai(first) or self._kept_from_ai(second):
            return PairVerdict(NOT_SURE, None, KEPT_REASON)
        sent = [self._sent(picture) for picture in (first, second)]
        if None in sent:
            return PairVerdict(NOT_SURE, None, "A picture could not be read.")
        verdict, provider, model = self._ask(
            pair_request(self._asked_names(), *sent, years=years), lambda reply: pair_verdict(reply.answer or {}, years=years))
        if verdict is None:  # Paid for too, and had its tries: not asked again.
            verdict = PairVerdict(NOT_SURE, None, "Claude gave no usable answer about these pictures.")
        self._repository.save_pair_verdict(self._album, first.signature, second.signature, verdict,
                                           names=self._names, provider=provider, model=model,
                                           now=self._owner._now())
        return verdict


def _address(url: object) -> str:
    return hashlib.md5(str(url).encode(), usedforsecurity=False).hexdigest()


def edition_cover(row: Mapping[str, object], names: AlbumNames, width: int, height: int) -> dict[str, object]:
    """The picture of another edition as Cover Look Up lists it."""
    return listed_cover(row, f"{_EDITION}:{_address(row['url'])}", names, width, height)


def listed_cover(cover: Mapping[str, object], number: str, names: AlbumNames, width: int, height: int) -> dict[str, object]:
    source = str(cover["source"])
    on_web = source == "web"
    return {"id": number, "source": source, "source_label": cover["site"] if on_web else SERVICE_SOURCE_LABELS[source],
            "lookup_group": "services" if on_web else source, "url": cover["url"], "thumbnail_url": cover.get("thumbnail_url") or cover["url"],
            "width": width, "height": height, "score": 1.0, "artist": names.artist, "album": names.title, "year": cover.get("year"),
            "art_kind": "cover", "art_label": cover.get("what") or "Front cover", "album_url": cover["album_url"], "display_only": False}


def _searched(cover: CoverCandidate) -> dict[str, object]:
    """What the free search found, as a saved cover is read."""
    return {"url": cover.url, "source": cover.source, "width": cover.width, "height": cover.height, "year": cover.matched_year,
            "album_url": (cover.debug_payload or {}).get("album_url")}


def _by_id_reason(cover: Mapping[str, object]) -> str:
    if cover.get("main"):
        return "It is the album's main cover."
    return f"It is the cover {_place(cover)} has for this release."


def _place(cover: Mapping[str, object]) -> str:
    """Where a cover was found, by name: the site of its page, or the music service."""
    return str(cover.get("site") or SERVICE_SOURCE_LABELS.get(str(cover["source"]), "a music service"))


def has_users_choice(album: Mapping[str, object]) -> bool:
    """Whether nothing may change this album's cover by itself (``cover_choice``): the cover was chosen or saved in the
    app. A saved origin "user" alone is no such choice. ``album``: its row, whose ``chosen`` is the metadata's reading."""
    return user_chose_the_cover(by_metadata=album["chosen"], save_accepted=album.get("save_accepted"))


def _kept(row: Mapping[str, object]) -> Verdict:
    return Verdict(str(row["verdict"]), str(row["reason"]), bool(row["marked"]), bool(row["nothing_against"]),
                   clear=bool(row["clearly_wrong"]), paper_strip=row["paper_strip"], second_look=row["second_look"],
                   seen=row.get("seen"), under_guard=bool(row.get("under_guard")))


def _told(verdict: Verdict) -> Outcome:
    """What the shown cover's verdict makes of the album. A cover that looks wrong and stays is no doubt to list: with
    another one suggested (``suggest_instead``) it lists "Cover looks wrong", and with none it is told in Cover Look Up alone."""
    if verdict.verdict == RIGHT:
        return Outcome(CONFIRMED, verdict.reason, marked=verdict.marked)
    if verdict.kept_from_ai:
        return Outcome(NOT_CHECKED, verdict.reason)
    return Outcome(NOT_SURE, f"This cover looks wrong. {verdict.reason}"[:600] if verdict.verdict == WRONG else verdict.reason,
                   nothing_against=verdict.nothing_against or verdict.verdict == WRONG)


class _Gone(Exception):
    """A picture known from an earlier look that can no longer be downloaded."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url


class LookAgain(Exception):
    """Not settled now, and looked at again later. ``counted``: only so many times."""

    def __init__(self, after: timedelta, *, counted: bool = False) -> None:
        super().__init__()
        self.after = after
        self.counted = counted


def pages_by_their_rules(linked: LinkedPages) -> ReadBytes:
    """Reads a web page only where its site lets a program read it, at the pace album research keeps. A picture such a page
    shows is read like any other public address."""
    def read(url: str, kinds: tuple[str, ...]) -> tuple[str, str, bytes] | None:
        if kinds == ("image/",):
            return _read_page(url, kinds)
        page = linked.page(url)
        return (page.kind, page.charset, as_read(page.body, page.url)) if page is not None else None
    return read


def _read_page(url: str, kinds: tuple[str, ...]) -> tuple[str, str, bytes] | None:
    """``read_bytes``, with a picture marked by the address that answered as well: an address may lead on to another site."""
    page = fetch(url, kinds)
    return (page.kind, page.charset, as_read(page.body, page.url)) if page is not None and page.status == 200 else None
