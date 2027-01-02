"""The stored parts of separated albums (migration 0422), refreshed for given albums only.

``refresh_album_separation_parts`` reads the given albums' active tracks (title, disc, number, length, physical
folder) and their stored release decisions in one keyed statement, decides each album's parts, and makes the
album's rows in library.album_separation_parts equal the decision: rows only for an album that separates into
two or more parts. The order: a stored MusicBrainz release whose pairs hold most of every folder's tracks, no
release track taken by two folders, keeps the family one album; when MusicBrainz names no release, a Discogs
release holding them so does; only when neither says anything, both having finished, does the folder rule
(album_separation) decide: a family MusicBrainz or Discogs is still working on is left as it is. One read
however many albums are given (the relation pass sends it inside its facts read), and a write only when any of
them separates or had parts.
Nothing reads the whole library, and nothing reads stored ratings, covers, Rules or earlier rows to decide.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from collections import defaultdict
from collections.abc import Iterable, Mapping

from psycopg.rows import dict_row

from music_app.services.album_local_membership import album_tracks_sql, physical_album_folder_sql
from music_app.services.album_separation import folder_separation_parts
from music_app.services.album_part_carry_over import (
    CHOICES_DIFFER_SQL, MANUAL_DECISIONS_SQL, carry_on_join, carry_to_parts, choices_conflict)
from music_app.services.empty_local_album_retirement import retire_vacated_local_albums

_FOLDER = physical_album_folder_sql("files.private_path")



# When the album (alias `family`, a row of family_tracks) last changed as matching sees it: its row, or its newest
# track or file first seen, or a file rewritten (a retag), its files read by its tracks' ids. A file's modification
# time counts no later than the scan that saw it, so a file dated in the future (a wrong clock, a copy) never keeps
# it waiting.
_LAST_CHANGED_SQL = """greatest(family.first_seen_at, family.newest_track_at, (
    select max(greatest(files.first_seen_at, least(files.modified_at, files.last_seen_at)))
    from library.local_track_files files where files.track_id = any(family.track_ids)))"""


def _waiting_sql() -> str:
    from music_app.services.musicbrainz_release_identity_postgres import (
        JOB_KIND, _ARTIST_WITH_IDENTITY_SQL, _TWO_SONGS_SQL)

    active = "jobs.state in ('queued', 'leased', 'retry_wait')"
    ended = "jobs.state in ('succeeded', 'needs_review', 'exhausted')"
    return f"""(
    -- A source still working on the album: its artist's job or its own, waiting to retry included.
    exists (select 1 from ops.metadata_enrichment_jobs jobs
            where jobs.library_id = family.library_id and jobs.local_artist_id = family.artist_id
              and jobs.job_kind = any(%(waiting_job_kinds)s::text[]) and {active})
    or exists (select 1 from ops.metadata_enrichment_jobs jobs
               where jobs.library_id = family.library_id and jobs.local_album_id = family.id
                 and jobs.job_kind = any(%(waiting_job_kinds)s::text[]) and {active})
    -- An album MusicBrainz compares and has not answered yet, and no matching job of it ended after the album
    -- last changed (such a job that wrote no decision is its answer: no release). An older ended job, the
    -- artist's from before this album was scanned, is no answer for it: a scan does not queue the new job, the
    -- matching worker's sweep does, later.
    or (%(musicbrainz_answers)s
        -- By key (offset 0): the planner cannot see which albums the family array holds and would otherwise
        -- hash the whole table for this test.
        and not exists (select 1 from library.local_album_musicbrainz_releases decisions
                        where decisions.library_id = family.library_id and decisions.album_key = family.album_key
                        offset 0)
        and (case when family.artist_id is null
                  then cardinality(family.track_ids) >= 2
                  else {_ARTIST_WITH_IDENTITY_SQL} end)
        and not exists (select 1 from ops.metadata_enrichment_jobs jobs
                        where jobs.library_id = family.library_id and jobs.job_kind = '{JOB_KIND}' and {ended}
                          and (jobs.local_artist_id = family.artist_id or jobs.local_album_id = family.id)
                          and coalesce(jobs.completed_at, jobs.updated_at) >= {_LAST_CHANGED_SQL})))"""


def matching_parameters(config: Mapping[str, object] | None) -> dict[str, object]:
    """The sources whose answer the folder rule waits for: MusicBrainz while its worker runs, Discogs while that
    worker has Discogs credentials. A source switched off never answers, so the folder rule decides at once.
    Without a config (a caller that has none) both are taken to answer."""
    from music_app.services.musicbrainz_album_discogs_lookup_postgres import JOB_KIND as DISCOGS_JOB_KIND
    from music_app.services.musicbrainz_release_identity_postgres import JOB_KIND as MUSICBRAINZ_JOB_KIND

    if config is None:
        musicbrainz = discogs = True
    else:
        musicbrainz = config.get("MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED",
                                 config.get("MUSICBRAINZ_ENRICHMENT_ENABLED")) is True
        discogs = musicbrainz and all(str(config.get(name) or "").strip()
                                      for name in ("DISCOGS_CONSUMER_KEY", "DISCOGS_CONSUMER_SECRET"))
    kinds = [kind for kind, on in ((MUSICBRAINZ_JOB_KIND, musicbrainz), (DISCOGS_JOB_KIND, discogs)) if on]
    return {"waiting_job_kinds": kinds, "musicbrainz_answers": musicbrainz}


def _family_tracks_from(songs_read: tuple[str, str] | None) -> str:
    """The from item `tracks` of the album row `family`: its songs' id, library_id, title, disc_number, track_number,
    duration_seconds and first_seen_at. With ``songs_read`` (a relation of the statement with one row for each
    album it has read: album_id and the arrays ids, library_ids, titles, disc_numbers, track_numbers, lengths and
    first_seen; and the SQL array of those albums' ids), those albums' songs come from it and only the others'
    are read: the second branch's test names no song, so it is decided before the album's songs are looked up."""
    if songs_read is None:
        return album_tracks_sql("family")
    relation, read_ids = songs_read
    return f"""(select song.* from {relation} held_album
        cross join lateral unnest(held_album.ids, held_album.library_ids, held_album.titles,
                                  held_album.disc_numbers, held_album.track_numbers, held_album.lengths,
                                  held_album.first_seen)
          song(id, library_id, title, disc_number, track_number, duration_seconds, first_seen_at)
        where held_album.album_id = family.id
        union all
        select keyed.id, keyed.library_id, keyed.title, keyed.disc_number, keyed.track_number,
               keyed.duration_seconds, keyed.first_seen_at
        from library.local_tracks keyed
        where keyed.album_id = family.id and family.id <> all({read_ids})
        offset 0) tracks"""


def separation_tracks_sql(album_ids: str, *, songs_read: tuple[str, str] | None = None) -> str:
    """The family of every album of the SQL array `album_ids` (its base key's album and that album's part
    albums, read through local_albums_part_family_idx), each family album once with its active tracks (none for
    an album without one, and none for a song an applied bonus-only join put on it). `album_key` is the family's
    base key, as 0422 stores it, `current_key` the album the
    track is on, `stored` whether the family has stored parts and `kept` whether a user kept its folders
    together (album_keep_together). A family whose albums hold stored release decisions has one more row, with
    no folder: `releases`, each decision's source ('musicbrainz' or 'discogs'), album key, release, match
    quality, stored pairs ([{disc_number, track_number, release_disc, release_position}]) and the matched
    tracklist's length. `waiting` is true on every row of a family whose matching has not finished
    (_WAITING_SQL); `choices_differ` on every row of a family two of whose albums hold different user choices
    (_CHOICES_DIFFER_SQL); `joined` is the family's join record (0464), if any. `%(library_id)s` names the library and `%(waiting_job_kinds)s` and `%(musicbrainz_answers)s`
    the sources that answer (matching_parameters)."""
    _WAITING_SQL = _waiting_sql()
    return f"""
with families as materialized (
  -- Each family with its albums, read here once. Of an album's metadata only its chosen cover is carried (what
  -- CHOICES_DIFFER_SQL reads, the record of its selection in the app among it): whole, 250 families spilled to disk.
  select given.base_key, members.albums
  from (select distinct split_part(album_key, '::part::', 1) as base_key from library.local_albums
        where library_id = %(library_id)s and id = any({album_ids})) given
  cross join lateral (
    select array_agg(jsonb_populate_record(albums, jsonb_build_object('metadata', jsonb_build_object(
      'cover_selection_origin', albums.metadata -> 'cover_selection_origin',
      'cover_selection_provenance', albums.metadata -> 'cover_selection_provenance',
      'remote_cover_url', albums.metadata -> 'remote_cover_url',
      'selected_local_cover_source_path', albums.metadata -> 'selected_local_cover_source_path')))) as albums
    from library.local_albums albums
    where albums.library_id = %(library_id)s and split_part(albums.album_key, '::part::', 1) = given.base_key
  ) members
), family_releases as (
  select families.base_key, jsonb_agg(decided.release) as releases
  from families
  cross join lateral unnest(families.albums) family
  cross join lateral (
    select jsonb_build_object('source', 'musicbrainz', 'album_key', family.album_key,
      'release', decisions.release_mbid::text, 'quality', decisions.match_quality, 'pairs', decisions.track_pairing,
      'release_tracks', (select count(*) from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium),
                           jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) release_tracks(track)
                         where decisions.disc_position is null
                            or (medium ->> 'position')::integer = decisions.disc_position)) as release
    from library.local_album_musicbrainz_releases decisions
    join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
    where decisions.library_id = family.library_id and decisions.album_key = family.album_key
      and decisions.state = 'release'
    union all
    select jsonb_build_object('source', 'discogs', 'album_key', family.album_key,
      'release', lookups.discogs_release_id::text, 'quality', lookups.match_quality, 'pairs', lookups.track_pairing,
      'release_tracks', case when lookups.disc_position is null then (
        select count(*) from jsonb_array_elements(releases.tracks) release_tracks(track)
        where coalesce(track ->> 'position', '') <> '') end)
    from library.local_album_discogs_lookups lookups
    join integration.discogs_releases releases on releases.id = lookups.discogs_release_id
    where lookups.library_id = family.library_id and lookups.album_key = family.album_key and lookups.state = 'found'
  ) decided
  group by families.base_key
), family_tracks as materialized (
  -- Each family album once with its tracks, read here once, by album: the waiting test and the listed tracks both
  -- answer from it. The arrays are null for an album without tracks and hold only what is listed (whole track
  -- rows of 250 families would spill to disk), so no reader joins back to the tracks. The songs an applied bonus-only
  -- join put on the album (album_bonus_joins, by its main album's key) are not listed: the join decided where they
  -- are, and the folder rule would make their folder, numbered like the album's, a part of its own.
  select families.base_key, family.id, family.library_id, family.album_key, family.artist_id, family.first_seen_at,
    held.track_ids, held.titles, held.disc_numbers, held.track_numbers, held.lengths, held.newest_track_at
  from families
  cross join lateral unnest(families.albums) family
  cross join lateral (
    select array(select song.track_id
                 from library.album_bonus_joins joins cross join lateral unnest(joins.bonus_track_ids) song(track_id)
                 where joins.library_id = family.library_id and joins.main_album_key = family.album_key
                   and joins.state = 'joined' and joins.applied_at is not null) as track_ids) joined_songs
  cross join lateral (
    select array_agg(tracks.id) as track_ids, array_agg(tracks.title) as titles,
      array_agg(tracks.disc_number) as disc_numbers, array_agg(tracks.track_number) as track_numbers,
      array_agg(tracks.duration_seconds) as lengths, max(tracks.first_seen_at) as newest_track_at
    from {_family_tracks_from(songs_read)} where tracks.library_id = family.library_id
      and tracks.id <> all(joined_songs.track_ids)
  ) held
), family_waiting as (
  select family.base_key, bool_or({_WAITING_SQL}) as waiting
  from family_tracks family
  left join lateral (select keyed.* from library.local_artists keyed where keyed.id = family.artist_id
                     offset 0) artists on true
  left join lateral (select keyed.* from library.local_artist_musicbrainz_matches keyed
                     where keyed.library_id = artists.library_id and keyed.local_artist_id = artists.id
                     offset 0) matches on true
  where family.track_ids is not null
  group by family.base_key
), family_state as (
  select families.base_key, {CHOICES_DIFFER_SQL} as choices_differ, {MANUAL_DECISIONS_SQL} as manual_decisions,
    (select jsonb_build_object('source', joins.source, 'release', joins.release,
                               'files_signature', joins.files_signature)
     from library.album_separation_joins joins
     where joins.library_id = %(library_id)s and joins.album_key = families.base_key) as joined
  from families
)
select albums.base_key as album_key, albums.album_key as current_key, albums.id as album_id, tracks.id as track_id,
  tracks.title, tracks.disc_number, tracks.track_number, tracks.duration_seconds, null::jsonb as releases,
  coalesce(family_waiting.waiting, false) as waiting, family_state.choices_differ, family_state.manual_decisions,
  family_state.joined,
  files.library_root_id::text || '/' || {_FOLDER} as folder,
  exists(select 1 from library.album_separation_parts stored
         where stored.library_id = albums.library_id and stored.album_key = albums.base_key) as stored,
  exists(select 1 from library.album_keep_together kept
         where kept.library_id = albums.library_id and kept.album_key = albums.base_key) as kept
from family_tracks albums
left join family_waiting on family_waiting.base_key = albums.base_key
join family_state on family_state.base_key = albums.base_key
left join lateral unnest(albums.track_ids, albums.titles, albums.disc_numbers, albums.track_numbers, albums.lengths)
  tracks(id, title, disc_number, track_number, duration_seconds) on true
left join lateral (select found.library_root_id, found.private_path from library.local_track_files found
                   where found.track_id = tracks.id and found.scan_cache_stale is false offset 0) files on true
union all
select base_key, null, null, null, null, null, null, null, releases, false, false, null, null, null, false, false
from family_releases
order by album_key, folder nulls first, disc_number nulls first, track_number nulls first, track_id
"""


_TRACKS_SQL = separation_tracks_sql("%(album_ids)s")

# The parts the folder rule stored: a row decided otherwise is written again, so it is not listed.
_STORED_PARTS_SQL = """
    select album_key, folder, part_index, part_count from library.album_separation_parts
    where library_id = %(library_id)s and album_key = any(%(album_keys)s::text[]) and decided_by = 'folder_rule'
"""

# One statement makes the given albums' rows equal the decision: the rows it no longer holds go, the decided
# ones are written; returns the album keys whose rows changed.
_WRITE_SQL = """
with decided(album_key, folder, part_index, part_count) as (
  select * from unnest(%(album_keys)s::text[], %(folders)s::text[], %(indexes)s::int[], %(counts)s::int[])
), dropped as (
  delete from library.album_separation_parts parts
  where parts.library_id = %(library_id)s and parts.album_key = any(%(stored_keys)s::text[])
    and (parts.album_key, parts.folder, parts.part_index, parts.part_count) not in (select * from decided)
  returning parts.album_key
), written as (
  insert into library.album_separation_parts (library_id, album_key, folder, part_index, part_count, decided_by)
  select %(library_id)s, album_key, folder, part_index, part_count, 'folder_rule' from decided
  on conflict (library_id, album_key, folder) do update
    set part_index = excluded.part_index, part_count = excluded.part_count, decided_by = excluded.decided_by,
        updated_at = now()
    where (album_separation_parts.part_index, album_separation_parts.part_count, album_separation_parts.decided_by)
      is distinct from (excluded.part_index, excluded.part_count, excluded.decided_by)
  returning album_key
)
select album_key from dropped union select album_key from written
"""


def refresh_album_separation_parts(connection, library_id: int, album_ids: Iterable[int],
                                   config: Mapping[str, object] | None = None,
                                   outcome: dict[str, object] | None = None) -> tuple[str, ...]:
    """Decide and store the parts of the given albums; returns the album keys whose rows changed, so a
    repeat call changes nothing. ``config`` says which matching sources answer (matching_parameters);
    ``outcome``, when given, receives decide_album_separation's."""
    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return ()
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_TRACKS_SQL, {"library_id": int(library_id), "album_ids": ids,
                                            **matching_parameters(config)}).fetchall()
    return store_album_separation_parts(connection, library_id, rows, outcome)


def separations_to_write(connection, library_id: int, album_ids: Iterable[int],
                         config: Mapping[str, object] | None = None) -> tuple[set[int], set[int]]:
    """Reads only: the given albums whose family refresh_album_separation_parts would write for, and those whose
    family is still being matched ("waiting")."""
    ids = sorted({int(album_id) for album_id in album_ids})
    outcome: dict[str, object] = {}
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_TRACKS_SQL, {"library_id": int(library_id), "album_ids": ids,
                                            **matching_parameters(config)}).fetchall()
        _tracks, stored_keys, decided, moves = decide_album_separation(rows, outcome)
        parts = set(zip(decided["album_keys"], decided["folders"], decided["indexes"], decided["counts"]))
        held = {(str(row["album_key"]), row["folder"], row["part_index"], row["part_count"])
                for row in cursor.execute(_STORED_PARTS_SQL, {
                    "library_id": int(library_id), "album_keys": stored_keys}).fetchall()} if stored_keys else set()
    keys = {part[0] for part in parts ^ held} | {move[1].split("::part::", 1)[0] for move in moves}
    keys |= {*outcome["joins"], *outcome["unjoins"]}
    waiting = {key for key, reason in outcome["held"].items() if reason == "waiting"}
    families = [(int(row["album_id"]), str(row["album_key"])) for row in rows if row["album_id"] is not None]
    return ({album_id for album_id, key in families if key in keys} & set(ids),
            {album_id for album_id, key in families if key in waiting} & set(ids))


def decide_album_separation(rows: Iterable[Mapping[str, object]], outcome: dict[str, object] | None = None):
    """The decision for the albums in `rows` (separation_tracks_sql), nothing written: the tracks by family, the
    families with stored parts, the decided part rows ({album_keys, folders, indexes, counts}) and the track
    moves that put each family's tracks on its parts' albums. In order: a user's Edit Tags merge stays one album;
    a family a stored release covers, or whose join record still holds, is one album; one MusicBrainz or Discogs
    is still working on stays as it is (held, "waiting"); else the folder rule. A decision that would join
    albums whose user choices differ is not made: they stay as they are (held, "choices", choices_conflict).
    ``outcome``, when given, receives the held families
    ({base key: reason}), the join records to write ({base key: (source, release, signature)}) and to drop."""
    tracks_by_album: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    stored_keys: list[str] = []
    # In the read's order, which an aggregate the relation pass reads it through need not keep.
    order = lambda row: (str(row["album_key"]), row["folder"] is not None, str(row["folder"] or ""),
                         row["disc_number"] is not None, row["disc_number"] or 0,
                         row["track_number"] is not None, row["track_number"] or 0)
    releases_by_album: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for row in sorted(rows, key=order):
        album_key = str(row["album_key"])
        if row["stored"] and album_key not in stored_keys:
            stored_keys.append(album_key)
        if row["folder"] is not None:
            tracks_by_album[album_key].append(row)
        releases_by_album[album_key].extend(_json_list(row.get("releases")))
    held: dict[str, str] = {}
    joins: dict[str, tuple[str, str, str]] = {}
    unjoins: list[str] = []
    decided: dict[str, list[object]] = {"album_keys": [], "folders": [], "indexes": [], "counts": []}
    for album_key, tracks in list(tracks_by_album.items()):
        record = _json_mapping(tracks[0].get("joined"))
        if any(track.get("kept") for track in tracks):
            continue
        covering = release_covers(tracks, releases_by_album[album_key])
        signature = files_signature(tracks)
        parts: list = []
        if covering:
            if album_key in stored_keys:
                joins[album_key] = (*covering, signature)
        elif record and _record_holds(record, signature, tracks[0].get("manual_decisions")):
            covering = (str(record.get("source")), str(record.get("release")))
        elif any(track.get("waiting") for track in tracks):
            held[album_key] = "waiting"
        else:
            parts = folder_separation_parts(tracks)
        # Fewer albums than the family has: a join, which never drops a choice of the user's that differs.
        if (album_key not in held and max(len(parts), 1) < len({track["current_key"] for track in tracks})
                and choices_conflict(tracks[0], covering)):
            held[album_key] = "choices"
            joins.pop(album_key, None)
        if album_key in held:
            del tracks_by_album[album_key]
            if album_key in stored_keys:
                stored_keys.remove(album_key)
            continue
        if covering:
            continue
        if record:
            unjoins.append(album_key)
        if len(parts) < 2:
            continue
        for index, folders in enumerate(parts):
            for folder in folders:
                decided["album_keys"].append(album_key)
                decided["folders"].append(folder)
                decided["indexes"].append(index)
                decided["counts"].append(len(parts))
    if outcome is not None:
        outcome.update(held=held, joins=joins, unjoins=unjoins)
    return tracks_by_album, stored_keys, decided, _part_moves(tracks_by_album, decided)


def files_signature(tracks: Iterable[Mapping[str, object]]) -> str:
    """The family's files and tags as separation reads them (track, folder, disc, number, title, length), in one
    canonical form whichever read they come from: a length is whole milliseconds, whether it arrives as numeric
    or through JSON."""
    def canonical(track: Mapping[str, object]) -> str:
        length = track.get("duration_seconds")
        milliseconds = None if length is None else int((Decimal(str(length)) * 1000).to_integral_value())
        return json.dumps([_whole(track.get("track_id")), str(track.get("folder")), _whole(track.get("disc_number")),
                           _whole(track.get("track_number")), str(track.get("title") or ""), milliseconds])

    return hashlib.sha1("\n".join(sorted(map(canonical, tracks))).encode("utf-8")).hexdigest()


def _whole(value: object) -> int | None:
    return None if value is None else int(value)


def _record_holds(record: Mapping[str, object], signature: str, manual_decisions: object) -> bool:
    """A join record holds while the family's files and tags are those it was joined with and no release has
    been chosen by hand other than the one that joined it. A later automatic match that names another release,
    or none, does not end it: only a release that covers the family (checked first) replaces it."""
    decisions = json.loads(manual_decisions) if isinstance(manual_decisions, str) else list(manual_decisions or [])
    return record.get("files_signature") == signature and not any(
        record.get("source") != "musicbrainz" or item.get("state") != "release"
        or item.get("release") != record.get("release") for item in decisions)


def _json_mapping(value: object) -> dict:
    if isinstance(value, str):
        value = json.loads(value)
    return dict(value) if isinstance(value, Mapping) else {}


def _json_list(value: object) -> list:
    if isinstance(value, str):
        value = json.loads(value)
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _local_position(disc: object, number: object) -> tuple[int, int] | None:
    try:
        number = int(number or 0)
        disc = int(disc or 0) or 1
    except (TypeError, ValueError):
        return None
    return (disc, number) if number > 0 else None


def _release_holds(tracks: list[Mapping[str, object]], decisions: list[Mapping[str, object]]) -> bool:
    """True when one release's stored pairs (``decisions``: the family albums' decisions naming it) hold most of
    every folder's tracks and no two folders' tracks take one release track. A pair names its local track by
    disc and number, so it is the album's own track at that place; two folders' tracks there take one release
    track; tracks of several folders at one place count only when the release pairs each to its own track. A
    decision whose pairs were never stored counts only when its tracklist pairs in order, is long enough for the
    album's tracks, and those tracks hold one place each."""
    taken: dict[tuple, str] = {}
    paired: dict[str, set[int]] = defaultdict(set)
    for decision in decisions:
        if decision.get("quality") == "ambiguous":
            continue
        own = [track for track in tracks if track["current_key"] == decision.get("album_key")]
        pairs = _json_list(decision.get("pairs"))
        if pairs:
            at: dict[tuple[int, int], list[Mapping[str, object]]] = defaultdict(list)
            for track in own:
                if (position := _local_position(track.get("disc_number"), track.get("track_number"))) is not None:
                    at[position].append(track)
            slots: dict[tuple[int, int] | None, list[tuple[tuple, object]]] = defaultdict(list)
            for pair in pairs:
                slot = ("release", pair.get("release_disc"), pair.get("release_position"))
                position = _local_position(pair.get("disc_number"), pair.get("track_number"))
                if slot not in (taken_slot for taken_slot, _delta in slots[position]):
                    slots[position].append((slot, pair.get("length_delta_s")))
            matched = [match for position, held in at.items()
                       for match in zip(held, _evidenced(held, slots.get(position, [])))]
        elif (decision.get("quality") == "order_exact" and int(decision.get("release_tracks") or 0) >= len(own)
              and len({_local_position(t.get("disc_number"), t.get("track_number")) for t in own}) == len(own)):
            matched = [(track, ("order", decision.get("album_key"), index)) for index, track in enumerate(own)]
        else:
            continue
        for track, slot in matched:
            if taken.setdefault(slot, str(track["folder"])) != str(track["folder"]):
                return False
            paired[str(track["folder"])].add(int(track["track_id"]))
    sizes: dict[str, int] = defaultdict(int)
    for track in tracks:
        sizes[str(track["folder"])] += 1
    return all(2 * len(paired[folder]) > size for folder, size in sizes.items())


def _evidenced(held: list[Mapping[str, object]], slots: list[tuple[tuple, object]]) -> list[tuple]:
    """The release tracks one place's pairs give its tracks. A pair whose lengths are both known counts only
    within the matcher's tolerance (3 s or 3 %). Tracks of several folders at one place are paired only when
    the release gives each its own track, every one with known, agreeing lengths: a pair by position alone, or
    one pair for several tracks, names none of them."""
    from music_app.services.musicbrainz_track_order import _LENGTH_TOLERANCE_SECONDS, _TITLED_LENGTH_SHARE

    longest = max((float(track.get("duration_seconds") or 0) for track in held), default=0.0)
    tolerance = max(_LENGTH_TOLERANCE_SECONDS, _TITLED_LENGTH_SHARE * longest)
    agreeing = [(slot, delta) for slot, delta in slots if delta is None or abs(float(delta)) <= tolerance]
    if len(held) == 1:
        return [slot for slot, _delta in agreeing]
    timed = [slot for slot, delta in agreeing if delta is not None]
    return timed if len(timed) >= len(held) else []


def release_covers(tracks: list[Mapping[str, object]],
                   releases: list[Mapping[str, object]]) -> tuple[str, str] | None:
    """The stored release (source, release) that holds the family's tracks folder by folder (_release_holds):
    MusicBrainz first, then Discogs when MusicBrainz names no release; None when none does. Only then, when
    neither says anything, does the folder rule decide."""
    for source in ("musicbrainz", "discogs"):
        decisions: dict[str, list[Mapping[str, object]]] = defaultdict(list)
        for decision in releases:
            if decision.get("source") == source:
                decisions[str(decision.get("release"))].append(decision)
        if decisions:
            return next(((source, release) for release, named in decisions.items()
                         if _release_holds(tracks, named)), None)
    return None


_WRITE_JOINS_SQL = """
insert into library.album_separation_joins (library_id, album_key, source, release, files_signature)
select %(library_id)s, joined.album_key, joined.source, joined.release, joined.signature
from unnest(%(album_keys)s::text[], %(sources)s::text[], %(releases)s::text[], %(signatures)s::text[])
  as joined(album_key, source, release, signature)
on conflict (library_id, album_key) do update
  set source = excluded.source, release = excluded.release, files_signature = excluded.files_signature,
      joined_at = now()
"""
_DROP_JOINS_SQL = ("delete from library.album_separation_joins"
                   " where library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])")


def store_album_separation_parts(connection, library_id: int, rows: Iterable[Mapping[str, object]],
                                 outcome: dict[str, object] | None = None) -> tuple[str, ...]:
    """Make the stored parts of the albums in `rows` (separation_tracks_sql, in its order) equal the decision;
    returns the album keys whose rows changed. A family one release joins again is remembered (0464), so a later
    match of the whole album that pairs less does not split it again; a family split again forgets it. Nothing
    is written, and no statement sent, when none of them separates, had parts or was joined."""
    outcome = {} if outcome is None else outcome
    rows = list(rows)
    _tracks, stored_keys, decided, moves = decide_album_separation(rows, outcome)
    joins, unjoins = outcome["joins"], outcome["unjoins"]
    if not stored_keys and not decided["album_keys"] and not moves and not unjoins:
        return ()
    with connection.cursor(row_factory=dict_row) as cursor:
        changed = {str(row["album_key"]) for row in cursor.execute(
            _WRITE_SQL, {"library_id": int(library_id), "stored_keys": stored_keys, **decided}).fetchall()}
        if moves:
            targets = sorted({move[1] for move in moves if move[3] is None and "::part::" in move[1]})
            existing = {str(row["album_key"]) for row in cursor.execute(
                "select album_key from library.local_albums where library_id = %(library_id)s"
                " and album_key = any(%(keys)s::text[])", {"library_id": int(library_id), "keys": targets}
            ).fetchall()} if targets else set()
            # The move queues the albums it changed for MusicBrainz matching again, one job per artist (0429).
            changed.update(str(row["key"]) for row in cursor.execute(
                "select library.move_album_part_tracks(%(library_id)s, %(track_ids)s::bigint[], %(keys)s::text[]) as key",
                {"library_id": int(library_id), "track_ids": [move[0] for move in moves],
                 "keys": [move[1] for move in moves]}).fetchall())
            # A part its tracks left is retired as any emptied album is: what it holds for the whole album is
            # carried to the album its tracks joined when that one holds none (carry_on_join first carries what
            # only the separation can). An album that keeps tracks is never touched, so a split, which empties
            # none, sends neither.
            moved = {int(move[0]) for move in moves}
            kept = {int(row["album_id"]) for row in rows
                    if row["track_id"] is not None and int(row["track_id"]) not in moved}
            joining = [move for move in moves if int(move[2]) not in kept]
            if joining:
                carry_on_join(connection, joining)
                retire_vacated_local_albums(connection, sorted({(move[2], move[3]) for move in joining}))
            # A part this move created takes what the album held for the whole album, once (carry-over).
            carry_to_parts(connection, library_id,
                           [(key.split("::part::", 1)[0], key) for key in targets if key not in existing])
        if joins:
            keys = sorted(joins)
            cursor.execute(_WRITE_JOINS_SQL, {"library_id": int(library_id), "album_keys": keys,
                                              "sources": [joins[key][0] for key in keys],
                                              "releases": [joins[key][1] for key in keys],
                                              "signatures": [joins[key][2] for key in keys]})
        if unjoins:
            cursor.execute(_DROP_JOINS_SQL, {"library_id": int(library_id), "album_keys": sorted(unjoins)})
    return tuple(sorted(changed))


def part_album_key(base_key: str, first_folder: str) -> str:
    """The album of a separated part other than the one keeping the album's key: the base key and a digest of
    the part's first folder, so a key never shows a path and the same folder always gets the same album."""
    return f"{base_key}::part::{hashlib.sha1(first_folder.encode('utf-8')).hexdigest()[:12]}"


def _part_moves(tracks_by_album: Mapping[str, list[Mapping[str, object]]],
                decided: Mapping[str, list[object]]) -> list[tuple[int, str, int, int | None]]:
    """The (track id, album key, album id it leaves, album id it joins when that album exists) moves that put each family's tracks on its parts' albums. The part holding the
    earliest track still on the base key keeps the key (with its id and everything chosen for the album); every
    other part has its own album. A family that is one album has all its tracks on the base key."""
    folders_by_part: dict[str, dict[int, list[str]]] = defaultdict(lambda: defaultdict(list))
    for album_key, folder, index in zip(decided["album_keys"], decided["folders"], decided["indexes"]):
        folders_by_part[album_key][index].append(folder)
    moves: list[tuple[int, str, int, int | None]] = []
    for base_key, tracks in tracks_by_album.items():
        album_ids = {str(track["current_key"]): int(track["album_id"]) for track in tracks}
        targets: dict[str, str] = {}
        parts = folders_by_part.get(base_key)
        if parts:
            on_base = [track for track in tracks if track["current_key"] == base_key] or list(tracks)
            keeper_folder = min(on_base, key=lambda track: int(track["track_id"]))["folder"]
            for folders in parts.values():
                key = base_key if keeper_folder in folders else part_album_key(base_key, sorted(folders)[0])
                targets.update((folder, key) for folder in folders)
        for track in tracks:
            target = targets.get(str(track["folder"]), base_key)
            if track["current_key"] != target:
                moves.append((int(track["track_id"]), target, int(track["album_id"]), album_ids.get(target)))
    return moves


_KEEP_TOGETHER_SQL = f"""
with destination as (
  select albums.id, albums.library_id, split_part(albums.album_key, '::part::', 1) as base_key
  from library.local_albums albums where albums.id = %(destination_album_id)s
), source as (
  select albums.library_id, split_part(albums.album_key, '::part::', 1) as base_key
  from library.local_albums albums where albums.id = %(source_album_id)s
), cleared as (
  -- Tracks taken out of a kept album to another album: the user separated them, so the decision goes.
  delete from library.album_keep_together kept
  using source, destination
  where kept.library_id = source.library_id and kept.album_key = source.base_key
    and source.base_key <> destination.base_key
  returning kept.album_key
), folders as (
  select distinct files.library_root_id::text || '/' || {_FOLDER} as folder
  from destination
  join lateral {album_tracks_sql("destination")} on tracks.library_id = destination.library_id
  join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
)
insert into library.album_keep_together (library_id, album_key, folder, account_id)
select destination.library_id, destination.base_key, folders.folder, %(account_id)s
from destination cross join folders
where (select count(*) from folders) > 1
  and exists (select 1 from library.local_albums base
              where base.library_id = destination.library_id and base.album_key = destination.base_key)
on conflict (library_id, album_key, folder) do update
  set account_id = excluded.account_id, decided_at = now()
"""


def edit_tags_move_keeps_nothing(result: Mapping[str, object], moved_paths: Iterable[str]) -> bool:
    """Whether a save's move can neither add nor clear a keep-together decision, from its own statement's row
    (``result``): the tracks went to an album made for them, every file of theirs is one of ``moved_paths``, those
    lie in one folder, and the album they left has no decision. False when the row does not say."""
    paths = [str(path) for path in moved_paths]
    return (result.get("inserted_destination_album") is True and result.get("source_kept_together") is False
            and result.get("moved_track_file_count") == len(paths)
            and len({path.replace("\\", "/").rpartition("/")[0] for path in paths}) == 1)


def record_edit_tags_keep_together(connection, *, source_album_id: int, destination_album_id: int,
                                   account_id: int | None) -> None:
    """An Edit Tags save moved tracks from one album to another: the destination's folders, when it now holds
    two or more, are kept together by the user (so separation never splits them back), and a kept album the
    tracks left for another album loses its decision. Only the Edit Tags save calls this, for an album its
    group changed; one keyed statement."""
    if not source_album_id or not destination_album_id or source_album_id == destination_album_id:
        return
    connection.execute(_KEEP_TOGETHER_SQL, {"source_album_id": int(source_album_id),
                                            "destination_album_id": int(destination_album_id),
                                            "account_id": account_id})
