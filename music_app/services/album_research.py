"""Album research: after every matcher is done, asks an AI provider about the albums they did not find, with the artist
where that was not found either, and once the setting says so about the matches that are less than certain. It checks each
answer itself and stores it.

Nothing is asked before the server's owner switched AI on and approved a run (``ai_runs``). Everything that costs nothing
comes first and needs no run: matching by the newest rules, then the steps of ``STEPS`` before the question. A step
that does not answer makes the album wait; only what all of them left open is asked about. One question at a time, never
for a page or a click. An unchanged album is never asked twice: its answer is found by the signature of what would be asked. An answer that leaves it unsettled is stored too. Where it holds a track
list, the next step has a stronger model decide from those alone; one that may search again is the owner's
setting (``second_search``). An album still not proven gets the free steps after the question, and waits for a run of round 3 or 4; each round is told what the ones before
tried. What the pages say is kept and compared with what MusicBrainz and Discogs have, then and whenever
either changes.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from functools import cache
from io import BytesIO
from pathlib import Path

from music_app.services import album_research_facts as web_facts
from music_app.services import album_research_pages as pages
from music_app.services.album_page_copies import PageCopies
from music_app.services.album_research_calls import KeysPaused, NoAnswer, ResearchCalls, TryLater
from music_app.services.ai_runs import AiScope, NotApproved
from music_app.services.album_deezer import DeezerLook
from music_app.services.album_discogs_look import DiscogsLook, DiscogsPause
from music_app.services.album_linked_pages import LinkedPages, Look
from music_app.services.album_page_lists import PageListLook
from music_app.services.album_page_match import TRACK_LIMIT
from music_app.services.album_research_check import (
    NOT_FOUND, NOT_SAME, NOT_SURE, SAME, Checked, _line, check_album, check_artist, check_discogs_release, check_genres, check_tags, named_page,
    cover_hint, unchecked, undecided, web_address, with_bonus_tracks, with_pages, without_lengths)
from music_app.services.album_research_evidence import evidence_of, judged, kept_text, with_evidence
from music_app.services.album_research_links import OutsideLinks, artists_own, is_of, outside_links, site_of
from music_app.services.album_research_postgres import AGAIN_RUNS, DEEPEST_ROUND, FIRST_RUNS, AlbumResearchPostgresRepository
from music_app.services.album_research_providers import ResearchReply, ResearchRequest, ResearchStopped, WebStep
from music_app.services.album_research_questions import (
    ALBUM_MATCH, ALBUM_SEARCH, EXTRA_TRACKS, OWN_COVER, SHOWN_COVER, TAG_BATCH, album_request, decision_request, further_look, genre_request, once_more, public_text,
    tag_request, whole_web)
from music_app.services.album_wikipedia import WikipediaLook
from music_app.services.album_youtube import YouTubeLook, YouTubePause
from music_app.services.music_sites import site_badge
from music_app.services.musicbrainz_album_info import verify_reference
from music_app.services.musicbrainz_unlink_rules import refuses
from music_app.services.pictures_kept_from_ai import kept_from_ai

_LOGGER = logging.getLogger(__name__)
# Where an album is looked for, in this order. Every step but the question is free. One before it settles the album or
# leaves it for the question; one after it looks only at what the question left open. A step moves by moving its name.
DISCOGS, LINKED_PAGES, PAGE_LISTS, DEEZER, ASK, YOUTUBE = "discogs", "linked_pages", "page_lists", "deezer", "ask", "youtube"
STEPS = (DISCOGS, LINKED_PAGES, PAGE_LISTS, DEEZER, ASK, YOUTUBE)
# Before them all: the stored duplicate results, which tell an album's copies apart (album_one_copy_postgres).
COPIES = "copies"
_IDLE = {"processed": False}
_DONE = {"processed": True, "state": "succeeded"}
# Paused keys are looked at again this often: the owner may have raised a limit or replaced a key.
_LONGEST_REST = timedelta(hours=1)
# After a call that failed where the provider may have charged for it, or that the provider rejected: a provider that is
# down, or a model's name that is wrong, fails the next question as well.
_FAILED_REST = timedelta(minutes=10)
_MUSICBRAINZ_AGAIN = _DISCOGS_AGAIN = timedelta(minutes=10)
# An album whose free step has not answered is looked at again after this; what it waits for can queue it sooner.
_STEP_AGAIN, _LIST_AGAIN = timedelta(days=1), timedelta(hours=1)
_LINKED_AGAIN = timedelta(hours=6)
# A free step whose site did not answer is tried twice, longer apart than a site's silence is remembered (``LinkedPages``).
# Then the question goes without it: many an artist's own site is gone for good.
_SILENT_AGAIN = timedelta(minutes=65)
_COPIES_AGAIN = timedelta(minutes=15)
# A question that got no usable answer is asked again on later days, this often in all.
_ASK_TIMES = 3
_ASK_AGAIN = timedelta(days=1)
_NO_USABLE_ANSWER = "The research services gave no usable answer for this album."
_TRIED_LIMIT = 40
# As library.research_steps holds them (0508).
_ADDRESS_LIMIT, _LINK_LIMIT = 2_048, 100
_COVER_EDGE = 512
_COVER_BYTES = 30_000_000
_COVER_PIXELS = 50_000_000  # More is not drawn: its memory is the picture's size, not the file's.
_EXTRA_TRACKS_PRIORITY, _DISCOGS_FIRST_PRIORITY = 3, 4
# What an answer names as its provider where the app itself found the page (0507).
OUR_READER = "app"


class AlbumResearchProcessor:
    """One step for the enrichment worker's loop: the next queued album or artist, else a batch of tags."""

    def __init__(self, *, repository: AlbumResearchPostgresRepository, calls: ResearchCalls, musicbrainz,
                 should_stop: Callable[[], bool] = lambda: False, read_page: Callable[[str], tuple[str | None, bool]] | None = None,
                 read_bytes=pages.read_bytes, discogs=None, linked: LinkedPages | None = None, lists=None, copies: PageCopies | None = None,
                 youtube: YouTubeLook | None = None, deezer: DeezerLook | None = None, wikipedia: WikipediaLook | None = None, steps: Sequence[str] = STEPS, now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 wait: Callable[[float], object] = time.sleep, asks: bool = True) -> None:
        self._repository = repository
        self._asks = asks  # Off, only the steps that ask no provider are made: the look for each album costs nothing.
        self._calls = calls
        self._musicbrainz = musicbrainz
        self._discogs = discogs  # A ``DiscogsMetadataClient``, where the server has a Discogs key.
        self._on_discogs = DiscogsLook(discogs, should_stop=should_stop) if discogs is not None else None  # Without it unmatched albums wait.
        self._should_stop = should_stop
        self._read_bytes = read_bytes
        self._linked = linked or LinkedPages(wait=wait, should_stop=should_stop)
        self._read_page = read_page or self._linked.named
        self._on_lists = PageListLook(lists, self._linked) if lists is not None else None  # ``lists``: an ``AlbumPageListStore``.
        self._copies = copies  # Without them no page's text is sent anywhere.
        self._on_youtube = youtube  # Where the server has a key for it.
        self._on_deezer = deezer  # It needs no key.
        self._on_wikipedia = wikipedia  # Nor does it. It goes with the outside links.
        self._looks = {DISCOGS: self._look_on_discogs, LINKED_PAGES: self._look_behind_links, PAGE_LISTS: self._look_in_lists,
                       DEEZER: self._look_on_deezer, YOUTUBE: self._look_on_youtube}
        self._before, self._after = steps[:steps.index(ASK)], steps[steps.index(ASK) + 1:]
        self._now = now
        self._wait = wait
        self._rest_until: datetime | None = None
        self._keys_rest_until: datetime | None = None
        self._later_rest_until: datetime | None = None

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        now = self._now()
        if self._rest_until is not None and now < self._rest_until or self._repository.matching(now=now):
            return dict(_IDLE)
        # While every key rests, what MusicBrainz and Discogs gained is still compared: that asks no provider.
        facts_only = not self._asks or self._keys_rest_until is not None and now < self._keys_rest_until
        entry = self._repository.claim(worker_id=worker_id, now=now, facts_only=facts_only)
        try:
            if entry is None:
                if done := self._later_look():
                    return done
                # Looking for albums without a genre asks nobody; asking about them comes last of all.
                if self._repository.sweep_genre_gaps():
                    return dict(_DONE)
                if facts_only:
                    return dict(_IDLE)
                done = self._tags()
                return done if done["processed"] else self._genres()
            (self._album if entry["subject_kind"] == "album" else self._artist)(entry)
        except (KeysPaused, TryLater, ResearchStopped) as pause:
            if entry is not None:
                # After a rest another entry goes first: one that MusicBrainz always fails for must not hold up the rest.
                later = 2 * pause.after if isinstance(pause, TryLater) else timedelta(0)
                self._repository.put_back(entry, at=self._now() + later, counted=False)
            self._rest(pause)
            return dict(_IDLE)
        except _WaitsForStep as waits:
            self._repository.put_back(entry, at=self._now() + waits.after, counted=False, waits_for=waits.step)
            return dict(_DONE)
        except _WaitsForRun as waits:
            self._repository.put_back(entry, at=self._now(), counted=False, compared=True, leaves_run=waits.leaves_run)
            return dict(_DONE)
        except NotApproved:
            # AI was switched off or the run reached its limit: the album waits for another run.
            if entry is not None:
                self._repository.put_back(entry, at=self._now(), counted=False)
            return dict(_IDLE)
        except _NextStep as step:
            self._repository.put_back(entry, at=max(step.at, self._now()), counted=False, fresh=step.answered)
            return dict(_DONE)
        except _Unanswered:
            self._repository.put_back(entry, at=self._now() + _ASK_AGAIN, counted=True)
            return {"processed": True, "state": "retry_wait"}
        except Exception as error:
            # The type only: a message can carry a provider's or a page's text.
            _LOGGER.warning("Album research failed safely (%s).", type(error).__name__)
            # Whatever failed may fail for the next one too, after its answer was paid for.
            self._rest_until = self._now() + _LONGEST_REST
            if entry is None:
                return dict(_IDLE)
            # Its answer may have been paid for each time: twice as long after every failure, half a year in the end.
            again = timedelta(hours=2 ** min(int(entry["attempt_count"]), 12))
            self._repository.put_back(entry, at=self._now() + again, counted=True)
            return {"processed": True, "state": "retry_wait"}
        self._repository.finish(entry)
        return dict(_DONE)

    def _rest(self, pause: Exception) -> None:
        now = self._now()
        if isinstance(pause, TryLater):
            self._rest_until = now + pause.after
        elif isinstance(pause, KeysPaused):
            self._keys_rest_until = min(pause.until or now + _LONGEST_REST, now + _LONGEST_REST)

    # --- Albums ---

    def _album(self, entry: Mapping[str, object]) -> None:
        album = self._without_refused_release(self._repository.album(int(entry["library_id"]), str(entry["album_key"])))
        if album is None:
            return
        if album["waits_for"] == COPIES:  # It has no track list to compare yet.
            raise _WaitsForStep(COPIES, _COPIES_AGAIN)
        unmatched = album["state"] in (None, "unresolved")
        if unmatched and not album["priority"]:
            self._repository.retire_open_answer(entry)
        waits = leaves_run = False
        if album["priority"] == _DISCOGS_FIRST_PRIORITY:
            # Discogs is to be asked about it again before anyone else.
            self._repository.sort_again(entry)
            raise _WaitsForStep("discogs", _STEP_AGAIN)
        # The owner refused one page, and another still proves the album: there is nothing to ask.
        proven = unmatched and album["rejected"] and album["still_proven"]
        # An entry asks only what it was queued for: an album whose match became doubtful since is queued anew, to wait.
        if album["priority"] is not None and album["priority"] > entry["priority"]:
            pass
        elif album["priority"] == 0:
            # Discogs has it: that release is compared at no cost, and an album it proves is not asked about.
            release = self._repository.discogs_release(entry)
            page = release and check_discogs_release(album, release)
            if page:
                self._repository.save_discogs_page(entry, page, now=self._now())
            if page and not page["proves_album"]:
                # A release that is no proof settles nothing: sorted with that page kept, the album is one Discogs lacks,
                # which the other free steps look for and its group's question asks about.
                self._repository.sort_again(entry)
                raise _NextStep(self._now())
            self._repository.nothing_to_ask(entry)
        elif album["priority"] is not None and not proven and (album["priority"] != _EXTRA_TRACKS_PRIORITY or album["extra"]) \
                and 0 < len(album["tracks"]) <= TRACK_LIMIT:
            earlier = self._repository.stored_answer(entry, str(album["signature"]))
            changed = self._repository.question_changed(entry, earlier)
            # The owner has it searched again: what was answered before they approved that is asked anew, once.
            again = bool(entry["again_since"]) and (
                earlier is None or not earlier["second_opinion_due"] and earlier["answered_at"] < entry["again_since"])
            # The free look is due once for each question, however far the paid rounds went.
            if again or earlier is None or earlier["second_opinion_due"] \
                    or self._goes_on(entry, earlier["round"], str(earlier["verdict"])) \
                    or unmatched and earlier["verdict"] != SAME and not entry["run_id"] \
                    and self._free_steps(entry, album)[1]:
                # Each album gets one first question, in a run for those: another only in the owner's run to search again.
                first_runs = AGAIN_RUNS if again or changed else FIRST_RUNS
                leaves_run = bool(entry["run_id"]) and (again or earlier is None) and entry["run_kind"] not in first_runs
                asks = entry["run_id"] and not leaves_run
                if earlier is None and not asks:
                    # What was left open was another question: the files changed since.
                    self._repository.retire_open_answer(entry)
                if album["waits_for"]:  # No round is paid for before it has answered.
                    # A list that stopped loading holds an album for an hour: it is looked at again then, not a day later.
                    raise _WaitsForStep(str(album["waits_for"]), _LIST_AGAIN if album["waits_for"] == PAGE_LISTS else _STEP_AGAIN)
                if asks:
                    self._ask_about_album(entry, album, None if again else earlier)
                else:
                    waits = not self._settled_free(entry, album, earlier)
        elif not proven:
            self._repository.nothing_to_ask(entry)
        # Its release is the one to compare with only once nothing more is to be asked about it, or research confirmed it.
        # Tracks missing put no doubt on the release, only on whether a shorter edition exists.
        settled = album["state"] == "release" and (
            album["priority"] is None or album["doubt"] == "missing_tracks" or self._repository.current_verdict(entry) == SAME)
        self._compare_facts(entry, album["release_mbid"] if settled else None, web_facts.read_release,
                            lambda facts, release: web_facts.release_has(
                                facts, release, disc_position=album["disc_position"], pairing=album["track_pairing"]),
                            missing=unmatched)
        if waits:
            raise _WaitsForRun(leaves_run=leaves_run)

    def _ask_about_album(self, entry: Mapping[str, object], album: Mapping[str, object],
                         earlier: Mapping[str, object] | None) -> None:
        album, matched, in_doubt, extra = self._question_of(album)
        task = EXTRA_TRACKS if extra else ALBUM_MATCH if matched else ALBUM_SEARCH
        of_artist = self._links("artist", album["artist_mbid"])
        links = of_artist.addresses + self._links("release", album["release_mbid"]).addresses
        learned, in_vain = self._repository.learned_sites(entry)
        album = {**album, "own_sites": of_artist.own_sites, "learned_sites": learned, "sites_in_vain": in_vain}
        found = [] if matched or earlier else self._repository.found_pages(entry)
        artist = None if matched else self._unknown_artist(entry, album)
        decides = None
        if earlier and earlier["round"] == 1 and not album["second_search"]:
            decides = earlier["evidence"]
            if not decides:  # Stored while a second search was allowed.
                self._repository.keep_answer(earlier["id"])
                self._keep_artist_answer(earlier, artist)
                return
        request = album_request(album, links=links, sites=self._repository.top_sites(), matched=matched,
                                images=self._covers(album), artist_albums=artist and artist["albums"], extra=extra,
                                found=[page["url"] for page in found if page["site"] != "discogs.com"])
        if earlier:
            request = decision_request(album, decides, earlier) if decides else further_look(request, int(earlier["round"]) + 1, earlier)
        asked = {**album, "about": "extra_tracks" if extra else "album", "found_pages": found,
                 "asked": None if extra else in_doubt}

        read, gone = self._reader()
        copy_list = self._copies.for_search(entry, album) if self._copies else lambda _url, _text: None
        compared: list = [None, None]  # The last reply, and what the comparison left of it.

        def check(given: ResearchReply, provider: str, final: bool = True) -> Checked | None:
            reply, about_artist = given, None
            if decides:
                reply = with_evidence(given, decides, earlier["sources"])
            elif artist and isinstance(reply.answer, dict):
                about_artist = replace(reply, answer=reply.answer.get("artist"))
                reply = replace(reply, answer={name: part for name, part in reply.answer.items() if name != "artist"})
            hint = None
            if isinstance(reply.answer, dict) and SHOWN_COVER in reply.answer:
                hint = cover_hint(reply, album.get("cover_revision"))
                reply = replace(reply, answer={name: part for name, part in reply.answer.items() if name != SHOWN_COVER})
            # An answer that will do as it is comes back for the last word: nothing is looked up for it again.
            if compared[0] is not given:
                compared[:] = given, self._checked_album(task, reply, asked, (lambda url: kept_text(decides, url) or read(url)) if decides else read, gone, copy_list)
                if decides and compared[1]:
                    compared[1] = judged(compared[1], earlier)
                if hint and compared[1]:
                    compared[1] = replace(compared[1], cover_hint=hint)
            checked = compared[1]
            if about_artist and final:
                self._store_artist(artist, about_artist, provider,
                                   asked_again=not earlier and album["second_search"] and checked is not None and checked.unsettled)
            return checked
        try:
            self._answer(entry, asked, request, check, earlier,
                         evidence=lambda given: None if matched or album["second_search"] else self._evidence(given, album["rejected"], read))
        except _NextStep as step:
            if step.answered:
                self._keep_artist_answer(earlier, artist)
            raise
        self._keep_artist_answer(earlier, artist)

    def _without_refused_release(self, album: Mapping[str, object] | None) -> Mapping[str, object] | None:
        """The album with the pages of the one release it refuses among those refused: MusicBrainz' own and those it links."""
        mbid = album and album.get("unlinked_release_mbid")
        return {**album, "rejected": [*album["rejected"], f"https://musicbrainz.org/release/{mbid}", *self._links("release", mbid).addresses]} \
            if mbid else album

    def _question_of(self, album: Mapping[str, object]) -> tuple[dict[str, object], dict[str, object] | None, dict[str, object] | None, list]:
        """The album with its artist's names on MusicBrainz, the release it was matched to, the same as the checks compare it,
        and the tracks that release lacks."""
        matched = _matched(album)
        return ({**album, "artist_names": cache(lambda: self._artist_names(album["artist_mbid"]))}, matched,
                matched and {"mbid": album["release_mbid"], "title": matched["title"], "artist": matched["artist"], "tracks": matched["tracks"]},
                album["extra"] if album["priority"] == _EXTRA_TRACKS_PRIORITY else [])

    def _free_steps(self, entry: Mapping[str, object], album: Mapping[str, object]) -> tuple[Sequence[str], Sequence[str]]:
        """The free steps already made for the album as it is now, and those before the question that are still to make."""
        done = self._repository.free_steps_done(entry, str(album["signature"]))
        return done, [step for step in self._before if step not in done]

    def _settled_free(self, entry: Mapping[str, object], album: Mapping[str, object], earlier: Mapping[str, object] | None = None) -> bool:
        """The steps that cost nothing, in their order: whether one settled the album. What they found is kept for the question.
        Each is made once for an album as it is now, also where it found nothing; only its user has it repeated."""
        album, matched, in_doubt, extra = self._question_of(album)
        done, left = ((), self._before) if matched else self._free_steps(entry, album)
        if not left:
            return False
        if matched and album["release_mbid"] and (
                checked := with_bonus_tracks(album, in_doubt, lambda: self._editions(album["release_group_mbid"]))
                or (None if extra else without_lengths(album, in_doubt))):
            self._keep_our_answer(entry, {**album, "about": "extra_tracks" if extra else "album"}, checked, earlier)
            return True
        of_artist = self._links("artist", album["artist_mbid"])
        album = {**album, "own_sites": of_artist.own_sites}
        kept = {"artist_link": _linked_pages(of_artist, "artist"), "album_link": _linked_pages(self._links("release", album["release_mbid"]), "album")}
        if matched:
            self._repository.save_found(entry, kept, now=self._now())
            return False
        found: list[dict[str, object]] = []
        # The last step this look waited for, and those before it, had their second try.
        tried = self._before[:self._before.index(entry["waits_for"]) + 1] if entry.get("waits_for") in self._before else ()
        made = list(done)
        rests: float | None = None

        def keep() -> None:
            self._repository.save_found(entry, {"own_look": found, **kept}, now=self._now(), signature=str(album["signature"]), steps=made, adds=bool(done))

        for step in left:
            look, how = self._looks[step](album, of_artist.addresses)
            if self._should_stop():
                raise ResearchStopped()
            found += look.found
            silent = look.again is not None and step not in tried and not look.unasked
            if look.unasked:
                rests = look.again  # The other steps go on meanwhile. None: left out, so no album waits, and the step stays to be made.
            elif not silent:
                made.append(step)
            if look.proven or silent:
                keep()
            if look.proven:
                self._keep_our_page(entry, album, look.proven, how, earlier)
                return True
            if silent:
                raise _WaitsForStep(step, _SILENT_AGAIN)
        keep()
        if rests is not None:
            raise _WaitsForStep(PAGE_LISTS, timedelta(seconds=rests))
        return False

    def _later_look(self) -> dict[str, object] | None:
        """The steps after the question, for the next album it left open or nobody asked about; None when there is none to look
        at now. YouTube allows few searches a day, so no question waits for it."""
        if not self._after or self._after == (YOUTUBE,) and self._on_youtube is None \
                or self._later_rest_until is not None and self._now() < self._later_rest_until:
            return None
        entry = self._repository.next_later_look()
        if entry is None:
            return None
        try:
            album = self._without_refused_release(
                self._repository.album(int(entry["library_id"]), str(entry["album_key"]), waits_for_copies=False))
            # Matched, changed or unlinked since: it is another question, or none.
            current = bool(album and album["priority"] == 1 and album["signature"] == entry["evidence_signature"])
            of_artist = self._links("artist", album["artist_mbid"]) if current else None
        except (ResearchStopped, TryLater, KeysPaused):
            raise
        except Exception as error:  # An album that cannot be read has no later look: the next album's is not held up by it.
            _LOGGER.warning("Album research: a later look failed safely (%s).", type(error).__name__)
            current = False
        if current:
            album = {**album, "own_sites": of_artist.own_sites}
            done, _left = self._free_steps(entry, album)
            for step in self._after:
                if step in done:
                    continue
                try:
                    look, how = self._looks[step](album, of_artist.addresses)
                    if look.proven and not self._should_stop():
                        self._keep_our_page(entry, album, look.proven, how, self._repository.stored_answer(entry, str(album["signature"])))
                        self._repository.sort_again(entry)  # It may wait for a deeper run.
                        break
                except _WaitsForStep as waits:
                    self._later_rest_until = self._now() + waits.after
                    return None
                except (ResearchStopped, TryLater):
                    raise
                except Exception as error:  # One album's odd reply holds up no other.
                    _LOGGER.warning("Album research: the %s step failed safely (%s).", step, type(error).__name__)
                    continue
                if self._should_stop():
                    raise ResearchStopped()
                if look.again is not None:
                    self._later_rest_until = self._now() + max(_LINKED_AGAIN, timedelta(seconds=look.again))
                    return None
        self._repository.later_looked(entry, now=self._now())
        return dict(_DONE)

    def _checked_album(self, task: str, reply: ResearchReply, asked: Mapping[str, object],
                       read_page: Callable[[str], str | None], gone: set[str],
                       copy_list: Callable[[str, str], ResearchReply | None]) -> Checked | None:
        try:
            return check_album(task, reply, asked, read_page=read_page, gone=gone, copy_list=copy_list,
                               read_release=lambda url: self._release(url, asked), read_discogs=self._discogs_release,
                               genres=self._repository.official_genres)
        except (ResearchStopped, TryLater):
            raise
        except Exception as error:
            _LOGGER.warning("Album research: an answer could not be checked (%s).", type(error).__name__)
            return unchecked(reply)

    def _reader(self) -> tuple[Callable[[str], str | None], set[str]]:
        """Our own reader for one answer's pages, each opened once, and those it finds gone."""
        gone: set[str] = set()

        @cache
        def read(url: str) -> str | None:
            text, is_gone = self._read_page(url)
            if is_gone:
                gone.add(url)
            return text
        return read, gone

    def _artist_names(self, mbid: object) -> tuple[str, ...]:
        """The artist's name on MusicBrainz and its aliases."""
        found = self._patiently(lambda: self._musicbrainz.lookup_artist(mbid), lambda answer: answer["classification"] in ("matched", "not_found"))["artist"] \
            if mbid else None
        return (found["canonical_name"], *(alias["name"] for alias in found["aliases"])) if found else ()

    def _editions(self, group: object) -> list[dict[str, object]]:
        listed = self._musicbrainz.release_group_editions(group) if group else {"classification": "not_found"}
        if listed["classification"] in ("rate_limited", "provider_unavailable"):
            raise TryLater(_MUSICBRAINZ_AGAIN)
        return listed.get("releases") or []

    # Each step: what it found, and how a page that proves the album was come by.

    def _look_on_discogs(self, album: Mapping[str, object], links: list[str]) -> tuple[Look, str]:
        if self._on_discogs is None:
            raise _WaitsForStep("discogs", _STEP_AGAIN)
        try:
            found = self._on_discogs.look(album, links)
        except DiscogsPause:
            raise TryLater(_DISCOGS_AGAIN) from None
        proven = found[0] if found and found[0]["proves_album"] else None
        return Look(proven, () if proven else tuple(found)), "Discogs lists it under this artist."

    def _look_behind_links(self, album: Mapping[str, object], links: list[str]) -> tuple[Look, str]:
        about = self._on_wikipedia.look(album) if self._on_wikipedia else Look()
        if about.proven:
            return about, "Wikipedia has an article about it."
        look = self._linked.look(album, links) if links and not self._should_stop() else Look()
        if look.proven:
            return look, f"The artist's page on {look.proven['site']} links to it."
        # One of them that did not answer has the whole step made once more.
        return Look(found=(*about.found, *look.found), again=min((at for at in (about.again, look.again) if at is not None), default=None)), ""

    def _look_in_lists(self, album: Mapping[str, object], _links: list[str]) -> tuple[Look, str]:
        look = self._on_lists.look(album) if self._on_lists else Look()
        return look, f"{look.proven['site']} lists it under this artist and title." if look.proven else ""

    def _look_on_deezer(self, album: Mapping[str, object], _links: list[str]) -> tuple[Look, str]:
        return self._on_deezer.look(album) if self._on_deezer else Look(), "Deezer lists it under this artist and title."

    def _look_on_youtube(self, album: Mapping[str, object], _links: list[str]) -> tuple[Look, str]:
        try:
            return self._on_youtube.look(album) if self._on_youtube else Look(), "YouTube has it under this artist and title."
        except YouTubePause as pause:
            _LOGGER.warning("Album research: YouTube is not asked until %s (%s).", pause.until.isoformat(timespec="minutes"), pause)
            raise _WaitsForStep(YOUTUBE, pause.until - self._now()) from None

    def _keep_our_page(self, entry: Mapping[str, object], album: Mapping[str, object], page: Mapping[str, object], how: str,
                       earlier: Mapping[str, object] | None = None) -> None:
        """A page the app found itself proves the album: that is the answer. ``earlier``: the one that left it open."""
        checked = Checked(verdict=SAME, reason=how, note=page["match_note"],
                          facts=tuple(web_facts.album_facts([page], album)), pages=(page,),
                          sources=({"url": page["url"], "site": page["site"], "title": page["title"] or page["site"]},))
        self._keep_our_answer(entry, {**album, "about": "album"}, checked, earlier)

    def _keep_our_answer(self, entry: Mapping[str, object], album: Mapping[str, object], checked: Checked,
                         earlier: Mapping[str, object] | None = None) -> None:
        now = self._now()
        self._repository.save_answer(entry, album, checked, provider=OUR_READER, model=OUR_READER, now=now, is_second=earlier is not None,
                                     history=_history(earlier, int(earlier["round"]) if earlier else 1, checked, (), OUR_READER, OUR_READER, now))

    def _keep_artist_answer(self, earlier: object, artist: Mapping[str, object] | None) -> None:
        """The second opinion is given. Where it said nothing better about the artist, the first answer stands."""
        if earlier and artist and artist["first_answer_id"]:
            self._repository.keep_answer(artist["first_answer_id"])

    def _answer(self, entry: Mapping[str, object], asked: Mapping[str, object], request: ResearchRequest,
                check: Callable[..., Checked | None], earlier: Mapping[str, object] | None,
                evidence: Callable[[ResearchReply], dict[str, object] | None]) -> None:
        """Asks, checks and stores. ``check``: a reply and its provider to what our comparison leaves of it, with ``final``
        False while the question may still go on. ``evidence``: a first answer to what a decision may be made from.
        ``earlier``: the answer of the round before, when this is a further one."""
        number = int(earlier["round"]) + 1 if earlier else 1
        replies: list[ResearchReply] = []
        searched: tuple[str, ...] = ()
        proven: list[Checked] = []

        def put_right(provider: str, reply: ResearchReply) -> str | None:
            found = check(reply, provider, final=False)
            if found is None or not found.slip:
                return None
            replies.append(reply)
            if found.verdict == SAME:
                proven.append(found)
            return once_more(found.slip)
        final = False  # Whether asking the same again would be cut off again, and paid for again.
        in_vain: list[str] = []  # Sites the search took in, of which it returned no page at all.
        try:
            # A first question costs less and may still have room under the cap: while one waits, work goes on.
            key, reply = self._calls.ask_providers(
                request, scope=AiScope(entry["run_id"], (str(entry["album_key"]),)), can_wait=bool(earlier) and self._repository.first_look_waits(entry),
                keep=lambda provider, steps: self._repository.save_steps(entry, number, provider, _kept_steps(steps), now=self._now()),
                go_on=lambda provider, reply: goes_on(check(reply, provider, final=False), in_doubt=bool(asked["asked"])),
                put_right=put_right)
            searched = reply.queries
            if searched:
                returned = {site_of(url) or "" for url in reply.seen_urls}
                in_vain = [site for site in request.first_sites if not any(is_of(found, (site,)) for found in returned)]
            provider, model = key.provider, reply.model
            checked = check(reply, provider)
            replies.insert(0, reply)
            if proven and (checked is None or checked.verdict != SAME):
                checked = proven[0]  # The repeat was for the table alone: it takes no proof away.
        except NoAnswer as nothing:
            provider, model, checked, final = nothing.provider, nothing.model, None, nothing.final
            if self._unasked(nothing):
                raise TryLater(_FAILED_REST) from None
        except KeysPaused as pause:
            if not earlier:
                raise
            raise _NextStep(min(pause.until or self._now() + _ASK_AGAIN, self._now() + _ASK_AGAIN)) from None
        if checked is None:
            if not final and int(entry["attempt_count"]) < _ASK_TIMES:
                raise _Unanswered()
            if earlier:
                due = self._goes_on(entry, number, str(earlier["verdict"]))
                self._repository.keep_answer(earlier["id"], number=number, due=due)
                if due:
                    raise _NextStep(self._now(), answered=True)
                return
            checked = Checked(verdict=NOT_SURE, reason=_NO_USABLE_ANSWER)
        if any(page.get("decided_by") for page in checked.pages) and not self._still_asked(entry, asked):
            checked = undecided(checked, "The files changed while the question was asked.")
        checked = with_pages(checked, asked["found_pages"], asked)
        due = self._goes_on(entry, number, checked.verdict, checked.unsettled)
        history = _history(earlier, number, checked, searched, provider, model, self._now())
        if any(label == OWN_COVER for label, _image in request.images):
            history["cover_hint"] = checked.cover_hint  # It saw the cover: what an earlier look thought of it is over.
        # A repeat may leave out the lists of the answer it was to put right.
        lists = next(filter(None, map(evidence, replies)), None) if number == 1 and due else None
        if number == 1 and due and not asked["second_search"] and lists is None:
            due, history["round"] = False, 2  # There is nothing to decide from, so the second round is over too.
        self._repository.save_answer(entry, asked, checked, provider=provider, model=model, now=self._now(),
                                     second_opinion_due=due, is_second=bool(earlier), evidence=lists,
                                     history={**history, "sites_in_vain": in_vain})
        if due:
            raise _NextStep(self._now(), answered=True)

    def _evidence(self, reply: ResearchReply, refused: Sequence[str], read_page: Callable[[str], str | None]) -> dict[str, object] | None:
        try:
            return evidence_of(reply, refused, read_page)
        except Exception as error:
            # The answer, which is paid for, is still to be stored.
            _LOGGER.warning("Album research: an answer's lists could not be kept (%s).", type(error).__name__)
            return None

    def _still_asked(self, entry: Mapping[str, object], asked: Mapping[str, object]) -> bool:
        """Whether the files are still those the question named by number."""
        album = self._repository.album(int(entry["library_id"]), str(entry["album_key"]))
        return album is not None and album["signature"] == asked["signature"]

    def _goes_on(self, entry: Mapping[str, object], number: int, verdict: str, unsettled: bool = False) -> bool:
        """Whether another round follows round ``number``: a second opinion on what is not settled; later ones
        only for an album without a match that no page proves, as far as the approved run goes; without one, as far as any
        run could."""
        still_open = entry["priority"] == 1 and verdict in (NOT_SURE, NOT_FOUND)
        if number == 1:
            return unsettled or still_open
        return still_open and number < (DEEPEST_ROUND[str(entry["run_kind"])] if entry["run_id"] else max(DEEPEST_ROUND.values()))

    def _compare_facts(self, entry: Mapping[str, object], mbid: object, read: Callable[..., dict[str, object] | None],
                       compare: Callable[..., set[object]], *, missing: bool) -> None:
        """Which kept facts MusicBrainz has now, and the "remote info update needed" flags of both providers.
        ``mbid``: what the facts are about on MusicBrainz, when that is certain; ``missing``: MusicBrainz lacks it."""
        facts = self._repository.facts(entry)
        has: set[object] = set()
        if mbid and facts:
            stored = read(self._musicbrainz, mbid)
            if stored is None:
                raise TryLater(_MUSICBRAINZ_AGAIN)
            # Gone from MusicBrainz: nothing to compare with until the matcher decides again.
            mbid, has = (mbid, compare(facts, stored)) if stored else (None, has)
        lacking = [fact for fact in facts if fact["id"] not in has and fact["field"] not in (web_facts.NOTE, web_facts.GENRE)]
        raised = [web_facts.MUSICBRAINZ_LACKS] if mbid and lacking else []
        if mbid or missing and self._repository.current_verdict(entry) == SAME:
            discogs = self._repository.discogs(entry) or {}
            if discogs.get("state") == "not_found" and (missing or lacking):
                raised.append(web_facts.MISSING_FROM_DISCOGS)
            elif discogs.get("state") == "found" and {fact["id"] for fact in lacking} - web_facts.discogs_has(lacking, discogs):
                raised.append(web_facts.DISCOGS_LACKS)
        managed = [web_facts.MUSICBRAINZ_LACKS, web_facts.MISSING_FROM_DISCOGS, web_facts.DISCOGS_LACKS]
        if entry["subject_kind"] == "artist" and mbid:
            # The matcher clears an album's own flag; nothing else clears an artist's once MusicBrainz has it.
            managed.append(web_facts.MISSING_FROM_MUSICBRAINZ)
        self._repository.settle_facts(entry, has=sorted(has), raised=raised, now=self._now(),
                                      cleared=[reason for reason in managed if reason not in raised])

    def _links(self, entity: str, mbid: object) -> OutsideLinks:
        if not mbid:
            return OutsideLinks()
        links = outside_links(self._musicbrainz, entity, mbid)
        if links is None:
            raise TryLater(_MUSICBRAINZ_AGAIN)
        self._repository.record_sites([site for link in links.addresses if (site := site_of(link))], now=self._now())
        return links

    def _release(self, url: str, album: Mapping[str, object]) -> dict[str, object] | None:
        """A MusicBrainz release looked up for the album by the same check a typed address gets; None for the one it refuses."""
        found = self._patiently(lambda: verify_reference(url, client=self._musicbrainz, album=dict(album)),
                                lambda answer: answer["status"] != "unavailable")
        release = found.get("release") if found["status"] == "ok" else None
        if not release or refuses(album, found["decision"]):
            return None
        return {"mbid": found["decision"]["release_mbid"], "group": found["decision"]["release_group_mbid"],
                "title": release["title"] or found["title"],
                "artist": "".join(f"{credit.get('name') or ''}{credit.get('join_phrase') or ''}" for credit in found["credits"]),
                "year": found["year"], "fits": found["tracklist"]["agrees"],
                "tracks": [{**track, "disc": medium.get("position")} for medium in release["media"] for track in medium["tracks"]]}

    def _discogs_release(self, url: str) -> dict[str, object] | None:
        """A Discogs release through its API; None without a key, or when Discogs has none or does not answer."""
        if self._discogs is None:
            return None
        number = int(url.rsplit("/", 1)[1])
        found = self._patiently(lambda: self._discogs.release(number),
                                lambda answer: answer["classification"] in ("complete", "not_found"))
        return {**found["release"], "release_id": number} if found["classification"] == "complete" else None

    def _patiently(self, ask: Callable[[], dict[str, object]], answered: Callable[[dict[str, object]], bool]) -> dict[str, object]:
        """The provider's answer is paid for: a catalogue gets a little time to come back before it counts as unproven."""
        for attempt in range(3):
            if attempt:
                self._wait(20.0)
            if self._should_stop():
                raise ResearchStopped()
            found = ask()
            if answered(found):
                break
        return found

    def _covers(self, album: Mapping[str, object]) -> tuple[tuple[str, bytes], ...]:
        images = []
        # The only pictures a question holds. One the album's record says came from Discogs stays here.
        if not _of_discogs(album) and (local := _small_cover_file(album.get("cover_path"))):
            images.append((OWN_COVER, local))
        if album["release_mbid"]:
            found = self._read_bytes(f"https://coverartarchive.org/release/{album['release_mbid']}/front-500", ("image/",))
            if found and (remote := _small_cover(BytesIO(found[2]))):
                images.append(("The matched release's cover:", remote))
        return tuple(images)

    # --- Artists and tags ---

    def _artist(self, entry: Mapping[str, object]) -> None:
        artist = self._repository.queued_artist(int(entry["library_id"]), int(entry["local_artist_id"]))
        if artist is None:
            return
        self._compare_artist(entry, artist)

    def _compare_artist(self, entry: Mapping[str, object], artist: Mapping[str, object]) -> None:
        self._compare_facts(entry, artist["artist_mbid"], web_facts.read_artist, web_facts.artist_has,
                            missing=artist["priority"] is not None)

    def _unknown_artist(self, entry: Mapping[str, object], album: Mapping[str, object]) -> dict[str, object] | None:
        """The album's artist where MusicBrainz lacks it and it is still to be asked about: once, with the first of its
        albums, and again with that album's second opinion when it was left unsettled. Never a question of its own."""
        if album["unknown_artist_id"] is None:
            return None
        of_artist = {"library_id": entry["library_id"], "subject_kind": "artist", "album_key": None,
                     "local_artist_id": album["unknown_artist_id"]}
        artist = self._repository.queued_artist(int(entry["library_id"]), int(album["unknown_artist_id"]))
        if artist is None or artist["priority"] is None:
            return None
        stored = self._repository.stored_answer(of_artist, str(artist["signature"]))
        if stored and not stored["second_opinion_due"]:
            return None
        return {**artist, "entry": of_artist, "first_answer_id": stored and stored["id"]}

    def _store_artist(self, artist: Mapping[str, object], reply: ResearchReply, provider: str, *,
                      asked_again: bool) -> None:
        """An answer that says nothing usable about the artist leaves it for its next album. ``asked_again``: the album
        gets a second opinion."""
        try:
            checked = check_artist(reply, artist["name"], [album["title"] for album in artist["albums"]], read_page=self._reader()[0])
        except Exception as error:
            # The album's answer, which came with it, is still to be stored.
            _LOGGER.warning("Album research: an answer about an artist could not be checked (%s).", type(error).__name__)
            return
        if checked is not None:
            self._repository.save_answer(
                artist["entry"], artist, checked, provider=provider, model=reply.model, now=self._now(),
                second_opinion_due=asked_again and checked.unsettled and not artist["first_answer_id"],
                is_second=bool(artist["first_answer_id"]))
            self._compare_artist(artist["entry"], artist)

    def _unasked(self, nothing: NoAnswer) -> bool:
        """Whether the call failed without being paid for, so that nothing was asked. After any failed call the worker rests."""
        if nothing.failed:
            self._rest_until = self._now() + _FAILED_REST
        return nothing.failed and not nothing.billed

    def _tags(self) -> dict[str, object]:
        found = self._repository.run_tags(TAG_BATCH)
        if found is None:
            return dict(_IDLE)
        run_id, stored = found
        tags = {sent: tag for tag in stored if (sent := public_text(tag, 100))}
        unasked = [{"tag": tag, "class": "not_sure", "genre": None, "url": None, "reason": "It holds no words to look up."}
                   for tag in stored if tag not in tags.values()]
        try:
            key, reply = self._calls.ask_providers(tag_request(list(tags)), scope=AiScope(run_id, tuple(stored)))
            provider, model = key.provider, reply.model
            try:
                answers = check_tags(reply, tags, genres=self._repository.known_genres, read_page=self._reader()[0])
            except Exception as error:  # It was paid for, and asking again would be too.
                _LOGGER.warning("Album research: an answer about tags could not be checked (%s).", type(error).__name__)
                answers = None
        except NoAnswer as nothing:
            if self._unasked(nothing):
                return dict(_IDLE)  # Not an answer about these tags: they stay taken, and are asked about after that.
            provider, model, answers = nothing.provider, nothing.model, None
        if answers is None:
            answers = [{"tag": tag, "class": "not_sure", "genre": None, "url": None,
                        "reason": "The research services gave no usable answer."} for tag in tags.values()]
        self._repository.save_tags(run_id, [*answers, *unasked], provider=provider, model=model, now=self._now())
        return dict(_DONE)

    def _genres(self) -> dict[str, object]:
        """One album of the approved run about genres: asked about once, and only for what still has no genre."""
        asked = self._repository.run_genre()
        if asked is None:
            return dict(_IDLE)
        album = self._repository.album(int(asked["library_id"]), str(asked["album_key"]), waits_for_copies=False)
        # By its corrected names, as every question and proof. The artist is asked about with one album only (``lacks``).
        album = album and {**album, "title": album["corrected_title"] or album["title"], "artist": album["corrected_artist"] or album["artist"],
                           "lacks_genre": [about for about in album["lacks_genre"] if about in (asked["lacks"] or album["lacks_genre"])]}
        if album is None or not album["lacks_genre"] or not album["title"] or not album["artist"]:
            self._repository.save_genres(asked, None, artist_id=None, provider="", model="", now=self._now())
            return dict(_DONE)
        try:
            key, reply = self._calls.ask_providers(genre_request(album), scope=AiScope(int(asked["run_id"]), (str(asked["album_key"]),)))
            provider, model, facts = key.provider, reply.model, None
            try:
                facts = check_genres(reply, album, genres=self._repository.official_genres, read_page=self._reader()[0])
            except Exception as error:  # It was paid for, and asking again would be too.
                _LOGGER.warning("Album research: an answer about genres could not be checked (%s).", type(error).__name__)
        except NoAnswer as nothing:
            if self._unasked(nothing):
                return dict(_IDLE)
            provider, model, facts = nothing.provider, nothing.model, None
        self._repository.save_genres(asked, facts or [], artist_id=album["artist_id"], provider=provider, model=model, now=self._now())
        return dict(_DONE)


def goes_on(checked: Checked | None, *, in_doubt: bool) -> str | None:
    """What to ask on the whole web after an answer from known sites alone; None when that answer settles the question or
    only has a slip to put right.
    ``in_doubt``: it is about a match, where a provider sure of the release and its differences has no more to find."""
    if checked is not None and (checked.slip or checked.verdict in (SAME, NOT_SAME) or in_doubt and checked.judgement["confidence"] == "high"):
        return None
    return whole_web(checked.tried if checked else ())


def _history(earlier: Mapping[str, object] | None, number: int, checked: Checked, searched: tuple[str, ...], provider: str,
             model: str, now: datetime) -> dict[str, object]:
    """What this round and the ones before it did, for the next one and for whoever reads the answer."""
    before = earlier or {}
    tried = {page["url"]: page for page in before.get("tried") or []}
    for page in checked.tried:
        seen = tried.pop(page["url"], {})  # What a look before this one saw of the page still holds when this one saw less.
        tried[page["url"]] = {**({"fit": seen["fit"]} if "fit" in seen else {}), **page, "round": number}
    # The newest are kept, and what they searched for goes out with the next question: no path in it.
    queries = [*(before.get("searched") or []), *(text for query in searched if (text := public_text(query, 200)))]
    return {"round": number, "later_looked_at": before.get("later_looked_at"), "cover_hint": before.get("cover_hint"), "tried": list(tried.values())[-_TRIED_LIMIT:], "searched": list(dict.fromkeys(queries))[-_TRIED_LIMIT:],
            # A free step that settles it later is an entry of its own (0511).
            "rounds": [*(before.get("rounds") or [])[-7:], {
                "round": number, "provider": provider, "model": model[:128], "verdict": checked.verdict,
                "reason": checked.reason[:500], "note": checked.note, "answered_at": now.isoformat(),
                **({"judgement": checked.judgement} if checked.judgement else {})}]}


def _kept_steps(steps: Sequence[WebStep]) -> list[dict[str, object]]:
    """The searches and pages as they are stored: addresses that a row can hold, and no path in a search text."""
    kept = []
    for step in steps:
        if step.thought is not None:
            continue
        if step.url is None:
            links = [url for link in step.links if (url := _line(link, _ADDRESS_LIMIT))]
            kept.append({"query": public_text(step.query, 500) or "?", "links": links[:_LINK_LIMIT]})
        elif url := _line(step.url, _ADDRESS_LIMIT):
            kept.append({"url": url, "opened": step.opened})
    return kept


class _NextStep(Exception):
    """The entry's work goes on at ``at`` with another round. ``answered``: the one before is stored."""

    def __init__(self, at: datetime, *, answered: bool = False) -> None:
        super().__init__("Another round is due.")
        self.at, self.answered = at, answered


def _linked_pages(links: OutsideLinks, of: str) -> list[dict[str, object]]:
    """The outside links of known sites and of the artist's own as pages to keep, whether or not a program may open them. No proof of anything."""
    return [{**named_page(url, f"MusicBrainz links to it from the {of}."), "artists_own": artists_own(site_of(url), links.own_sites)}
            for link in links.addresses if (url := web_address(link))
            and ("icon" in site_badge(site_of(url) or "") or artists_own(site_of(url), links.own_sites))]


class _WaitsForStep(Exception):
    """A free step has not answered, so the album waits: that is no "not found"."""

    def __init__(self, step: str, after: timedelta) -> None:
        super().__init__(step)
        self.step, self.after = step, after


class _WaitsForRun(Exception):
    """All that costs nothing is done; the question itself waits for an approved run; with ``leaves_run`` for another
    than the one the album is in."""

    def __init__(self, *, leaves_run: bool = False) -> None:
        super().__init__()
        self.leaves_run = leaves_run


class _Unanswered(Exception):
    """Asked, and no usable answer came: asked again on a later day."""


# library.research_doubt's reasons, as the question gives them.
_DOUBTS = {"no_edition_known": "only the album was found, not which edition",
           "no_matching_edition": "no edition on MusicBrainz fits these files exactly",
           "tracks_not_placed": "some of its tracks could not be placed",
           "missing_tracks": "the release lists tracks that are not among these files",
           "incomplete_evidence": "the evidence for it is incomplete"}


def _matched(album: Mapping[str, object]) -> dict[str, object] | None:
    """The release or album in doubt as the question names it; None when nothing was matched."""
    if album["state"] not in ("release", "release_group"):
        return None
    exact = album["state"] == "release"
    tracks = [{**track, "disc_number": medium.get("position")} for medium in album["media"] or []
              for track in medium.get("tracks") or []]
    kind, mbid = ("release", album["release_mbid"]) if exact else ("release-group", album["release_group_mbid"])
    # Where no edition is known, or the one known lists more or fewer tracks than the files hold, the question is which fits in full.
    seeks = "group" if not exact else "shorter" if album["doubt"] == "missing_tracks" \
        else "longer" if album["priority"] == _EXTRA_TRACKS_PRIORITY and album.get("extra") else None
    return {"url": f"https://musicbrainz.org/{kind}/{mbid}", "title": album["release_title"], "seeks_edition": seeks,
            "artist": album["release_artist"], "year": album["release_year"], "doubt": _DOUBTS.get(album["doubt"]), "tracks": tracks}


def _of_discogs(album: Mapping[str, object]) -> bool:
    """Whether the album's cover is recorded as one of Discogs, by the source of the file or of the choice."""
    return kept_from_ai(*(album.get(name) for name in ("cover_source", "cover_file_source", "cover_address", "cover_page", "cover_file_page")))


def _small_cover_file(path: object) -> bytes | None:
    if not path:
        return None
    try:
        file = Path(str(path))
        if file.stat().st_size > _COVER_BYTES:
            return None
        with file.open("rb") as stream:
            return _small_cover(stream)
    except (OSError, ValueError):
        return None


def _small_cover(stream) -> bytes | None:
    """The picture alone, small: drawn anew, so nothing the file says about its origin goes with it."""
    from PIL import Image

    try:
        with Image.open(stream) as image:
            if image.width * image.height > _COVER_PIXELS:
                return None
            image.draft("RGB", (_COVER_EDGE, _COVER_EDGE))
            image.thumbnail((_COVER_EDGE, _COVER_EDGE))
            plain = Image.new("RGB", image.size)
            plain.paste(image.convert("RGB"))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None
    target = BytesIO()
    plain.save(target, "JPEG", quality=80)
    return target.getvalue()
