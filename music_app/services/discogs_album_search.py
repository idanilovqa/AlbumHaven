"""Where the title searches found no certain Discogs release: the same album read or searched for another way.

Nothing here loosens what makes a release certain (``_Search.fits``): titled like the album and credited to its artist,
its track titles and track count agree; titled otherwise, or credited otherwise for an artist nobody knows, its lengths
agree too. In order, each step only
when the ones before it found nothing:

1. the releases already fetched, their headings read as the files that join the tracks under them, and the album
   without the karaoke or instrumental copies of its own songs (no request);
2. every edition of a fetched release's master, those likeliest the files' own first;
3. the artist with a song's exact title, for an album titled otherwise;
4. the artist's discography, the releases nearest the album's year first;
5. the one release read of the artist's that is titled otherwise and has every song's title, each file longer, or each
   shorter, by a few seconds;
6. the one release read of the artist's that has the files' lengths under translated titles (``translated``).
"""
from __future__ import annotations

import re

from music_app.services.country_names import country_name
from music_app.services.musicbrainz_discogs_fallback import (
    _FREE_TEXT_RELEASES,
    _FREE_TEXT_RESULTS,
    _Budget,
    _Failure,
    _agreement,
    _another_part,
    _call,
    _certain_album,
    _credits,
    _found_album,
    discogs_search_title,
)
from music_app.services.musicbrainz_enrichment import album_level
from music_app.services.musicbrainz_evidence import (
    RELEASE_IN_SEVERAL_FILES, alternate_version, fold, name_keys, year_of)
from music_app.services.musicbrainz_release_identity import sampled_titles
from music_app.services.musicbrainz_track_order import file_runs, release_signals
from music_app.services.release_versions import marked_files, mostly_other_recordings, whole_performance

# All the requests one album may cost here, and of them: the editions compared of one master, the masters asked for
# them, the songs searched by title and the releases read for each. A discography is read while requests are left.
MAX_FURTHER_REQUESTS = 40
MAX_EDITIONS = 20
_MAX_MASTERS = 2
_MAX_SONGS = 2
_MAX_SONG_RELEASES = 3
# A release titled otherwise is the album from this many songs.
_FEWEST_SONGS = 3
# Lengths alone name a release from this many songs, each this close in seconds, as for a MusicBrainz release group
# (musicbrainz_enrichment._translated).
_FEWEST_LENGTHS = 8
_TRANSLATED_SECONDS = 2
TRANSLATED_TITLES = "translated_titles"
NOT_AUDIO = ("dvd", "blu-ray", "vhs", "video")
_SONGS_AGREE = frozenset({"track_list", "track_count"})
_ALL_AGREES = _SONGS_AGREE | {"durations"}
# A release counts as having the album's track count with one track more or fewer, and its lengths as agreeing when
# they are all off alike: near, where another edition may be exact.
_ONLY_NEAR = frozenset({"superset", "bonus_extras", "incomplete", "partial_copy", "renamed_track", "length_offset",
                        "speed_shifted"})
_KARAOKE = re.compile(r"\s*[-–—(\[~〜（]?\s*(?:instrumental|karaoke|off[ -]?vocal|カラオケ|インスト(?:ゥルメンタル)?)"
                      r"(?:\s+(?:version|ver\.?|mix|track))?\s*[-–—)\]~〜）]?\s*$", re.IGNORECASE)
# The kinds of medium MusicBrainz's and Discogs' format names say ("12\" Vinyl" and "LP" are both vinyl).
_MEDIA = {kind: re.compile(rf"(?<!\w)(?:{words})(?!\w)", re.IGNORECASE) for kind, words in {
    "cd": "cd|cdr|sacd|hdcd|shm-cd", "vinyl": "vinyl|lp|7\"|10\"|12\"|shellac", "cassette": "cassette|cass",
    "file": "file|digital media"}.items()}
_COPIES = re.compile(r"(\d+)\s*x")
# Discogs' own words for a country MusicBrainz gives as a code.
_COUNTRY_CODES = {"UK": "GB", "USA": "US"}


def further_release(album: dict[str, object], fetched: list, *, discogs, artist_known: bool = True,
                    artists: dict | None = None) -> dict[str, object]:
    """``classification`` "found" (with ``album`` and ``search_step``, the step that found it), "not_found", or why
    Discogs did not answer. ``fetched``: the
    (kind of search, release) pairs the title searches read. ``artist_known`` False: Discogs has no such artist, so the
    title and the artist name are searched as free text and there is no discography. ``artists`` keeps what a job's
    earlier albums learned of their artist."""
    search = _Search(album, fetched, discogs, any_credit=not artist_known)
    steps = {"fetched_ones": search.fetched_ones, **({} if artist_known else {"further_free_text": search.free_text}),
             "editions": search.editions, "by_song": search.by_song}
    if artist_known:
        steps["discography"] = lambda: search.discography({} if artists is None else artists)
        steps["length_offset"] = search.at_an_offset
        steps[TRANSLATED_TITLES] = search.translated
    try:
        for name, step in steps.items():
            if found := step():
                return {"classification": "found", "album": found, "search_step": name}
    except _Failure as failure:
        return {"classification": failure.classification}
    return {"classification": "not_found"}


def fits_whole(album: dict[str, object], found: dict[str, object]) -> bool:
    """Whether the files are the found release track for track, at its lengths."""
    signals = set(found["signals"])
    return "durations" in signals and not signals & _ONLY_NEAR and len(found["track_pairing"]) >= len(album.get("tracks") or [])


def closest_edition(album: dict[str, object], found: dict[str, object], *, discogs) -> dict[str, object]:
    """The found release, or the edition of its master the files are track for track where they are not the found one."""
    if fits_whole(album, found) or not found.get("discogs_master_id") or not lengths_known(album, found):
        return {"classification": "found", "album": found}
    search = _Search(album, [], discogs)
    search.releases[int(found["discogs_release_id"])] = {"tracks": found["tracks"]}
    try:
        better = search.edition_of(int(found["discogs_master_id"]))
    except _Failure as failure:
        return {"classification": failure.classification}
    return {"classification": "found", "album": better if better and fits_whole(album, better) else found}


def lengths_known(album: dict[str, object], found: dict[str, object]) -> bool:
    """Whether both sides have every length: only then can another edition's agree better."""
    return all(track.get("duration_seconds") for track in album.get("tracks") or []) \
        and all(track.get("length") for track in found.get("tracks") or [])


class _Search:
    def __init__(self, album: dict[str, object], fetched: list, discogs, *, any_credit: bool = False) -> None:
        self.any_credit = any_credit
        self.album, self.discogs, self.budget = album, discogs, _Budget(MAX_FURTHER_REQUESTS)
        self.title = str(album.get("title") or "")
        names = {name.casefold(): name for key in ("canonical_name", "local_name")
                 if (name := str(album.get(key) or "").strip())}
        self.names = tuple(reversed(names.values()))
        self.releases = {release["id"]: release for _kind, release in fetched}
        self.readings = [album, *([bare] if (bare := without_karaoke(album)) is not album else [])]
        self.masters: set[int] = set()
        # The releases titled otherwise that are the album but for one offset of its lengths, one of each master.
        self.offset: dict[int, dict[str, object]] = {}
        # The releases of the discography within a year of the album's.
        self.of_its_year: list[int] = []

    # What counts ------------------------------------------------------------------------------------

    def fits(self, release: dict[str, object]) -> dict[str, object] | None:
        agreement = _agreement(self.title, release["title"], self.names)
        credited = any(_credits(name, release) for name in self.names)
        if not agreement and not credited:
            return None
        for reading in self.readings:
            certain = agreement and (_certain_album(reading, agreement, release, release.get("year"))
                                     or _by_headings(reading, agreement, release))
            if certain and (credited or self.any_credit and "durations" in certain["signals"]):
                return certain
            if credited and not agreement and len(release["tracks"]) >= _FEWEST_SONGS:
                signals = self.compared(reading, release)
                near = signals & _ONLY_NEAR
                if not _ALL_AGREES <= signals or near - {"length_offset"} or _another_part(self.album, release, signals):
                    continue
                if not near:
                    return _found_album(reading, release, release["tracks"], None, signals)
                # Every title agrees, and every length is off one way. A live album of the same songs is another one.
                if whole_performance(reading["tracks"], self.title) == whole_performance(
                        release["tracks"], release["title"]):
                    self.offset.setdefault(release.get("master_id") or -release["id"],
                                           _found_album(reading, release, release["tracks"], None, signals))
        return None

    @staticmethod
    def compared(album: dict[str, object], release: dict[str, object]) -> set[str]:
        return release_signals(album, {"first_release_date": release.get("year"), "tracks": release["tracks"]})

    def read(self, release_id: int) -> dict[str, object] | None:
        """A release not read before; None also once no request is left."""
        if release_id in self.releases or self.budget.remaining <= 0:
            return None
        self.releases[release_id] = release = (_call(self.budget, self.discogs.release, release_id) or {}).get("release")
        return release

    def first_fitting(self, release_ids) -> dict[str, object] | None:
        for release_id in release_ids:
            release = self.read(release_id)
            if release and (found := self.fits(release)):
                return found
        return None

    # The steps --------------------------------------------------------------------------------------

    def fetched_ones(self) -> dict[str, object] | None:
        return next((found for release in self.releases.values() if release and (found := self.fits(release))), None)

    def free_text(self) -> dict[str, object] | None:
        found = _call(self.budget, self.discogs.search_releases, limit=_FREE_TEXT_RESULTS,
                      query=f"{self.names[0] if self.names else ''} {discogs_search_title(self.title, free_text=True)}".strip())
        titled = [hit["id"] for hit in (found or {}).get("releases") or [] if self.titled(hit)]
        return self.first_fitting(titled[:_FREE_TEXT_RELEASES])

    def titled(self, hit: dict[str, object]) -> bool:
        """A search result is titled "Artist - Title"."""
        return bool(_agreement(self.title, hit["title"].partition(" - ")[2] or hit["title"], self.names))

    def editions(self) -> dict[str, object] | None:
        masters = dict.fromkeys(
            release["master_id"] for release in list(self.releases.values()) if release and release.get("master_id")
            and _agreement(self.title, release["title"], self.names) and any(_credits(name, release) for name in self.names))
        for master in list(masters)[:_MAX_MASTERS]:
            if found := self.edition_of(master):
                return found
        return None

    def edition_of(self, master_id: int) -> dict[str, object] | None:
        """The master's edition the files are track for track, else the first otherwise certain one, those likeliest the
        files' own read first (``unlike``). None for a master asked before."""
        if master_id in self.masters:
            return None
        self.masters.add(master_id)
        listed = (_call(self.budget, self.discogs.master_versions, master_id) or {}).get("versions") or []
        versions = [version for version in listed if not any(
            word in version["format"].casefold() for word in NOT_AUDIO)]
        read = [version for version in versions if version["id"] in self.releases]
        unread = [version for version in versions if version["id"] not in self.releases]
        other_counts = {_pressing(version) for version in read if self.of_another_count(self.releases[version["id"]])}
        first = None
        for _edition in range(min(len(unread), MAX_EDITIONS - len(read))):
            version = min(unread, key=lambda version: self.unlike(version, other_counts))
            unread.remove(version)
            release = self.read(version["id"])
            found = release and self.fits(release)
            if found and fits_whole(self.readings[-1], found):
                return found
            first = first or found
            if self.of_another_count(release):
                other_counts.add(_pressing(version))
        return first or None

    def of_another_count(self, release: dict[str, object] | None) -> bool:
        return bool(release) and len(release["tracks"]) not in {len(reading["tracks"]) for reading in self.readings}

    def unlike(self, version: dict[str, object], other_counts: set[tuple]) -> tuple:
        """What a master's version list says against an edition, before its page is read: another format than the album's
        MusicBrainz release has; a track count that is not the files', told by an edition read of the same format and
        country, as the list gives none, or by the number of discs; another country; another year."""
        ours, theirs = _media_kinds(*(self.album.get("mb_formats") or [])), _media_kinds(version["format"])
        copies = _COPIES.search(version["format"])
        discs = len({track.get("disc_number") or 1 for track in self.album.get("tracks") or []})
        countries = [_country(place) for place in (self.album.get("mb_country"), version.get("country"))]
        year = str(self.album.get("year") or "")
        return (bool(ours and theirs) and not ours & theirs, _pressing(version) in other_counts,
                (int(copies[1]) if copies else 1) != discs, all(countries) and countries[0] != countries[1],
                not year or version.get("year") != year)

    def by_song(self) -> dict[str, object] | None:
        if not self.names:
            return None
        for song in sampled_titles(self.readings[-1])[:_MAX_SONGS]:
            listed = (_call(self.budget, self.discogs.search_releases, artist=self.names[0], track=song,
                            limit=_FREE_TEXT_RESULTS) or {}).get("releases") or []
            unread = [hit for hit in listed if hit["id"] not in self.releases]
            unread.sort(key=lambda hit: not self.titled(hit))
            if found := self.first_fitting([hit["id"] for hit in unread[:_MAX_SONG_RELEASES]]):
                return found
        # While requests are left: another edition of a release off by an offset may have the files' lengths.
        return next((found for master in list(self.offset) if master > 0 and (found := self.edition_of(master))), None)

    def discography(self, artists: dict) -> dict[str, object] | None:
        """The releases of the artist's own discography: those titled like the album, then those nearest its year, those
        of an unknown year last; as Discogs lists them for an album without a year. Discogs' list says no track count.
        One of the same songs at other lengths stands for its master, whose editions are compared."""
        year = year_of(self.album.get("year"))

        def far(item: dict[str, object]) -> tuple:
            theirs = year_of(item.get("year"))
            return (not _agreement(self.title, item["title"], self.names), bool(year) and not theirs,
                    abs(theirs - year) if year and theirs else 0)

        items = sorted(self.listing(artists), key=far)
        self.of_its_year = [item["main_release"] or item["id"] for item in items
                            if year and year_of(item.get("year")) and abs(year_of(item["year"]) - year) <= 1]
        for item in items:
            if self.budget.remaining <= 0:
                break
            release = self.read(item["main_release"] or item["id"])
            if not release:
                continue
            found = self.fits(release)
            if item["kind"] == "master" and not (found and fits_whole(self.readings[-1], found)) \
                    and _SONGS_AGREE <= self.compared(self.readings[-1], release):
                found = self.edition_of(item["id"]) or found
            if found:
                return found
        return None

    def at_an_offset(self) -> dict[str, object] | None:
        """The one release titled otherwise whose songs are the album's, each length off one way, or the edition of its
        master whose lengths agree. Two such releases say nothing."""
        if len(self.offset) != 1:
            return None
        (master, found), = self.offset.items()
        return master > 0 and self.edition_of(master) or found

    def translated(self) -> dict[str, object] | None:
        """The artist's release of the album's year, give or take one, under titles in another language. Only where every
        release of those years was read and no second one read, of any year, has the files' lengths. Marked
        ``TRANSLATED_TITLES``: which language the files' titles belong to is not known."""
        if any(release_id not in self.releases for release_id in self.of_its_year):
            return None
        fitting = {release.get("master_id") or -release["id"]: release
                   for release in self.releases.values() if release and self.has_the_lengths(release)}
        if len(fitting) != 1:
            return None
        (release,) = fitting.values()
        if release["id"] not in self.of_its_year:
            return None
        return _found_album(self.readings[-1], release, release["tracks"], None,
                            {"track_count", "durations", "year", TRANSLATED_TITLES}, titled=False)

    def has_the_lengths(self, release: dict[str, object]) -> bool:
        """Whether a release credited to the artist has as many tracks as the files, eight or more, each length in place,
        and is no other version or part."""
        files, tracks = marked_files(self.readings[-1]["tracks"], self.title), release["tracks"]
        return len(tracks) == len(files) >= _FEWEST_LENGTHS \
            and all(file.get("duration_seconds") and track.get("length") and abs(
                float(file["duration_seconds"]) - float(track["length"]) / 1000) <= _TRANSLATED_SECONDS
                for file, track in zip(files, tracks)) \
            and any(_credits(name, release) for name in self.names) \
            and not _another_part(self.album, release, ()) and not mostly_other_recordings(files, tracks) \
            and whole_performance(files, self.title) == whole_performance(tracks, release["title"]) \
            and not alternate_version(release["title"], [track["title"] for track in tracks], self.title,
                                      local_titles=[file.get("title") for file in files])

    def listing(self, artists: dict) -> list[dict[str, object]]:
        # An answer cut short by the budget is never kept for the artist's other albums.
        if not self.names or self.budget.remaining <= len(self.names):
            return []
        if self.names not in artists:
            keys = set().union(*map(name_keys, self.names))
            named = [artist for name in self.names for artist in (
                _call(self.budget, self.discogs.search_artists, name) or {}).get("artists") or []
                if name_keys(artist["name"]) & keys]
            artists[self.names] = ((_call(self.budget, self.discogs.artist_releases, named[0]["id"]) or {}).get("releases")
                                   or []) if named else []
        return artists[self.names]


def without_karaoke(album: dict[str, object]) -> dict[str, object]:
    """The album without the karaoke or instrumental copies of its own songs ("Slow Ember (Instrumental)" beside "Slow
    Ember"); itself where it has none. A song that is only called "Karaoke" is a song."""
    tracks = album.get("tracks") or []
    sung = {fold(track.get("title")) for track in tracks if not _KARAOKE.search(str(track.get("title") or ""))}

    def copy(title: str) -> bool:
        bare = fold(_KARAOKE.sub("", title))
        return bool(bare) and bare != fold(title) and bare in sung

    kept = [track for track in tracks if not copy(str(track.get("title") or ""))]
    return {**album, "tracks": kept} if len(kept) < len(tracks) else album


def _media_kinds(*names: object) -> set[str]:
    return {kind for kind, words in _MEDIA.items() if any(words.search(str(name or "")) for name in names)}


def _country(place: object) -> str:
    """A country's name, of MusicBrainz's code or as Discogs writes it."""
    text = str(place or "").strip()
    return country_name(_COUNTRY_CODES.get(text.upper(), text)).casefold() if text else ""


def _pressing(version: dict[str, object]) -> tuple:
    """Editions alike in this mostly hold the same tracks."""
    return version["format"], version.get("country")


def _joined_under_headings(tracks: list[dict[str, object]]) -> list[dict[str, object]] | None:
    """The release as its headings read as tracks: each as long as the tracks under it, which must all have a length.
    A track under no heading stays. ``place``: where its first track is on its disc; ``parts``: how many it joins."""
    joined, places = [], {}
    for track in tracks:
        places[track["disc"]] = place = places.get(track["disc"], 0) + 1
        last = joined[-1] if joined else None
        if track.get("section") and last and (last["title"], last["disc"]) == (track["section"], track["disc"]) and last["heading"]:
            last["length"] = last["length"] + track["length"] if last["length"] and track["length"] else None
            last["parts"] += 1
        else:
            joined.append({**track, "title": track.get("section") or track["title"], "section": None, "place": place,
                           "parts": 1, "heading": bool(track.get("section"))})
    if not any(track["parts"] > 1 for track in joined) or not all(track["length"] for track in joined):
        return None
    return joined


def _by_headings(album: dict[str, object], agreement: str, release: dict[str, object]) -> dict[str, object] | None:
    """The release whose headings are the files, by title, count and length: each file pairs with the tracks under its
    heading, as one holding several tracks does."""
    joined = _joined_under_headings(release["tracks"])
    if not joined:
        return None
    signals = _Search.compared(album, {**release, "tracks": joined})
    if not (_ALL_AGREES <= signals and album_level(agreement, signals) == "strong") \
            or _another_part(album, release, signals):
        return None
    found = _found_album(album, release, joined, None, signals)
    by_place: dict[tuple[int, int], dict[str, object]] = {}
    counted: dict[int, int] = {}
    for track in joined:
        counted[track["disc"]] = counted.get(track["disc"], 0) + 1
        by_place[(track["disc"], counted[track["disc"]])] = track
    for entry in found["track_pairing"]:
        track = by_place[(entry["release_disc"], entry["release_position"])]
        entry["release_position"] = track["place"]
        entry["joined"] = "split" if track["parts"] > 1 else entry.get("joined", False)
    counts: dict[int, int] = {}
    for track in release["tracks"]:
        counts[track["disc"]] = counts.get(track["disc"], 0) + 1
    found["file_runs"] = file_runs(found["track_pairing"][:len(album["tracks"])], [], [], counts)
    if found["file_runs"]:
        found["signals"] = sorted({*found["signals"], RELEASE_IN_SEVERAL_FILES})
    return found
