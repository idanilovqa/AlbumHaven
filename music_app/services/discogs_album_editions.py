"""Every album's best Discogs edition, whether or not MusicBrainz has the album (Delivery 4).

For each album: the Discogs releases already known to be it (its MusicBrainz release's own Discogs link, the
certain release a lookup or the artist fallback found, the release with the MusicBrainz release's barcode), else
the titles its Discogs artist's page lists, else a search; then the versions of the same master, so the edition in
the library is picked over its reissues. Where Discogs has nothing of the title, the artist's releases with the album's
songs, then the others on the artist's page, are compared by their songs and lengths (``same_songs``). An album has a
bounded number of requests a step: until an edition certainly is the album and holds its files as they are, a later
job goes on where the last one stopped (``_Search.fits``).
``discogs_edition_scoring`` decides what counts and ranks it.

The answer is stored beside the MusicBrainz match and never changes it: it is Discogs-derived information, not
a tag proposal. One job covers one artist's albums, a few at a time, and runs only while every other
background step is idle.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from music_app.services.discogs_edition_scoring import (
    FIT_RANK,
    edition_comparison,
    edition_differences,
    edition_order,
    may_be_one_file,
    same_songs,
    suggestion_evidence,
    suggestion_order,
    promising_versions,
    release_songs,
    score_release,
)
from music_app.services.discogs_metadata import artist_name
from music_app.services.discogs_suggestions import supported
from music_app.services.musicbrainz_discogs_fallback import (
    discogs_search_title,
    job_retry_delay,
    release_credits_artist,
    release_title_agreement,
)
from music_app.services.musicbrainz_evidence import name_keys, year_of
from music_app.services.musicbrainz_release_identity import sampled_titles

# A job stays short, so the app can stop: each album costs at most MAX_REQUESTS paced requests.
MAX_ALBUMS_PER_JOB = 5
MAX_REQUESTS = 12
# Of those, the releases read before the versions of a master are.
_MAX_FOUND_RELEASES = 4
_MAX_MASTERS = 2
_MAX_VERSIONS = 5
_SEARCH_RESULTS = 10
_LISTING_PAGES = 3
# For an album Discogs has no title of: the songs searched for, the releases read for each, and the releases read of the
# artist's page, those nearest the album's year.
_MAX_SONGS = 2
_MAX_SONG_RELEASES = 3
_MAX_BROWSED = 40
VERSIONS_PAGE = 100
OTHERS_KEPT = 4
# The editions kept from step to step that hold most of the files: one of them may hold another's missing files.
HOLDERS_KEPT = 24
# Releases read before an edition that holds the files among tracks they lack ends the comparison: files that lack a
# track fit no edition better, however many versions a master has.
_ENOUGH_READ = 3 * MAX_REQUESTS
SEEN_KEPT = 5
_SEEN_TEXT = 200
# The closest first.
_SEEN_WHY = ("By another artist", "Another title")
# How long until a job looks again whether its albums' copies were told apart.
_COPIES_DELAY = timedelta(minutes=10)
# A title that only resembles the album's counts by its tracks, never without them.
_SAME_TITLE = frozenset({"exact", "fuzzy"})
_VARIOUS = name_keys("Various Artists") | name_keys("Various") | name_keys("VA")


class ProviderPause(Exception):
    """Discogs or MusicBrainz did not answer: the job waits and asks again."""

    def __init__(self, classification: str) -> None:
        super().__init__(classification)
        self.classification = classification


def _answered(result: dict[str, object]) -> dict[str, object]:
    classification = str(result.get("classification") or "provider_unavailable")
    if classification not in {"complete", "not_found", "invalid_request"}:
        raise ProviderPause(classification)
    return result


class ArtistListing:
    """The masters and releases of the job's Discogs artist, asked once and only when an album needs it."""

    def __init__(self, discogs, discogs_artist_id: int | None) -> None:
        self._discogs, self._artist_id, self._items = discogs, discogs_artist_id, None

    @property
    def asked(self) -> bool:
        return self._items is not None

    def titled(self, album: dict[str, object], names: tuple[str, ...]) -> list[dict[str, object]]:
        if not self._artist_id:
            return []
        if self._items is None:
            self._items = _answered(self._discogs.artist_releases(
                int(self._artist_id), max_pages=_LISTING_PAGES)).get("releases") or []
        return [item for item in self._items if _searched_title(album, item["title"], names)]

    def by_year(self, year: int | None) -> list[int]:
        """The releases of the page already read, a master by its main one, those nearest the year first."""
        items = sorted(self._items or [], key=lambda item: (
            not (year and year_of(item.get("year"))), abs((year_of(item.get("year")) or 0) - (year or 0))))
        return list(dict.fromkeys(int(release_id) for item in items if (
            release_id := item["main_release"] if item["kind"] == "master" else item["id"])))


def _searched_title(album: dict[str, object], title: object, names: tuple[str, ...]) -> str | None:
    """How a result's title agrees with the one searched for, or with the one compared."""
    return next(filter(None, (release_title_agreement(asked, title, names) for asked in dict.fromkeys(
        (album.get("search_title") or album["title"], album["title"])))), None)


class _Search:
    """One album's comparison: the releases read, and what is left for a later step (``tasks``), each as it is stored:
    ["release", id, credited], ["versions", master id, page, versions on it and after], ["search", fields], or, only
    while Discogs has nothing of the album's title, ["song", title, artist] and ["browse", id]."""

    def __init__(self, album: dict[str, object], discogs) -> None:
        self.album, self.discogs = album, discogs
        self.names = tuple(dict.fromkeys(
            str(album.get(key)) for key in ("local_name", "canonical_name") if album.get(key)))
        self.remaining = MAX_REQUESTS
        self.read: set[int] = set()
        self.editions: list[dict[str, object]] = []
        self.tasks: list[list[object]] = []
        # Masters whose versions were asked for, and those of the releases read.
        self.listed: set[int] = set()
        self.masters: list[int] = []
        # Why the comparison can never be complete: asking again would not help.
        self.blocked: str | None = None
        self.linked: int | None = None
        # The album's own releases read, and the closest of those that do not fit it at all, one its songs support before
        # any other: (closeness, release).
        self.compared = 0
        self.nearest: tuple[tuple[bool, tuple[int, int]], dict[str, object]] | None = None
        self.one_file = False
        # What was asked, and the releases seen that are not the album, by id.
        self.asked: list[str] = []
        self.seen: dict[int, dict[str, object]] = {}
        self.others: list[dict[str, object]] = []
        # Which files each edition read so far lacks, kept from step to step: {"id", "title", "year", "unpaired"}.
        self.holders: dict[int, dict[str, object]] = {}
        self._bonus: tuple[int, dict[str, object] | None] = (-1, None)

    def ask(self, method, *args, **kwargs) -> dict[str, object]:
        self.remaining -= 1
        return _answered(method(*args, **kwargs))

    def later(self, *task: object) -> None:
        if not any(waiting[:2] == list(task[:2]) for waiting in self.tasks):
            self.tasks.append(list(task))

    def note(self, release: dict[str, object], *, titled: bool) -> None:
        """A release read that is not the album, kept as a suggestion when its songs support it
        (``suggestion_evidence``): ``fits`` says what speaks for it."""
        artist, songs = _credit(release), release_songs(self.album, release)
        fits = suggestion_evidence(self.album, self.names, songs, artist=artist, release=release)
        if fits is None:
            return
        self.seen[int(release["id"])] = {
            "id": int(release["id"]), "title": str(release["title"])[:_SEEN_TEXT], "artist": artist,
            "year": release.get("year"), "songs": songs, "fits": fits, "why": _SEEN_WHY[0 if titled else 1]}

    def closest(self) -> list[dict[str, object]]:
        return sorted(self.seen.values(), key=lambda seen: (
            suggestion_order(seen), _SEEN_WHY.index(seen["why"])))[:SEEN_KEPT]

    def credits_artist(self, release: dict[str, object]) -> bool:
        """Whether the release's own credit is the album's artist, by name or as the matched Discogs artist."""
        matched = self.album.get("discogs_artist_id")
        return release_credits_artist(self.names, release) or bool(matched) and any(
            str(credit.get("id")) == str(matched) for credit in release.get("artists") or [])

    def consider(self, release_id: object, *, linked: bool = False, credited: bool = True) -> None:
        """Read and score one release. ``credited`` False: only a title search found it, so its credit has to
        name the artist."""
        if not release_id or int(release_id) in self.read:
            return
        if self.remaining <= 0:
            self.later("release", int(release_id), credited)
            return
        self.read.add(int(release_id))
        release = self.ask(self.discogs.release, int(release_id)).get("release")
        if not release:
            return
        if linked:
            self.linked = int(release_id)
        credited = credited or release_credits_artist(self.names, release)
        titles = release_title_agreement(self.album["title"], release["title"], self.names)
        # MusicBrainz's own link, or the certain release another job found, says it is this album, however Discogs
        # titles it; so do the album's own songs under its artist.
        told = linked or int(release_id) in map(int, self.album.get("known_release_ids") or [])
        songs = None if told or titles in _SAME_TITLE or not self.credits_artist(release) else same_songs(self.album, release)
        credited = credited or bool(songs)
        agreement = "exact" if songs == "album" else titles or ("exact" if told else None)
        scored = credited and agreement and score_release(self.album, release, agreement=agreement, linked=linked)
        ours = told or bool(songs) or credited and titles in _SAME_TITLE
        if scored or ours:
            self.seen.pop(int(release["id"]), None)
        if scored:
            self.compared += 1
            if scored["fit"] == "partial":
                # It is proposed, not decided: only where its songs support it, which is stored with its first reason.
                next(reason for reason in scored["reasons"] if reason["key"] == "tracks")["songs"] = release_songs(
                    self.album, release)
            # How it was scored, to score it again without its bonus tracks.
            self.editions.append({**scored, "release": release, "agreement": agreement, "linked": linked})
            if not scored["holds_all"]:
                self.holders[int(release["id"])] = {
                    "id": int(release["id"]), "title": str(release["title"])[:_SEEN_TEXT], "year": release.get("year"),
                    "unpaired": scored["unpaired"]}
        elif ours:
            self.compared += 1
            if may_be_one_file(self.album, release):
                self.one_file = True
            else:
                near = supported(release_songs(self.album, release)), edition_differences(self.album, release)[0]
                if self.nearest is None or near > self.nearest[0]:
                    self.nearest = near, release
        else:
            self.note(release, titled=titles in _SAME_TITLE)
            return
        if release.get("master_id"):
            self.masters.append(int(release["master_id"]))

    def versions(self, master_id: int, *, page: int = 1, left: int = 0, main_release: int | None = None) -> list[int]:
        """One page of a master's versions worth reading; the page after it is left for later."""
        if self.remaining <= 0:
            self.later("versions", master_id, page, left)
            return []
        self.listed.add(master_id)
        answer = self.ask(self.discogs.master_versions, master_id, page=page)
        after = int(answer.get("total") or 0) - page * VERSIONS_PAGE
        if after > 0 and answer.get("versions"):
            self.later("versions", master_id, page + 1, after)
        return promising_versions(self.album, answer.get("versions") or [], main_release=main_release)

    def exact(self) -> bool:
        return any(edition["fit"] == "exact" for edition in self.editions)

    def own(self) -> bool:
        """An edition certainly is the album and holds its files in their order, or the one file can be a whole
        release: nothing more is looked for."""
        return self.one_file or any(
            edition["fit"] != "partial" and not edition["reordered"] and not edition["aside"] for edition in self.editions)

    def settled(self) -> bool:
        """An exact edition named by a link or barcode: no other version can be the better one."""
        return any(edition["fit"] == "exact" and any(
            reason["agrees"] and reason["key"] in {"linked", "barcode"} for reason in edition["reasons"])
            for edition in self.editions)

    def held(self) -> bool:
        """An edition holds every file, or every file but another edition's bonus tracks, or the one file can be a
        whole one: the files can be an edition Discogs has."""
        return self.one_file or any(edition["holds_all"] for edition in self.editions) or bool(self.with_bonus())

    def fits(self) -> bool:
        """No further edition is read: one is the files' own (``own``). An edition that holds them in another order, but
        for karaoke copies or but for another edition's bonus tracks ends the comparison only once nothing is left to
        compare, one that holds them among tracks they lack also after ``_ENOUGH_READ`` releases: a later one may be
        the files' own."""
        if self.own():
            return True
        # With a certain edition in another order every edition is read: one may be the files' own.
        return self.held() and (not self.tasks or len(self.read) >= _ENOUGH_READ and all(
            edition["fit"] == "partial" for edition in self.editions) and any(
            edition["holds_all"] and not edition["reordered"] for edition in self.editions))

    def with_bonus(self) -> dict[str, object] | None:
        """The album's edition when no edition holds every file, but the files one lacks are all held by other
        editions of the album: it is that edition, and those files are bonus tracks from the others (``bonus``:
        [{"id", "title", "year", "tracks": [{"id", "title"}]}]). None when a file is on no edition read so far."""
        if self._bonus[0] != len(self.read):
            self._bonus = (len(self.read), self._edition_with_bonus())
        return self._bonus[1]

    def _edition_with_bonus(self) -> dict[str, object] | None:
        if not self.editions or any(edition["holds_all"] for edition in self.editions):
            return None
        tracks = list(self.album["tracks"])
        for own in sorted(self.editions, key=lambda edition: (len(edition["unpaired"]), edition_order(edition))):
            others = [other for other in self.holders.values() if other["id"] != own["release"]["id"]]
            held_by: dict[int, list[int]] = {}
            for place in own["unpaired"]:
                holder = next((other for other in others if place not in other["unpaired"]), None)
                if holder is None:
                    break
                held_by.setdefault(holder["id"], []).append(place)
            else:
                kept = [track for place, track in enumerate(tracks) if place not in own["unpaired"]]
                scored = score_release({**self.album, "tracks": kept}, own["release"], agreement=own["agreement"],
                                       linked=own["linked"])
                if not scored or not scored["holds_all"] or scored["fit"] == "partial":
                    continue
                count = len(own["unpaired"])
                scored["reasons"].append({"key": "bonus", "agrees": None, "text": (
                    "1 more track is a bonus track" if count == 1 else f"{count} more tracks are bonus tracks")
                    + " from another edition"})
                return {**scored, "release": own["release"], "bonus": [
                    {"id": release_id, "title": self.holders[release_id]["title"],
                     "year": self.holders[release_id]["year"],
                     "tracks": [{"id": tracks[place].get("id"), "title": str(tracks[place].get("title") or "")}
                                for place in places]}
                    for release_id, places in held_by.items()]}
        return None


def find_edition(album: dict[str, object], *, discogs, listing: ArtistListing, musicbrainz=None) -> dict[str, object]:
    """``{"state", "edition", "others", "lacks", "left"}`` for one album. ``album``: ``title``, ``local_name``,
    ``canonical_name``, ``tracks``, ``known`` (what its MusicBrainz release says of its edition), ``names``
    (title and folder name), ``release_mbid`` and ``known_release_ids``; ``search_title`` and ``search_artist`` where
    the search asks with others than are compared. Raises ``ProviderPause`` when a
    provider does not answer, so a half-made comparison is never stored.

    ``unclear``, without an edition: why that does not say Discogs lacks the album. ``lacks``: what Discogs has not,
    once everything of the title was compared: the "album", or only this "edition" of it; None while an edition can
    hold the files. ``searched``: what was compared, once that ended without one.
    ``left``: where the comparison goes on, given back as ``album["resume"]``; None when it ended."""
    search = _Search(album, discogs)
    if album.get("resume"):
        _go_on(search, album["resume"])
    else:
        _start(search, listing, musicbrainz)
    return _answer(search)


def _start(search: _Search, listing: ArtistListing, musicbrainz) -> None:
    album = search.album
    if album.get("release_mbid") and musicbrainz is not None:
        search.asked.append("the Discogs link of its MusicBrainz release")
        link = _answered(musicbrainz.lookup_release_discogs_id(album["release_mbid"]))
        search.consider(link.get("discogs_release_id"), linked=True)
    for release_id in album.get("known_release_ids") or []:
        search.consider(release_id)
    _search_barcode(search)
    masters: list[tuple[int, int | None]] = []
    if not search.own():
        titled = listing.titled(album, search.names)
        if listing.asked:
            search.asked.append("the artist's page on Discogs")
        for item in titled[:_MAX_FOUND_RELEASES]:
            search.consider(item["main_release"] if item["kind"] == "master" else item["id"])
        for item in titled[_MAX_FOUND_RELEASES:]:
            if item["kind"] != "master" and item["id"] not in search.read:
                search.later("release", item["id"], True)
        # A master whose main release is another edition still lists the album's own.
        masters = [(item["id"], item["main_release"]) for item in titled if item["kind"] == "master"]
        if not search.own():
            _search_titles(search)
    # An edition's own master comes first: the album is one of its versions.
    found = [edition["release"]["master_id"] for edition in sorted(search.editions, key=edition_order)
             if edition["release"].get("master_id")]
    main_releases = {master: main for master, main in masters if main}
    master_ids = list(dict.fromkeys([*found, *(master for master, _main in masters), *search.masters]))
    listed, left = [], []
    for master_id in master_ids[:_MAX_MASTERS]:
        if search.settled():
            break
        versions = search.versions(master_id, main_release=main_releases.get(master_id))
        listed += versions
        for version in versions[:_MAX_VERSIONS]:
            search.consider(version)
            if search.settled():
                break
        left += versions[_MAX_VERSIONS:]
    # Without an exact edition yet, what is left of the album's requests goes to further versions.
    for version in left:
        if search.exact() or not search.remaining:
            break
        search.consider(version)
    if search.settled():
        search.tasks = []
        return
    for version in listed:
        if version not in search.read:
            search.later("release", version, True)
    _masters_later(search, master_ids[_MAX_MASTERS:])
    if not (search.compared or search.blocked):
        waiting = bool(search.tasks)
        _look_by_songs(search, listing)
        if not waiting:
            _compare(search)


def _look_by_songs(search: _Search, listing: ArtistListing) -> None:
    """Discogs has nothing of the album's title so far: it may have the album under another one."""
    artist = str(search.album.get("search_artist") or next(iter(search.names), ""))
    songs = sampled_titles(search.album)[:_MAX_SONGS] if artist and not name_keys(artist) & _VARIOUS else []
    for song in songs:
        search.later("song", song, artist)
    year = year_of((search.album.get("known") or {}).get("year")) or year_of(search.album.get("year"))
    unread = [release_id for release_id in listing.by_year(year) if release_id not in search.read]
    for release_id in unread[:_MAX_BROWSED]:
        search.later("browse", release_id)
    if songs:
        search.asked.append(f"{' and '.join(f'“{song}”' for song in songs)} as songs by {artist}"[:_SEEN_TEXT])


def _masters_later(search: _Search, master_ids: list[int]) -> None:
    for master_id in dict.fromkeys([*master_ids, *search.masters]):
        if master_id not in search.listed:
            search.later("versions", master_id, 1, 0)


def _go_on(search: _Search, left: dict[str, object]) -> None:
    """Compare what the last step left, until an edition is the files' own (``_Search.fits``) or this step's requests
    are used. The closest release so far is read again: only its id was kept."""
    searched = left["searched"]
    closest = (searched.get("closest") or {}).get("id")
    search.tasks = [list(task) for task in left["tasks"]]
    search.read, search.listed = set(left["read"]) - {closest}, set(left["listed"])
    search.blocked, search.linked = left["blocked"], left["linked"]
    search.asked, search.seen = list(searched["asked"]), {
        seen["id"]: seen for seen in searched["seen"] if supported(seen.get("songs"))}
    search.others = list(left["others"])
    search.holders = {int(holder["id"]): holder for holder in left.get("holders") or []}
    search.compared = searched["compared"] - (closest is not None)
    search.consider(closest, linked=closest == search.linked)
    _compare(search)


def _compare(search: _Search) -> None:
    """What is left, while this step has requests and no edition is the files' own."""
    while search.tasks and search.remaining > 0 and not search.fits():
        kind, *task = search.tasks.pop(0)
        if kind == "release":
            search.consider(task[0], credited=task[1])
        elif kind == "search":
            _search_title(search, task[0])
        elif kind in ("song", "browse"):
            # An edition of the album is known by now: only its master's others are left to compare.
            if not search.compared:
                _search_song(search, *task) if kind == "song" else search.consider(task[0], credited=False)
        else:
            versions = search.versions(task[0], page=task[1], left=task[2])
            waiting = {item[1] for item in search.tasks if item[0] == "release"}
            search.tasks[:0] = [["release", version, True] for version in versions
                                if version not in search.read | waiting]
        _masters_later(search, [])


def _search_barcode(search: _Search) -> None:
    """The edition MusicBrainz names by its barcode, asked for directly: a version list has no barcodes, and an
    album can have more versions than are read."""
    barcode = re.sub(r"\D", "", str((search.album.get("known") or {}).get("barcode") or ""))
    if not barcode or search.settled():
        return
    search.asked.append(f"the barcode {barcode}")
    found = search.ask(search.discogs.search_releases, barcode=barcode, limit=_SEARCH_RESULTS).get("releases") or []
    for item in _titled(search, found, searched_artist=False)[:_MAX_MASTERS]:
        search.consider(item["id"])
        if search.settled():
            return


def _titled(search: _Search, found: list[dict[str, object]], *, searched_artist: bool) -> list[dict[str, object]]:
    """The search results of the album's title: a result is titled "Artist - Title". ``mine``: its
    artist is the album's, or was asked for or is not named; those come first. A result says nothing of its songs, so none
    is a suggestion before it is read."""
    titled = []
    for item in found:
        artist, _dash, title = item["title"].partition(" - ")
        title, artist = (title, artist_name(artist)) if title else (item["title"], "")
        agreement = _searched_title(search.album, title, search.names)
        mine = searched_artist or not artist or release_credits_artist(search.names, {"artists": [{"name": artist}]})
        if agreement:
            titled.append({**item, "mine": mine})
    return sorted(titled, key=lambda item: not item["mine"])


def _search_titles(search: _Search) -> None:
    """The album by artist and title, then by title alone where its credit names the artist."""
    title = discogs_search_title(search.album.get("search_title") or search.album["title"])
    names = [str(name) for name in dict.fromkeys((search.album.get("search_artist"), *search.names)) if name]
    if not title or not names:
        search.blocked = "Discogs could not search for this title"
        return
    various = bool(name_keys(names[0]) & _VARIOUS)
    asked = [{"artist": "Various" if various else name, "title": title} for name in names]
    for fields in asked + ([] if various else [{"title": title}]):
        _search_title(search, fields)
        if search.own():
            return


def _search_title(search: _Search, fields: dict[str, str]) -> None:
    if search.remaining <= 0:
        search.later("search", fields)
        return
    search.asked.append(f"“{fields['title']}” by {fields.get('artist', 'any artist')}"[:_SEEN_TEXT])
    found = search.ask(search.discogs.search_releases, limit=_SEARCH_RESULTS, **fields).get("releases") or []
    titled = _titled(search, found, searched_artist="artist" in fields)
    # Versions of one master are compared by its version list, not one search result at a time.
    by_master = {item.get("master_id") or f"release-{item['id']}": item["id"] for item in reversed(titled)}
    credited, ids = "artist" in fields, list(reversed(by_master.values()))
    for release_id in ids[:_MAX_MASTERS]:
        search.consider(release_id, credited=credited)
    mine = {item["id"] for item in titled if item["mine"]}
    for release_id in ids[_MAX_MASTERS:]:
        if release_id in mine and release_id not in search.read:
            search.later("release", release_id, credited)


def _search_song(search: _Search, song: str, artist: str) -> None:
    """The artist's releases with a song of that title, one of each master."""
    found = search.ask(search.discogs.search_releases, artist=artist, track=song, limit=_SEARCH_RESULTS).get("releases") or []
    by_master: dict[object, int] = {}
    for item in found:
        if item["id"] not in search.read:
            by_master.setdefault(item.get("master_id") or f"release-{item['id']}", item["id"])
    # Before what is left: a release with the album's song is the likelier one.
    search.tasks[:0] = [["browse", release_id] for release_id in list(by_master.values())[:_MAX_SONG_RELEASES]]


def _answer(search: _Search) -> dict[str, object]:
    left = [] if search.fits() else search.tasks
    # Bonus tracks are told once every edition was compared: one still to read may hold all the files.
    with_bonus = None if left else search.with_bonus()
    best, *rest = sorted(search.editions, key=lambda edition: (not _may_be_shown(edition), edition_order(edition))) or [None]
    if with_bonus:
        rest = [edition for edition in [best, *rest] if edition["release"] is not with_bonus["release"]]
        best = with_bonus
    waiting = sum(1 if task[0] == "release" else task[3] if task[0] == "versions" else 0 for task in search.tasks)
    # Nothing is matched while the comparison goes on: until then the best so far is only the closest.
    answer = {"state": "not_found" if best is None else "partial" if best["fit"] == "partial" or left else "matched",
              "edition": best, "others": [], "lacks": None, "left": None}
    if best is not None:
        if waiting or left:
            count = f"{waiting} other edition{'' if waiting == 1 else 's'}" if waiting else "Other editions"
            verb = ("is" if waiting == 1 else "are") + " not compared yet" if left else \
                ("was" if waiting == 1 else "were") + " not compared"
            best["reasons"].append({"key": "not_compared", "agrees": None, "text": f"{count} {verb}"})
        # A partial edition is no alternative to one that is certainly the album.
        ids = {edition["release"]["id"] for edition in search.editions}
        shown = [_shown(edition) for edition in rest] + [other for other in search.others if other["id"] not in ids]
        answer["others"] = sorted(
            (other for other in shown if (best["fit"] == "partial" and supported(other.get("songs")))
             or FIT_RANK[other["fit"]] > FIT_RANK["partial"]),
            key=lambda other: (-FIT_RANK[other["fit"]], -other["score"], other["id"]))[:OTHERS_KEPT]
    closest = best["release"] if best else search.nearest[1] if search.nearest else None
    if best is None:
        # Stored with the answer: without a reason, Discogs lacks the album (discogs_answers).
        answer["unclear"] = search.blocked or (
            "Your album is one file" if search.one_file else "Not every release of this title was compared" if left
            else "Discogs lists this title with other tracks" if search.compared else None)
    if search.fits():
        return answer
    songs = release_songs(search.album, closest) if closest else None
    searched = {
        "asked": search.asked, "seen": search.closest(), "compared": search.compared,
        "closest": closest and {
            "id": int(closest["id"]), "title": str(closest["title"])[:_SEEN_TEXT], "artist": _credit(closest),
            "year": closest.get("year"), **edition_comparison(search.album, closest),
            "songs": songs, "fits": suggestion_evidence(search.album, search.names, songs, artist=_credit(closest),
                                                        release=closest) or []}}
    if left:
        answer["left"] = {"tasks": left, "read": sorted(search.read), "listed": sorted(search.listed),
                          "linked": search.linked, "blocked": search.blocked, "searched": searched,
                          "others": answer["others"],
                          "holders": sorted(search.holders.values(), key=lambda holder: (
                              len(holder["unpaired"]), holder["id"]))[:HOLDERS_KEPT]}
        return answer
    if not search.blocked:
        answer["lacks"] = "edition" if search.compared else "album"
    return {**answer, "searched": searched}


def _credit(release: dict[str, object]) -> str:
    return ", ".join(credit["name"] for credit in release.get("artists") or [])[:_SEEN_TEXT]


def _songs(edition: dict[str, object]) -> dict[str, int] | None:
    """The counts ``consider`` stored with a partial edition; None for one that is certainly the album."""
    return next((reason["songs"] for reason in edition["reasons"] if "songs" in reason), None)


def _may_be_shown(edition: dict[str, object]) -> bool:
    return edition["fit"] != "partial" or supported(_songs(edition))


def _shown(edition: dict[str, object]) -> dict[str, object]:
    release = edition["release"]
    label = next(iter(release.get("labels") or []), {})
    return {"id": release["id"], "title": release["title"], "year": release.get("year"),
            "country": release.get("country"), "label": label.get("name"), "catno": label.get("catno"),
            "formats": list(dict.fromkeys(item["name"] for item in release.get("formats") or [])),
            "score": edition["score"], "fit": edition["fit"],
            **({"songs": songs} if (songs := _songs(edition)) else {})}


class DiscogsAlbumEditionsProcessor:
    """Runs one queued artist's edition checks, or one album's when it has no local artist."""

    def __init__(self, *, repository, discogs, musicbrainz=None, now=None, max_attempts: int = 6) -> None:
        self._repository = repository
        self._discogs = discogs
        self._musicbrainz = musicbrainz
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lease = timedelta(minutes=10)
        self._max_attempts = max_attempts

    def queue_artist(self, local_artist_id: int) -> int:
        """Once an artist's albums are decided: its check, when an album is due."""
        return self._repository.enqueue(local_artist_id=local_artist_id, reason="album_releases_decided",
                                        observed_at=self._now())

    def queue_album(self, local_album_id: int) -> int:
        return self._repository.enqueue(local_album_id=local_album_id, reason="album_releases_decided",
                                        observed_at=self._now())

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        observed_at = self._now()
        job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at, lease_duration=self._lease)
        if not job:
            return {"processed": False, "state": "idle"}
        job_id, attempts = int(job["id"]), int(job.get("attempt_count") or 0)
        albums, waits = self._repository.load_albums(
            job_id=job_id, worker_id=worker_id, limit=MAX_ALBUMS_PER_JOB, observed_at=observed_at,
            waiting_since=job.get("copies_waiting_since"))
        listing = ArtistListing(self._discogs, albums[0].get("discogs_artist_id") if albums else None)
        found, unfinished, paused, masters = 0, len(albums) == MAX_ALBUMS_PER_JOB, None, set()
        compared = 0
        for album in albums:
            answer = None
            try:
                # Its master's year, asked for once a job. One that does not answer holds neither the comparison nor
                # the job back: it is asked for again when the artist is next queued.
                master_id = album.get("year_master_id")
                if master_id and master_id not in masters:
                    masters.add(master_id)
                    self._repository.record_master(
                        master_id, _answered(self._discogs.master_year(master_id)).get("year"), observed_at=observed_at)
            except ProviderPause as pause:
                paused = pause.classification if pause.classification == "rate_limited" else paused
            try:
                if paused != "rate_limited" and not album.get("year_only"):
                    answer = find_edition(album, discogs=self._discogs, musicbrainz=self._musicbrainz, listing=listing)
            except ProviderPause as pause:
                # One release a provider cannot serve does not hold back the artist's other albums.
                paused = pause.classification
            if paused == "rate_limited":
                break
            if answer is None:
                continue
            self._repository.record(job_id=job_id, worker_id=worker_id, album=album, answer=answer,
                                    observed_at=observed_at)
            compared += 1
            found += answer["state"] == "matched"
            unfinished = unfinished or bool(answer["left"])
        if paused:
            # What was found before the pause still tells of the artist's identity.
            return {**self._retry(job_id, attempts, worker_id, paused, observed_at), "found": found,
                    "local_artist_id": job.get("local_artist_id")}
        if waits:
            # The same job goes on: it knows since when the album waits.
            self._repository.wait_for_copies(job_id=job_id, worker_id=worker_id, observed_at=observed_at,
                                             retry_at=observed_at if unfinished else observed_at + _COPIES_DELAY)
            return {"processed": True, "state": "waiting", "job_id": job_id, "asked": compared, "found": found,
                    "local_artist_id": job.get("local_artist_id")}
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="succeeded", classification="complete",
                                observed_at=observed_at)
        # Asked once the job has ended: from then on a correction queues a job of its own.
        if unfinished or self._repository.corrected_meanwhile(job_id):
            target = "local_artist_id" if job.get("local_artist_id") else "local_album_id"
            self._repository.enqueue(**{target: int(job[target])}, observed_at=observed_at,
                                     reason="discogs_editions_continue")
        logging.getLogger(__name__).info("Discogs editions: %d albums compared, %d matched (job %d).",
                                         compared, found, job_id)
        return {"processed": True, "state": "succeeded", "job_id": job_id, "asked": compared, "found": found,
                "local_artist_id": job.get("local_artist_id")}

    def _retry(self, job_id, attempts, worker_id, classification, observed_at) -> dict[str, object]:
        delay = job_retry_delay(classification, attempts=attempts, max_attempts=self._max_attempts)
        state = "exhausted" if delay is None else "retry_wait"
        self._repository.finish(job_id=job_id, worker_id=worker_id, state=state, classification=classification,
                                observed_at=observed_at, retry_at=None if delay is None else observed_at + delay)
        return {"processed": True, "state": state, "classification": classification, "job_id": job_id}
