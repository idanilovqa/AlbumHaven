"""The MusicBrainz releases suggested for an album that is matched with none, each held against the album's own files: the
evidence for it, its tracks beside theirs, and what is different, the titles or the order, never both.

The matcher stores the suggestions (0427), the lookups the releases (0190). One keyed read; where nothing is suggested,
nothing more is read. Nobody is asked and nothing is written.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from music_app.services.album_connected_resources import track_milliseconds
from music_app.services.album_one_copy_postgres import read_one_copy_now
from music_app.services.album_page_match import TRACK_LIMIT
from music_app.services.country_names import COUNTRY_NAMES
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.music_sites import page_badge
from music_app.services.musicbrainz_correction_kinds import credited_album_artist
from music_app.services.musicbrainz_evidence import fold
from music_app.services.musicbrainz_one_file import release_tracks
from music_app.services.musicbrainz_track_order import (
    lengths_agree, lengths_agree_in_place, pair_tracks, same_track_title)
from music_app.services.postgres_connections import pooled_connection
from music_app.services.release_suggestion_rule import agreeing_songs, songs_support

RENAME, REORDER = "rename", "reorder"
# Of a release group's stored editions the ones compared: those nearest to the album's number of tracks.
EDITIONS_READ, EDITIONS_COMPARED = 10, 5
_SUGGESTED_SQL = f"""
    select suggestions.release_group_mbid::text as release_group_mbid, groups.title, left(groups.first_release_date, 4) as year,
           groups.artist_credit, suggestions.tracks_agree, suggestions.track_count,
           (select coalesce(jsonb_agg(to_jsonb(edition)), '[]'::jsonb) from (
              select releases.mbid::text as mbid, releases.title, releases.release_date, releases.artist_credit, releases.media,
                     releases.country, releases.disambiguation
              from integration.musicbrainz_releases releases
              where releases.release_group_mbid = suggestions.release_group_mbid
              order by releases.release_date nulls last, releases.mbid
              limit {EDITIONS_READ}) edition) as editions
    from library.local_album_musicbrainz_release_suggestions suggestions
    join integration.musicbrainz_release_groups groups on groups.mbid = suggestions.release_group_mbid
    where suggestions.library_id = %(library_id)s and suggestions.album_key = %(album_key)s
    order by suggestions.rank
"""
# The other sources that may list the album as its files have it: its Discogs release, and the web pages that proved it.
# Text the library owner pasted is their own word.
_OTHER_SOURCES_SQL = f"""
    select discogs.id as discogs_release_id, discogs.tracks as discogs_tracks,
           (select coalesce(jsonb_agg(to_jsonb(page)), '[]'::jsonb) from (
              select pages.url, pages.site, pages.tracks from library.web_release_pages pages
              where pages.library_id = albums.library_id and pages.album_key = albums.album_key and pages.rejected_at is null
                and pages.proves_album and pages.added_by is distinct from 'pasted'
                and jsonb_array_length(pages.tracks) = %(track_count)s
              order by pages.id limit 5) page) as pages
    from library.local_albums albums
    left join integration.discogs_releases discogs on discogs.id = {discogs_release_id_sql("albums")}
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""
Track = Mapping[str, object]


def compare(files: Sequence[Track], media: object) -> dict[str, object]:
    """``files`` (one copy's, in order) beside a release's tracks: ``{finding, paired, lengths, rows}``.

    ``finding``: RENAME where every length agrees in place and titles differ, REORDER where the songs stand in another
    order and every length is known, None for anything else. ``lengths``: how many pairs last as long. A row: ``{key, position, title, seconds,
    remote_title, remote_seconds, change}``; ``change`` is what the finding proposes for it, ``{field, old, new}``. The
    release's tracks no file holds come last, without a title of the album's."""
    files, remote = list(files), release_tracks(media)
    listed = {(track["disc_number"], track["track_number"]): track for track in remote}
    pairing = pair_tracks(files, {"media": media})
    places = {item["local_track_id"]: (int(item["release_disc"]), int(item["release_position"])) for item in pairing["pairing"]}
    finding = None
    if pairing["quality"] == "reordered" and all(item["length_delta_s"] is not None for item in pairing["pairing"]):
        finding = REORDER
    elif lengths_agree_in_place(files, [{"length": track["length_ms"]} for track in remote]):
        places = {file["id"]: place for file, place in zip(files, listed)}
        if any(_text(file.get("title")) != _text(track["title"]) for file, track in zip(files, remote)):
            finding = RENAME
    several = len({file.get("disc_number") or 1 for file in files}) > 1 or len({disc for disc, _number in places.values()}) > 1

    def place(disc: object, number: object) -> str:
        return f"{disc or 1}-{number}" if several else str(number)

    rows, lengths = [], 0
    for file in files:
        track = listed.get(places.get(file["id"]))
        seconds, remote_seconds = float(file.get("duration_seconds") or 0), track["length_ms"] / 1000 if track else 0
        lengths += bool(seconds and remote_seconds and lengths_agree(seconds, remote_seconds))
        own, change = place(file.get("disc_number"), file.get("track_number") or ""), None
        if track and finding == RENAME and _text(file.get("title")) != _text(track["title"]):
            change = {"field": "title", "old": file.get("title") or "", "new": track["title"]}
        elif track and finding == REORDER and own != (new := place(track["disc_number"], track["track_number"])):
            change = {"field": "position", "old": own, "new": new}
        rows.append({"key": f"file-{file['id']}", "position": own, "title": file.get("title") or "", "seconds": seconds or None,
                     "remote_title": track["title"] if track else None, "remote_seconds": remote_seconds or None, "change": change})
    held = set(places.values())
    rows += [{"key": f"release-{disc}-{number}", "position": place(disc, number), "title": None, "seconds": None,
              "remote_title": track["title"], "remote_seconds": track["length_ms"] / 1000 or None, "change": None}
             for (disc, number), track in listed.items() if (disc, number) not in held]
    return {"finding": finding, "paired": len(places), "lengths": lengths, "rows": rows}


def matches_of(rows: Sequence[Mapping[str, object]], files: Sequence[Track], *, artist: object, year: object) -> list[dict[str, object]]:
    """``_SUGGESTED_SQL``'s rows as the detail lists them, best first: ``[{reference, url, release_mbid, title, artist, year,
    edition, track_count, evidence, comparison}]``. Only what has the album's songs (``songs_support``) is one. Of a release group
    each edition that holds as many of them as its best one is listed, for the reader to choose; ``edition`` tells them
    apart. A group none of whose stored editions fits is named by its own page, without a ``comparison``."""
    found = []
    for row in rows:
        editions = _fitting_editions(row, files)
        if not editions and songs_support(row["tracks_agree"], row["track_count"]):
            editions = [(None, None)]
        found += [_match(row, release, comparison, files, artist=artist, year=year) for release, comparison in editions]
    return found


def _match(row: Mapping[str, object], release: Mapping[str, object] | None, comparison: dict[str, object] | None, files: Sequence[Track], *,
           artist: object, year: object) -> dict[str, object]:
    release = release or {}
    credit = credited_album_artist(list(release.get("artist_credit") or row["artist_credit"] or []))
    released = str(release.get("release_date") or "")[:4] or row["year"]
    kind, mbid = ("release", release["mbid"]) if release else ("release-group", row["release_group_mbid"])
    url = f"https://musicbrainz.org/{kind}/{mbid}"
    evidence = [_songs_evidence(row, files, comparison), "Artist" if credit and fold(credit) == fold(artist) else "",
                "Year" if released and str(year or "") in (released, row["year"]) else ""]
    return {"reference": url, "url": url, "release_mbid": mbid if release else None, "title": release.get("title") or row["title"],
            "artist": credit, "year": released or None, "edition": _edition_facts(release),
            "track_count": len(release_tracks(release["media"])) if release else None,
            "evidence": [chip for chip in evidence if chip], "comparison": comparison}


def _edition_facts(release: Mapping[str, object]) -> list[str]:
    """What tells one edition of an album from another: its country, its formats and MusicBrainz' own note."""
    country = str(release.get("country") or "")
    formats = dict.fromkeys(str(medium.get("format") or "") for medium in release.get("media") or [])
    return [fact for fact in (COUNTRY_NAMES.get(country, country), " + ".join(filter(None, formats)), release.get("disambiguation")) if fact]


def titles_proven_by(files: Sequence[Track], comparison: Mapping[str, object], sources: Mapping[str, object]) -> dict[str, object] | None:
    """The other source (``_OTHER_SOURCES_SQL``'s row) that lists these songs in this order under the files' own titles where
    MusicBrainz has others, ``{site, url}``. None where no source does: then MusicBrainz is not known to be wrong."""
    lists = [(f"https://www.discogs.com/release/{sources['discogs_release_id']}", "discogs.com", sources.get("discogs_tracks"))] \
        if sources.get("discogs_release_id") else []
    lists += [(page["url"], page["site"], page["tracks"]) for page in sources.get("pages") or []]
    renamed = {row["key"] for row in comparison["rows"] if row["change"]}
    for url, site, listed in lists:
        tracks = [{"title": str(track.get("title") or ""), "length": track_milliseconds(track.get("length"))} for track in listed or []]
        if len(tracks) != len(files) or not all(
                _text(file.get("title")) == _text(track["title"]) if f"file-{file['id']}" in renamed
                else same_track_title(file.get("title"), track["title"]) for file, track in zip(files, tracks)):
            continue
        if any(track["length"] for track in tracks) and not lengths_agree_in_place(list(files), tracks):
            continue
        return {"site": page_badge(str(site))["site"], "url": url}
    return None


class SuggestedMatches:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] = pooled_connection) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for suggested matches.")
        self._connect = connect

    def list(self, *, library_id: int, album_key: str, artist: object, year: object) -> list[dict[str, object]]:
        """``matches_of`` the album, each with ``titles_proven_by``."""
        album = {"library_id": library_id, "album_key": album_key}
        with self._connect(self._database_url) as connection:
            rows = connection.execute(_SUGGESTED_SQL, album).fetchall()
            if not rows:
                return []
            files = (read_one_copy_now(connection, library_id, album_key) or {"tracks": []})["tracks"]
            matches = matches_of(rows, files, artist=artist, year=year)
            sources = connection.execute(_OTHER_SOURCES_SQL, {**album, "track_count": len(files)}).fetchone() \
                if any(_finding(match) == RENAME for match in matches) else None
        return [{**match, "titles_proven_by": titles_proven_by(files, match["comparison"], sources)
                 if sources and _finding(match) == RENAME else None} for match in matches]


def _fitting_editions(row: Mapping[str, object], files: Sequence[Track]) -> list[tuple[Mapping[str, object], dict[str, object]]]:
    """The group's stored editions that hold the most of the files, each with its comparison, the nearest first."""
    def apart(edition: Mapping[str, object]) -> int:
        return abs(len(release_tracks(edition["media"])) - len(files))

    if not files or len(files) > TRACK_LIMIT:
        return []
    editions = [edition for edition in row["editions"] or [] if 0 < len(release_tracks(edition["media"])) <= TRACK_LIMIT]
    compared = [(edition, compare(files, edition["media"])) for edition in sorted(editions, key=apart)[:EDITIONS_COMPARED]
                if _supports(files, edition["media"])]
    most = max((comparison["paired"] for _edition, comparison in compared), default=0)
    return sorted((found for found in compared if found[1]["paired"] == most),
                  key=lambda found: (-found[1]["lengths"], found[1]["finding"] is not None, apart(found[0])))


def _supports(files: Sequence[Track], media: object) -> bool:
    found = agreeing_songs(files, [{"title": track["title"], "length": track["length_ms"]} for track in release_tracks(media)])
    return songs_support(found["agreeing"], found["files"])


def _songs_evidence(row: Mapping[str, object], files: Sequence[Track], comparison: Mapping[str, object] | None) -> str:
    if comparison and comparison["lengths"]:
        return _of(comparison["lengths"], len(files), "length")
    return _of(comparison["paired"], len(files), "track") if comparison else _of(row["tracks_agree"], row["track_count"], "track")


def _of(agreeing: object, count: object, noun: str) -> str:
    count, agreeing = int(count or 0), int(agreeing or 0)
    if not agreeing:
        return ""
    return f"All {count} {noun}s" if agreeing == count > 1 else f"{agreeing} of {count} {noun}{'' if count == 1 else 's'}"


def _finding(match: Mapping[str, object]) -> object:
    return (match["comparison"] or {}).get("finding")


def _text(title: object) -> str:
    return " ".join(str(title or "").split()).casefold()


__all__ = ["RENAME", "REORDER", "SuggestedMatches", "compare", "matches_of", "titles_proven_by"]
