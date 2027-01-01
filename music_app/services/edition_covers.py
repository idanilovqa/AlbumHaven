"""Second covers: an album that was released with different front covers gets them in its artbox (migration 0703).

First, free of charge and at the archives' pace (``ArchiveReading``), with one request for each picture, the front
pictures of the other releases in the album's MusicBrainz release group and of the versions of its Discogs master. The
same picture counts once, and an edition whose songs are not the album's is left out; so is every cover of another
recording of the album's name, which is another release group and no edition. Then, only under an administrator's approval,
a model tells different artwork from another scan of the same. A cover the user chose in the app is never touched, and a cover that was there stays.

The same free reading tells the album's main cover (``album_main_cover``, migration 0718), which goes before that of one
edition: before one the app put in, and before one that only shows it in a frame or in part, whoever's that is. Behind the main
cover goes the front of the very release the album certainly is, where that is clearly another picture, and nobody is asked.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from music_app.services.album_main_cover import is_main, main_cover, shows_in_a_frame
from music_app.services.album_research_providers import ResearchStopped
from music_app.services.cover_art_archive_reading import direct_front
from music_app.services.cover_judgment import (
    CONFIRMED, EDITION_QUESTION, NOT_SURE, ONE_COVER, OTHER_RELEASE, RIGHT, TWO_COVERS, WAITING, AlbumNames, Outcome, PairVerdict,
    edition_pair_request, edition_pair_verdict, kept_pair, problem_of, read_picture, same_or_none, sent_picture)
from music_app.services.cover_judgment_apply import AlbumFiles, NewCover
from music_app.services.cover_judgment_processor import (
    ASK_AGAIN, ASK_TIMES, MATCHING_AGAIN, REFUSED_AGAIN, CoverJudgmentProcessor, LookAgain, edition_cover)
from music_app.services.cover_other_recordings import shown_on
from music_app.services.cover_paper_strip import may_have_a_strip
from music_app.services.cover_provider_musicbrainz_caa import CoverArtUnavailable
from music_app.services.cover_release_fit import is_another_work
from music_app.services.pictures_kept_from_ai import kept_from_ai
from music_app.services.picture_signature import is_nearer, may_be_one_design, same_picture

ADDED, NOTHING_TO_ADD = "added", "nothing_to_add"
# An artbox holds three covers.
MOST_COVERS = 3
# The editions looked at, oldest first, and the different pictures one album may be asked about.
_EDITIONS, _QUESTIONS = 40, 6
# The fronts of one album that are compared with its main cover for a frame.
_FRAMED = 8
# Reading a Discogs version costs a request.
_VERSIONS = 8

_CHOSEN = "Its covers were chosen, or it has several already."

# The releases of a group or master, or None when they could not be read now.
ReadEditions = Callable[[object], "Sequence[Mapping[str, object]] | None"]


def edition_text(year: object, country: object, label: object) -> str | None:
    """"1993, Japan"; the label stands in for an unknown country."""
    return ", ".join(str(part) for part in (year, country or label) if part)[:120] or None


def discogs_versions(discogs, master_id: object) -> list[dict[str, object]] | None:
    """The master's releases with their pictures and songs, one for each year and country, oldest first."""
    listed = discogs.master_versions(int(master_id))
    if listed["classification"] != "complete":
        return [] if listed["classification"] == "not_found" else None
    wanted: dict[tuple[object, object], int] = {}
    for version in sorted(listed["versions"], key=lambda version: version.get("year") or "9999"):
        wanted.setdefault((version.get("year"), version.get("country")), version["id"])
    releases = []
    for release_id in list(wanted.values())[:_VERSIONS]:
        found = discogs.release(release_id)
        if found["classification"] == "complete":
            releases.append(found["release"])
        elif found["classification"] != "not_found":
            return None
    return releases


class EditionCoverProcessor(CoverJudgmentProcessor):
    """The cover check's queue handling with another look: ``by_id_done`` says that the free part is done. Without
    ``read_editions`` it does the paid part only."""

    def __init__(self, *, read_editions: ReadEditions | None, read_versions: ReadEditions | None, **parts) -> None:
        super().__init__(**parts)
        self._read_editions = read_editions
        self._read_versions = read_versions

    def _fetches(self, now: datetime) -> bool:
        return self._read_editions is not None and super()._fetches(now)

    def _look(self, entry: Mapping[str, object]) -> Outcome | None:
        album = self._repository.album(entry["album_id"])
        if album is None or album["has_artbox"] or album["chosen"] and (
                entry["by_id_done"] or self._read_editions is None or not album["cover_path"] or not album["release_group_mbid"]):
            return Outcome(NOTHING_TO_ADD, _CHOSEN)
        # Which album it is, and its own cover, come first: covers beside a wrong one would only settle it. Reading versions
        # takes requests of the budget that matching needs. The album's main cover is looked for once all the same: the
        # choice of its own cover needs it.
        no_cover_yet = not album["chosen"] and (album["cover_state"] == WAITING or not album["cover_path"])
        later = album["undecided"] or no_cover_yet or not album["chosen"] and album["cover_state"] == NOT_SURE or bool(
            album["release_group_mbid"] and album["discogs_master_id"] and self._read_versions is not None
            and not entry["by_id_done"] and self._repository.discogs_is_matching(album))
        if later and (album["undecided"] or album.get("main_read") is not False or self._read_editions is None):
            raise LookAgain(MATCHING_AGAIN)
        if not album["release_group_mbid"]:
            # Editions that only Discogs lists have pictures that are not given to AI: reading them would settle nothing.
            return Outcome(NOTHING_TO_ADD, "Its editions are known from Discogs alone, whose pictures are not given to AI."
                           if album["discogs_master_id"] else "It is matched to no release.")
        if no_cover_yet:
            _EditionLook(self, entry, album).find_main()
            raise LookAgain(MATCHING_AGAIN)
        own_folder = self._writer.files(album)
        only_told = album["chosen"] or own_folder is None
        files = own_folder or self._writer.shown(album)
        if files is None or only_told and entry["by_id_done"]:
            return Outcome(NOTHING_TO_ADD, "It has no folder of its own.")
        raw = self._writer.read(files.cover) if files.cover else None
        shown = read_picture(raw) if raw else None
        if shown is None or str(files.cover) != str(album["cover_path"]):
            raise LookAgain(ASK_AGAIN)  # Held by another program, or another file the next scan will list.
        look = _EditionLook(self, entry, album, files, raw, shown[0])
        if not entry["by_id_done"]:
            look.find_main()
            if (outcome := look.put_main_first(only_told=only_told)) is not None:
                return outcome
        if only_told:
            return Outcome(NOTHING_TO_ADD, _CHOSEN if album["chosen"] else "It has no folder of its own.")
        if later:
            raise LookAgain(MATCHING_AGAIN)
        if kept_from_ai(album["cover_source"]):
            return Outcome(NOTHING_TO_ADD, "Its cover comes from Discogs, whose pictures are not given to AI, so it is compared with no other.")
        return look.add_covers() if entry["by_id_done"] else look.read_editions()


class _EditionLook:
    """One album at a time: its shown cover, if it has one, and the pictures of its editions."""

    def __init__(self, owner: EditionCoverProcessor, entry: Mapping[str, object], album: Mapping[str, object],
                 files: AlbumFiles | None = None, cover: bytes = b"", signature: str | None = None) -> None:
        self._owner = owner
        self._repository = owner._repository
        self._entry = entry
        self._album = album
        self._files = files
        self._cover = cover
        self._signature = signature
        self._last_try = int(entry["attempt_count"]) >= ASK_TIMES
        self._others = (owner.other_recordings(album, last_try=self._last_try) if files else None) or []
        self._names = replace(AlbumNames.of(album), others_named_so=tuple(self._others))
        self._main: dict[str, object] | None = album.get("main_cover")
        self._thumbnails: dict[str, bytes] = {}
        self._too_small = False

    # --- Free of charge ---

    def find_main(self) -> None:
        """Reads the fronts of the archive and keeps which is the album's main cover, or that none certainly is."""
        self._read_pictures(self._archive_editions())
        fronts = [row for row in self._present(self._repository.edition_pictures(self._album))
                  if row["source"] == "cover_art_archive" and row["signature"] and not row["problem"]]
        main = main_cover(fronts, lambda: self._groups_front(fronts), self._shows_in_a_frame)
        self._main = None
        if main is not None:
            others: list[dict[str, object]] = []
            for row in fronts:
                if len(others) < _FRAMED and not any(same_picture(row["signature"], other["signature"]) for other in (main, *others)):
                    others.append(row)
            self._main = {**{key: main[key] for key in ("url", "thumbnail_url", "source", "year", "edition", "album_url", "signature")},
                          "framed": [row["signature"] for row in others
                                     if self._shows_in_a_frame(row, main) or self._shows_in_a_frame(main, row)]}
        self._repository.save_main(self._entry, self._album, self._main)

    def _groups_front(self, fronts: Sequence[dict[str, object]]) -> dict[str, object] | None:
        """The front of the edition whose picture the archive gives the release group."""
        listed = self._owner.fronts("release-group", str(self._album["release_group_mbid"]))[:1]
        return next((row for row in fronts if listed and str(row["album_url"]).rsplit("/", 1)[1] in str(listed[0]["url"])), None)

    def _shows_in_a_frame(self, picture: Mapping[str, object], artwork: Mapping[str, object]) -> bool:
        return shows_in_a_frame(self._thumbnail(picture), self._thumbnail(artwork))

    def _thumbnail(self, row: Mapping[str, object]) -> bytes:
        url = str(row["thumbnail_url"])
        if url not in self._thumbnails:
            raw = self._owner._download(url)
            if raw is None and not self._last_try:
                raise LookAgain(ASK_AGAIN, counted=True)
            self._thumbnails[url] = raw or b""
        return self._thumbnails[url]

    def put_main_first(self, *, only_told: bool) -> Outcome | None:
        """The album's main cover before that of one edition, which stays as the second. A cover the app did not put in gives
        way only where it shows the main one in a frame or in part; it is no wrong cover, and nothing says so. ``only_told``:
        it was chosen, or is not this album's alone, so the main one is just marked in Cover Look Up. None: all stays."""
        main, album = self._main, self._album
        if main is None:
            return None
        # A doubted cover is put beside no other, but one that shows the main one in a frame is this album's.
        apps = not only_told and album["cover_state"] != NOT_SURE and self._is_the_apps()
        framed = not same_picture(self._signature, main["signature"]) and self._cover_is_framed(main)
        if not framed and is_main(main, self._signature):
            may_add = not only_told and album["cover_state"] != NOT_SURE and album["release_certain"] and not album.get("replaced")
            own = self._own_front(main) if may_add else None
            return self._put_in_order(own, first=False, behind=not apps) if own is not None else None
        if not framed and not apps:
            return None
        if only_told:
            self._suggest_main(main)
            return None
        if album.get("replaced"):
            return None  # One Undo at a time: that of the wrong cover it was put in for stays.
        if not apps and not album["checks_on"]:
            raise LookAgain(MATCHING_AGAIN)  # What was there is changed only while an administrator lets covers be checked.
        return self._put_in_order(main, first=True, anyones=not apps)

    def _cover_is_framed(self, main: Mapping[str, object]) -> bool:
        if any(same_picture(self._signature, framed) for framed in main["framed"]):
            return True
        artwork = self._thumbnail(main)
        return shows_in_a_frame(self._cover, artwork) or shows_in_a_frame(artwork, self._cover)

    def _own_front(self, main: Mapping[str, object]) -> dict[str, object] | None:
        """The front of the release the album certainly is, where it is clearly another picture than the main one. One with a
        paper strip is never put beside another cover, and one that was added before not again."""
        fronts = [row for row in self._present(self._repository.edition_pictures(self._album)) if row["signature"] and not row["problem"]]
        own = next((row for row in fronts if row["album_url"] == f"https://musicbrainz.org/release/{self._album['release_mbid']}"), None)
        if own is None or own["added_at"] or any(may_have_a_strip(own["signature"], row["signature"]) for row in fronts):
            return None
        another = not may_be_one_design(own["signature"], main["signature"]) or any(
            same_picture(own["signature"], framed) for framed in main["framed"])
        return own if another else None

    def _put_in_order(self, row: Mapping[str, object], *, first: bool, behind: bool = False, anyones: bool = False) -> Outcome | None:
        if any(same_picture(row["signature"], other) for other in self._second_artbox()):
            return None
        cover = self._full(row)
        if cover is None:
            return None
        ordered = [cover, self._files.cover] if first else [self._files.cover, cover]
        return self._write(ordered, [str(row["url"])], behind=behind, anyones=anyones) or Outcome(
            ADDED, "The album's main cover comes first, and that of one edition second.")

    def _suggest_main(self, main: Mapping[str, object]) -> None:
        cover = self._full(main)
        if cover is None:
            return
        _signature, width, height = read_picture(cover.raw)
        listed = edition_cover(main, self._names, width, height)
        if self._repository.suggest_instead(self._album, listed, because=None) is None and not self._last_try:
            raise LookAgain(REFUSED_AGAIN, counted=True)

    def _is_the_apps(self) -> bool:
        """The file itself tells too: one the user put in its place since the last scan is not the app's. A cover said to be
        the user's is not the app's either, whoever wrote its file last."""
        album = self._album
        return bool(album["cover_origin"] != "user" and album["app_wrote"]
                    and hashlib.sha256(self._cover).hexdigest() == album["cover_revision"])

    def _read_pictures(self, editions: Sequence[Mapping[str, object]]) -> None:
        """Those not read before, each once, until as many different ones are found as an album is asked about."""
        known = {row["url"]: row for row in self._repository.edition_pictures(self._album)}
        unreached = False
        others, shown_found = [*([self._signature] if self._signature else []), *self._second_artbox()], self._signature is None
        ask_about = len(others) + _QUESTIONS
        for edition in editions:
            if self._owner._should_stop():
                raise ResearchStopped()
            if shown_found and len(others) >= ask_about and edition["source"] == "cover_art_archive":
                continue  # As many different pictures as an album is asked about are found, and they are the oldest.
            url, small = edition["url"], edition["thumbnail_url"] or edition["url"]
            seen = known.get(url)
            if seen is not None:
                if seen["found_by"] != edition["found_by"]:  # Its group or master has another id now.
                    self._repository.save_edition_picture(self._album, {**seen, **edition, "thumbnail_url": small})
            else:
                raw = self._owner._download(small)
                if raw is None:
                    unreached = True
                    continue
                self._thumbnails[small] = raw
                read = read_picture(raw)
                # Of a small copy only the shape is judged.
                scale = 1 if small == url else 8
                problem = problem_of(read[1] * scale, read[2] * scale) if read else "unreadable"
                seen = known[url] = {**edition, "thumbnail_url": small, "signature": read[0] if read else None, "problem": problem}
                self._repository.save_edition_picture(self._album, seen)
            if seen["signature"] and not seen["problem"]:
                shown_found = shown_found or same_picture(seen["signature"], self._signature)
                if not any(same_picture(seen["signature"], other) for other in others):
                    others.append(seen["signature"])
        if unreached and not self._last_try:
            raise LookAgain(ASK_AGAIN, counted=True)

    def read_editions(self) -> Outcome | None:
        """After ``find_main``, which reads the archive. None: there are different pictures, and what they are is for the
        model to tell."""
        self._read_pictures(self._discogs_editions())
        rows = self._present(self._repository.edition_pictures(self._album))
        if shown_on(self._signature, self._others) and not any(
                row["source"] == "cover_art_archive" and row["signature"] and same_picture(row["signature"], self._signature) for row in rows):
            return Outcome(NOTHING_TO_ADD, "Its cover is that of another recording, so nothing is put beside it.")
        different = self._different()
        if not different:
            return Outcome(NOTHING_TO_ADD, "No edition found has another cover.")
        self._repository.save_open(self._entry, len(different))
        return None

    def _archive_editions(self) -> list[dict[str, object]]:
        """The front of each edition in the release group that is this album, oldest first."""
        album, editions = self._album, []
        listed = sorted((release for release in self._read(self._owner._read_editions, album["release_group_mbid"])
                         if release["has_front"] and not is_another_work(album, release["tracks"])),
                        key=lambda release: release["year"] or 9999)
        # A picture that was read, here or on another copy of the library, needs no request to be found again.
        known = {row["album_url"]: row for row in self._repository.edition_pictures(album) if row["source"] == "cover_art_archive"}
        for release in listed[:_EDITIONS]:
            page = f"https://musicbrainz.org/release/{release['id']}"
            front = known.get(page) or direct_front(release["id"])
            editions.append({"url": front["url"], "thumbnail_url": front["thumbnail_url"], "source": "cover_art_archive",
                             "found_by": str(album["release_group_mbid"]), "year": release["year"],
                             "edition": edition_text(release["year"], release["country"], None), "album_url": page})
        return editions

    def _discogs_editions(self) -> list[dict[str, object]]:
        """The same of each version of the Discogs master."""
        album, owner, editions = self._album, self._owner, []
        if album["discogs_master_id"] and owner._read_versions is not None:
            for release in self._read(owner._read_versions, album["discogs_master_id"]):
                front = next((image for image in release["images"] if image["type"] == "primary"), None)
                if front is None or is_another_work(album, release["tracks"]):
                    continue
                year = int(release["year"]) if str(release["year"] or "").isdigit() else None
                label = next((label["name"] for label in release["labels"]), None)
                editions.append({"url": front["url"], "thumbnail_url": None, "source": "discogs",
                                 "found_by": str(album["discogs_master_id"]), "year": year,
                                 "edition": edition_text(year, release["country"], label),
                                 "album_url": f"https://www.discogs.com/release/{release['id']}"})
        return editions

    def _read(self, read: ReadEditions, number: object) -> Sequence[Mapping[str, object]]:
        found = read(number)
        if found is None:
            raise CoverArtUnavailable  # Down for the next album too: reading rests, and this one is never given up.
        return found

    def _different(self) -> list[dict[str, object]]:
        """The pictures of the album's present match that are neither the shown cover nor one added before, also as
        another scan, each once and from its oldest edition."""
        rows = [row for row in self._repository.edition_pictures(self._album) if row["signature"] and not row["problem"]]
        added = [row["signature"] for row in rows if row["added_at"]]
        said = self._repository.pair_verdicts(self._album, self._names) if added else []
        taken = [self._signature, *added, *self._second_artbox()]
        different: list[dict[str, object]] = []
        for row in self._present(rows):
            # A picture that is kept from AI cannot be asked about: only its year is used, where it is the shown artwork.
            if kept_from_ai(row["source"], row["url"], row["thumbnail_url"]):
                continue
            if not any(same_picture(row["signature"], other) for other in taken) and not any(
                    (kept := kept_pair(said, other, row["signature"])) and kept["verdict"] == ONE_COVER for other in added):
                taken.append(row["signature"])
                different.append(row)
        return different[:_QUESTIONS]

    def _second_artbox(self) -> list[str]:
        """The pictures in the album's second artbox: one picture is never in both."""
        signatures = []
        for path in self._album["additional_cover_paths"]:
            raw = self._owner._writer.read(Path(str(path)))
            read = read_picture(raw) if raw else None
            if read is None and not self._last_try:
                raise LookAgain(ASK_AGAIN, counted=True)
            if read:
                signatures.append(read[0])
        return signatures

    def _present(self, rows: Sequence[dict[str, object]]) -> list[dict[str, object]]:
        """Those found for the release the album is matched to now, oldest first."""
        found_by = {str(self._album["release_group_mbid"]), str(self._album["discogs_master_id"])}
        return sorted((row for row in rows if row["found_by"] in found_by), key=lambda row: row["year"] or 9999)

    # --- What the model tells ---

    def add_covers(self) -> Outcome:
        self._small: dict[str, bytes | None] = {self._signature: sent_picture(self._cover)}
        new: list[dict[str, object]] = []
        # The oldest edition with the shown artwork, in whatever scan.
        shown = [row["year"] for row in self._present(self._repository.edition_pictures(self._album))
                 if row["signature"] and same_picture(row["signature"], self._signature)]
        scans: list[tuple[dict[str, object], str | None]] = []
        others: list[tuple[dict[str, object], str]] = []
        vouched = bool(shown) or self._album["cover_state"] == CONFIRMED
        self._rows = self._different()
        for row in self._rows:
            if len(new) == MOST_COVERS - 1:
                break
            answer = self._said(self._signature, row)
            verdict = answer.verdict
            vouched = vouched or verdict in (ONE_COVER, TWO_COVERS)
            if verdict == ONE_COVER:
                scans.append((row, answer.cleaner))
            if verdict == OTHER_RELEASE:
                others.append((row, answer.reason))
            if verdict != TWO_COVERS or answer.paper_strip in ("second", "both"):
                continue  # A picture with a paper strip is never put beside another cover.
            for place, other in enumerate(new):
                answer = self._said(other["signature"], row)
                if answer.verdict == ONE_COVER:
                    other["scans"].append(row)
                    if answer.cleaner == "second":
                        # The rows come oldest first: the artwork stays as old as the first scan of it.
                        new[place] = {**row, "artwork_year": other["artwork_year"], "scans": other["scans"]}
                if answer.verdict != TWO_COVERS:
                    break
            else:
                new.append({**row, "artwork_year": row["year"], "scans": [row]})
        for other in list(new):
            # A scan said to show the shown artwork, though it looks more like this other cover: is it one of that?
            claimed = [row for row, _cleaner in scans if is_nearer(row["signature"], other["signature"], self._signature)
                       and self._said(other["signature"], row).verdict == ONE_COVER]
            if not claimed:
                continue
            verdict = self._settled(other, claimed)
            if verdict == TWO_COVERS:
                scans = [scan for scan in scans if scan[0] not in claimed]
                other["artwork_year"] = min((row["year"] for row in (*other["scans"], *claimed) if row["year"]), default=None)
                continue
            new.remove(other)
            if verdict == ONE_COVER:
                scans += [(row, None) for row in other["scans"]]
        shown += [row["year"] for row, _cleaner in scans]
        copies = [row for row, cleaner in scans if cleaner == "second"]
        known = same_or_none(self._repository.verdicts(self._album, self._names), self._signature)
        if known is not None and (known["marked"] or known["paper_strip"]):
            self._suggest(copies)
        if others and not vouched and not (known is not None and known["verdict"] == RIGHT):
            return self._doubt(*others[0])
        covers = [(row, cover) for row in new if (cover := self._full(row)) is not None]
        if not covers:
            return Outcome(NOTHING_TO_ADD, "No edition has a cover that is surely another one." if not new
                           else "An edition has another cover, but the picture found of it is too small to add." if self._too_small
                           else "An edition has another cover, but its picture can no longer be had.")
        behind = not self._is_the_apps()
        # The album's main cover stays the first, however old another edition is.
        stays = behind or is_main(self._main, self._signature)
        ordered = self._ordered(covers, None if stays else min((year for year in shown if year), default=None))
        return self._write(ordered, [str(row["url"]) for row, _cover in covers], behind=behind) or Outcome(
            ADDED, "It was released with different covers.")

    def _write(self, ordered: list, urls: Sequence[str], *, behind: bool, anyones: bool = False) -> Outcome | None:
        """Fills the artbox and notes which cover was there before, the one Undo keeps. None: it is done."""
        def noted(connection: object, selected: Sequence[Mapping[str, object]]) -> None:
            # By its place: the saved path may be spelled another way than the album's.
            self._repository.mark_added(self._album, urls, connection=connection, kept=selected[ordered.index(self._files.cover)]["selection_id"])
        if not self._owner._writer.write_covers(self._album, self._files, ordered, over=self._cover, behind=behind, anyones=anyones,
                                                noted=noted):
            if not self._last_try:
                raise LookAgain(REFUSED_AGAIN, counted=True)
            return Outcome(NOTHING_TO_ADD, "The album's cover changed meanwhile.")
        return None

    def _suggest(self, rows: Sequence[Mapping[str, object]]) -> None:
        """The first of these editions' covers that can be had, for the user's own choice in Cover Look Up."""
        for row in rows:
            cover = self._full(row)
            if cover is not None:
                _signature, width, height = read_picture(cover.raw)
                self._repository.list_covers(self._album, [edition_cover(row, self._names, width, height)])
                self._repository.suggest_cover(self._album, str(row["url"]))
                return

    def _doubt(self, row: Mapping[str, object], reason: str) -> Outcome:
        """One of two pictures is another release's, and nothing speaks for the shown one: it is told like any doubtful
        cover, and the edition's own is suggested."""
        self._suggest([row])
        self._repository.doubt_cover(self._album, f"This cover may be that of another release. {reason}"[:600], now=self._owner._now())
        return Outcome(NOTHING_TO_ADD, "Its cover may be that of another release, so nothing is put beside it.")

    def _ordered(self, covers: Sequence[tuple[Mapping[str, object], NewCover]], shown: int | None) -> list:
        """The shown cover first, unless ``shown``, the year of its artwork, is known and an edition with another is older."""
        placed = [(shown, self._files.cover), *((row["artwork_year"], cover) for row, cover in covers)]
        if shown is not None:
            placed.sort(key=lambda one: one[0] or 9999)
        return [cover for _year, cover in placed]

    def _full(self, row: Mapping[str, object]) -> NewCover | None:
        """The picture in full size; None when it is gone, too small, or not the one that was compared."""
        raw = self._owner._download(row["url"])
        if raw is None:
            if not self._last_try:
                raise LookAgain(ASK_AGAIN, counted=True)
            return None
        read = read_picture(raw)
        if read is None or not same_picture(read[0], row["signature"]):
            return None
        if (problem := problem_of(read[1], read[2])) is not None:
            self._too_small = self._too_small or problem == "too_small"
            return None
        return NewCover(raw, row["source"], row["album_url"], edition=row["edition"])

    def _said(self, shown: str, row: Mapping[str, object]) -> PairVerdict:
        """What is known of the two pictures, asked for once: the first model, and the stronger one for its doubts."""
        signature = row["signature"]
        kept = kept_pair(self._repository.pair_verdicts(self._album, self._names), shown, signature)
        if kept is not None and not kept["second_opinion_due"]:
            return PairVerdict(kept["verdict"], None, kept["reason"], kept["cleaner"], kept["paper_strip"])
        if kept is None:
            verdict, due = self._ask(shown, signature)
            if not due:
                return verdict
        return self._ask(shown, signature, again=True)[0]

    def _ask(self, shown: str, signature: str, *, again: bool = False, same_as: Sequence[Mapping[str, object]] = ()) -> tuple[PairVerdict, bool]:
        """The answer, kept, and whether it is a doubt for the stronger model. ``again``: that model is asked, and its answer
        is final. ``same_as``: other scans of the second picture, for which it is kept too."""
        pictures = [self._sent(one) for one in (shown, signature)]
        if None in pictures:
            return PairVerdict(NOT_SURE, None, "A picture could not be read."), False
        verdict, provider, model = self._owner.ask_paid(
            self._entry, edition_pair_request(self._names, *pictures, again=again), lambda reply: edition_pair_verdict(reply.answer or {}))
        if verdict is None:  # Paid for too, and had its tries: not asked again.
            verdict, again = PairVerdict(NOT_SURE, None, "Claude gave no usable answer about these pictures."), True
        # Kept before the second question: that one may have to wait, and the first is paid for.
        due = verdict.verdict == NOT_SURE and not again
        for one in (signature, *(row["signature"] for row in same_as if row["signature"] != signature)):
            self._repository.save_pair_verdict(
                self._album, shown, one, verdict if one == signature else replace(verdict, cleaner=None), names=self._names,
                provider=provider, model=model, now=self._owner._now(), second_opinion_due=due, question_version=EDITION_QUESTION)
        return verdict, due

    def _settled(self, other: Mapping[str, object], claimed: Sequence[Mapping[str, object]]) -> str:
        """Scans of one cover were answered differently beside the shown one: the stronger model decides, for all of them, so
        that it does not matter which was asked about first, and a later look finds no such difference."""
        return self._ask(self._signature, str(other["signature"]), again=True, same_as=(*other["scans"], *claimed))[0].verdict

    def _sent(self, signature: str) -> bytes | None:
        if signature not in self._small:
            row = next(row for row in self._rows if row["signature"] == signature)
            raw = self._owner._download(row["thumbnail_url"])
            if raw is None and not self._last_try:
                raise LookAgain(ASK_AGAIN, counted=True)
            self._small[signature] = sent_picture(raw) if raw else None
        return self._small[signature]
