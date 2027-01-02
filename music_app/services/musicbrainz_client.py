from __future__ import annotations

import re
import unicodedata
import urllib.parse
import uuid
from collections.abc import Callable, Mapping
from functools import partial

from music_app.services.musicbrainz_http import count_json_matches
from music_app.services.musicbrainz_http import get_json as _shared_get_json
from music_app.services.release_versions import marked_instrumental, names_instrumental, whole_instrumental

# Identity enrichment never remembers failures: a direct-entity 404 after a
# successful search is mirror catch-up and must be retried on the next run.
default_get_json = partial(_shared_get_json, cache_failures=False)


JsonDict = dict[str, object]
_DEFAULT_BASE_URL = "http://localhost:5050/ws/2/"
_WHITESPACE = re.compile(r"\s+")


def _text(value: object) -> str:
    return _WHITESPACE.sub(" ", str(value or "").strip())


def normalize_name(value: object) -> str:
    return unicodedata.normalize("NFC", _text(value)).casefold()


_NAME_KEY_DROP = re.compile(r"[\W_]+")
_LUCENE_SPECIAL = re.compile(r'([+\-!(){}\[\]^"~*?:\\/])')
_LUCENE_OPERATOR = re.compile(r"\b(AND|OR|NOT)\b")


def name_match_key(value: object) -> str:
    """Compare artist names regardless of case, punctuation, spacing and "&"/"and".

    "A.A.Williams" and "A.A. Williams", or "...And Oceans" and "…and Oceans",
    share a key. A name made only of punctuation keeps its exact form.
    """
    text = unicodedata.normalize("NFKC", _text(value)).casefold()
    return _NAME_KEY_DROP.sub("", text.replace("&", " and ")) or text


def _escape_phrase(text: str) -> str:
    return _LUCENE_SPECIAL.sub(r"\\\1", text)


def _plain_artist_query(name: str) -> str:
    escaped = _escape_phrase(name)
    return _LUCENE_OPERATOR.sub(lambda match: match.group(1).lower(), escaped)


# Words of a name that are asked for one by one: a title before its lyrics is among the first.
_ANY_WORDS = 8
# How many of them are also asked for misspelt, the longest ones, and from how many letters on. Each stands for all the
# words near it, and the search server refuses a query of too many (503, every time it is asked).
_MISSPELT_WORDS, _MISSPELT_LETTERS = 2, 4


def _any_words(name: str) -> str:
    """The first words of a name, any of them, the longest also a letter or two off."""
    words = [word.lower() for word in re.findall(r"\w+", name.replace("_", " "))[:_ANY_WORDS]]
    long = sorted((place for place, word in enumerate(words) if len(word) >= _MISSPELT_LETTERS),
                  key=lambda place: -len(words[place]))[:_MISSPELT_WORDS]
    return "(" + " OR ".join(f"{word}~" if place in long else word for place, word in enumerate(words)) + ")"


_BRACKETED_SUFFIX = re.compile(r"[\(\[][^\)\]]*[\)\]]")
_NON_WORD = re.compile(r"[^\w]+")


def release_title_key(value: object) -> str:
    """Compare release titles without edition suffixes or punctuation.

    Local tags often carry "(Remastered)" or "[Deluxe]" where MusicBrainz
    release-group titles do not.
    """
    text = _BRACKETED_SUFFIX.sub(" ", normalize_name(value))
    return " ".join(_NON_WORD.sub(" ", text).split())


def _related_artists(payload: object):
    """Each artist a relationship names, wherever in the answer it stands (a recording's, its work's)."""
    if isinstance(payload, list):
        for item in payload:
            yield from _related_artists(item)
    elif isinstance(payload, dict):
        for relation in payload.get("relations") or []:
            artist = relation.get("artist") if isinstance(relation, dict) else None
            if isinstance(artist, dict) and artist.get("id"):
                yield {"type": _text(relation.get("type")), "mbid": _text(artist["id"]).lower(),
                       "name": _text(artist.get("name"))}
        for key in ("relations", "media", "tracks", "recording", "work"):
            yield from _related_artists(payload.get(key))


def _valid_mbid(value: object) -> str | None:
    text = _text(value).lower()
    try:
        parsed = uuid.UUID(text)
    except (AttributeError, ValueError):
        return None
    if parsed.int == 0 or str(parsed) != text:
        return None
    return text


def _integer(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _canonical_id(payload: Mapping[str, object], requested: str) -> str:
    """MusicBrainz answers a merged MBID with the entity it was merged into."""
    return _valid_mbid(payload.get("id")) or requested


def artist_url(mbid: object) -> str | None:
    normalized = _valid_mbid(mbid)
    return f"https://musicbrainz.org/artist/{normalized}" if normalized else None


def release_url(mbid: object) -> str | None:
    normalized = _valid_mbid(mbid)
    return f"https://musicbrainz.org/release/{normalized}" if normalized else None


def release_group_url(mbid: object) -> str | None:
    normalized = _valid_mbid(mbid)
    return f"https://musicbrainz.org/release-group/{normalized}" if normalized else None


def discogs_release_url(release_id: object) -> str | None:
    return f"https://www.discogs.com/release/{release_id}" if release_id else None


def discogs_artist_url(artist_id: object) -> str | None:
    return f"https://www.discogs.com/artist/{artist_id}" if artist_id else None


def _bounded_aliases(value: object, limit: int) -> list[JsonDict]:
    aliases: list[JsonDict] = []
    if not isinstance(value, list) or limit <= 0:
        return aliases
    seen: set[tuple[str, str]] = set()
    for raw_alias in value:
        if not isinstance(raw_alias, dict):
            continue
        name = _text(raw_alias.get("name"))
        normalized = normalize_name(name)
        locale = _text(raw_alias.get("locale")).lower()
        key = (normalized, locale)
        if not normalized or key in seen:
            continue
        seen.add(key)
        aliases.append({
            "name": name,
            "normalized_name": normalized,
            "locale": locale or None,
            "primary": bool(raw_alias.get("primary")),
        })
        if len(aliases) >= limit:
            break
    return aliases


def _bounded_votes(value: object, limit: int) -> list[JsonDict]:
    merged: dict[str, JsonDict] = {}
    if isinstance(value, list):
        for raw_item in value:
            if not isinstance(raw_item, dict):
                continue
            name = _text(raw_item.get("name"))
            normalized = normalize_name(name)
            if not normalized:
                continue
            try:
                votes = int(raw_item.get("count") or 0)
            except (TypeError, ValueError):
                votes = 0
            current = merged.get(normalized)
            if current is None:
                merged[normalized] = {"name": name, "normalized_name": normalized, "vote_count": votes}
            else:
                current["vote_count"] = int(current["vote_count"]) + votes
    return sorted(
        merged.values(),
        key=lambda item: (-int(item["vote_count"]), str(item["normalized_name"])),
    )[:limit]


def _contains_native_spelling(value: str) -> bool:
    return any(character.isalpha() and not character.isascii() for character in value)


def project_artist(
    payload: object,
    *,
    max_aliases: int = 24,
    max_tags: int = 64,
    max_genres: int = 24,
) -> JsonDict | None:
    if not isinstance(payload, dict) or "title" in payload:
        return None
    mbid = _valid_mbid(payload.get("id"))
    canonical_name = _text(payload.get("name"))
    if not mbid or not canonical_name:
        return None
    aliases = _bounded_aliases(payload.get("aliases"), max(0, int(max_aliases)))
    preferred_native_name = canonical_name if _contains_native_spelling(canonical_name) else None
    if preferred_native_name is None:
        preferred_native_name = next(
            (
                str(alias["name"])
                for alias in aliases
                if alias["primary"] and _contains_native_spelling(str(alias["name"]))
            ),
            None,
        )
    country = _text(payload.get("country")).upper()
    return {
        "mbid": mbid,
        "canonical_name": canonical_name,
        "sort_name": _text(payload.get("sort-name")) or canonical_name,
        "artist_type": _text(payload.get("type")) or None,
        "disambiguation": _text(payload.get("disambiguation"))[:1024] or None,
        "country_code": country if len(country) == 2 and country.isalpha() else None,
        **_artist_area(payload),
        "preferred_native_name": preferred_native_name,
        "source_url": artist_url(mbid),
        "aliases": aliases,
        "tags": _bounded_votes(payload.get("tags"), max(0, int(max_tags))),
        "genres": _bounded_votes(payload.get("genres"), max(0, int(max_genres))),
        "discogs_artist_id": discogs_artist_id(payload.get("relations")),
    }


_DISCOGS_URL = re.compile(r"^https?://(?:www\.)?discogs\.com/(artist|release)/([1-9][0-9]{0,11})(?:-[^/?#]*)?/?$")


def discogs_artist_id(relations: object) -> int | None:
    """The Discogs artist ID from MusicBrainz url-rels."""
    return discogs_link_id(relations, "artist")


def discogs_link_id(relations: object, kind: str) -> int | None:
    """The Discogs ``kind`` ("artist" or "release") ID from MusicBrainz url-rels.

    Only current "discogs" URL relations to a discogs.com page of that kind count. When
    they name several different Discogs entities, none is chosen.
    """
    found = set()
    for relation in relations if isinstance(relations, list) else []:
        if not isinstance(relation, dict) or relation.get("type") != "discogs" or relation.get("ended"):
            continue
        url = relation.get("url")
        match = _DISCOGS_URL.match(_text(url.get("resource")) if isinstance(url, dict) else "")
        if match and match.group(1) == kind:
            found.add(int(match.group(2)))
    return found.pop() if len(found) == 1 else None


def select_display_genres(genres: object, *, limit: int = 3) -> list[str]:
    items = [item for item in genres if isinstance(item, dict)] if isinstance(genres, list) else []

    def vote_count(item: JsonDict) -> int:
        try:
            return int(item.get("vote_count") or 0)
        except (TypeError, ValueError):
            return 0

    positive = [item for item in items if vote_count(item) > 0]
    eligible = positive or [item for item in items if vote_count(item) == 0]
    selected = sorted(
        eligible,
        key=lambda item: (-vote_count(item), normalize_name(item.get("normalized_name") or item.get("name"))),
    )[:max(0, int(limit))]
    names = [_text(item.get("name")) for item in selected if _text(item.get("name"))]
    return names or ["Genre unavailable"]


def _transport_classification(metadata: JsonDict, *, discovered_by_search: bool = False) -> str:
    status = str(metadata.get("status") or "")
    http_status = _integer(metadata.get("http_status"))
    if http_status == 404:
        return "catch_up_pending" if discovered_by_search else "not_found"
    if http_status == 429:
        return "rate_limited"
    if http_status in {401, 403} or http_status >= 500 or status in {
        "timeout",
        "connection_error",
        "blocked",
        "exhausted",
        # A loopback mirror that just refused a connection is skipped for a few minutes; that is an
        # outage to retry, not an answer about the entity.
        "mirror_unavailable",
    }:
        return "provider_unavailable"
    return "invalid_response"


# MusicBrainz's special-purpose "[data]" artist credits a mixed-mode CD's data track.
_DATA_ARTIST_MBID = "33cf029c-63b0-41a0-9855-be2a3665fb3b"


# Video media are not discs of the album (a bonus DVD).
VIDEO_FORMATS = frozenset({"dvd", "dvd-video", "blu-ray", "hd-dvd", "vhs", "vcd", "svcd", "umd", "laserdisc"})


def is_video_medium(medium: JsonDict) -> bool:
    """A video medium by its format; the video side of a hybrid disc ("DVDplus (DVD-Video side)") is video too."""
    media_format = _text(medium.get("format")).casefold()
    return media_format in VIDEO_FORMATS or "video side" in media_format


def _is_audio_medium(medium: JsonDict) -> bool:
    return not is_video_medium(medium) and _integer(medium.get("track-count")) > 0


def _album_media(release: JsonDict) -> list[JsonDict]:
    """The media that are the album: its audio media, or, of a release out only on video, those."""
    media = [medium for medium in release.get("media") or [] if isinstance(medium, dict)]
    return [medium for medium in media if _is_audio_medium(medium)] \
        or [medium for medium in media if _integer(medium.get("track-count")) > 0]


def _audio_tracks(medium: JsonDict) -> list[JsonDict]:
    """A medium's tracks without its data tracks ("[data track]" on a mixed-mode CD),
    which a local rip never has."""
    return [
        track for track in medium.get("tracks") or [] if isinstance(track, dict)
        and _text(track.get("title")).casefold() != "[data track]"
        and not any(isinstance(credit, dict) and isinstance(credit.get("artist"), dict)
                    and _valid_mbid(credit["artist"].get("id")) == _DATA_ARTIST_MBID
                    for credit in track.get("artist-credit") or [])
    ]


# The most releases of one group a decision compares and keeps (MusicBrainz's page size).
MAX_GROUP_RELEASES = 100
_GROUP_RELEASE_PAGES = 4


def _group_release(release: JsonDict) -> JsonDict:
    """One release of a group browse: positions count audio tracks only, as a local rip numbers them."""
    media = _album_media(release)
    return {"id": _valid_mbid(release.get("id")), "date": _text(release.get("date")) or None,
            "status": _text(release.get("status")) or None,
            "track_count": sum(_integer(medium.get("track-count")) for medium in media),
            "title": _text(release.get("title")),
            # The edition MusicBrainz names ("deluxe edition"): a local title naming it is that edition.
            "disambiguation": _text(release.get("disambiguation")) or None,
            "artist_credit": [{key: part[key] for key in ("name", "artist_mbid", "join_phrase")}
                              for part in _artist_credit(release.get("artist-credit"))],
            "media": [{"position": _integer(medium.get("position")), "tracks": _marked_tracks([
                {"position": index, "title": _text(track.get("title")), "length": _integer(track.get("length")) or None,
                 "recording_id": _valid_mbid((track.get("recording") or {}).get("id"))
                 if isinstance(track.get("recording"), dict) else None, **_recording_mark(track),
                 # What tells a live or demo take titled as the album's song from that song.
                 **({"recording_note": note} if (note := _recording_note(track)) else {})}
                for index, track in enumerate(_audio_tracks(medium), start=1)], release, medium)} for medium in media]}


def _recording_note(track: JsonDict) -> str:
    recording = track.get("recording")
    return _text(recording.get("disambiguation")) if isinstance(recording, dict) else ""


def _recording_mark(track: JsonDict) -> JsonDict:
    """A track whose recording's note names it instrumental ("instrumental version"), marked so."""
    return {"instrumental": True} if names_instrumental(_recording_note(track)) else {}


def _marked_tracks(tracks: list[JsonDict], release: JsonDict, medium: JsonDict) -> list[JsonDict]:
    """A medium's tracks, marked instrumental where its title says so, or the release's title or note of the whole
    release: a note beside a disc titled so ("Instrumentals") speaks of that disc."""
    titled = any(names_instrumental(other.get("title")) for other in release.get("media") or [] if isinstance(other, dict))
    whole = whole_instrumental(release.get("title")) or not titled and whole_instrumental(release.get("disambiguation"))
    return marked_instrumental(tracks, medium.get("title"), "instrumental" if whole else None)


def _tracklist_track(position: int, track: JsonDict) -> JsonDict:
    """One audio track of a release tracklist. Its recording's credit is kept only where it names others than the
    track's: a track credited to the release's artist may be another artist's recording."""
    credit = _artist_credit(track.get("artist-credit"))
    recording = track.get("recording") if isinstance(track.get("recording"), dict) else {}
    recording_credit = _artist_credit(recording.get("artist-credit"))
    return {"position": position, "title": _text(track.get("title")), "length": _integer(track.get("length")) or None,
            "artist_credit": credit, **_recording_mark(track),
            **({"recording_artist_credit": recording_credit}
               if recording_credit and recording_credit != credit else {})}


def _recording_id(track: JsonDict) -> str | None:
    recording = track.get("recording")
    return _valid_mbid(recording.get("id")) if isinstance(recording, dict) else None


def _covered_work(recording: object) -> str | None:
    """The work a recording is a cover of: its one "performance" of a work, with the "cover" attribute.
    A recording of several works (a medley) covers no single one."""
    relations = recording.get("relations") if isinstance(recording, dict) else None
    performed = [relation for relation in relations if isinstance(relation, dict)
                 and relation.get("type") == "performance" and relation.get("target-type") == "work"
                 and isinstance(relation.get("work"), dict)] if isinstance(relations, list) else []
    if len(performed) != 1 or "cover" not in (performed[0].get("attributes") or []):
        return None
    return _valid_mbid(performed[0]["work"].get("id"))


def _performs_as_cover(recording: JsonDict, work_mbid: str) -> bool:
    return any(isinstance(relation, dict) and relation.get("type") == "performance"
               and isinstance(relation.get("work"), dict) and _valid_mbid(relation["work"].get("id")) == work_mbid
               and "cover" in (relation.get("attributes") or [])
               for relation in recording.get("relations") or [])


def _padded_date(date: str) -> str:
    """A partial date sorted before the full dates it may stand for ("1983" before "1983-10")."""
    return (date + "-00-00")[:10]


# The most pages of a work's recordings read for its original band; a work with more names none.
WORK_RECORDING_PAGES = 20
# A configured mirror is read further for such a work, WORK_RECORDING_PAGES at a time (0998); beyond these it
# names none either. musicbrainz.org keeps the bound above.
MIRROR_WORK_RECORDING_PAGES = 300
# The most recordings of a work's earliest year kept while its pages are read.
_EARLIEST_RECORDINGS_KEPT = 100
# The most tied artists whose members are read to find the one that wrote the work; more stay a tie.
TIED_ARTISTS_READ = 5
# MusicBrainz's artist-work relations that say the artist wrote the work, and its work-work relations that say one
# work is a later form of another.
_WRITER_RELATIONS = frozenset({"writer", "composer", "lyricist", "librettist"})
_VERSION_RELATIONS = frozenset({"other version", "arrangement", "orchestration", "based on", "revision of",
                                "adaptation"})


def _lead_artist(recording: JsonDict) -> str | None:
    credit = _artist_credit(recording.get("artist-credit"))
    return credit[0]["artist_mbid"] if credit else None


def _named(recording: JsonDict) -> JsonDict | None:
    """A recording as a work's original, with its band as credited; None without a credit."""
    credit = _artist_credit(recording.get("artist-credit"))
    return {"classification": "complete", "state": "found", "original_recording_mbid": _valid_mbid(recording.get("id")),
            "original_artist_credit": credit} if credit else None


def _without_tied(found: JsonDict) -> JsonDict:
    return {key: value for key, value in found.items() if key != "tied"}


def _undetermined(way: str) -> JsonDict:
    """No band is named; ``way`` says why (stored with the work, 0996)."""
    return {"classification": "complete", "state": "undetermined", "way": way,
            "original_recording_mbid": None, "original_artist_credit": None}


def _recordings_read(progress: object = None) -> JsonDict:
    """What the pages of a work's recordings read so far hold, begun anew or from a stored ``progress``: the next
    ``page``, how many recordings were ``seen``, whether any is no cover (``uncovered``), and the dated ones that
    are no cover of the ``earliest`` year, one per lead artist and date."""
    stored = progress if isinstance(progress, dict) else {}
    earliest = [item for item in stored.get("earliest") or []
                if isinstance(item, dict) and _text(item.get("first-release-date"))]
    return {"page": max(0, _integer(stored.get("page"))), "seen": max(0, _integer(stored.get("seen"))),
            "uncovered": bool(stored.get("uncovered")), "earliest": earliest[:_EARLIEST_RECORDINGS_KEPT]}


def _add_recordings(read: JsonDict, recordings: list[JsonDict], work: str) -> None:
    """One more page folded into ``read``, so a work's pages are never held together. Only the earliest year is
    kept: the recordings that may tie with the earliest share its year."""
    read["seen"] += len(recordings)
    kept = read["earliest"]
    for item in recordings:
        if _performs_as_cover(item, work):
            continue
        read["uncovered"] = True
        date = _text(item.get("first-release-date"))
        if not date or (kept and date[:4] > kept[0]["first-release-date"][:4]):
            continue
        if kept and date[:4] < kept[0]["first-release-date"][:4]:
            del kept[:]
        lead = _lead_artist(item)
        if any(other["first-release-date"] == date and _lead_artist(other) == lead for other in kept):
            continue
        kept.append({"id": item.get("id"), "first-release-date": date, "artist-credit": [
            {"name": credit.get("name"), "joinphrase": credit.get("joinphrase"),
             "artist": {"id": credit["artist"].get("id"), "name": credit["artist"].get("name")}}
            for credit in item.get("artist-credit") or []
            if isinstance(credit, dict) and isinstance(credit.get("artist"), dict)]})
    if len(kept) > _EARLIEST_RECORDINGS_KEPT:
        kept.sort(key=lambda item: _padded_date(item["first-release-date"]))
        del kept[_EARLIEST_RECORDINGS_KEPT:]


def _earliest_band(read: JsonDict) -> JsonDict:
    """The band of the earliest recording that is no cover, once every page is read. A tie carries ``tied``: the
    recordings that may be the earliest, in date order."""
    dated = sorted(read["earliest"], key=lambda item: _padded_date(item["first-release-date"]))
    if not dated:
        return _undetermined("all_covers" if read["seen"] and not read["uncovered"] else "none_dated")
    original = dated[0]
    raw = original["first-release-date"]
    # The same date at the precision either gives ("1983" and "1983-10") may be the earlier one.
    tied = [item for item in dated[1:]
            if (item["first-release-date"].startswith(raw) or raw.startswith(item["first-release-date"]))
            and _lead_artist(item) != _lead_artist(original)]
    if tied:
        return {**_undetermined("tie"), "tied": [original, *tied]}
    return _named(original) or _undetermined("no_credit")


def _artist_credit(value: object) -> list[JsonDict]:
    """An artist credit as MusicBrainz orders it: each credited name, its artist and the
    join phrase after it ("Ada North" " & " "Ben South"), its spaces kept."""
    return [
        {"name": _text(credit.get("name")), "artist_mbid": _valid_mbid(credit["artist"].get("id")),
         "artist_name": _text(credit["artist"].get("name")),
         "join_phrase": _WHITESPACE.sub(" ", str(credit.get("joinphrase") or ""))}
        for credit in value or [] if isinstance(credit, dict) and isinstance(credit.get("artist"), dict)
        and _valid_mbid(credit["artist"].get("id"))
    ] if isinstance(value, list) else []


# A series of this many members or more is "Featured In": the exact
# size beyond it never matters, so a series is counted only up to it.
SERIES_SIZE_CUTOFF = 50
# Each release group or release a series lists, as its lookup writes the relationship.
_SERIES_MEMBER = re.compile(rb'"target-type"\s*:\s*"release(?:_group)?"')


def _series_parts(relations: object) -> list[JsonDict]:
    """The MusicBrainz series a release or release group is "part of", with its number when
    MusicBrainz gives one ("Example Series", "Release group series", number "18")."""
    parts: dict[str, JsonDict] = {}
    for relation in relations if isinstance(relations, list) else []:
        if not isinstance(relation, dict) or relation.get("target-type") != "series" \
                or relation.get("type") != "part of" or relation.get("direction") != "forward":
            continue
        series = relation.get("series") if isinstance(relation.get("series"), dict) else {}
        mbid, name = _valid_mbid(series.get("id")), _text(series.get("name"))
        if not mbid or not name or mbid in parts:
            continue
        values = relation.get("attribute-values") if isinstance(relation.get("attribute-values"), dict) else {}
        ordering_key = relation.get("ordering-key")
        parts[mbid] = {"mbid": mbid, "name": name, "type": _text(series.get("type")) or None,
                       "disambiguation": _text(series.get("disambiguation")) or None,
                       "number": _text(values.get("number")) or None,
                       "ordering_key": ordering_key if type(ordering_key) is int else None}
    return list(parts.values())


def latin_transliteration_id(release: object) -> str | None:
    """The pseudo-release a release links to by "transl-tracklisting" whose tracklist is in
    Latin script (S7). A translation is not a transliteration: one its disambiguation calls a
    translation ("English translation"), or in another language than the release, never
    counts. Of several left, one called a transliteration first, then the lowest MBID."""
    if not isinstance(release, dict):
        return None
    representation = release.get("text-representation")
    language = _text(representation.get("language")) if isinstance(representation, dict) else ""
    found = []
    for relation in release.get("relations") or []:
        if not isinstance(relation, dict) or relation.get("type") != "transl-tracklisting" \
                or relation.get("direction") != "forward" or not isinstance(relation.get("release"), dict):
            continue
        target = relation["release"]
        mbid = _valid_mbid(target.get("id"))
        script = target.get("text-representation") if isinstance(target.get("text-representation"), dict) else {}
        note = _text(target.get("disambiguation")).casefold()
        other = _text(script.get("language"))
        if not mbid or script.get("script") != "Latn" or "translation" in note.replace("transliteration", "") \
                or (language and other and other != language):
            continue
        found.append(("transliteration" not in note, mbid))
    return min(found)[1] if found else None


def _candidate(payload: object) -> JsonDict | None:
    if not isinstance(payload, dict) or "title" in payload:
        return None
    mbid = _valid_mbid(payload.get("id") or payload.get("mbid"))
    name = _text(payload.get("name") or payload.get("canonical_name"))
    if not mbid or not name:
        return None
    result: JsonDict = {
        "mbid": mbid,
        "canonical_name": name,
        "score": _integer(payload.get("score")),
    }
    sort_name = _text(payload.get("sort-name") or payload.get("sort_name"))
    if sort_name:
        result["sort_name"] = sort_name
    for sources, target in (
        (("type", "artist_type"), "artist_type"),
        (("country", "country_code"), "country_code"),
        (("disambiguation",), "disambiguation"),
        (("release_titles",), "release_titles"),
    ):
        source = next((key for key in sources if key in payload), None)
        if source:
            result[target] = payload[source]
    if isinstance(payload.get("aliases"), list):
        result["aliases"] = _bounded_aliases(payload["aliases"], 24)
    result.update({key: value for key, value in _artist_area(payload).items() if value})
    return result


def _artist_area(payload: Mapping[str, object]) -> JsonDict:
    """The area MusicBrainz gives an artist (a country, region or city such as "Springfield"), with its
    MBID; where it names no country, a split name's label shows it (0257)."""
    area = payload.get("area") if isinstance(payload.get("area"), Mapping) else {}
    name = _text(area.get("name"))[:256]
    return {"area_mbid": _valid_mbid(area.get("id")) if name else None, "area_name": name or None}


def _searched_release(raw: JsonDict) -> JsonDict:
    """A release as a search lists it: its title, date, track count, release group and credits."""
    group = raw.get("release-group") if isinstance(raw.get("release-group"), dict) else {}
    credits = [
        {"name": _text(credit.get("name")), "artist_mbid": _valid_mbid(credit["artist"].get("id")),
         "artist_name": _text(credit["artist"].get("name"))}
        for credit in raw.get("artist-credit") or []
        if isinstance(credit, dict) and isinstance(credit.get("artist"), dict)
    ]
    return {"id": _valid_mbid(raw.get("id")), "title": _text(raw.get("title")),
            "date": _text(raw.get("date")) or None, "track_count": _integer(raw.get("track-count")),
            "release_group_id": _valid_mbid(group.get("id")),
            "release_group_title": _text(group.get("title")) or None,
            "credits": [credit for credit in credits if credit["artist_mbid"]]}


class MusicBrainzClient:
    def __init__(
        self,
        *,
        base_url: str = _DEFAULT_BASE_URL,
        user_agent: str,
        get_json: Callable[..., tuple[dict | None, JsonDict]] = default_get_json,
        count_matches: Callable[..., tuple[int | None, JsonDict]] = count_json_matches,
        search_page_size: int = 25,
        max_search_pages: int = 4,
        max_candidates: int = 25,
    ) -> None:
        self.base_url = (_text(base_url) or _DEFAULT_BASE_URL).rstrip("/")
        self.user_agent = _text(user_agent)
        self.get_json = get_json
        self.count_matches = count_matches
        self.search_page_size = max(1, min(_integer(search_page_size, 25), 100))
        self.max_search_pages = max(1, _integer(max_search_pages, 4))
        self.max_candidates = max(1, _integer(max_candidates, 25))

    def lookup_artist(self, mbid: object, *, discovered_by_search: bool = False) -> JsonDict:
        normalized = _valid_mbid(mbid)
        if not normalized:
            return {"classification": "invalid_request", "artist": None}
        query = urllib.parse.urlencode({"fmt": "json", "inc": "aliases+genres+tags+url-rels"})
        payload, transport = self.get_json(
            f"{self.base_url}/artist/{normalized}?{query}",
            self.user_agent,
        )
        if payload is None:
            return {
                "classification": _transport_classification(transport, discovered_by_search=discovered_by_search),
                "artist": None,
                "transport": transport,
            }
        artist = project_artist(payload)
        if artist is None:
            return {"classification": "invalid_response", "artist": None, "transport": transport}
        return {"classification": "matched", "artist": artist, "transport": transport}

    def artist_links(self, mbid: object) -> JsonDict:
        """An artist's ``aliases`` and the artists its relationships name, either way (``related``:
        [{type, mbid, name}]): the bands a person plays in, a band's members, a collaboration's artists."""
        return self._artist_relations("artist", mbid, "aliases artist-rels")

    def release_people(self, release_mbid: object) -> JsonDict:
        """The artists a release's relationships name (``related``), its recordings' and its works' included: who
        performed and who composed it."""
        return self._artist_relations(
            "release", release_mbid, "artist-rels recordings recording-level-rels work-rels work-level-rels")

    def _artist_relations(self, entity: str, mbid: object, inc: str) -> JsonDict:
        normalized = _valid_mbid(mbid)
        if not normalized:
            return {"classification": "invalid_request", "aliases": [], "related": []}
        query = urllib.parse.urlencode({"fmt": "json", "inc": inc})
        payload, transport = self.get_json(f"{self.base_url}/{entity}/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "aliases": [], "related": [],
                    "transport": transport}
        aliases = [_text(alias.get("name")) for alias in payload.get("aliases") or [] if isinstance(alias, dict)]
        return {"classification": "complete", "aliases": [name for name in aliases if name],
                "related": list(_related_artists(payload))}

    def browse_release_group_titles(
        self,
        mbid: object,
        *,
        wanted_titles: object = (),
        max_pages: int = 5,
        page_size: int = 100,
    ) -> JsonDict:
        """Return a candidate's release-group titles for local-album evidence.

        Paging is bounded and stops early once every wanted local title is seen.
        """
        normalized = _valid_mbid(mbid)
        if not normalized:
            return {"classification": "invalid_request", "titles": []}
        wanted = {release_title_key(title) for title in wanted_titles or ()} - {""}
        titles: list[str] = []
        release_groups: list[JsonDict] = []
        seen: set[str] = set()
        for page in range(max(1, int(max_pages))):
            query = urllib.parse.urlencode({
                "artist": normalized,
                "fmt": "json",
                "limit": page_size,
                "offset": page * page_size,
            })
            payload, transport = self.get_json(f"{self.base_url}/release-group?{query}", self.user_agent)
            if not isinstance(payload, dict):
                return {"classification": _transport_classification(transport), "titles": titles,
                        "transport": transport}
            groups = payload.get("release-groups")
            if not isinstance(groups, list):
                return {"classification": "invalid_response", "titles": titles, "transport": transport}
            for group in groups:
                title = _text(group.get("title")) if isinstance(group, dict) else ""
                if title:
                    titles.append(title)
                    release_groups.append({
                        "id": _valid_mbid(group.get("id")),
                        "title": title,
                        "first_release_date": _text(group.get("first-release-date")) or None,
                        # An alternative title often lives here ("Straka v hrsti").
                        "disambiguation": _text(group.get("disambiguation")) or None,
                    })
                    seen.add(release_title_key(title))
            total = _integer(payload.get("release-group-count"))
            if (wanted and wanted <= seen) or (page + 1) * page_size >= total:
                break
        return {"classification": "complete", "titles": titles, "groups": release_groups}

    def search_releases(self, title: object, *, credit_name: object = None, phrase: bool = True,
                        limit: int = 25, as_credited: bool = False, fuzzy: bool = False,
                        track_count: int | None = None) -> JsonDict:
        """Releases titled like a local album, with their artist credits.

        With ``credit_name`` the search also requires that name: by default as a credited
        artist's own name (``artistname``), which reaches an artist known under another name
        ("3 Crows" on Chris Buck); ``as_credited``, as the credit prints it (``artist``), which
        reaches an artist whose own name is written otherwise. ``fuzzy`` asks for the name's
        words with typos allowed. ``phrase=False`` searches the escaped words instead: the
        index reads "It's" as "its", so a phrase can miss a title the words still find.
        ``track_count`` keeps only the releases of that many tracks: a common title has more
        releases than one page lists.
        """
        query_title = _text(title)
        if not query_title:
            return {"classification": "invalid_request", "releases": []}

        def field(name: str, value: str) -> str:
            return f'{name}:"{_escape_phrase(value)}"' if phrase else f"{name}:({_plain_artist_query(value)})"

        query_text = field("release", query_title)
        if _text(credit_name):
            name_field = "artist" if as_credited else "artistname"
            typo_words = " ".join(f"{word}~" for word in _plain_artist_query(_text(credit_name)).split())
            query_text += " AND " + (f"{name_field}:({typo_words})" if fuzzy else field(name_field, _text(credit_name)))
        if track_count:
            query_text += f" AND tracks:{int(track_count)}"
        query = urllib.parse.urlencode({"query": query_text, "fmt": "json", "limit": max(1, min(int(limit), 100))})
        payload, transport = self.get_json(f"{self.base_url}/release/?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "releases": [], "transport": transport}
        releases = [_searched_release(raw) for raw in payload.get("releases") or [] if isinstance(raw, dict)]
        return {"classification": "complete" if releases else "not_found", "releases": releases}

    def search_recording_releases(self, title: object, *, limit: int = 50) -> JsonDict:
        """The releases of the recordings titled like a local track, whoever is credited, each once, in the
        search's order (matcher 12: an album with no release titled like it is found by its songs)."""
        query_title = _text(title)
        if not query_title:
            return {"classification": "invalid_request", "releases": []}
        query = urllib.parse.urlencode({"query": f'recording:"{_escape_phrase(query_title)}"', "fmt": "json",
                                        "limit": max(1, min(int(limit), 100))})
        payload, transport = self.get_json(f"{self.base_url}/recording/?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "releases": [], "transport": transport}
        releases: dict[str, JsonDict] = {}
        for recording in payload.get("recordings") or []:
            for raw in (recording.get("releases") or []) if isinstance(recording, dict) else []:
                release = _searched_release(raw) if isinstance(raw, dict) else {}
                if release.get("id") and release["id"] not in releases:
                    releases[release["id"]] = release
        return {"classification": "complete" if releases else "not_found", "releases": list(releases.values())}

    def search_release_groups(self, title: object, artist_name: object, *, limit: int = 10) -> JsonDict:
        """Release groups titled like a local album and credited like its artist, by the words of each
        (matcher 11): the index finds a group by both far more often than a release search by either."""
        query_title, name = _text(title), _text(artist_name)
        if not (query_title and name):
            return {"classification": "invalid_request", "release_groups": []}
        query_text = f"releasegroup:({_plain_artist_query(query_title)}) AND artist:({_plain_artist_query(name)})"
        query = urllib.parse.urlencode({"query": query_text, "fmt": "json", "limit": max(1, min(int(limit), 100))})
        payload, transport = self.get_json(f"{self.base_url}/release-group/?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "release_groups": [], "transport": transport}
        groups = [{"id": _valid_mbid(raw.get("id")), "title": _text(raw.get("title")),
                   "first_release_date": _text(raw.get("first-release-date")) or None,
                   "credits": _artist_credit(raw.get("artist-credit"))}
                  for raw in payload.get("release-groups") or [] if isinstance(raw, dict) and _valid_mbid(raw.get("id"))]
        return {"classification": "complete" if groups else "not_found", "release_groups": groups}

    def search_recordings(self, title: object, artist_mbids: list[object], *, limit: int = 25,
                          track_count: int | None = None, credit_name: object = None,
                          credit_within: tuple[str, ...] = (), on_release: object = None,
                          any_words: bool = False, seconds: float | None = None) -> JsonDict:
        """Recordings titled like a local track and credited to one of ``artist_mbids`` (or,
        without them, to an artist named like ``credit_name``, or with ``credit_within`` by one of
        those names, each a phrase), with each one's credited artists and their names and the releases it is on (for
        a split name's undecided album); with ``track_count``, only on a medium of that many tracks
        and naming only its releases of that many tracks. ``on_release`` asks by a release's title instead of any
        artist (a loose track whose artist tag is wrong), ``seconds`` by a length within 3 s of it. With
        ``any_words`` a title may hold any of the first words, each also misspelt. "truncated": more were found."""
        query_title, release = _text(title), _text(on_release)
        artists = [mbid for mbid in (_valid_mbid(value) for value in artist_mbids) if mbid]
        name = _text(credit_name)
        if not query_title or not (artists or name or release or seconds):
            return {"classification": "invalid_request", "recordings": []}
        titled = _any_words(query_title) if any_words else f'"{_escape_phrase(query_title)}"'
        query_text = (f'recording:{titled} AND '
                      + ("(" + " OR ".join(f"arid:{mbid}" for mbid in artists) + ")" if artists
                         else f'release:"{_escape_phrase(release)}"' if release
                         else "artist:(" + " OR ".join(f'"{_escape_phrase(held)}"' for held in credit_within) + ")"
                         if credit_within
                         else f"dur:[{max(0, round(seconds * 1000) - 3000)} TO {round(seconds * 1000) + 3000}]" if seconds
                         else f'artist:"{_escape_phrase(name)}"'))
        if track_count:
            query_text += f" AND tracks:{int(track_count)}"
        query = urllib.parse.urlencode({"query": query_text, "fmt": "json", "limit": max(1, min(int(limit), 100))})
        payload, transport = self.get_json(f"{self.base_url}/recording/?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "recordings": [], "transport": transport}
        recordings: list[JsonDict] = []
        for raw in payload.get("recordings") or []:
            if not isinstance(raw, dict):
                continue
            recordings.append({
                "id": _valid_mbid(raw.get("id")), "title": _text(raw.get("title")),
                "artist_mbids": [mbid for mbid in (
                    _valid_mbid((credit.get("artist") or {}).get("id"))
                    for credit in raw.get("artist-credit") or [] if isinstance(credit, dict)) if mbid],
                "artist_names": [name for name in (
                    _text((credit.get("artist") or {}).get("name"))
                    for credit in raw.get("artist-credit") or [] if isinstance(credit, dict)) if name],
                "release_mbids": [mbid for mbid in (
                    _valid_mbid(release.get("id")) for release in raw.get("releases") or []
                    if isinstance(release, dict)
                    and (not track_count or _integer(release.get("track-count")) == int(track_count))) if mbid],
                # For one loose track (musicbrainz_loose_tracks): how long it is and what it was released on.
                "length": _integer(raw.get("length")),
                "releases": [{
                    "title": _text(release.get("title")), "status": _text(release.get("status")),
                    "release_group": {
                        "id": _valid_mbid(group.get("id")), "title": _text(group.get("title")),
                        "type": _text(group.get("primary-type")),
                        "secondary_types": [_text(kind) for kind in group.get("secondary-types") or []]}}
                    for release in raw.get("releases") or [] if isinstance(release, dict)
                    for group in [release.get("release-group")] if isinstance(group, dict)],
            })
        return {"classification": "complete" if recordings else "not_found", "recordings": recordings,
                **({"truncated": True} if (_integer(payload.get("count")) or 0) > len(recordings) else {})}

    def search_releases_by_barcode(self, barcode: object) -> JsonDict:
        """Releases carrying this barcode (a Discogs release's barcode leads back to MusicBrainz)."""
        digits = re.sub(r"\D", "", _text(barcode))
        if not 8 <= len(digits) <= 14:
            return {"classification": "invalid_request", "releases": []}
        query = urllib.parse.urlencode({"query": f"barcode:{digits}", "fmt": "json", "limit": 10})
        payload, transport = self.get_json(f"{self.base_url}/release/?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "releases": [], "transport": transport}
        releases = [
            {"id": _valid_mbid(raw.get("id")), "title": _text(raw.get("title")), "barcode": _text(raw.get("barcode")),
             "release_group_id": _valid_mbid((raw.get("release-group") or {}).get("id"))
             if isinstance(raw.get("release-group"), dict) else None,
             "credits": _artist_credit(raw.get("artist-credit"))}
            for raw in payload.get("releases") or []
            if isinstance(raw, dict) and _valid_mbid(raw.get("id")) and re.sub(r"\D", "", _text(raw.get("barcode"))) == digits
        ]
        return {"classification": "complete" if releases else "not_found", "releases": releases}

    def release_group_tracks(self, release_group_id: object, *, track_count: int = 0,
                             exclude: tuple[str, ...] = (), non_latin: bool = False) -> JsonDict:
        """The tracks of the release in a release group closest to ``track_count``: an
        original before its pseudo-release (a transliteration), and for an album titled in a
        non-Latin script (``non_latin``) a release in its script before a Latin edition.
        Read from the group's browse with its tracks, the one the edition choice reads.

        ``exclude`` skips releases already compared."""
        listing = self._group_releases(release_group_id)
        if listing["classification"] != "complete":
            return {**listing, "tracks": []}
        releases = listing["releases"][:MAX_GROUP_RELEASES]
        if not releases:
            return {"classification": "not_found", "tracks": []}

        def count(release: JsonDict) -> int:
            # Audio media only: the tracks of a DVD-Video beside a CD are never the album's.
            return sum(_integer(medium.get("track-count")) for medium in _album_media(release))

        remaining = [release for release in releases if _valid_mbid(release.get("id")) not in exclude]
        if not remaining:
            return {"classification": "not_found", "tracks": []}
        def latin(release: JsonDict) -> bool:
            representation = release.get("text-representation")
            return isinstance(representation, dict) and _text(representation.get("script")) == "Latn"

        best = min(remaining, key=lambda release: (
            abs(count(release) - int(track_count or 0)), _text(release.get("status")) == "Pseudo-Release",
            bool(non_latin) and latin(release), _text(release.get("date")) or "9999"))
        others = len(remaining) > 1
        release_id = _valid_mbid(best.get("id"))
        if not release_id:
            return {"classification": "invalid_response", "tracks": []}
        tracks = [
            track for medium in best.get("media") or [] if isinstance(medium, dict)
            for track in _marked_tracks([{"title": _text(track.get("title")), "length": _integer(track.get("length")),
                                          **_recording_mark(track)} for track in _audio_tracks(medium)], best, medium)
        ]
        return {"classification": "complete", "tracks": tracks, "release_id": release_id, "other_releases": others}

    def release_group_editions(self, release_group_id: object) -> JsonDict:
        """The group's releases, at most ``MAX_GROUP_RELEASES``: each one's title, date, artist
        credit and audio media with their tracks (title, length, recording). The release choice
        compares them and each decision keeps their titles."""
        listing = self._group_releases(release_group_id)
        if listing["classification"] != "complete":
            return listing
        return {"classification": "complete", "releases": [
            _group_release(release) for release in listing["releases"] if _valid_mbid(release.get("id"))
        ][:MAX_GROUP_RELEASES]}

    def _group_releases(self, release_group_id: object) -> JsonDict:
        """A group's raw releases with their media, tracks and credits: one browse of
        ``MAX_GROUP_RELEASES``, paged only when MusicBrainz shortens a page of long tracklists.
        The same URLs for every reader, so the HTTP layer answers repeats."""
        group = _valid_mbid(release_group_id)
        if not group:
            return {"classification": "invalid_request"}
        releases: list[JsonDict] = []
        listed = 0
        for _page in range(_GROUP_RELEASE_PAGES):
            query = urllib.parse.urlencode({"release-group": group, "inc": "media recordings artist-credits",
                                            "fmt": "json", "limit": MAX_GROUP_RELEASES, "offset": listed})
            payload, transport = self.get_json(f"{self.base_url}/release?{query}", self.user_agent)
            if not isinstance(payload, dict):
                return {"classification": _transport_classification(transport), "transport": transport}
            page = [release for release in payload.get("releases") or [] if isinstance(release, dict)]
            listed += len(page)
            releases.extend(page)
            if not page or listed >= min(_integer(payload.get("release-count")), MAX_GROUP_RELEASES):
                break
        return {"classification": "complete", "releases": releases}

    def browse_release_discs(self, mbid: object, *, max_pages: int = 3, page_size: int = 100) -> JsonDict:
        """An artist's releases with their discs (title, position, format, track count),
        so a local album can match one disc of a box set. The largest artists' pages take the mirror longest: one
        that runs out of time is asked again as half a page, and so are those after it."""
        normalized = _valid_mbid(mbid)
        if not normalized:
            return {"classification": "invalid_request", "releases": []}
        releases: list[JsonDict] = []
        offset, end, limit = 0, max(1, int(max_pages)) * page_size, page_size
        while offset < end:
            query = urllib.parse.urlencode({"artist": normalized, "inc": "media release-groups", "fmt": "json",
                                            "limit": limit, "offset": offset})
            payload, transport = self.get_json(f"{self.base_url}/release?{query}", self.user_agent)
            if not isinstance(payload, dict) and transport.get("status") == "timeout" and limit == page_size > 1:
                limit = page_size // 2
                continue
            if not isinstance(payload, dict):
                return {"classification": _transport_classification(transport), "releases": releases,
                        "transport": transport}
            for raw in payload.get("releases") or []:
                if not isinstance(raw, dict) or not _valid_mbid(raw.get("id")):
                    continue
                group = raw.get("release-group") if isinstance(raw.get("release-group"), dict) else {}
                releases.append({
                    "id": _valid_mbid(raw.get("id")), "title": _text(raw.get("title")),
                    "date": _text(raw.get("date")) or None,
                    "release_group_id": _valid_mbid(group.get("id")),
                    # The group's own first release, which dates the group (the release may be a reissue).
                    "release_group_first_release_date": _text(group.get("first-release-date")) or None,
                    "discs": [{"position": _integer(medium.get("position")), "title": _text(medium.get("title")),
                               "format": _text(medium.get("format")), "track_count": _integer(medium.get("track-count"))}
                              for medium in raw.get("media") or [] if isinstance(medium, dict)],
                })
            offset += limit
            if offset >= _integer(payload.get("release-count")):
                break
        return {"classification": "complete" if releases else "not_found", "releases": releases}

    def lookup_release(self, release_mbid: object) -> JsonDict:
        """One release with its release group and credited artists (a local album's
        Last.fm identifier, checked against the album's own title before it counts)."""
        normalized = _valid_mbid(release_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        query = urllib.parse.urlencode({"inc": "release-groups artist-credits media", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/release/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        group = payload.get("release-group") if isinstance(payload.get("release-group"), dict) else {}
        return {"classification": "complete", "release": {
            "id": normalized, "canonical_id": _canonical_id(payload, normalized),
            "title": _text(payload.get("title")), "date": _text(payload.get("date")) or None,
            "track_count": sum(_integer(medium.get("track-count")) for medium in payload.get("media") or []
                               if isinstance(medium, dict)),
            "release_group_id": _valid_mbid(group.get("id")),
            "release_group_title": _text(group.get("title")) or None,
            "credits": [
                {"name": _text(credit.get("name")), "artist_mbid": _valid_mbid(credit["artist"].get("id")),
                 "artist_name": _text(credit["artist"].get("name"))}
                for credit in payload.get("artist-credit") or []
                if isinstance(credit, dict) and isinstance(credit.get("artist"), dict)
                and _valid_mbid(credit["artist"].get("id"))
            ],
        }}

    def lookup_release_group(self, release_group_mbid: object, *, artist_credit: bool = False) -> JsonDict:
        """A release group's raw types, first-release date, genres and tags (each most votes
        first) and the series it is part of; with ``artist_credit``, who it is credited to."""
        normalized = _valid_mbid(release_group_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        included = "artist-credits genres tags series-rels" if artist_credit else "genres tags series-rels"
        query = urllib.parse.urlencode({"inc": included, "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/release-group/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        genres, tags = ([
            {"name": _text(vote.get("name")), "count": _integer(vote.get("count"))}
            for vote in payload.get(key) or [] if isinstance(vote, dict) and _text(vote.get("name"))
        ] for key in ("genres", "tags"))
        return {"classification": "complete", "release_group": {
            "id": normalized, "canonical_id": _canonical_id(payload, normalized),
            "title": _text(payload.get("title")),
            "primary_type": _text(payload.get("primary-type")) or None,
            "secondary_types": [_text(kind) for kind in payload.get("secondary-types") or [] if _text(kind)],
            "first_release_date": _text(payload.get("first-release-date")) or None,
            "disambiguation": _text(payload.get("disambiguation")) or None,
            "genres": sorted(genres, key=lambda genre: (-genre["count"], genre["name"].casefold())),
            "tags": sorted(tags, key=lambda tag: (-tag["count"], tag["name"].casefold())),
            "series": _series_parts(payload.get("relations")),
            **({"artist_credit": _artist_credit(payload.get("artist-credit"))} if artist_credit else {}),
        }}

    def release_group_inclusions(self, release_group_mbid: object) -> JsonDict:
        """The release groups MusicBrainz says are "included in" this one: the albums a double
        album or box set collects, each also released on its own."""
        normalized = _valid_mbid(release_group_mbid)
        if not normalized:
            return {"classification": "invalid_request", "release_groups": []}
        query = urllib.parse.urlencode({"inc": "release-group-rels", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/release-group/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "release_groups": [],
                    "transport": transport}
        groups = [relation["release_group"] for relation in payload.get("relations") or []
                  if isinstance(relation, dict) and relation.get("type") == "included in"
                  and relation.get("direction") == "backward" and isinstance(relation.get("release_group"), dict)]
        return {"classification": "complete", "release_groups": [
            {"id": _valid_mbid(group.get("id")), "title": _text(group.get("title"))}
            for group in groups if _valid_mbid(group.get("id"))]}

    def list_genres(self, *, offset: int, limit: int = 100) -> JsonDict:
        """One page of MusicBrainz's official genre list (genre/all), for the explicit genre refresh
        job. Aliases come only when the mirror includes them."""
        query = urllib.parse.urlencode({"fmt": "json", "limit": max(1, min(_integer(limit, 100), 100)),
                                        "offset": max(0, _integer(offset, 0))})
        payload, transport = self.get_json(f"{self.base_url}/genre/all?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        genres = [
            {"id": _valid_mbid(genre.get("id")), "name": _text(genre.get("name")),
             "disambiguation": _text(genre.get("disambiguation")),
             "aliases": [_text(alias.get("name")) for alias in genre.get("aliases") or []
                         if isinstance(alias, dict) and _text(alias.get("name"))]}
            for genre in payload.get("genres") or []
            if isinstance(genre, dict) and _valid_mbid(genre.get("id")) and _text(genre.get("name"))
        ]
        return {"classification": "complete", "count": _integer(payload.get("genre-count")), "genres": genres}

    def lookup_series(self, series_mbid: object) -> JsonDict:
        """How many release groups and releases MusicBrainz lists in a series, counted up to
        SERIES_SIZE_CUTOFF: a list or an award names far more albums than a real series.

        The web service has no count and no paged browse for a series' members; its lookup
        returns every one in a single payload (30 MB for the largest lists). So the response
        is counted while it streams and closed at the cutoff, never parsed or cached. An
        album's own series and number come from its release and release group lookups."""
        normalized = _valid_mbid(series_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        query = urllib.parse.urlencode({"inc": "release-group-rels release-rels", "fmt": "json"})
        count, transport = self.count_matches(f"{self.base_url}/series/{normalized}?{query}", self.user_agent,
                                              pattern=_SERIES_MEMBER, stop_at=SERIES_SIZE_CUTOFF)
        if count is None:
            return {"classification": _transport_classification(transport), "transport": transport}
        return {"classification": "complete", "series": {"id": normalized, "member_count": count}}

    def lookup_series_links(self, series_mbid: object) -> JsonDict:
        """A series' URL relationships (Wikipedia, Wikidata), for its general information."""
        normalized = _valid_mbid(series_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        query = urllib.parse.urlencode({"inc": "url-rels", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/series/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        relations = payload.get("relations")
        return {"classification": "complete", "relations": relations if isinstance(relations, list) else []}

    def original_release_id(self, release_group_mbid: object) -> JsonDict:
        """The release group's original release: the earliest dated official release
        (undated and unofficial ones only when nothing else exists), and the fewest audio
        discs any of its releases has (that many discs are the main album;
        None when MusicBrainz lists no media)."""
        group = _valid_mbid(release_group_mbid)
        if not group:
            return {"classification": "invalid_request"}
        query = urllib.parse.urlencode({"release-group": group, "inc": "media", "fmt": "json", "limit": 100})
        payload, transport = self.get_json(f"{self.base_url}/release?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        releases = [release for release in payload.get("releases") or []
                    if isinstance(release, dict) and _valid_mbid(release.get("id"))]
        if not releases:
            return {"classification": "not_found"}
        original = min(releases, key=lambda release: (
            _text(release.get("status")) != "Official", not _text(release.get("date")),
            _text(release.get("date")), _valid_mbid(release.get("id"))))
        discs = [sum(1 for medium in release["media"] if isinstance(medium, dict) and _is_audio_medium(medium))
                 for release in releases if isinstance(release.get("media"), list)]
        return {"classification": "complete", "release_id": _valid_mbid(original.get("id")),
                "fewest_discs": min((count for count in discs if count), default=None)}

    def lookup_release_tracklist(self, release_mbid: object) -> JsonDict:
        """One release's media with every track and its artist credit, for the main-album
        end, the track artists shown in place of unreadable tags and the series it is part of."""
        normalized = _valid_mbid(release_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        query = urllib.parse.urlencode({"inc": "recordings artist-credits release-groups series-rels", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/release/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        group = payload.get("release-group") if isinstance(payload.get("release-group"), dict) else {}
        media = []
        for medium in payload.get("media") or []:
            if not isinstance(medium, dict):
                continue
            # Positions count audio tracks only, as a local rip numbers them.
            tracks = _marked_tracks([_tracklist_track(index, track) for index, track in
                                     enumerate(_audio_tracks(medium), start=1)], payload, medium)
            media.append({
                "position": _integer(medium.get("position")), "title": _text(medium.get("title")) or None,
                "format": _text(medium.get("format")) or None, "track_count": len(tracks), "tracks": tracks,
            })
        return {"classification": "complete", "release": {
            "id": normalized, "canonical_id": _canonical_id(payload, normalized),
            "title": _text(payload.get("title")), "date": _text(payload.get("date")) or None,
            "country": _text(payload.get("country")) or None, "barcode": _text(payload.get("barcode")) or None,
            "status": _text(payload.get("status")) or None, "disambiguation": _text(payload.get("disambiguation")) or None,
            "release_group_id": _valid_mbid(group.get("id")),
            "artist_credit": _artist_credit(payload.get("artist-credit")), "media": media,
            "series": _series_parts(payload.get("relations")),
        }}

    def lookup_release_recording_works(self, release_mbid: object) -> JsonDict:
        """One release's audio tracks, as lookup_release_tracklist positions them, each with its recording and
        the work that recording is a cover of (None for none): the cover credit beside a track title."""
        normalized = _valid_mbid(release_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        query = urllib.parse.urlencode({"inc": "recordings recording-level-rels work-rels", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/release/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        media = [{"position": _integer(medium.get("position")), "tracks": [
            {"position": index, "title": _text(track.get("title")), "recording_id": _recording_id(track),
             "cover_of_work": _covered_work(track.get("recording"))}
            for index, track in enumerate(_audio_tracks(medium), start=1)]}
            for medium in payload.get("media") or [] if isinstance(medium, dict)]
        return {"classification": "complete", "release": {"id": normalized, "media": media}}

    def work_original_artist(self, work_mbid: object) -> JsonDict:
        """The band of a work's original recording: the earliest released recording of it that is no cover.
        Undetermined when none is dated, when another artist's recording may be as early (the same date at
        the precision given), or when the work has more recordings than WORK_RECORDING_PAGES pages. A credit
        led by the same artist ("Ironvale feat. Ada North" beside "Ironvale") is the same band, not another.

        Two more reads settle what the recordings alone cannot, each bounded:
        - a tie is the band that wrote the work: the one tied artist among its writers, or the one tied band with
          a writer among its members (one read of the work, one per tied artist, at most TIED_ARTISTS_READ);
        - a work with no original recording of its own (a translated or arranged version is its own work) takes
          the band of the one work it is a version of (one read of the work, then that work's recordings)."""
        normalized = _valid_mbid(work_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        return self._settled(normalized, self._earliest_recording_band(normalized))

    @property
    def reads_mirror(self) -> bool:
        """True when the configured source is a mirror, not musicbrainz.org itself."""
        host = (urllib.parse.urlparse(self.base_url).hostname or "").casefold()
        return bool(host) and host != "musicbrainz.org" and not host.endswith(".musicbrainz.org")

    def work_original_artist_further(self, work_mbid: object, progress: object, *,
                                     pages: int = WORK_RECORDING_PAGES) -> JsonDict:
        """The next ``pages`` of a work with more recordings than ``work_original_artist`` reads, on a configured
        mirror only. ``progress`` is what the last call answered, None at first, so a work is never begun twice.
        While pages are left the answer's ``state`` is "reading" and it carries ``progress``, as does one the
        mirror cut short. The last answer is ``work_original_artist``'s: every recording was read, or
        MIRROR_WORK_RECORDING_PAGES were and the work still has too many."""
        normalized = _valid_mbid(work_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        if not self.reads_mirror:
            return _undetermined("too_many_recordings")
        read = _recordings_read(progress)
        ended, failure = self._read_recording_pages(
            normalized, read, min(read["page"] + max(1, int(pages)), MIRROR_WORK_RECORDING_PAGES))
        if failure:
            return {**failure, "progress": read}
        if ended == "complete":
            return self._settled(normalized, _earliest_band(read))
        if ended == "short" or read["page"] >= MIRROR_WORK_RECORDING_PAGES:
            return _undetermined("too_many_recordings")
        return {"classification": "complete", "state": "reading", "progress": read}

    def _settled(self, normalized: str, found: JsonDict) -> JsonDict:
        """``found`` from the work's recordings, with the two reads that settle a tie or a version."""
        way = found.get("way")
        if found.get("classification") != "complete" or way not in {"tie", "all_covers", "none_dated"}:
            return _without_tied(found)
        relations = self._work_relations(normalized)
        if relations.get("classification") != "complete":
            return relations
        if way == "tie":
            return self._tie_settled_by_writers(found, relations["writers"])
        if len(relations["version_of"]) != 1:
            return found
        earlier = self._earliest_recording_band(relations["version_of"][0])
        if earlier.get("classification") != "complete":
            return earlier
        return _without_tied(earlier) if earlier["state"] == "found" else found

    def _earliest_recording_band(self, work: str) -> JsonDict:
        """``work_original_artist`` from the work's recordings alone, WORK_RECORDING_PAGES at most."""
        read = _recordings_read()
        ended, failure = self._read_recording_pages(work, read, WORK_RECORDING_PAGES)
        if failure:
            return failure
        return _earliest_band(read) if ended == "complete" else _undetermined("too_many_recordings")

    def _read_recording_pages(self, work: str, read: JsonDict, last: int) -> tuple[str | None, JsonDict | None]:
        """The work's recordings from ``read``'s page up to page ``last``, each page folded into ``read``. Ends
        "complete" with every recording seen, "short" on an empty page before that, None with pages left; the
        second value is a read the source did not answer."""
        while read["page"] < last:
            query = urllib.parse.urlencode({"work": work, "inc": "artist-credits work-rels", "fmt": "json",
                                            "limit": 100, "offset": read["page"] * 100})
            payload, transport = self.get_json(f"{self.base_url}/recording?{query}", self.user_agent)
            if not isinstance(payload, dict):
                return None, {"classification": _transport_classification(transport), "transport": transport}
            found = [item for item in payload.get("recordings") or [] if isinstance(item, dict)]
            _add_recordings(read, found, work)
            read["page"] += 1
            if read["seen"] >= _integer(payload.get("recording-count"), read["seen"]):
                return "complete", None
            if not found:
                return "short", None
        return None, None

    def _work_relations(self, work: str) -> JsonDict:
        """A work's writers (artists) and the works it is a version of, in one read."""
        query = urllib.parse.urlencode({"inc": "artist-rels work-rels", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/work/{work}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        relations = [relation for relation in payload.get("relations") or [] if isinstance(relation, dict)]
        writers = {_valid_mbid(relation["artist"].get("id")) for relation in relations
                   if relation.get("type") in _WRITER_RELATIONS and isinstance(relation.get("artist"), dict)}
        # "backward": this work is the later one of the two (MusicBrainz names the earlier work first).
        earlier = {_valid_mbid(relation["work"].get("id")) for relation in relations
                   if relation.get("type") in _VERSION_RELATIONS and relation.get("direction") == "backward"
                   and isinstance(relation.get("work"), dict)}
        return {"classification": "complete", "writers": writers - {None},
                "version_of": sorted(earlier - {None, work})}

    def _tie_settled_by_writers(self, tie: JsonDict, writers: set[str]) -> JsonDict:
        undetermined = _without_tied(tie)
        leads = list(dict.fromkeys(filter(None, map(_lead_artist, tie["tied"]))))
        wrote = [artist for artist in leads if artist in writers]
        if writers and not wrote and len(leads) <= TIED_ARTISTS_READ:
            for artist in leads:
                query = urllib.parse.urlencode({"inc": "artist-rels", "fmt": "json"})
                payload, transport = self.get_json(f"{self.base_url}/artist/{artist}?{query}", self.user_agent)
                if not isinstance(payload, dict):
                    return {"classification": _transport_classification(transport), "transport": transport}
                members = {_valid_mbid(relation["artist"].get("id")) for relation in payload.get("relations") or []
                           if isinstance(relation, dict) and relation.get("type") == "member of band"
                           and isinstance(relation.get("artist"), dict)}
                if members & writers:
                    wrote.append(artist)
        if len(wrote) != 1:
            return undetermined
        return _named(next(item for item in tie["tied"] if _lead_artist(item) == wrote[0])) or undetermined

    def lookup_disc_toc(self, track_seconds: list[float]) -> JsonDict:
        """Releases with a CD whose disc TOC is near one built from a disc's track lengths, in order
        (fuzzy ``discid/-?toc``: 75 frames a second, the first track at frame 150), each with its
        audio tracks per medium. For a disc whose names say nothing."""
        seconds = [float(value or 0) for value in track_seconds or []]
        if not seconds or min(seconds) <= 0:
            return {"classification": "invalid_request", "releases": []}
        offsets = [150]
        for length in seconds:
            offsets.append(offsets[-1] + round(length * 75))
        toc = "+".join(str(value) for value in (1, len(seconds), offsets[-1], *offsets[:-1]))
        query = urllib.parse.urlencode({"toc": toc, "inc": "recordings", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/discid/-?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "releases": [], "transport": transport}
        releases = [
            {"id": _valid_mbid(raw.get("id")), "title": _text(raw.get("title")), "media": [
                {"position": _integer(medium.get("position")), "tracks": [
                    {"position": index, "title": _text(track.get("title")),
                     "length": _integer(track.get("length")) or None}
                    for index, track in enumerate(_audio_tracks(medium), start=1)]}
                for medium in raw.get("media") or [] if isinstance(medium, dict)]}
            for raw in payload.get("releases") or [] if isinstance(raw, dict) and _valid_mbid(raw.get("id"))]
        return {"classification": "complete" if releases else "not_found", "releases": releases}

    def lookup_release_discogs_id(self, release_mbid: object) -> JsonDict:
        """The Discogs release a MusicBrainz release links to, for its tracklist headings (S8)."""
        normalized = _valid_mbid(release_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        query = urllib.parse.urlencode({"inc": "url-rels", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/release/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        return {"classification": "complete",
                "discogs_release_id": discogs_link_id(payload.get("relations"), "release")}

    def lookup_discogs_release_link(self, discogs_release_id: object) -> JsonDict:
        """The MusicBrainz releases a Discogs release's page is related to (its current "discogs" URL
        relations), MusicBrainz's order; ``not_found`` when MusicBrainz links none (0446)."""
        release_id = _integer(discogs_release_id)
        if release_id <= 0:
            return {"classification": "invalid_request", "release_mbids": []}
        query = urllib.parse.urlencode({"resource": f"https://www.discogs.com/release/{release_id}",
                                        "inc": "release-rels", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/url?{query}", self.user_agent)
        if not isinstance(payload, dict):
            classification = _transport_classification(transport)
            return {"classification": classification, "release_mbids": [],
                    **({} if classification == "not_found" else {"transport": transport})}
        mbids = []
        for relation in payload.get("relations") or []:
            if isinstance(relation, dict) and relation.get("type") == "discogs" and not relation.get("ended") \
                    and relation.get("target-type") == "release" and isinstance(relation.get("release"), dict):
                mbid = _valid_mbid(relation["release"].get("id"))
                if mbid and mbid not in mbids:
                    mbids.append(mbid)
        return {"classification": "complete" if mbids else "not_found", "release_mbids": mbids}

    def lookup_release_transliteration(self, release_mbid: object) -> JsonDict:
        """The Latin pseudo-release holding a release's transliterated tracklist (S7), or None,
        the release's MusicBrainz language ("jpn"; "" when it gives none) and, for a
        pseudo-release, the releases whose tracklist it translates (``translates``)."""
        normalized = _valid_mbid(release_mbid)
        if not normalized:
            return {"classification": "invalid_request"}
        query = urllib.parse.urlencode({"inc": "release-rels", "fmt": "json"})
        payload, transport = self.get_json(f"{self.base_url}/release/{normalized}?{query}", self.user_agent)
        if not isinstance(payload, dict):
            return {"classification": _transport_classification(transport), "transport": transport}
        representation = payload.get("text-representation")
        language = _text(representation.get("language")) if isinstance(representation, dict) else ""
        translates = sorted({_valid_mbid(relation["release"].get("id"))
                             for relation in payload.get("relations") or []
                             if isinstance(relation, dict) and relation.get("type") == "transl-tracklisting"
                             and relation.get("direction") == "backward" and isinstance(relation.get("release"), dict)
                             and _valid_mbid(relation["release"].get("id"))})
        return {"classification": "complete", "transliteration_mbid": latin_transliteration_id(payload),
                "language": language if re.fullmatch(r"[a-z]{3}", language) else "", "translates": translates}

    def search_artists(self, name: object, *, phrase: bool = True, fuzzy: bool = False,
                       max_pages: int | None = None) -> JsonDict:
        """Search by exact phrase, with ``phrase=False`` by escaped plain terms, or with ``fuzzy`` by its words, each
        also misspelt.

        The phrase query misses names whose punctuation or spacing differs from
        MusicBrainz ("A.A.Williams"); the plain query ranks those first.
        """
        query_name = _text(name)
        if not query_name:
            return {"classification": "invalid_request", "candidates": [], "truncated": False}
        query_text = _any_words(query_name) if fuzzy else (
            f'artist:"{query_name}"' if phrase else _plain_artist_query(query_name))
        page_limit = self.max_search_pages if max_pages is None else max(1, min(max_pages, self.max_search_pages))
        candidates: dict[str, JsonDict] = {}
        advertised_count = 0
        pages_completed = 0
        for page in range(page_limit):
            offset = page * self.search_page_size
            query = urllib.parse.urlencode({
                "query": query_text,
                "fmt": "json",
                "limit": self.search_page_size,
                "offset": offset,
            })
            payload, transport = self.get_json(f"{self.base_url}/artist/?{query}", self.user_agent)
            if not isinstance(payload, dict):
                ordered_partial = sorted(
                    candidates.values(),
                    key=lambda item: (-int(item["score"]), str(item["mbid"])),
                )
                return {
                    "classification": _transport_classification(transport),
                    "candidates": ordered_partial[:self.max_candidates],
                    "truncated": True,
                    "transport": transport,
                }
            pages_completed += 1
            try:
                advertised_count = max(advertised_count, int(payload.get("count") or 0))
            except (TypeError, ValueError):
                pass
            artists = payload.get("artists")
            if not isinstance(artists, list):
                return {
                    "classification": "invalid_response",
                    "candidates": [],
                    "truncated": False,
                    "transport": transport,
                }
            for raw_artist in artists:
                candidate = _candidate(raw_artist)
                if candidate is not None:
                    mbid = str(candidate["mbid"])
                    existing = candidates.get(mbid)
                    if existing is None or int(candidate["score"]) > int(existing["score"]):
                        candidates[mbid] = candidate
            if (offset + self.search_page_size) >= advertised_count:
                break
        ordered = sorted(candidates.values(), key=lambda item: (-int(item["score"]), str(item["mbid"])))
        capacity = pages_completed * self.search_page_size
        truncated = advertised_count > capacity or len(ordered) > self.max_candidates
        return {
            "classification": "complete" if ordered else "not_found",
            "candidates": ordered[:self.max_candidates],
            "truncated": truncated,
        }
