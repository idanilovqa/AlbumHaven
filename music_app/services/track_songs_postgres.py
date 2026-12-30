"""Song pages, and the album details' sections and English titles (Delivery 5).

A song is a work; a recording is one performance of it; a track is that recording on one album. A page is
read for one local track by keyed statements whose number never depends on the library: the track and its
recording, its works, the local tracks of those works, and what MusicBrainz lists elsewhere. Every list is cut
to ``LIST_LIMIT`` with its full count. Nothing here asks a provider.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _connect,
    _row_mapping,
    _transaction,
)
from music_app.services.musicbrainz_track_order import same_track_title
from music_app.services.title_languages import is_excluded
from music_app.services.track_identity import version_words
from music_app.services.tracklist_sections import local_disc_number, untagged_disc

LIST_LIMIT = 100
OTHER_TRACKS_SECTION = "Other tracks"
_LIVE = re.compile(r"\blive\b", re.IGNORECASE)
_DEMO = re.compile(r"\b(?:demo|rehearsal|outtake)\b", re.IGNORECASE)
_REMIX = re.compile(r"\bremix\b", re.IGNORECASE)

# The machine translation of the title ``{title}`` of ``{of}`` (migration 0566), read by its key.
_MACHINE_TITLE_JOIN = """left join library.title_translations machine on machine.library_id = {of}.library_id
        and machine.title_key = md5(btrim({title})) and machine.state = 'translated'"""
# The tracks of the album ``%(album_id)s``, read once for every column of Album Details' statement that needs them.
ALBUM_TRACKS_CTE = """
        album_tracks as materialized (
          select tracks.id, tracks.library_id, tracks.disc_number, tracks.track_number, tracks.corrected_artist,
                 coalesce(tracks.corrected_title, tracks.title) as shown_title
          from library.local_tracks tracks where tracks.album_id = %(album_id)s
        )"""
# Album Details' columns (``_album_musicbrainz_detail``), beside ``ALBUM_TRACKS_CTE``: the tracks with a section or an
# English title, the second from MusicBrainz or else a machine's; and the machine's English title of the album.
ALBUM_SONGS_COLUMN = f"""(
      select jsonb_agg(jsonb_build_object(
               'disc_number', tracks.disc_number, 'track_number', tracks.track_number,
               'section', identity.work_section, 'translated_title', identity.translated_title,
               'machine_title', machine.english)
             order by tracks.disc_number, tracks.track_number, tracks.id)
             filter (where identity.work_section is not null or identity.translated_title is not null
                     or machine.english is not null)
      from album_tracks tracks
      left join library.local_track_identities identity on identity.track_id = tracks.id
      {_MACHINE_TITLE_JOIN.format(of="tracks", title="tracks.shown_title")}
        and identity.translated_title is null)"""
ALBUM_MACHINE_TITLE_COLUMN = """(
      select jsonb_build_object('english', machine.english) from library.title_translations machine
      where machine.library_id = album.library_id and machine.state = 'translated'
        and machine.title_key = md5(btrim(coalesce(album.corrected_title, album.title))))"""

# For ``title_languages.hide_excluded_translations``: nothing while no language is left out. ``decisions`` names the
# album's release decision where the statement has read it already.
TITLE_LANGUAGES_SQL = """(
      select jsonb_build_object('excluded', jsonb_agg(excluded.language), 'release', (
               select release.language from {decisions} decision
               join integration.musicbrainz_release_transliterations release on release.release_mbid = decision.release_mbid
               where decision.library_id = {album}.library_id and decision.album_key = {album}.album_key
                 and decision.state = 'release'))
      from library.title_translation_excluded_languages excluded where excluded.library_id = {library}
      having count(*) > 0)"""
TITLE_LANGUAGES_COLUMN = TITLE_LANGUAGES_SQL.format(
    album="album", library="album.library_id", decisions="album_decision")


def with_work_sections(sections: list[dict[str, object]], songs: object, rows: object) -> list[dict[str, object]]:
    """The album's sections with its works' over them: a disc whose tracks belong to larger works is headed by
    those works, any other disc keeps the headings it has (the release's, else Discogs'). A section is named by its
    track's tags, and follows the order the album shows its tracks in (``display_track_number``)."""
    songs = [song for song in songs or [] if song.get("section")] if isinstance(songs, list) else []
    if not songs:
        return sections
    rows = [row for row in rows or [] if isinstance(row, Mapping)]
    untagged = untagged_disc(row.get("disc_number") for row in rows)
    named = {(local_disc_number(song["disc_number"], untagged), int(song["track_number"] or 0)): song["section"]
             for song in songs}
    discs = {disc for disc, _number in named}
    kept = [item for item in sections if item.get("path") or int(item.get("disc_number") or 0) not in discs]
    places = sorted({(_number(row.get("display_disc_number")) or disc, _number(row.get("display_track_number")) or number,
                      disc, number)
                     for row in rows for disc, number in [(local_disc_number(row.get("disc_number"), untagged),
                                                           _number(row.get("track_number")))]})
    found, started = [], set()
    for shown_disc, _shown_number, disc, number in places:
        section = named.get((disc, number))
        if section:
            started.add(shown_disc)
        elif shown_disc not in started:
            continue
        # A song after a symphony is no movement of it.
        found.append({"disc_number": disc, "track_number": number, "section": section or OTHER_TRACKS_SECTION})
    return [*kept, *found]


def apply_english_titles(album: dict[str, object] | None, songs: object,
                         machine_title: object = None) -> dict[str, object] | None:
    """MusicBrainz's English name of each track's work, or else a machine's translation marked as one, under a title
    no edition's translation names already; and the machine's translation of the album's own title."""
    if album and machine_title:
        album["title_machine_translation"] = str(machine_title)
    named = [song for song in songs or [] if song.get("translated_title") or song.get("machine_title")] \
        if isinstance(songs, list) else []
    rows = [row for row in (album or {}).get("track_rows") or [] if isinstance(row, dict)]
    if not named or not rows:
        return album
    untagged = untagged_disc(row.get("disc_number") for row in rows)

    def place(item: Mapping[str, object]) -> tuple[int, int]:
        return local_disc_number(item.get("disc_number"), untagged), _number(item.get("track_number"))

    places = [place(row) for row in rows]
    english = {place(song): song for song in named}
    for row, at in zip(rows, places):
        # Two files at one place: the title belongs to one of them, unknown which.
        if (song := english.get(at)) and not row.get("title_translation") and places.count(at) == 1:
            row["title_translation"] = str(song.get("translated_title") or song["machine_title"])
            if not song.get("translated_title"):
                row["title_translation_machine"] = True
    return album


def _number(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def version_kind(*, attributes: object, title: object, disambiguation: object, release_types: object) -> str:
    """"live", "demo", "remix" or "studio": what MusicBrainz says of the performance, then its title's version words, then the
    type of the release group it is on."""
    attributes = set(attributes or [])
    names = f"{version_words(title)} {disambiguation or ''}"
    types = {str(value).casefold() for value in release_types or []}
    if "live" in attributes or _LIVE.search(names):
        return "live"
    if "demo" in attributes or _DEMO.search(names):
        return "demo"
    if _REMIX.search(names):
        return "remix"
    return "live" if "live" in types else "demo" if "demo" in types else "studio"


class SongPagesPostgresRepository:
    def __init__(self, config, *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for song pages.")
        self._connect = connect or _connect

    def read(self, track_id: int, song: int | None = None) -> dict[str, object] | None:
        """One local track's song page, or that of the ``song``-th song inside its file; None when the library has
        no such track or song."""
        with self._connect(self._database_url) as connection:
            def rows(sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
                return [_row_mapping(row) for row in connection.execute(sql, params).fetchall()]

            tracks = rows(_TRACK_SQL, {"track_id": track_id})
            if not tracks:
                return None
            track = {**tracks[0], "song": song}
            languages = track["title_languages"] or {}
            excluded = set(languages.get("excluded") or [])
            if is_excluded(track["title"], excluded, languages.get("release")):
                track.update(translated_title=None, machine_title=None)
            in_files = album_songs(connection, track["album_id"]) if track["album_id"] is not None else []
            own = next((row for row in in_files if row["track_id"] == track_id and row["song"] == song), None)
            if song is not None:
                named = rows(_RECORDING_SQL, {"recording": own["recording_mbid"]}) if own else []
                if not named:
                    return None
                track.update(named[0], title=own["title"], state="matched", reason=None, decision_source="automatic",
                             translated_title=None, machine_title=None)
            track["start_seconds"] = own["start_seconds"] if own else None
            track["file_songs"] = [row for row in in_files if row["track_id"] == track_id and row["song"] is not None]
            recording = track["recording_mbid"]
            works = rows(_WORKS_SQL, {"recording": recording, "library_id": track["library_id"]}) if recording else []
            work_ids = [work["mbid"] for work in works]
            for work in works:
                if is_excluded(work["title"], excluded, (work["languages"] or [None])[0]):
                    work["english_title"] = None
            params = {"recording": recording, "works": work_ids, "library_id": track["library_id"],
                      "artist": track["artist_mbid"], "limit": LIST_LIMIT}
            versions = rows(_VERSIONS_SQL, params) if recording else []
            related = rows(_RELATED_WORKS_SQL, params) if work_ids else []
            covers = rows(_COVERS_SQL, params) if work_ids else []
            releases = rows(_RELEASES_SQL, params) if recording else []
            recordings = rows(_RECORDING_RELATIONS_SQL, params) if recording else []
            listed = rows(_RELEASE_TRACKS_SQL, {"release": track["identity_release"]}) \
                if not recording and song is None and track["identity_release"] else []
        return _page(track, works, versions, related, covers, releases, recordings,
                     recording_candidates(track, listed))

    def request_details(self, *, track_id: int, now: datetime, song: int | None = None) -> bool:
        """What an open page lacks is asked for next: its works' details and its recording's releases."""
        params = {"track_id": track_id, "song": song, "now": _aware_utc(now)}
        with self._connect(self._database_url) as connection, _transaction(connection):
            asked = connection.execute(_REQUEST_WORKS_SQL, params).rowcount or 0
            return bool(asked + (connection.execute(_REQUEST_RELEASES_SQL, params).rowcount or 0))


def album_songs(connection: Any, album_id: object) -> list[dict[str, object]]:
    """The album's songs that share a file with other songs, each with where it starts in that file: the songs of an
    active CUE sheet (tracks of their own: ``song`` is None), else the songs worked out inside a file that holds
    several of its release's tracks (``song``: its number in the file of ``track_id``).

    THE PLACE TO SWAP: whoever needs an album's songs and starts asks here. When Delivery 2's reader names the songs
    of such files itself, its rows replace ``library.local_track_file_songs`` behind this function
    (``track_identity.file_songs`` fills them today)."""
    return [_row_mapping(row) for row in connection.execute(_SONGS_IN_FILES_SQL, {"album_id": album_id}).fetchall()]


def same_recording(connection: Any, first_track_id: int, second_track_id: int, *, first_song: int | None = None,
                   second_song: int | None = None) -> str:
    """Whether two local tracks are one MusicBrainz recording: "same", "different", or "unknown" when either has no
    decided recording. ``*_song`` names a song inside a track's file (an album kept as one file) by its number
    there. One statement, two reads by key; the caller answers for the tracks being of its own library."""
    row = _row_mapping(connection.execute(_SAME_RECORDING_SQL, {
        "first": first_track_id, "first_song": first_song, "second": second_track_id,
        "second_song": second_song}).fetchone())
    if not row["first"] or not row["second"]:
        return "unknown"
    return "same" if row["first"] == row["second"] else "different"


def inferred_work_links(config, *, after: tuple[str, str] | None = None, limit: int = 100,
                        connect: Callable[[str], Any] | None = None) -> dict[str, object]:
    """The work links MusicBrainz lacks, for contribution drafts (Delivery 8 reads them only through here).

    ``{"items": [...], "next": (title key, recording MBID) | None}``, in the order of the recordings' MBIDs (the
    key the links are stored by, so a page costs its own rows); pass ``next`` back as ``after``. Each item names the recording and the work it is inferred to be a recording of, on what basis
    (``same_artist``, ``same_title``, ``length_agrees``), one recording already linked to that work as evidence
    with how many there are, and the keys of the local albums holding it. An item leaves by itself once
    MusicBrainz has the link."""
    limit = max(1, min(int(limit), 500))
    with (connect or _connect)(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
        found = [_row_mapping(row) for row in connection.execute(_INFERRED_SQL, {
            "limit": limit + 1, "after_mbid": after[1] if after else None}).fetchall()]
    items = [{**{key: row[key] for key in (
        "recording_mbid", "recording_title", "artist_credit", "artist_mbid", "length_ms", "work_mbid", "work_title",
        "basis", "evidence_recording_mbid", "evidence_count", "album_keys")},
        "recording_url": f"https://musicbrainz.org/recording/{row['recording_mbid']}",
        "work_url": f"https://musicbrainz.org/work/{row['work_mbid']}"} for row in found[:limit]]
    last = found[limit - 1] if len(found) > limit else None
    return {"items": items, "next": (last["title_key"], last["recording_mbid"]) if last else None}


# Recordings offered for a track without one.
CANDIDATE_LIMIT = 5
# As far as a titled track may be from its recording (owner rule, 2026-12-23).
CANDIDATE_LENGTH_GAP_SECONDS = 15


def recording_candidates(track: Mapping[str, object], release_tracks: Iterable[Mapping[str, object]],
                         ) -> list[dict[str, object]]:
    """The recordings of the album's release a reviewer may pick for a track without one: the one at the file's
    place, and those whose title or length agrees with the file, the best agreement first. Provider data only."""
    place = (track.get("release_disc"), track.get("release_position"))
    seconds, ranked = float(track.get("duration_seconds") or 0), []
    for row in release_tracks:
        at_place = (row["medium_position"], row["track_position"]) == place
        titled = any(same_track_title(track.get(name), row["title"]) for name in ("title", "file_title"))
        gap = abs(seconds - float(row["length_ms"]) / 1000) if seconds and row.get("length_ms") else None
        timed = gap is not None and gap <= CANDIDATE_LENGTH_GAP_SECONDS
        if at_place or titled or timed:
            ranked.append(((not (titled and timed), not at_place, not titled, gap if gap is not None else 1e9,
                            row["medium_position"], row["track_position"]), row))
    return [{"mbid": row["recording_mbid"], "title": row["title"], "artist_credit": row.get("artist_credit") or "",
             "disc": row["medium_position"], "position": row["track_position"],
             "duration_seconds": _seconds(row["length_ms"] / 1000 if row.get("length_ms") else None),
             "url": f"https://musicbrainz.org/recording/{row['recording_mbid']}"}
            for _rank, row in sorted(ranked, key=lambda item: item[0])[:CANDIDATE_LIMIT]]


def _page(track, works, versions, related, covers, releases, recordings, candidates=()) -> dict[str, object]:
    def total(rows: list[dict[str, object]]) -> int:
        return int(rows[0]["total"]) if rows else 0

    recording = {
        "mbid": track["recording_mbid"], "title": track["recording_title"], "artist_credit": track["artist_credit"],
        "length_ms": track["length_ms"], "disambiguation": track["disambiguation"],
        "url": f"https://musicbrainz.org/recording/{track['recording_mbid']}"} if track["recording_mbid"] else None
    return {
        "track": {"track_id": track["track_id"], "title": track["title"], "artist": track["artist_name"],
                  "album_key": track["album_key"], "album_title": track["album_title"],
                  "track_number": track["track_number"],
                  "translated_title": track["translated_title"],
                  "machine_title": None if track["translated_title"] else track["machine_title"], "song": track["song"],
                  "start_seconds": _seconds(track["start_seconds"])},
        # The songs inside this track's file, where it holds several: each opens its own page.
        "file_songs": [{"song": row["song"], "title": row["title"], "start_seconds": _seconds(row["start_seconds"]),
                        "duration_seconds": _seconds(row["seconds"])} for row in track["file_songs"]],
        "state": track["state"] or "pending", "reason": track["reason"],
        "decision_source": track["decision_source"], "recording": recording,
        # For a track without a recording: what its album's release has for it, to pick from.
        "candidates": list(candidates),
        "works": [{**{key: work[key] for key in ("mbid", "title", "type", "disambiguation", "english_title",
                                                 "languages", "attributes", "inferred", "credits")},
                   "url": f"https://musicbrainz.org/work/{work['mbid']}"} for work in works],
        "versions": [_version(row, track) for row in versions], "version_count": total(versions),
        "related_works": [{key: row[key] for key in ("mbid", "title", "relation", "direction", "position", "track_id")}
                          | {"url": f"https://musicbrainz.org/work/{row['mbid']}"} for row in related],
        "covers": [{key: row[key] for key in ("mbid", "title", "artist_credit", "date", "track_id")}
                   | {"url": f"https://musicbrainz.org/recording/{row['mbid']}"} for row in covers],
        "cover_count": total(covers),
        "releases": [{key: row[key] for key in ("mbid", "title", "artist_credit", "date", "country", "type", "local")}
                     | {"url": f"https://musicbrainz.org/release/{row['mbid']}"} for row in releases],
        "release_count": int(track["release_count"] or total(releases)),
        "recording_relations": [{key: row[key] for key in ("mbid", "title", "artist_credit", "relation", "direction",
                                                           "year", "release_title", "video")}
                                | {"url": f"https://musicbrainz.org/recording/{row['mbid']}"} for row in recordings],
        # The Edits Queue compares only albums whose release is decided.
        "tags_proposable": bool(recording) and bool(track["release_decided"]) and track["song"] is None,
        # MusicBrainz was not asked yet about something this page shows.
        "details_pending": bool(recording) and (track["releases_checked_at"] is None
                                                or any(not work["details_read"] for work in works)),
    }


def _seconds(value: object) -> float | None:
    return float(value) if value is not None else None


def _version(row: Mapping[str, object], track: Mapping[str, object]) -> dict[str, object]:
    return {
        "track_id": row["track_id"], "song": row["song"], "start_seconds": _seconds(row["start_seconds"]),
        "title": row["title"], "artist": row["artist_name"],
        "album_key": row["album_key"], "album_title": row["album_title"],
        # Leaves the server as the cover's opaque reference (cover_reference_boundary).
        "cover_path": row["cover_path"], "cover_revision": row["cover_revision"],
        # What a press on the row plays; null where nothing plays. Its path leaves the server as the track's opaque
        # reference, with the track id and file format the player reads (cover_reference_boundary).
        "play": {"path": row["play_path"]} if row["play_path"] else None,
        "duration_seconds": _seconds(row["duration_seconds"]), "date": row["date"],
        "this_track": (row["track_id"], row["song"]) == (track["track_id"], track["song"]),
        "same_recording": row["recording_mbid"] == track["recording_mbid"], "inferred": bool(row["inferred"]),
        "kind": version_kind(attributes=row["attributes"], title=row["recording_title"],
                             disambiguation=row["disambiguation"], release_types=row["secondary_types"])}


# A local name as the library shows it: its correction from the moment that is in the Edits Queue, else the tag's. A
# track without an artist of its own is the album artist's.
_TITLE = "coalesce(tracks.corrected_title, tracks.title)"
# The release a track's identity was judged on, by its key: its tracks, a few hundred at most.
_RELEASE_TRACKS_SQL = """
    select tracks.medium_position, tracks.track_position, tracks.recording_mbid::text as recording_mbid, tracks.title,
           tracks.length_ms, recordings.artist_credit
    from integration.musicbrainz_release_recordings tracks
    left join integration.musicbrainz_recordings recordings on recordings.mbid = tracks.recording_mbid
    where tracks.release_mbid = %(release)s::uuid
    order by tracks.medium_position, tracks.track_position
    limit 1000
"""

_ARTIST = """coalesce(tracks.corrected_artist,
                      case when tracks.artist_id is null then albums.corrected_album_artist end, artists.name)"""
_ALBUM_TITLE = "coalesce(albums.corrected_title, albums.title)"

_TRACK_SQL = _active_library_cte() + f"""
    select tracks.id as track_id, tracks.library_id, tracks.album_id, {_TITLE} as title, {_ARTIST} as artist_name,
           albums.album_key,
           {_ALBUM_TITLE} as album_title, identity.state, identity.reason, identity.decision_source,
           coalesce(tracks.corrected_track_number, tracks.track_number) as track_number,
           tracks.title as file_title, tracks.duration_seconds, identity.release_mbid::text as identity_release,
           identity.release_disc, identity.release_position,
           {TITLE_LANGUAGES_SQL.format(album="albums", library="tracks.library_id", decisions="library.local_album_musicbrainz_releases")} as title_languages,
           identity.translated_title, machine.english as machine_title, identity.recording_mbid::text as recording_mbid,
           recordings.title as recording_title, recordings.artist_credit, recordings.length_ms,
           recordings.disambiguation, recordings.artist_mbid::text as artist_mbid, recordings.release_count,
           recordings.releases_checked_at,
           exists (select 1 from library.local_album_musicbrainz_releases decision
                   where decision.library_id = albums.library_id and decision.album_key = albums.album_key
                     and decision.state = 'release') as release_decided
    from library.local_tracks tracks
    join active_library on active_library.library_id = tracks.library_id
    left join library.local_albums albums on albums.id = tracks.album_id
    left join library.local_artists artists on artists.id = coalesce(tracks.artist_id, albums.artist_id)
    left join library.local_track_identities identity on identity.track_id = tracks.id
    left join integration.musicbrainz_recordings recordings on recordings.mbid = identity.recording_mbid
    {_MACHINE_TITLE_JOIN.format(of="tracks", title=_TITLE)}
    where tracks.id = %(track_id)s
"""

# The recording of a song inside a file, as ``_TRACK_SQL`` names a track's.
_RECORDING_SQL = """
    select recordings.mbid::text as recording_mbid, recordings.title as recording_title, recordings.artist_credit,
           recordings.length_ms, recordings.disambiguation, recordings.artist_mbid::text as artist_mbid,
           recordings.release_count, recordings.releases_checked_at
    from integration.musicbrainz_recordings recordings where recordings.mbid = %(recording)s::uuid
"""

_SAME_RECORDING_SQL = """
    select (select held.recording_mbid::text from library.local_recordings held
            where held.track_id = %(first)s and held.song is not distinct from %(first_song)s::integer
            limit 1) as first,
           (select held.recording_mbid::text from library.local_recordings held
            where held.track_id = %(second)s and held.song is not distinct from %(second_song)s::integer
            limit 1) as second
"""

# ``album_songs``: a CUE frame is a 75th of a second.
_SONGS_IN_FILES_SQL = f"""
    select tracks.id as track_id, null::integer as song, {_TITLE} as title, segments.start_frame / 75.0 as start_seconds,
           tracks.duration_seconds as seconds, identity.recording_mbid::text as recording_mbid,
           coalesce(tracks.disc_number, 0) as disc_number, coalesce(tracks.track_number, 0) as track_number
    from library.local_tracks tracks
    join library.cue_track_segments segments on segments.track_id = tracks.id
    join library.cue_programs programs on programs.id = segments.program_id and programs.is_active and programs.is_valid
    left join library.local_track_identities identity on identity.track_id = tracks.id
    where tracks.album_id = %(album_id)s
    union all
    select held.track_id, held.ordinal, held.title, held.start_seconds, held.seconds, held.recording_mbid::text,
           coalesce(tracks.disc_number, 0), coalesce(tracks.track_number, 0)
    from library.local_track_file_songs held
    join library.local_tracks tracks on tracks.id = held.track_id
    where tracks.album_id = %(album_id)s
    order by disc_number, track_number, track_id, song
    limit 2000
"""

_WORKS_SQL = f"""
    select works.mbid::text as mbid, works.title, works.work_type as type, works.disambiguation, works.english_title,
           works.languages, performed.attributes, performed.inferred,
           works.details_checked_at is not null as details_read,
           coalesce((select jsonb_agg(jsonb_build_object('role', credits.role, 'name', credits.artist_name,
                                                         'artist_mbid', credits.artist_mbid::text)
                                      order by credits.role, credits.artist_name)
                     from integration.musicbrainz_work_credits credits where credits.work_mbid = works.mbid),
                    '[]'::jsonb) as credits
    from (
      select work_mbid, attributes, false as inferred from integration.musicbrainz_recording_works
      where recording_mbid = %(recording)s::uuid
      union all
      select work_mbid, '{{}}'::text[], true from library.inferred_recording_works
      where library_id = %(library_id)s and recording_mbid = %(recording)s::uuid
    ) performed
    join integration.musicbrainz_works works on works.mbid = performed.work_mbid
    order by performed.inferred, works.title, works.mbid
    limit {LIST_LIMIT}
"""

# Every local track of the works, and of the recording itself, oldest first: when it was performed, else when the
# recording first came out, else when its album did on MusicBrainz (its corrected year is MusicBrainz's too). A
# recording came out no later than the release its track was matched on, whatever MusicBrainz's first date for it says;
# one named by hand need not be on that release. The
# year in the files' tags cannot be trusted: it is shown where MusicBrainz has none, and such a version is listed last.
_VERSIONS_SQL = f"""
    with performed as (
      select %(recording)s::uuid as recording_mbid, '{{}}'::text[] as attributes, null::text as begin_date,
             false as inferred, 1 as rank
      union all
      select recording_mbid, attributes, begin_date, false, 0 from integration.musicbrainz_recording_works
      where work_mbid = any(%(works)s::uuid[])
      union all
      select recording_mbid, '{{}}'::text[], null, true, 2 from library.inferred_recording_works
      where work_mbid = any(%(works)s::uuid[]) and library_id = %(library_id)s
    ), songs as (
      select distinct on (recording_mbid) * from performed order by recording_mbid, rank
    ), versions as (
      select tracks.id as track_id, identity.song, identity.start_seconds,
             coalesce(identity.song_title, {_TITLE}) as title, {_ARTIST} as artist_name, albums.album_key,
             {_ALBUM_TITLE} as album_title, coalesce(identity.song_seconds, tracks.duration_seconds) as duration_seconds,
             albums.cover_path, albums.metadata ->> 'cover_revision' as cover_revision,
             -- The file a press on the row plays, by the track (its key). A song of a CUE sheet has no file of its own.
             case when tracks.evidence_source is distinct from 'cue_program' then (
               select files.private_path from library.local_track_files files
               where files.track_id = tracks.id and files.scan_cache_stale is false
               order by files.id limit 1) end as play_path,
             songs.recording_mbid::text as recording_mbid,
             songs.attributes, songs.inferred, recordings.title as recording_title, recordings.disambiguation,
             groups.secondary_types,
             coalesce(songs.begin_date,
                      case when left(recordings.first_release_date, 4) > left(releases.release_date, 4)
                             and identity.decision_source = 'automatic'
                           then releases.release_date else recordings.first_release_date end,
                      groups.first_release_date, releases.release_date, albums.corrected_release_year::text) as musicbrainz_date,
             albums.release_year::text as tag_year
      from songs
      -- Both by key (offset 0): the planner cannot see how few recordings a work has here and would read them all.
      -- library.local_recordings with who decided, from the same row.
      cross join lateral (
        select track_id, null::integer as song, null::text as song_title, null::numeric as song_seconds,
               null::numeric as start_seconds, decision_source
        from library.local_track_identities
        where recording_mbid = songs.recording_mbid and library_id = %(library_id)s
        union all
        select track_id, ordinal, title, seconds, start_seconds, 'automatic' from library.local_track_file_songs
        where recording_mbid = songs.recording_mbid and library_id = %(library_id)s
        offset 0) identity
      join library.local_tracks tracks on tracks.id = identity.track_id
      join library.local_albums albums on albums.id = tracks.album_id
      left join library.local_artists artists on artists.id = coalesce(tracks.artist_id, albums.artist_id)
      cross join lateral (select title, disambiguation, first_release_date from integration.musicbrainz_recordings
                          where mbid = songs.recording_mbid offset 0) recordings
      left join library.local_album_musicbrainz_releases decision
        on decision.library_id = albums.library_id and decision.album_key = albums.album_key
      left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
      left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
      -- A file that is gone, and a song no CUE sheet plays any more, keep their track rows; neither is a version.
      -- Values, not exists(): Postgres may answer an exists() inside "or" by reading its whole table.
      where coalesce((select bool_or(files.scan_cache_stale is false) from library.local_track_files files
                      where files.track_id = tracks.id), true)
        and (tracks.evidence_source is distinct from 'cue_program'
             or coalesce((select true from library.cue_track_segments segments
                          join library.cue_programs programs on programs.id = segments.program_id
                           and programs.is_active and programs.is_valid
                          where segments.track_id = tracks.id limit 1), false))
    )
    select versions.*, coalesce(musicbrainz_date, tag_year) as date, count(*) over () as total from versions
    order by musicbrainz_date nulls last, album_title, track_id, song
    limit %(limit)s
"""

# A local track of the other work, to open its page: the first one.
_LOCAL_TRACK_OF_WORK = """(
      select identity.track_id
      from integration.musicbrainz_recording_works links
      join library.local_track_identities identity
        on identity.recording_mbid = links.recording_mbid and identity.library_id = %(library_id)s
      where links.work_mbid = works.mbid order by identity.track_id limit 1)"""

_RELATED_WORKS_SQL = f"""
    select works.mbid::text as mbid, works.title, found.relation, found.direction, found.position,
           {_LOCAL_TRACK_OF_WORK} as track_id
    from (
      select related_mbid as other, relation, 'to' as direction, position
      from integration.musicbrainz_work_relations where work_mbid = any(%(works)s::uuid[])
      union
      select work_mbid, relation, 'from', position
      from integration.musicbrainz_work_relations where related_mbid = any(%(works)s::uuid[])
      order by relation, direction, position nulls last, other
      limit %(limit)s
    ) found
    join integration.musicbrainz_works works on works.mbid = found.other
    order by found.relation, found.direction, found.position nulls last, works.title, works.mbid
"""

_COVERS_SQL = """
    select recordings.mbid::text as mbid, recordings.title, recordings.artist_credit,
           coalesce(links.begin_date, recordings.first_release_date) as date,
           (select identity.track_id from library.local_track_identities identity
            where identity.recording_mbid = recordings.mbid and identity.library_id = %(library_id)s
            order by identity.track_id limit 1) as track_id,
           count(*) over () as total
    -- A recording of two of the page's works (a medley and its part) is one cover.
    from (select distinct on (recording_mbid) recording_mbid, begin_date
          from integration.musicbrainz_recording_works where work_mbid = any(%(works)s::uuid[])
          order by recording_mbid, begin_date) links
    join integration.musicbrainz_recordings recordings on recordings.mbid = links.recording_mbid
    where recordings.artist_mbid is distinct from %(artist)s::uuid
      and recordings.artist_mbid is not null and %(artist)s::uuid is not null
    order by date nulls last, recordings.artist_credit, recordings.mbid
    limit %(limit)s
"""

_RELEASES_SQL = """
    select releases.release_mbid::text as mbid, releases.title, releases.artist_credit, releases.release_date as date,
           releases.country, concat_ws(' + ', releases.primary_type, nullif(array_to_string(releases.secondary_types, ' + '), ''))
             as type,
           coalesce((select true from library.local_album_musicbrainz_releases decision
                     where decision.library_id = %(library_id)s
                       and decision.release_group_mbid = releases.release_group_mbid
                       -- The edition held, where it is known; every edition only while it is not.
                       and (decision.release_mbid is null or decision.release_mbid = releases.release_mbid)
                     limit 1), false) as local,
           count(*) over () as total
    from integration.musicbrainz_recording_releases releases
    where releases.recording_mbid = %(recording)s::uuid
    order by releases.release_date nulls last, releases.title, releases.release_mbid
    limit %(limit)s
"""

# ``year``: kept with the relation (0573), else the related recording's where that is stored. ``release_title``: only
# where a release with the related recording is stored. Both by key.
_RECORDING_RELATIONS_SQL = """
    select relations.related_mbid::text as mbid, relations.title, relations.artist_credit, relations.relation,
           relations.direction,
           left(coalesce(relations.first_release_date,
                         (select held.first_release_date from integration.musicbrainz_recordings held
                          where held.mbid = relations.related_mbid)), 4) as year,
           relations.video,
           (select releases.title from integration.musicbrainz_release_recordings tracks
            join integration.musicbrainz_releases releases on releases.mbid = tracks.release_mbid
            where tracks.recording_mbid = relations.related_mbid
            order by releases.release_date nulls last, releases.mbid limit 1) as release_title
    from integration.musicbrainz_recording_relations relations
    where relations.recording_mbid = %(recording)s::uuid
    order by relations.relation, relations.direction, relations.title, relations.related_mbid
    limit %(limit)s
"""

_REQUEST_WORKS_SQL = _active_library_cte() + """
    update integration.musicbrainz_works works
    set details_requested_at = %(now)s, details_priority = 1, next_attempt_at = null
    from (
      select links.work_mbid
      from library.local_recordings identity
      join active_library on active_library.library_id = identity.library_id
      join integration.musicbrainz_recording_works links on links.recording_mbid = identity.recording_mbid
      where identity.track_id = %(track_id)s and identity.song is not distinct from %(song)s::integer
      union
      select inferred.work_mbid
      from library.local_recordings identity
      join active_library on active_library.library_id = identity.library_id
      join library.inferred_recording_works inferred
        on inferred.library_id = identity.library_id and inferred.recording_mbid = identity.recording_mbid
      where identity.track_id = %(track_id)s and identity.song is not distinct from %(song)s::integer
    ) asked
    where works.mbid = asked.work_mbid and works.details_checked_at is null and works.details_priority = 0
"""

_REQUEST_RELEASES_SQL = _active_library_cte() + """
    update integration.musicbrainz_recordings recordings
    set releases_requested_at = %(now)s, next_attempt_at = null
    from library.local_recordings identity
    join active_library on active_library.library_id = identity.library_id
    where identity.track_id = %(track_id)s and identity.song is not distinct from %(song)s::integer
      and recordings.mbid = identity.recording_mbid
      and recordings.releases_checked_at is null and recordings.releases_requested_at is null
"""

_INFERRED_SQL = _active_library_cte() + """
    select recordings.mbid::text as recording_mbid, recordings.title as recording_title, recordings.title_key,
           recordings.artist_credit, recordings.artist_mbid::text as artist_mbid, recordings.length_ms,
           works.mbid::text as work_mbid, works.title as work_title, inferred.basis,
           inferred.evidence_recording_mbid::text as evidence_recording_mbid, inferred.evidence_count,
           array(select distinct albums.album_key
                 from library.local_track_identities identity
                 join library.local_tracks tracks on tracks.id = identity.track_id
                 join library.local_albums albums on albums.id = tracks.album_id
                 where identity.recording_mbid = inferred.recording_mbid and identity.library_id = inferred.library_id
                 order by albums.album_key) as album_keys
    from library.inferred_recording_works inferred
    join active_library on active_library.library_id = inferred.library_id
    join integration.musicbrainz_recordings recordings on recordings.mbid = inferred.recording_mbid
    join integration.musicbrainz_works works on works.mbid = inferred.work_mbid
    -- Paged along the table's own key: a page reads its rows, never every link of the library to sort them.
    where (%(after_mbid)s::uuid is null or inferred.recording_mbid > %(after_mbid)s::uuid)
      -- A recording that left the library keeps its row until its song is worked out again.
      and exists (select 1 from library.local_recordings identity
                  where identity.recording_mbid = inferred.recording_mbid
                    and identity.library_id = inferred.library_id)
    order by inferred.library_id, inferred.recording_mbid
    limit %(limit)s
"""
