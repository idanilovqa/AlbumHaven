"""MusicBrainz data corrections and the Edits Queue (Delivery 2, S4).

Problematic Files labels an album "Data Correction Needed" when its tags differ from the
release it certainly is. Trivial changes apply automatically and the Edits Queue lists them as
"Applied automatically", with Undo; the rest wait there for approval, and an approved row stays
there until it is written. Rows are decided one by one, as a selection, or all of a section at once
(Approve all never approves artist changes or albums under review whole: those are approved by
row). "Applied" is display only until Bulk Correction (which depends on PR 65) writes tags; nothing
here writes tags.
"""
from __future__ import annotations

import math
import os
from collections import Counter
from pathlib import Path
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta, timezone

from music_app.services.edits_queue_both_sections import BOTH
from music_app.services.edits_queue_states import SECTION_OF, QueueFilter, choices
from music_app.services.foreground_requests import mark_request_step
from music_app.services.musicbrainz_correction_kinds import SOUND_KIND
from music_app.services.musicbrainz_corrections_search import SEARCH_ROW_LIMIT, search_patterns
from music_app.services.replaced_file_texts import old_files_text

DATA_CORRECTION_LABEL = "Data Correction Needed"
AUTO_SUBMIT_INTERVAL = timedelta(hours=1)
SECTIONS = frozenset({"applied", "review"})
# What a search found: the albums with their found rows, and whether that is only a part.
Found = tuple[list[dict[str, object]], bool]
# An Edits Queue page: at most 50 albums, ending at about 50 rows (an album with more rows is a page of its own).
EDITS_QUEUE_PAGE_ALBUMS = 50
EDITS_QUEUE_PAGE_ROWS = 50
# What each Edits Queue action records (None clears an approval) and the states it decides, by section.
ROW_ACTIONS = {
    "approve": ("approved", {"review": ("pending",)}),
    "unapprove": (None, {"review": ("approved",)}),
    "undo": ("undone", {"review": ("pending", "approved"), "applied": ("applied",)}),
    # An undone row stands in the section it was undone in: only picked ones, never all of the queue.
    "redo": ("redo", {"review": ("undone",), "applied": ("undone",)}),
}
_FIELD_LABELS = {"album": "Album title", "edition": "Edition", "album_artist": "Album artist", "title": "title", "artist": "artist",
                 "disc_number": "disc number", "disc_total": "disc total", "track_number": "track number",
                 "year": "Year", "disc_subtitle": "disc name", "file": "file", "folder": "folder",
                 "cue": "CUE sheet", "cue_replace": "replace CUE sheet", "split": "file", "convert": "files",
                 "bonus_disc": "bonus disc", "release": "release"}


def label_rows(rows: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """Each row with its label: "Album title", "Track 3 title", "Disc 2, track 1 artist"; a row of the
    track order names its song alone ("Low Tide"), whose numbers are in their own columns."""
    rows = [dict(row) for row in rows]
    several_discs = len({row["disc_number"] for row in rows if row.get("track_number")}) > 1
    for row in rows:
        if row.get("kind") == "track_order":
            row["label"] = str(row.get("track_title") or "")
        elif not row.get("track_number"):
            label = _FIELD_LABELS[row["field"]]
            row["label"] = label[:1].upper() + label[1:]
        else:
            place = f"Disc {row['disc_number']}, track" if several_discs else "Track"
            row["label"] = f"{place} {row['track_number']} {_FIELD_LABELS[row['field']]}"
    return rows


def _with_old_file(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """A finished split's or conversion's row with what became of its old files, in words."""
    for row in rows:
        if old_files := row.pop("old_files", None):
            row["old_file"] = old_files_text(old_files.values())
    return rows


def next_auto_submit_at(settings: Mapping[str, object], now: datetime) -> datetime | None:
    """While "Auto submit bulks" is on, the queue is due every hour from when it was
    switched on."""
    changed_at = settings.get("changed_at")
    if not settings.get("auto_submit_bulks") or not isinstance(changed_at, datetime):
        return None
    hours = max(1, math.ceil((now - changed_at) / AUTO_SUBMIT_INTERVAL))
    return changed_at + hours * AUTO_SUBMIT_INTERVAL


def holds_dsd(path: str) -> bool:
    """Whether a file the app converts is DSD, by one read of its header (a .dsf always is)."""
    if path.casefold().endswith(".dsf"):
        return True
    from music_app.services.playback_own_lossless import wavpack_holds_dsd

    try:
        return wavpack_holds_dsd(Path(path))
    except (OSError, ValueError):
        return False


class MusicBrainzCorrectionService:
    """Owner operations behind ``/api/musicbrainz/corrections``; routes own authorization."""

    def __init__(self, repository, *, now: Callable[[], datetime] | None = None, song_starts=None,
                 loose_tracks=None, flat_pages=None) -> None:
        self._repository = repository
        # The Flat view's pages by the stored order (edits_queue_flat_pages); without them Flat lists what is loaded.
        self._flat_pages = flat_pages
        # The Loose Tracks rows (musicbrainz_loose_track_edits): listed, counted and decided by the track.
        self._loose_tracks = loose_tracks
        self._now = now or (lambda: datetime.now(timezone.utc))
        # Where a one-file album's songs start (OneFileSteps.song_starts): the sheet write's own.
        self._song_starts = song_starts

    def list_correction_summaries(self, *, album_keys=None, offset: int = 0, limit: int | None = None,
                                  after: tuple[str, str] | None = None, holding: str = "") -> dict[str, object]:
        """Stored counts for Problematic Files (no comparison): the listed albums' labels, or
        a page of the albums needing a correction, with the total; ``holding`` searches them by title and artist."""
        return self._repository.list_summaries(album_keys=album_keys, offset=offset, limit=limit, after=after,
                                               **({"holding": holding} if holding else {}))

    def get_correction(self, *, album_key: str) -> dict[str, object] | None:
        """One album's stored rows with their kind, mode and state (album detail)."""
        rows = [row for row in self._repository.album_rows(album_key=album_key) if row.get("kind") != SOUND_KIND]
        if not rows:
            return None
        album = {"album_key": album_key, "corrections": label_rows(rows)}
        if any(row.get("mode") == "auto" for row in rows):
            # The library's Data Corrections setting, read with the rows: whether these are written.
            album["writes_automatic"] = rows[0].get("writes_automatic") is True
        return album

    def edits_queue(self, *, section: str, collapsed: frozenset[str] = frozenset(),
                    query: str = "") -> dict[str, object]:
        """The "Applied automatically" history or the rows waiting for approval, by kind, how many rows
        Write to files writes, and the first page of each kind not ``collapsed``, read together. With a ``query``,
        only the changes it finds."""
        _section(section)
        settings, seen = self._opening()
        found = self._found((section,), query)
        read, write_count = self._section_read(section, collapsed, found)
        return {"section": section, **read, "seen": seen, **self._queue_state(settings, write_count, found)}

    def _loose_counts(self) -> tuple[Mapping[str, tuple[int, int]], int]:
        """Every section's loose tracks and changes, and how many Write to files writes: one read for all sections."""
        return self._loose_tracks.counts(now=self._now()) if self._loose_tracks is not None else ({}, 0)

    def _kinds(self, sections: tuple[str, ...]) -> tuple[dict[str, list[dict[str, object]]], int]:
        """Each section's kinds with their counts and what Write to files writes: the albums' kinds, then the loose
        tracks of the section as a kind of their own, each track counted once."""
        from music_app.services.musicbrainz_loose_track_edits import KIND

        counts, due = self._loose_counts()
        mark_request_step("edits_queue_loose_tracks_counted")
        kinds, write_count = self._repository.kinds(sections=sections)
        mark_request_step("edits_queue_albums_counted")
        both = counts.get(BOTH, (0, 0))[0] if len(sections) > 1 else 0
        for section in sections:
            tracks, rows = counts.get(section) or (0, 0)
            if tracks:
                kinds[section] = [*kinds[section], {"kind": KIND, "albums": tracks, "rows": rows,
                                                    **({"in_both": both} if both and section == "applied" else {})}]
        return kinds, write_count + int(due)

    def queue_filter_counts(self) -> dict[str, object]:
        """How many changes stand in each stored state and kind, for the filter's menu, and its choices; ``ready``
        False, and no count, until every album is stored by state (0961)."""
        ready, automatic = self._repository.states_ready()
        # In the queue's order: the kinds holding a change to review first.
        counts = sorted(self._state_counts(), key=lambda row: (SECTION_OF[str(row["state"])] != "review", str(row["kind"]))) if ready else []
        return {"ready": ready, "choices": choices(automatic=automatic), "counts": counts}

    def _state_counts(self) -> list[dict[str, object]]:
        from music_app.services.musicbrainz_loose_track_edits import KIND

        # The loose tracks' changes are counted in the same stored totals, as a kind of their own.
        return [row for row in self._repository.state_counts() if (row["rows"] or row["left_rows"])
                and (self._loose_tracks is not None or row["kind"] != KIND)]

    def _filtered_kinds(self, wanted: QueueFilter) -> dict[str, list[dict[str, object]]]:
        """Each section's kinds with how many of their changes the filter lists. How many albums is not told: an album
        stands in several states."""
        kinds: dict[str, dict[str, int]] = {"review": {}, "applied": {}}
        for row in self._state_counts():
            state, kind = str(row["state"]), str(row["kind"])
            rows = int(row["rows"]) + (int(row["left_rows"]) if state in wanted.left else 0)
            if state in wanted.states and rows and (wanted.kinds is None or kind in wanted.kinds):
                section = kinds[SECTION_OF[state]]
                section[kind] = section.get(kind, 0) + rows
        return {section: [{"kind": kind, "albums": None, "rows": rows} for kind, rows in sorted(found.items())]
                for section, found in kinds.items()}

    def edits_queue_sections(self, *, collapsed: frozenset[str] = frozenset(), query: str = "",
                             wanted: QueueFilter | None = None) -> dict[str, object] | None:
        """The one-page Edits Queue as it opens: both sections' kinds with their counts (waiting for approval
        first), the first page of the kinds its first screen shows (:func:`_first_screen_kinds`), and the settings
        and Write to files count once. Every other kind's first page is read when it comes into view. With a
        ``query``, only the changes it finds, all of them; ``wanted``: of the queue or the found, only the filter's;
        None then until every album is stored by state (0961)."""
        mark_request_step("edits_queue_started")
        settings, seen = self._opening()
        mark_request_step("edits_queue_settings_read")
        if wanted is not None and settings.get("states_ready") is not True:
            return None
        found = self._found(("review", "applied"), query, wanted)
        mark_request_step("edits_queue_searched")
        filtered = wanted is not None and found is None
        # A filtered queue counts its kinds by state: of the sections' counts it needs one read, for Write to files.
        # Write to files writes the whole queue, searched or not: its count is the stored one.
        counted, write_count = self._kinds(("review",) if filtered else ("review", "applied"))
        if filtered:
            counted = self._filtered_kinds(wanted)
        first = _first_screen_kinds(counted["review"] + counted["applied"], collapsed)
        sections = {}
        for section in ("review", "applied"):
            if found is not None:
                sections[section] = _found_section(found[0], section)
                if section == "applied":
                    _count_found_in_both(found[0], sections[section]["kinds"])
                continue
            shown = [group["kind"] for group in counted[section] if group["kind"] in first]
            sections[section] = {"kinds": counted[section], "pages": self._pages(
                section=section, kinds=shown, after=None, limit=EDITS_QUEUE_PAGE_ALBUMS, wanted=wanted) if shown else {}}
            mark_request_step(f"edits_queue_{section}_page_read")
        return {"sections": sections, "seen": seen, **self._queue_state(settings, write_count, found)}

    def _found(self, sections: tuple[str, ...], query: str, wanted: QueueFilter | None = None) -> Found | None:
        """What a search finds in ``sections``, and whether that is only a part of it; None without a search."""
        patterns = search_patterns(query)
        filtered = {} if wanted is None else {"queue_filter": wanted}
        return self._repository.search(sections=sections, patterns=patterns, limit=SEARCH_ROW_LIMIT, **filtered) if patterns else None

    def _section_read(self, section: str, collapsed: frozenset[str],
                      found: Found | None) -> tuple[dict[str, object], int]:
        # Write to files writes the whole queue, searched or not: its count is the stored one.
        counted, write_count = self._kinds((section,))
        kinds = counted[section]
        if found is not None:
            # Everything a search found comes with this read, whichever kinds are closed: it has no further pages.
            return _found_section(found[0], section), write_count
        shown = [group["kind"] for group in kinds if group["kind"] not in collapsed]
        return {"kinds": kinds, "pages": self._pages(
            section=section, kinds=shown, after=None, limit=EDITS_QUEUE_PAGE_ALBUMS) if shown else {}}, write_count

    def _opening(self) -> tuple[Mapping[str, object], tuple[int, datetime]]:
        """The queue's settings, and what its counts and pages, read after them, hold at least: every change up to the
        newest one's id, and up to this moment. A selection's run decides nothing newer."""
        now = self._now()
        settings = self._repository.settings()
        return settings, (int(settings.get("newest_row_id") or 0), now)

    def _queue_state(self, settings: Mapping[str, object], write_count: int, found: Found | None) -> dict[str, object]:
        return {"write_count": write_count, "settings": self._settings_payload(settings),
                "flat_ready": self._flat_pages is not None and settings.get("flat_ready") is True,
                "states_ready": settings.get("states_ready") is True,
                "choices": choices(automatic=settings.get("writes_automatic") is True),
                "refreshing": _queue_progress(settings), "measuring": _measuring_progress(settings),
                "deciding": _open_run(settings),
                **({} if found is None else {"partial": found[1]})}

    def write_count(self) -> int:
        """How many rows Write to files writes: approved, and with "Write in tags" applied automatically."""
        return self._kinds(("applied",))[1]

    def edits_queue_page(self, *, section: str, kind: str, after: tuple[str, str] | None,
                         limit: int, through: str | None = None, seen: tuple[int, datetime] | None = None,
                         wanted: QueueFilter | None = None) -> dict[str, object]:
        """One kind's next page: at most ``limit`` albums, ending at about EDITS_QUEUE_PAGE_ROWS rows;
        ``reached`` once no page after it holds the album ``through`` (the queue opened at its row). A change
        stored after ``seen`` (_opening) is ``late``."""
        _section(section)
        page = self._pages(section=section, kinds=[kind], after=after, limit=limit, through=through,
                           wanted=wanted)[kind]
        for row in (row for album in page["albums"] for row in album["rows"]) if seen else ():
            row["late"] = (row.get("row_id") or 0) > seen[0] or bool(row.get("asked_at") and row["asked_at"] > seen[1])
        return page

    def edits_queue_flat_page(self, *, after: Mapping[str, object] | None, limit: int, through: str | None = None,
                              wanted: QueueFilter | None = None) -> dict[str, object]:
        """The Flat view's next page, both sections and the loose tracks together by the stored order (0950)."""
        page = self._flat_pages.page(after=after, limit=limit, rows=EDITS_QUEUE_PAGE_ROWS, now=self._now(), through=through,
                                     **({} if wanted is None else {"queue_filter": wanted}))
        return {**page, "albums": _labelled_pages({"flat": {"albums": page["albums"], "more": False}})["flat"]["albums"]}

    def _pages(self, *, section: str, kinds: list[str], after: tuple[str, str] | None,
               limit: int, through: str | None = None,
               wanted: QueueFilter | None = None) -> dict[str, dict[str, object]]:
        from music_app.services.musicbrainz_loose_track_edits import KIND

        through_album = {"through": through} if through is not None else {}
        filtered = {} if wanted is None else {"queue_filter": wanted}
        album_kinds = [kind for kind in kinds if kind != KIND or self._loose_tracks is None]
        pages = _labelled_pages(
            self._repository.kind_pages(section=section, kinds=album_kinds, after=after, limit=limit,
                                        rows=EDITS_QUEUE_PAGE_ROWS, **through_album, **filtered), reached=bool(through_album),
        ) if album_kinds else {}
        if len(album_kinds) < len(kinds):
            pages[KIND] = _labelled_pages({KIND: self._loose_page(section, after, limit, through, **filtered)},
                                          reached=bool(through_album))[KIND]
        return pages

    def _loose_page(self, section: str, after: tuple[str, str] | None, limit: int,
                    through: str | None, **filtered) -> dict[str, object]:
        """A page of the section's loose tracks in artist and title order, after the track ``after`` names. A page
        read through an album never holds it: it is reached at once."""
        from music_app.services.musicbrainz_loose_track_edits import queue_item, track_id_of

        place = (after[0], track_id_of(after[1]) or 0) if after else None
        stored, more = self._loose_tracks.page(section=section, after=place, limit=limit, now=self._now(), **filtered)
        return {"albums": [queue_item(row) for row in stored], "more": more,
                **({"reached": True} if through is not None else {})}

    def start_decision_run(self, *, action: str, section: str | None, actor_account_id: int | None,
                           rests: list[Mapping[str, object]] | None = None,
                           seen: tuple[int, datetime] | None = None,
                           wanted: QueueFilter | None = None,
                           may_move_files: bool = True) -> dict[str, object] | None:
        """Approve, unapprove or undo every change of one Edits Queue section, or with None of each section that
        has this action, as one run in the background; None while another goes, or with nothing to decide. With
        ``rests``, only what follows a page's place (``after``: sort title and key, None for all) in each of these
        kinds, and nothing stored or decided after the page's read (``seen``); of each kind the page knew ``before``
        changes up to that place that the action still decides and ``changes`` after it, for the run's progress. With ``wanted``,
        only the changes the filtered queue lists."""
        sections = list(ROW_ACTIONS[action][1]) if section is None else [section]
        selected = {} if wanted is None else {"queue_filter": wanted}
        if not may_move_files:
            selected["may_move_files"] = False  # An approval passes the changes that move files by.
        if rests is not None:
            from music_app.services.musicbrainz_loose_track_edits import track_id_of

            sections = sorted({str(rest["section"]) for rest in rests})
            places = [(rest, rest["after"] or ("", "")) for rest in rests]
            selected |= {"seen": seen, "rests": [
                {"section": rest["section"], "kind": rest["kind"], "after_title": title, "after_key": key,
                 "after_track": track_id_of(key) or 0, "before": rest["before"], "changes": rest["changes"]}
                for rest, (title, key) in places]}
        return _run_progress(self._repository.start(action=action, sections=sections, **selected,
                                                    actor_account_id=actor_account_id, observed_at=self._now()))

    def decision_run(self) -> dict[str, object] | None:
        """The newest such run, going or ended."""
        return _run_progress(self._repository.latest())

    def decide_rows(self, *, action: str, section: str, rows: list[Mapping[str, object]],
                    actor_account_id: int | None, split_format: str | None = None) -> int:
        """Approve, unapprove, undo or redo the picked ``rows`` of one Edits Queue section, albums' and loose tracks';
        remembered. A redone automatic change is applied again, one that needed approval is approved.
        Only the albums of the decided rows are read and written. An album in one file,
        approved alone from its dialog, keeps the plan the dialog showed (``approved_plan``); ``split_format`` is
        the format that dialog named."""
        _section(section)
        decision, states = ROW_ACTIONS[action]
        if section not in states:
            raise ValueError("This section has no such action.")
        loose, decided = [], 0
        if self._loose_tracks is not None:
            from music_app.services.musicbrainz_loose_track_edits import part_picked

            rows, loose = part_picked(rows)
        if loose:
            decided = self._loose_tracks.decide(decision=decision, from_states=states[section], picked=loose,
                                                actor_account_id=actor_account_id, now=self._now())
            if not rows:
                return decided
        plan = self.approved_plan(rows, chosen=split_format) if decision == "approved" else None
        return decided + self._repository.decide(
            decision=decision, from_states=states[section], rows=rows,
            actor_account_id=actor_account_id, observed_at=self._now(), plan=plan)

    def approved_plan(self, rows: list[Mapping[str, object]], *, chosen: str | None) -> dict[str, object] | None:
        """What an approval of one album in one file keeps (0467), or None for any other approval: the format of a
        file that is converted (``chosen``, the dialog's, when it is one of the two; else the library's choice, as
        an older client sends none), the starts (none yet: worked out from the track lengths when written), and the
        file's size and modification time, read once, so a file changed before it is written is not written."""
        from music_app.services.library_roots import RARE_LOSSLESS_FORMATS
        from music_app.services.musicbrainz_file_conversion import CONVERT_FIELD
        from music_app.services.musicbrainz_one_file import CUE_FIELD, CUE_REPLACE_FIELD, SPLIT_FIELD, split_format

        if len(rows) == 1 and rows[0].get("field") == CONVERT_FIELD:
            # A file-by-file conversion keeps only its format; each file is checked when it is converted.
            plan = self._repository.conversion_plan(library_id=None, album_key=str(rows[0]["album_key"]))
            made = chosen if chosen in RARE_LOSSLESS_FORMATS else (plan or {}).get("format")
            return {"split_format": made if made in RARE_LOSSLESS_FORMATS else RARE_LOSSLESS_FORMATS[0],
                    "approved_starts": None, "file_size_bytes": None, "file_mtime_ns": None}
        if len(rows) != 1 or rows[0].get("field") not in (SPLIT_FIELD, CUE_FIELD, CUE_REPLACE_FIELD):
            return None
        plan = self._repository.one_file_plan(library_id=None, album_key=str(rows[0]["album_key"]),
                                              part=int(rows[0].get("track_number") or 0))
        if plan is None:
            return None
        path = str(plan["path"])
        converted = rows[0]["field"] == SPLIT_FIELD and split_format(path) == "convert"
        try:
            stat = os.stat(path)
            file = {"file_size_bytes": stat.st_size, "file_mtime_ns": stat.st_mtime_ns}
        except OSError:
            # Unreadable now: the write finds out, as it does for any approval.
            file = {"file_size_bytes": None, "file_mtime_ns": None}
        return {"split_format": (chosen if chosen in RARE_LOSSLESS_FORMATS
                                 else plan.get("format") or RARE_LOSSLESS_FORMATS[0]) if converted else None,
                "approved_starts": None, **file}

    def clear_applied(self, *, actor_account_id: int | None) -> int:
        """Clear applied: how many applied, written or undone rows left the Edits Queue."""
        cleared = self._repository.clear_applied(actor_account_id=actor_account_id, observed_at=self._now())
        return cleared + (self._loose_tracks.clear_applied(now=self._now()) if self._loose_tracks is not None else 0)

    def save_move_target(self, *, album_key: str, local_track_id: int, parent_path: str, folder_name: str,
                         folder_name_custom: bool, actor_account_id: int | None) -> bool:
        """Save (or with no parent, clear) the folder a user named for a found track; False when the track has no
        folder row to move by."""
        return self._repository.save_move_target(
            album_key=album_key, local_track_id=local_track_id, parent_path=parent_path, folder_name=folder_name,
            folder_name_custom=folder_name_custom, actor_account_id=actor_account_id, observed_at=self._now())

    def split_plan(self, *, album_key: str, part: int = 0) -> dict[str, object] | None:
        """What the album's one file becomes (its Split dialog; of several files, the file of ``part``), read by the
        album's key: the files a split makes, or
        for a file the app does not cut the tracks its CUE sheet plays (``cue``); each part's name, length, start (CUE
        frames, as its CUE sheet and split place them; None when they cannot be placed) and note ("best_guess": a cut
        where no gap was found), and
        ``format``, how they are made: "copy" (an MP3 cut as it is), "flac" or "mp3" (a converted file: its
        approval's format, else the library's choice), and ``dsd``, whether a converted file is DSD, whose FLAC parts
        are 24-bit PCM rather than its exact audio. None when the album is not one file."""
        from music_app.services.musicbrainz_one_file import file_name, part_format, part_names, split_format

        plan = self._repository.one_file_plan(library_id=None, album_key=album_key, part=part)
        if plan is None:
            return None
        how = split_format(str(plan["path"]))
        tracks = (plan.get("written") or {}).get("tracks") or plan["tracks"]
        made = part_format(how, plan.get("format")) if how else None
        names = part_names(tracks, f".{made}") if how else [str(track.get("title") or "") for track in tracks]
        found = self._song_starts(plan, list(tracks)) if self._song_starts is not None else None
        starts = (found.starts if found else None) or [None] * len(tracks)
        notes = [("best_guess" if guess else None) for guess in found.best_guess] if found and found.starts \
            else [None] * len(tracks)
        return {"file_name": file_name(str(plan["path"])), "cue": how is None,
                "format": None if how is None else "copy" if how == "copy" else made,
                "dsd": how == "convert" and holds_dsd(str(plan["path"])),
                "parts": [{"name": name, "length_seconds": round(int(track.get("length_ms") or 0) / 1000),
                           "start": start, "note": note}
                          for name, track, start, note in zip(names, tracks, starts, notes)]}

    def conversion_plan(self, *, album_key: str) -> dict[str, object] | None:
        """What a file-by-file conversion of the album makes (its Convert dialog), read by the album's key: each
        file in a rare lossless format with its new name and length, ``formats`` (the files' formats as one phrase),
        ``format`` ("flac" or "mp3": its approval's, else the library's choice) and ``dsd``, whether any file is
        DSD, whose FLAC files are 24-bit PCM rather than its exact audio. None when no file of the album is
        converted."""
        from music_app.services.library_roots import RARE_LOSSLESS_FORMATS
        from music_app.services.musicbrainz_file_conversion import format_name, new_file_name, shown_formats
        from music_app.services.musicbrainz_one_file import file_name

        plan = self._repository.conversion_plan(library_id=None, album_key=album_key)
        files = [(file, name) for file in (plan or {}).get("files") or ()
                 if (name := format_name(file_name(str(file.get("path") or ""))))]
        if not files:
            return None
        made = plan["format"] if plan.get("format") in RARE_LOSSLESS_FORMATS else RARE_LOSSLESS_FORMATS[0]
        return {"formats": shown_formats([name for _file, name in files]), "format": made,
                "dsd": any(holds_dsd(str(file["path"])) for file, _name in files),
                "files": [{"name": file_name(str(file["path"])),
                           "new_name": new_file_name(file_name(str(file["path"])), made),
                           "length_seconds": round(float(file.get("duration_seconds") or 0))}
                          for file, _name in files]}

    def save_queue_settings(self, *, auto_submit_bulks: bool, actor_account_id: int | None) -> dict[str, object]:
        return self._settings_payload(self._repository.save_queue_settings(
            auto_submit_bulks=auto_submit_bulks, actor_account_id=actor_account_id, observed_at=self._now()))

    def submit_due_bulk_corrections(self) -> int:
        """The hourly "Auto submit bulks" run. A no-op until Bulk Correction exists.

        TODO(PR 65): when the setting is on and a run is due, write the applied changes through
        that PR's run_edit_tags_payload. next_auto_submit_at is always ahead of now, so being due
        needs a stored last run. Never write tags from here before then."""
        return 0

    def settings(self) -> dict[str, object]:
        return self._settings_payload(self._repository.settings())

    def matcher_notice(self) -> dict[str, object] | None:
        """The notification for changes waiting for approval, while it stands."""
        return self._repository.matcher_notice()

    def dismiss_matcher_notice(self) -> bool:
        return self._repository.dismiss_matcher_notice(observed_at=self._now())

    def _settings_payload(self, settings: Mapping[str, object]) -> dict[str, object]:
        return {"auto_submit_bulks": bool(settings.get("auto_submit_bulks")),
                "next_run_at": next_auto_submit_at(settings, self._now()),
                # The library's "Convert rare lossless formats to", where the settings were read with it.
                **({"rare_lossless_format": "mp3" if settings["rare_lossless_format"] == "mp3" else "flac"}
                   if "rare_lossless_format" in settings else {})}


def _labelled_pages(pages: Mapping[str, Mapping[str, object]], *, reached: bool = False) -> dict[str, dict[str, object]]:
    """The repository's pages as the queue shows them: each row with its label and its old file's line."""
    return {kind: {"albums": [{**album, "rows": _with_old_file(label_rows(album["rows"]))} for album in page["albums"]],
                   "more": page["more"], **({"reached": page["reached"]} if reached else {})}
            for kind, page in pages.items()}


def _count_found_in_both(found: list[Mapping[str, object]], applied: list[dict[str, object]]) -> None:
    """Say of a search's ``applied`` kinds how many of their albums it also found waiting for approval."""
    standing = {section: {(album["kind"], album["album_key"]) for album in found if album["section"] == section}
                for section in ("review", "applied")}
    both = Counter(kind for kind, _key in standing["review"] & standing["applied"])
    for group in applied:
        if both[group["kind"]]:
            group["in_both"] = both[group["kind"]]


def _found_section(found: list[Mapping[str, object]], section: str) -> dict[str, object]:
    """A search's found albums of one section as the queue shows a section: its kinds, each counting what was found,
    and each kind's one page of them in the queue's own order."""
    pages: dict[str, dict[str, object]] = {}
    for album in sorted((album for album in found if album["section"] == section),
                        key=lambda album: (str(album["kind"]), str(album["sort_title"]), str(album["album_key"]))):
        listed = {name: value for name, value in album.items() if name != "section"}
        pages.setdefault(str(album["kind"]), {"albums": [], "more": False})["albums"].append(listed)
    kinds = [{"kind": kind, "albums": len(page["albums"]), "rows": sum(len(album["rows"]) for album in page["albums"])}
             for kind, page in pages.items()]
    return {"kinds": kinds, "pages": _labelled_pages(pages)}


def _queue_progress(settings: Mapping[str, object]) -> dict[str, int] | None:
    """How far an open refresh of every compared album is (0456's run row, read with the settings), or None."""
    total = int(settings.get("refresh_total") or 0)
    return {"checked": min(total, int(settings.get("refresh_checked") or 0)), "total": total} if total else None


def _open_run(settings: Mapping[str, object]) -> dict[str, object] | None:
    """The Approve all or Undo all going now (0930's open run, read with the settings), or None."""
    if not settings.get("deciding_action"):
        return None
    return _run_progress({"action": settings["deciding_action"], "checked_changes": settings["deciding_checked"],
                          "total_changes": settings["deciding_total"]})


def _run_progress(run: Mapping[str, object] | None) -> dict[str, object] | None:
    """What the queue shows of a run: what it does, how many changes it has passed, and whether it ended early."""
    if run is None:
        return None
    return {"action": run["action"], "checked": int(run["checked_changes"]), "total": int(run["total_changes"]),
            "running": run.get("completed_at") is None, "failed": run.get("failed") is True}


def _measuring_progress(settings: Mapping[str, object]) -> dict[str, int] | None:
    """How far the measuring of one-file albums' files is (0466, read with the settings), or None: also while no lane
    in this process can measure (no FFmpeg, or the worker off), so nothing shows a count that never moves."""
    from music_app.services.one_file_levels_jobs import measuring_available

    if not measuring_available():
        return None
    total = int(settings.get("measuring_total") or 0)
    return {"checked": min(total, int(settings.get("measuring_checked") or 0)), "total": total} if total else None


def build_musicbrainz_correction_service(config: Mapping[str, object]) -> MusicBrainzCorrectionService:
    from music_app.services.edits_queue_flat_pages import EditsQueueFlatPages
    from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits
    from music_app.services.musicbrainz_one_file_steps import OneFileSteps

    return MusicBrainzCorrectionService(MusicBrainzCorrectionDecisionRuns(config),
                                        song_starts=OneFileSteps(config).song_starts,
                                        loose_tracks=LooseTrackEdits(config), flat_pages=EditsQueueFlatPages(config))


def _first_screen_kinds(kinds: list[dict[str, object]], collapsed: frozenset[str]) -> set[str]:
    """The open kinds the Edits Queue's first screen shows, in the order it lists them (each kind once, at its
    first section): as many as hold a page of rows together. The kinds after them start below the screen."""
    first: set[str] = set()
    rows = 0
    for group in kinds:
        kind = str(group["kind"])
        if kind in collapsed:
            continue
        if kind not in first and rows >= EDITS_QUEUE_PAGE_ROWS:
            continue
        first.add(kind)
        rows += min(int(group["rows"]), EDITS_QUEUE_PAGE_ROWS)
    return first


def _section(section: str) -> None:
    if section not in SECTIONS:
        raise ValueError("Unknown Edits Queue section.")
