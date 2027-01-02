"""Cover credits in Postgres (0762): the work each read recording covers, each covered work's original band, and
each certainly matched album's track recordings. Every read and write is keyed: by recording, by work, or by a
batch of decisions in index order."""
from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime

# The decisions a batch fills and the covered works a batch looks up.
TRACK_RECORDINGS_BATCH = 25
WORK_ORIGINALS_BATCH = 10

# Each covered work new to the store waits for its original band as a row with no state (0762's partial index).
_UPSERT_RECORDING_COVERS = """
    with rows as (
      select * from jsonb_to_recordset(%(rows)s::jsonb) as rows(recording_mbid uuid, cover_of_work_mbid uuid)
    ), works as (
      insert into integration.musicbrainz_recording_covers (recording_mbid, cover_of_work_mbid, refreshed_at)
      select recording_mbid, cover_of_work_mbid, %(observed_at)s from rows
      on conflict (recording_mbid) do update
      set cover_of_work_mbid = excluded.cover_of_work_mbid, refreshed_at = excluded.refreshed_at
    )
    insert into integration.musicbrainz_work_originals (work_mbid, created_at, updated_at)
    select distinct cover_of_work_mbid, %(observed_at)s, %(observed_at)s from rows where cover_of_work_mbid is not null
    on conflict (work_mbid) do nothing
"""


def recording_work_rows(releases: Iterable[dict[str, object]]) -> list[dict[str, object]]:
    """Each recording a release names with the work it covers (None for none), as
    lookup_release_recording_works reads them."""
    rows: dict[str, object] = {}
    for release in releases:
        for medium in release.get("media") or []:
            for track in medium.get("tracks") or []:
                if isinstance(track, dict) and track.get("recording_id") and "cover_of_work" in track:
                    rows[str(track["recording_id"])] = track.get("cover_of_work")
    return [{"recording_mbid": mbid, "cover_of_work_mbid": work} for mbid, work in sorted(rows.items())]


def store_recording_works(connection, releases: Iterable[dict[str, object]], observed: datetime) -> None:
    rows = recording_work_rows(releases)
    if rows:
        connection.execute(_UPSERT_RECORDING_COVERS, {"rows": json.dumps(rows), "observed_at": observed})


# The next decisions of the active library waiting for their track recordings (0762's partial index), each with
# its release, pairing and local tracks as the matcher pairs them.
TRACK_RECORDINGS_DUE = """
    select decision.library_id, decision.album_key, decision.release_mbid::text, decision.track_pairing,
           album_tracks.tracks
    from active_library
    join library.local_album_musicbrainz_releases decision
      on decision.library_id = active_library.library_id
     and decision.state = 'release' and decision.track_recordings is null
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    cross join lateral (
      select coalesce(json_agg(json_build_object(
               'title', tracks.title, 'disc_number', nullif(tracks.disc_number, 0),
               'track_number', tracks.track_number)
               order by nullif(tracks.disc_number, 0) nulls last, tracks.track_number, tracks.title), '[]'::json) as tracks
      from library.local_tracks tracks
      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
    ) album_tracks
    order by decision.library_id, decision.album_key
    limit %(limit)s
"""

# The first pass over the albums already decided (0762): counted once, when its row does not exist yet; each batch
# moves the row in its own commit, and the first batch that finds no album ends it. One keyed row.
START_BACKFILL = """
    insert into library.musicbrainz_cover_credit_backfills (library_id, total, updated_at)
    select active_library.library_id,
           (select count(*) from library.local_album_musicbrainz_releases decision
            where decision.library_id = active_library.library_id
              and decision.state = 'release' and decision.track_recordings is null), now()
    from active_library
    where not exists (select 1 from library.musicbrainz_cover_credit_backfills backfills
                      where backfills.library_id = active_library.library_id)
    on conflict (library_id) do nothing
"""
READ_BACKFILL = """
    select backfills.done, backfills.total, backfills.completed_at is not null as completed
    from active_library
    join library.musicbrainz_cover_credit_backfills backfills on backfills.library_id = active_library.library_id
"""
ADVANCE_BACKFILL = """
    update library.musicbrainz_cover_credit_backfills backfills
    set done = backfills.done + moved.albums, total = greatest(backfills.total, backfills.done + moved.albums),
        updated_at = %(observed_at)s
    from (select rows.library_id, count(*)::integer as albums
          from jsonb_to_recordset(%(rows)s::jsonb) as rows(library_id bigint) group by rows.library_id) moved
    where backfills.library_id = moved.library_id and backfills.completed_at is null
"""
END_BACKFILL = """
    update library.musicbrainz_cover_credit_backfills backfills
    set completed_at = now(), updated_at = now()
    from active_library
    where backfills.library_id = active_library.library_id and backfills.completed_at is null
"""

STORE_TRACK_RECORDINGS = """
    update library.local_album_musicbrainz_releases decision
    set track_recordings = rows.track_recordings
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(library_id bigint, album_key text, release_mbid uuid,
                                                     track_recordings jsonb)
    where decision.library_id = rows.library_id and decision.album_key = rows.album_key
      and decision.release_mbid = rows.release_mbid and decision.state = 'release'
"""

# The covered works waiting for their original band (0762's partial index holds only them), never tried or
# failed more than a day ago; the claim stamps failed_at, so another lane skips them and a failure rests them a day.
CLAIM_WORK_ORIGINALS = """
    update integration.musicbrainz_work_originals originals
    set failed_at = %(now)s, updated_at = %(now)s
    where originals.work_mbid in (
      select work_mbid from integration.musicbrainz_work_originals
      where state is null and (failed_at is null or failed_at < %(now)s - interval '1 day')
      order by work_mbid
      limit %(limit)s
      for update skip locked)
    returning originals.work_mbid::text
"""

STORE_WORK_ORIGINALS = """
    update integration.musicbrainz_work_originals originals
    set state = rows.state, original_recording_mbid = rows.original_recording_mbid,
        original_artist_credit = rows.original_artist_credit, undetermined_way = rows.undetermined_way,
        recording_browse_ended_at = null,
        checked_at = %(observed_at)s, failed_at = null, updated_at = %(observed_at)s
    from jsonb_to_recordset(%(rows)s::jsonb) as rows(work_mbid uuid, state text, original_recording_mbid uuid,
                                                     original_artist_credit text, undetermined_way text)
    where originals.work_mbid = rows.work_mbid
"""

# A work with more recordings than one look-up reads, read further on a mirror (0998): the next such work in key
# order (0998's partial index holds only them), claimed by failed_at for a quarter of an hour, so another lane
# skips it and a stopped or failed read goes on after that from the page stored. Only once the marker row of the
# pass below exists, completed or not: without it nothing is claimed.
CLAIM_WORK_RECORDING_BROWSE = """
    update integration.musicbrainz_work_originals originals
    set failed_at = %(now)s, updated_at = %(now)s
    where originals.work_mbid = (
      select work_mbid from integration.musicbrainz_work_originals
      where state = 'undetermined' and undetermined_way = 'too_many_recordings'
        and recording_browse_ended_at is null
        and (failed_at is null or failed_at < %(now)s - interval '15 minutes')
        and exists (select 1 from integration.musicbrainz_work_original_rereads)
      order by work_mbid
      limit 1
      for update skip locked)
    returning originals.work_mbid::text, originals.recording_browse as progress
"""
# The pages read so far; a read the mirror cut short keeps its claim, so it rests.
STORE_WORK_RECORDING_BROWSE = """
    update integration.musicbrainz_work_originals originals
    set recording_browse = %(progress)s::jsonb,
        failed_at = case when %(rests)s then originals.failed_at end, updated_at = %(observed_at)s
    where originals.work_mbid = %(work_mbid)s
      and originals.state = 'undetermined' and originals.undetermined_way = 'too_many_recordings'
"""
# The further read's end, with a band or with the reason none is named.
END_WORK_RECORDING_BROWSE = """
    update integration.musicbrainz_work_originals originals
    set state = %(state)s, original_recording_mbid = %(original_recording_mbid)s,
        original_artist_credit = %(original_artist_credit)s, undetermined_way = %(undetermined_way)s,
        recording_browse = null, recording_browse_ended_at = %(observed_at)s,
        checked_at = %(observed_at)s, failed_at = null, updated_at = %(observed_at)s
    where originals.work_mbid = %(work_mbid)s
      and originals.state = 'undetermined' and originals.undetermined_way = 'too_many_recordings'
"""

# The one-time pass that reads the undetermined works again (0996), a keyed batch at a time: the next works after
# the last one it took wait again (no state, so CLAIM_WORK_ORIGINALS finds them), and the batch that finds none
# ends it. It runs only while its marker row exists and is not completed; a work read again and undetermined again
# lies before the marker's last work and is not taken twice. No row comes back when no pass runs.
REREAD_BATCH = 500
REREAD_UNDETERMINED_WORKS = """
    with pass as (
      select last_work_mbid from integration.musicbrainz_work_original_rereads
      where completed_at is null
      for update
    ), batch as (
      select originals.work_mbid
      from pass
      join integration.musicbrainz_work_originals originals
        on originals.state = 'undetermined'
       and (pass.last_work_mbid is null or originals.work_mbid > pass.last_work_mbid)
      order by originals.work_mbid
      limit %(limit)s
    ), waiting as (
      update integration.musicbrainz_work_originals originals
      set state = null, undetermined_way = null, failed_at = null, updated_at = %(now)s
      from batch
      where originals.work_mbid = batch.work_mbid
      returning originals.work_mbid
    )
    update integration.musicbrainz_work_original_rereads rereads
    set last_work_mbid = coalesce((select work_mbid from batch order by work_mbid desc limit 1), rereads.last_work_mbid),
        done = rereads.done + (select count(*) from waiting)::integer,
        total = greatest(rereads.total, rereads.done + (select count(*) from waiting)::integer),
        updated_at = %(now)s,
        completed_at = case when exists (select 1 from batch) then null else %(now)s end
    from pass
    where rereads.completed_at is null
    returning rereads.done, rereads.total, rereads.completed_at is not null as completed
"""

# One album's cover credits for Album Details: its track recordings joined by key to the works they cover and
# those works' original bands. Read inside the album's release column (library_browse_postgres).
TRACK_COVERS_SQL = """(
      select coalesce(jsonb_agg(jsonb_build_object(
               'disc_number', item ->> 'disc_number', 'track_number', item ->> 'track_number',
               'original_artist', originals.original_artist_credit)), '[]'::jsonb)
      from jsonb_array_elements(coalesce(decision.track_recordings, '[]'::jsonb)) item
      join integration.musicbrainz_recording_covers works
        on works.recording_mbid = (item ->> 'recording_mbid')::uuid
      join integration.musicbrainz_work_originals originals
        on originals.work_mbid = works.cover_of_work_mbid and originals.state = 'found')"""
