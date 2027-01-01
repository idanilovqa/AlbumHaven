"""Discogs fallback for artists and albums MusicBrainz lacks, then MusicBrainz again
(MusicBrainz Delivery 2, S3).

1. Discogs: the artist by name (Discogs numbers namesakes, "Twin Name (2)"), then each local
   album against that artist's masters and releases by title ("original = translation"
   titles included) and, decisively, by tracks: the same bar as MusicBrainz, a release is
   certain on its title, track titles and track count.
2. MusicBrainz again, with what Discogs proved: a certain release's barcode leads to the
   MusicBrainz release and its credited artist; the Discogs artist's aliases, real name and
   name variations are searched as names.
3. What MusicBrainz still lacks keeps its Discogs IDs, marked Discogs-derived, and the
   artist is flagged "remote info update needed" for the future contribution feature.

MusicBrainz stays authoritative: a MusicBrainz artist found here is only a hint the artist
matcher still has to prove on album evidence. Nothing writes media tags.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from music_app.services.album_copies_wait import CopiesOutOfDate, wait_for_copies
from music_app.services.discogs_metadata import DiscogsMetadataClient
from music_app.services.musicbrainz_album_credit_match import credit_names_artist
from music_app.services.musicbrainz_enrichment import retry_delay
from music_app.services.musicbrainz_evidence import (
    RELEASE_IN_SEVERAL_FILES,
    SPECIAL_PURPOSE_ARTISTS,
    album_level,
    candidate_name_keys,
    name_keys,
    search_title,
    title_agreement,
)
from music_app.services.musicbrainz_track_order import (
    file_runs,
    lengths_agree_in_place,
    pair_copies,
    pair_tracks,
    release_signals,
)
from music_app.services.release_versions import (
    is_instrumental, is_other_performance, marked_files, mostly_other_recordings, names_another_part, names_other_part,
    songs_prove_part)
from music_app.services.tracklist_sections import discogs_sections, local_discs

_MAX_ARTISTS = 3
_MAX_RELEASES_PER_ALBUM = 2
# The search, the artist and its release list, then up to two releases per album.
_BASE_DISCOGS_REQUESTS = 6
_DISCOGS_REQUESTS_PER_ALBUM = 3
_MAX_DISCOGS_REQUESTS = 120
_MAX_BARCODES = 6
_MAX_NAME_SEARCHES = 4
_CERTAIN = frozenset({"track_list", "track_count"})
# What a release keeps besides its tracks and credits (0405).
_DETAILS = ("extraartists", "genres", "styles", "labels", "country", "formats", "released", "images")


class _Budget:
    def __init__(self, requests: int) -> None:
        self.remaining = requests


class _Failure(Exception):
    def __init__(self, classification: str) -> None:
        super().__init__(classification)
        self.classification = classification


def _call(budget: _Budget, method, *args, **kwargs):
    if budget.remaining <= 0:
        return None
    budget.remaining -= 1
    result = method(*args, **kwargs)
    if result.get("classification") not in {"complete", "not_found"}:
        raise _Failure(str(result.get("classification") or "provider_unavailable"))
    return result


def _title_parts(title: str) -> list[str]:
    """A Discogs title and, for "original = translation", each side of it."""
    parts = [title] + [part.strip() for part in title.split(" = ")] if " = " in title else [title]
    return [part for part in dict.fromkeys(parts) if part]


# Words Discogs and local tags abbreviate alike: each side is also compared with them spelt out.
_SPELT_OUT = ((re.compile(r"\bdr\b\.?", re.IGNORECASE), "Doctor"), (re.compile(r"\bst\b\.?", re.IGNORECASE), "Saint"),
              (re.compile(r"\bmt\b\.?", re.IGNORECASE), "Mount"), (re.compile(r"\s*&\s*"), " and "))


def _spelt_out(title: str) -> str:
    for pattern, word in _SPELT_OUT:
        title = pattern.sub(word, title)
    return title


def _agreement(local_title: str, remote_title: str, names: tuple[str, ...]) -> str | None:
    for part in _title_parts(remote_title):
        agreement = title_agreement(local_title, part, names) \
            or title_agreement(_spelt_out(local_title), _spelt_out(part), names)
        if agreement:
            return agreement
    return None


def release_title_agreement(local_title: object, remote_title: object, names: tuple[str, ...]) -> str | None:
    """How a Discogs title agrees with an album's: either side of "original = translation", and
    abbreviations spelt out. None when it does not."""
    return _agreement(str(local_title or ""), str(remote_title or ""), names)


# Quote marks the tags use for an apostrophe, and the punctuation a free-text search reads as noise.
_APOSTROPHES = re.compile(r"[`´‘’ʼ′]")
_SEARCH_NOISE = re.compile(r"[^\w\s']+")


def discogs_search_title(title: object, *, free_text: bool = False) -> str:
    """An album title as Discogs' search reads it best: without its brackets, edition words and disc
    marker (``search_title``) and with straight apostrophes; for a free-text search, other punctuation dropped."""
    title = _APOSTROPHES.sub("'", search_title(title))
    return " ".join(_SEARCH_NOISE.sub(" ", title).split()) if free_text else title


def resolve_with_discogs(context: dict[str, object], *, discogs: DiscogsMetadataClient, musicbrainz) -> dict[str, object]:
    """``context``: ``local_name`` and ``albums`` (id, title, year, tracks) of one local artist
    MusicBrainz could not identify."""
    try:
        albums = len(context.get("albums") or [])
        budget = min(_MAX_DISCOGS_REQUESTS, _BASE_DISCOGS_REQUESTS + _DISCOGS_REQUESTS_PER_ALBUM * albums)
        return _resolve(context, discogs, musicbrainz, _Budget(budget))
    except _Failure as failure:
        return {"classification": failure.classification}


def _resolve(context, discogs, musicbrainz, budget) -> dict[str, object]:
    local_name = str(context.get("local_name") or "").strip()
    local_keys = name_keys(local_name)
    albums = [album for album in context.get("albums") or [] if isinstance(album, dict) and album.get("title")]
    search = _call(budget, discogs.search_artists, local_name)
    named = [artist for artist in (search or {}).get("artists") or [] if name_keys(artist["name"]) & local_keys]
    best = None
    for candidate in named[:_MAX_ARTISTS]:
        found = _match_albums(candidate, albums, local_name, discogs, budget)
        if found and (best is None or len(found) > len(best[1])):
            best = (candidate, found)
    if best is None:
        return {"classification": "not_found", "albums": [], "musicbrainz_hints": [], "remote_info_needed": True,
                "name_on_discogs": bool(named),
                "evidence_summary": "Neither MusicBrainz nor Discogs has an artist with these albums."}
    candidate, matched = best
    detail = _call(budget, discogs.artist, candidate["id"])
    artist = (detail or {}).get("artist") or {"id": candidate["id"], "name": candidate["name"]}
    hints = _musicbrainz_hints(artist, matched, musicbrainz)
    return {
        "classification": "found", "discogs_artist": artist, "albums": matched, "musicbrainz_hints": hints,
        # Whatever MusicBrainz still lacks is collected for the future contribution feature.
        "remote_info_needed": not any(hint["via"] == "barcode" for hint in hints),
        "evidence_summary": (f"Found on Discogs with {len(matched)} of your album"
                             f"{'' if len(matched) == 1 else 's'}; " +
                             ("MusicBrainz has it under another name." if hints else "MusicBrainz does not have it yet.")),
    }


def _match_albums(candidate, albums, local_name, discogs, budget) -> list[dict[str, object]]:
    """Local albums one of the candidate's Discogs releases certainly is."""
    listing = _call(budget, discogs.artist_releases, candidate["id"])
    items = (listing or {}).get("releases") or []
    names = (local_name, candidate["name"])
    matched = []
    for album in albums:
        titled = [(item, _agreement(album["title"], item["title"], names)) for item in items]
        titled = [(item, agreement) for item, agreement in titled if agreement]
        for item, agreement in titled[:_MAX_RELEASES_PER_ALBUM]:
            release_id = item["main_release"] if item["kind"] == "master" else item["id"]
            if not release_id:
                continue
            found = _call(budget, discogs.release, release_id)
            release = (found or {}).get("release")
            if not release:
                continue
            found_album = _certain_album(album, agreement, release, release.get("year") or item.get("year"))
            if found_album:
                matched.append(found_album)
                break
    return matched


def _certain_album(album, agreement, release, year) -> dict[str, object] | None:
    """The release, or one disc of a multi-disc release (a local album of disc 1 of Keep
    Rockin's two CDs), when its title, track titles and track count agree."""
    discs = sorted({track["disc"] for track in release["tracks"]})
    candidates = [(None, release["tracks"])]
    if len(discs) > 1:
        candidates += [(disc, [track for track in release["tracks"] if track["disc"] == disc]) for disc in discs]
    for disc, tracks in candidates:
        signals = release_signals(album, {"first_release_date": year, "tracks": tracks})
        if _another_part(album, release, signals, disc):
            continue
        if "durations" not in signals and is_other_performance(album, tracks, release["title"], *{
                track.get("section") for track in tracks}):
            continue
        # A few files that are the whole release, each several of its tracks, are named as no song: the exact title decides.
        if album_level(agreement, signals) == "strong" and _CERTAIN <= signals \
                or RELEASE_IN_SEVERAL_FILES in signals and agreement == "exact":
            return _found_album(album, release, tracks, disc, signals)
    return None


def _another_part(album, release, signals, disc: int | None = None) -> bool:
    """Whether the album's title names a part of a series and the release's title or headings another, or none where
    the songs and their lengths (``signals``) do not both agree: the matcher's own rule (``_is_another_part``)."""
    title, names = album.get("title"), [release["title"], *{
        track.get("section") for track in release["tracks"] if disc in (None, track["disc"])}]
    return names_another_part(title, names, disc=disc, release_title=release["title"]) and (
        names_other_part(title, names) or not songs_prove_part(signals))


def _found_album(album, release, tracks, disc, signals, *, titled: bool = True) -> dict[str, object]:
    paired = _pairing(marked_files(album.get("tracks") or [], album.get("title")), tracks, titled=titled)
    if paired["file_runs"]:
        signals = {*signals, RELEASE_IN_SEVERAL_FILES}
    pair_copies(album, paired["track_pairing"])
    return {**{key: release.get(key) for key in _DETAILS}, **paired,
            "local_album_id": album.get("id"), "local_title": album["title"],
            "discogs_release_id": release["id"], "discogs_master_id": release.get("master_id"),
            "discogs_title": release["title"], "discogs_year": release.get("year"), "disc_position": disc,
            "artists": release.get("artists") or [],
            # The whole release is stored; ``disc_position`` names the disc that matched.
            "barcodes": release["barcodes"], "signals": sorted(signals), "tracks": release["tracks"],
            "track_sections": discogs_sections(local_discs(album.get("tracks") or []), tracks)}


# A tracklist this long at least, for lengths alone to name the release.
_LENGTH_MATCH_TRACKS = 3


def _length_difference(local_tracks, tracks) -> float | None:
    """The tracks' summed length difference in seconds where the whole release lists as many tracks as the files,
    their lengths agree in place (the "durations" rule), and the tracklist is long enough to tell; else None."""
    ordered = sorted(local_tracks, key=lambda track: (int(track.get("disc_number") or 1),
                                                      int(track.get("track_number") or 0)))
    if len(ordered) < _LENGTH_MATCH_TRACKS or not lengths_agree_in_place(ordered, tracks):
        return None
    return sum(abs(float(local.get("duration_seconds") or 0) - float(remote.get("length") or 0) / 1000)
               for local, remote in zip(ordered, tracks))


def release_by_lengths(album: dict[str, object], fetched: list[tuple[str, dict[str, object]]]) -> dict | None:
    """The album's release among those its searches already fetched (no request of its own), for a tracklist
    titled otherwise (translated or misspelled, G8): a release titled like the album, listing as many tracks as
    the files at lengths that agree, the closest: a title search's first, then an artist and title search's, then
    a free-text search's. A release only the title or free text found counts when its credit names the artist, as
    a title search's must. ``fetched`` holds (the search's kind, release) in fetch order. None when none fits."""
    local_title = str(album.get("title") or "")
    names = tuple(str(album.get(key) or "") for key in ("local_name", "canonical_name") if album.get(key))
    for kind in ("title", "artist", "free_text"):
        best = None
        for searched, release in fetched:
            if searched != kind or not _agreement(local_title, release["title"], names) \
                    or (kind != "artist" and not _credits(str(album.get("local_name") or ""), release)) \
                    or _another_part(album, release, ()):
                continue
            files = marked_files(album.get("tracks") or [], local_title)
            difference = None if mostly_other_recordings(files, release["tracks"]) \
                else _length_difference(files, release["tracks"])
            if difference is not None and (best is None or difference < best[0]):
                best = (difference, release)
        if best:
            release = best[1]
            signals = {"track_count", "durations"} | ({"year"} if release.get("year") == album.get("year")
                                                      else set())
            # Picked for its lengths under other titles: the lengths pair it, place by place.
            return _found_album(album, release, release["tracks"], None, signals, titled=False)
    return None


def _credits(artist_name: str, release: dict[str, object]) -> bool:
    """Whether a release's credit names the artist or one of its participants, in any script."""
    return credit_names_artist(artist_name, [
        {"name": part.get("name"), "artist_name": part.get("anv"), "join_phrase": part.get("join") or " & "}
        for part in release.get("artists") or []])


def release_credits_artist(names: tuple[str, ...], release: dict[str, object]) -> bool:
    """Whether a release's credit names the artist by any of ``names``."""
    return any(_credits(name, release) for name in names)


def _media(tracks: list[dict[str, object]]) -> dict[int, list[dict[str, object]]]:
    media: dict[int, list[dict[str, object]]] = {}
    for track in tracks:
        media.setdefault(int(track["disc"]), []).append(track)
    return media


def pair_discogs_tracks(local_tracks: list[dict[str, object]], tracks: list[dict[str, object]], *,
                        titled: bool = True) -> dict[str, object]:
    """``pair_tracks`` against Discogs tracks: each by its disc and place on that disc. ``titled`` False pairs by
    lengths alone, for a release whose titles are known to differ (``release_by_lengths``): a translated title
    never contradicts its song there."""
    return pair_tracks(local_tracks, {"media": [
        {"position": disc, "tracks": [{"title": track["title"] if titled else "", "length": track["length"],
                                       "position": place, "instrumental": is_instrumental(track)}
                                      for place, track in enumerate(listed, start=1)]}
        for disc, listed in sorted(_media(tracks).items())]})


def _pairing(local_tracks: list[dict[str, object]], tracks: list[dict[str, object]], *,
             titled: bool = True) -> dict[str, object]:
    """How the local tracks pair with the matched Discogs tracks, every pair listed: each by its
    disc and place on that disc, and by Discogs' own position ("A1", "2-03")."""
    labels = {(disc, place): track["position"]
              for disc, listed in _media(tracks).items() for place, track in enumerate(listed, start=1)}
    paired = pair_discogs_tracks(local_tracks, tracks, titled=titled)
    return {"match_quality": paired["quality"], "file_runs": file_runs(
        paired["pairing"], paired["missing"], paired["unpaired"],
        {disc: len(listed) for disc, listed in _media(tracks).items()}), "track_pairing": [
        {**pair, "position": labels[(pair["release_disc"], pair["release_position"])]} for pair in paired["pairing"]]}


def refresh_certain_release(album: dict[str, object], *, release_id: int,
                            discogs: DiscogsMetadataClient) -> dict[str, object]:
    """The Discogs release a lookup already found, fetched again for what it now keeps (0405):
    one request, and "found" only while the album still certainly is that release."""
    try:
        looked_up = _call(_Budget(1), discogs.release, release_id)
    except _Failure as failure:
        return {"classification": failure.classification}
    release = (looked_up or {}).get("release")
    names = tuple(str(album.get(key) or "") for key in ("local_name", "canonical_name") if album.get(key))
    agreement = release and _agreement(str(album.get("title") or ""), release["title"], names)
    certain = agreement and _certain_album(album, agreement, release, release.get("year"))
    return {"classification": "found", "album": certain} if certain else {"classification": "not_found"}


# A barcode search, an artist and title search, and two releases from each.
_SEARCH_REQUESTS = 6
_SEARCH_RELEASES = 2
# A free-text search of this many results, whose first _FREE_TEXT_RELEASES titled like the album are fetched.
_FREE_TEXT_RESULTS = 25
_FREE_TEXT_RELEASES = 3


def search_certain_release(album: dict[str, object], *, artist_name: str, barcode: str | None,
                           discogs: DiscogsMetadataClient, title_alone: bool = False,
                           free_text: bool = False, fetched: list | None = None) -> dict[str, object]:
    """The Discogs release a local album certainly is, found by search (S8: a " / " album whose
    MusicBrainz release links to no Discogs release): the MusicBrainz barcode first, then the
    artist and title. With ``free_text`` it makes one free-text search of the artist and title instead (matcher
    12: a release the fielded search misses), and compares its first candidates titled like the album. A
    candidate counts only by the fallback's own rule (title, track titles and track count, a whole release or
    one disc), never by the search hit. With ``title_alone`` it searches the title
    only, for a release Discogs credits in another script or spelling, and a candidate counts
    only when its credit names the artist or one of its participants ("Илья Оринов" for
    "Ilya Orinov & Solar Lantern"). ``classification`` is "found" (with ``album``),
    "not_found" when nothing is certain, or why Discogs did not answer. Each release fetched is added to
    ``fetched``, with the kind of search that listed it (``release_by_lengths``)."""
    budget = _Budget(1 + _FREE_TEXT_RELEASES if free_text else _SEARCH_REQUESTS)
    names = (artist_name,)
    local_title = str(album.get("title") or "")
    title = discogs_search_title(local_title)
    searches = [] if free_text else ([{"barcode": barcode}] if barcode else []) + [
        {"title": title} if title_alone else {"artist": artist_name, "title": title}]

    def certain(candidate_id: int):
        looked_up = _call(budget, discogs.release, candidate_id)
        release = (looked_up or {}).get("release")
        if release and fetched is not None:
            fetched.append(("title" if title_alone else "free_text" if free_text else "artist", release))
        agreement = release and _agreement(local_title, release["title"], names)
        return agreement and (not title_alone or _credits(artist_name, release)) \
            and _certain_album(album, agreement, release, release.get("year"))

    try:
        for search in searches:
            found = _call(budget, discogs.search_releases, **search)
            for candidate in ((found or {}).get("releases") or [])[:_SEARCH_RELEASES]:
                if album_found := certain(candidate["id"]):
                    return {"classification": "found", "album": album_found}
        if free_text:
            found = _call(budget, discogs.search_releases, limit=_FREE_TEXT_RESULTS,
                          query=f"{artist_name} {discogs_search_title(local_title, free_text=True)}")
            # A result is titled "Artist - Title": only those whose title agrees are fetched and compared.
            titled = [candidate for candidate in (found or {}).get("releases") or []
                      if _agreement(local_title, candidate["title"].partition(" - ")[2] or candidate["title"], names)]
            for candidate in titled[:_FREE_TEXT_RELEASES]:
                if album_found := certain(candidate["id"]):
                    return {"classification": "found", "album": album_found}
    except _Failure as failure:
        return {"classification": failure.classification}
    return {"classification": "not_found"}


def search_album_alone(album: dict[str, object], *, artist_name: str, discogs: DiscogsMetadataClient,
                       fetched: list | None = None) -> dict[str, object]:
    """The Discogs release of an album whose artist neither MusicBrainz nor Discogs found (G8): one search of its
    title, then one of its title and the local artist name, two releases from each. Under any credit (Discogs may
    spell the artist otherwise), a release counts only when its title, track titles, track count and lengths all
    agree. ``classification`` "found" (with ``album``), "not_found", or why Discogs did not answer."""
    budget = _Budget(_SEARCH_REQUESTS)
    local_title = str(album.get("title") or "")
    title = discogs_search_title(local_title)
    asked: set[int] = set()
    try:
        for search in ({"title": title}, {"artist": artist_name, "title": title}):
            found = _call(budget, discogs.search_releases, **search)
            for candidate in ((found or {}).get("releases") or [])[:_SEARCH_RELEASES]:
                if candidate["id"] in asked:
                    continue
                asked.add(candidate["id"])
                release = (_call(budget, discogs.release, candidate["id"]) or {}).get("release")
                if release and fetched is not None:
                    fetched.append(("artist" if search.get("artist") else "title", release))
                agreement = release and _agreement(local_title, release["title"], (artist_name,))
                certain = agreement and _certain_album(album, agreement, release, release.get("year"))
                if certain and "durations" in certain["signals"]:
                    return {"classification": "found", "album": certain}
    except _Failure as failure:
        return {"classification": failure.classification}
    return {"classification": "not_found"}


def _musicbrainz(method, *args):
    """A MusicBrainz outage retries the fallback; it never reads as "MusicBrainz lacks it"."""
    result = method(*args)
    if result.get("classification") not in {"complete", "not_found", "invalid_request"}:
        raise _Failure(str(result.get("classification") or "provider_unavailable"))
    return result


def _musicbrainz_hints(artist, matched, musicbrainz) -> list[dict[str, object]]:
    """MusicBrainz artists Discogs leads to: by a certain release's barcode, then by the
    Discogs artist's other names. Hints only; the artist matcher still decides."""
    hints: dict[str, dict[str, object]] = {}
    barcodes = [barcode for album in matched for barcode in album["barcodes"]][:_MAX_BARCODES]
    for barcode in barcodes:
        found = _musicbrainz(musicbrainz.search_releases_by_barcode, barcode)
        for release in found.get("releases") or []:
            for credit in release.get("credits") or []:
                mbid = str(credit.get("artist_mbid") or "")
                if mbid and mbid not in SPECIAL_PURPOSE_ARTISTS and mbid not in hints:
                    hints[mbid] = {"artist_mbid": mbid, "via": "barcode", "barcode": barcode,
                                   "release_mbid": release["id"], "name": credit.get("artist_name")}
    other_names = [artist.get("real_name"), *(artist.get("name_variations") or []),
                   *(alias["name"] for alias in artist.get("aliases") or [])]
    for name in [name for name in dict.fromkeys(other_names) if name][:_MAX_NAME_SEARCHES]:
        found = _musicbrainz(musicbrainz.search_artists, name)
        for candidate in found.get("candidates") or []:
            mbid = str(candidate.get("mbid") or "")
            if mbid and mbid not in hints and mbid not in SPECIAL_PURPOSE_ARTISTS \
                    and candidate_name_keys(candidate) & name_keys(name):
                hints[mbid] = {"artist_mbid": mbid, "via": "name", "name": name}
    return list(hints.values())


def job_retry_delay(classification: str, *, attempts: int, max_attempts: int) -> timedelta | None:
    """When a Discogs job runs again. Discogs' rate limit and outages are transient; None
    means its retries are used up."""
    if attempts >= max_attempts:
        return None
    reason = classification if classification == "rate_limited" else "provider_unavailable"
    return retry_delay(reason, attempt_count=attempts)


class DiscogsFallbackProcessor:
    """Runs one fallback job: the leased artist MusicBrainz did not find, against Discogs."""

    def __init__(self, *, repository, discogs: DiscogsMetadataClient, musicbrainz, now=None, sweep_interval=None,
                 max_attempts: int = 6) -> None:
        self._repository = repository
        self._discogs = discogs
        self._musicbrainz = musicbrainz
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lease = timedelta(minutes=10)
        self._sweep_interval = sweep_interval or timedelta(minutes=30)
        self._max_attempts = max_attempts
        self._last_sweep = None

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        observed_at = self._now()
        job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at, lease_duration=self._lease)
        if not job and (self._last_sweep is None or observed_at - self._last_sweep >= self._sweep_interval):
            self._last_sweep = observed_at
            if self._repository.enqueue(reason="discogs_fallback_sweep", observed_at=observed_at):
                job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at, lease_duration=self._lease)
        if not job:
            return {"processed": False, "state": "idle"}
        job_id, attempts = int(job["id"]), int(job.get("attempt_count") or 0)
        try:
            stale = self._repository.stale_releases(job_id=job_id, worker_id=worker_id, observed_at=observed_at)
            context = {} if stale else self._repository.load_context(job_id=job_id, worker_id=worker_id) or {}
        except CopiesOutOfDate:
            return wait_for_copies(self._repository, job_id=job_id, worker_id=worker_id, observed_at=observed_at)
        if stale:
            return self._refresh(job_id, attempts, worker_id, stale, observed_at)
        outcome = resolve_with_discogs(context, discogs=self._discogs, musicbrainz=self._musicbrainz)
        classification = str(outcome.get("classification") or "provider_unavailable")
        if classification not in {"found", "not_found"}:
            return self._retry(job_id, attempts, worker_id, classification, observed_at)
        self._repository.record(job_id=job_id, worker_id=worker_id, outcome=outcome, observed_at=observed_at)
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="succeeded", classification=classification,
                                observed_at=observed_at)
        return {"processed": True, "state": "succeeded", "job_id": job_id, "classification": classification,
                "local_artist_id": job.get("local_artist_id")}

    def _refresh(self, job_id, attempts, worker_id, stale, observed_at) -> dict[str, object]:
        """Releases found before they were kept whole (0405), each fetched again by its id. One
        the album no longer certainly is stays as it was, for the next whole fallback."""
        refreshed = 0
        for album in stale:
            result = refresh_certain_release(album, release_id=int(album["known_release_id"]), discogs=self._discogs)
            classification = str(result["classification"])
            if classification not in {"found", "not_found"}:
                return self._retry(job_id, attempts, worker_id, classification, observed_at)
            if classification == "found":
                self._repository.refresh_release(job_id=job_id, worker_id=worker_id, album=album,
                                                 found=result["album"], observed_at=observed_at)
                refreshed += 1
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="succeeded", classification="complete",
                                observed_at=observed_at)
        logging.getLogger(__name__).info("Discogs fallback releases fetched again: %d of %d (job %d).",
                                         refreshed, len(stale), job_id)
        return {"processed": True, "state": "succeeded", "job_id": job_id, "refreshed": refreshed}

    def _retry(self, job_id, attempts, worker_id, classification, observed_at) -> dict[str, object]:
        delay = job_retry_delay(classification, attempts=attempts, max_attempts=self._max_attempts)
        exhausted = delay is None
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="exhausted" if exhausted else "retry_wait",
                                classification=classification, observed_at=observed_at,
                                retry_at=None if exhausted else observed_at + delay)
        return {"processed": True, "state": "exhausted" if exhausted else "retry_wait",
                "classification": classification, "job_id": job_id}
