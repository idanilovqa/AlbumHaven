"""Copies of an album's songs that the stray rule does not fold, kept per changed album.

A song's copy is a live track of the same folded title, disc and track number within 2 s (a missing track
number never matches), found through 0415's index. Two things follow from it:

- A folder of loose copies (a container): files of at least 3 albums, at least 3 files, and at least 75 %
  of them copies of a song in another folder. One row per folder in ``library.local_folder_copy_classes``.
- ``metadata.incomplete_copy_of`` on an album that is an incomplete copy of a fuller one (more tracks, years
  that agree, every one of its songs a song of the fuller album at its place). Of the same folded title when
  it has 3 or more tracks; of another title, by the same album artist, only for 1 or 2 tracks in container
  folders, or one track the scan labels a loose track (a single track in a folder of unrelated tracks), and
  when exactly one album qualifies. An album folded as a stray copy gets no such link. The link
  never folds a card: the duplicate results read it as they read ``stray_duplicate_of``.

Everything is keyed: the relation pass hands in the albums a change of what a link is found by has marked
(library.copy_link_marks, written by 0948's triggers: a new input of these statements needs its place there), with
what those albums were found by before (library.copy_link_before), and the folders, copies and fuller albums
are read through their indexes. Only the one-time pass (``refresh_all_copy_folders_and_links``, with the duplicate
results' backfill) walks the library, in batches.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable

from music_app.services.album_local_membership import physical_album_folder_sql
from music_app.services.scoped_relation_projection import STRAY_NAMED_ALBUM_SQL

BATCH = 500
# The scan's membership label on a file that is a lone track among unrelated ones (album_local_membership).
LOOSE_TRACK_LABEL = "Single track in a folder of unrelated tracks"
_FOLDER = physical_album_folder_sql("files.private_path")
_OTHER_FOLDER = physical_album_folder_sql("other_files.private_path")

# Every track of the given albums, with what a copy is compared by. Gone ones too: a song that left still had
# copies whose folders and albums it changes.
_PLACED_TRACKS = """
          select tracks.id, tracks.album_id, library.duplicate_identity_text(tracks.title) as title_identity,
            tracks.track_number, coalesce(nullif(tracks.disc_number, 0), 1) as disc, tracks.duration_seconds{live}
          from library.local_tracks tracks
          where tracks.album_id = any(%(album_ids)s::bigint[])
"""
# Those, each with whether it has a live file (``live``), looked up per track: "offset 0" keeps it so. Without it
# (a "limit 1" is dropped inside an exists) the planner may read the live files of the whole library into a hash.
_GIVEN_TRACKS = _PLACED_TRACKS.format(live=""",
            exists (select 1 from library.local_track_files files
                    where files.track_id = tracks.id and files.scan_cache_stale is false offset 0) as live""")


# The same rows for the albums the array ``album_ids_sql`` names, and no read when it names none. A statement
# reads an album's tracks once: each later step reads only the albums no earlier step read, and an ordinary save
# leaves it none.
def _tracks_of(album_ids_sql: str) -> str:
    return f"""
          select tracks.* from (select {album_ids_sql} as ids) wanted
          cross join lateral ({_GIVEN_TRACKS.replace('%(album_ids)s::bigint[]', 'wanted.ids')}
                              offset 0) tracks
          where cardinality(wanted.ids) > 0"""


# A live song elsewhere that is a copy of ``mine`` (a row with title_identity, track_number, disc,
# duration_seconds): 0415's index on (folded title, number, length) reads only the matching songs.
_COPY_OF = """
                {mine}.duration_seconds > 0
                and library.duplicate_identity_text(other.title) = {mine}.title_identity
                and other.track_number = {mine}.track_number
                and other.duration_seconds between {mine}.duration_seconds - 2 and {mine}.duration_seconds + 2
                and coalesce(nullif(other.disc_number, 0), 1) = {mine}.disc
                and other.library_id = %(library_id)s
"""


# The albums an album can link to or be linked from: those of its folded title, and its artist's (by artist row).
# A link needs one or the other (``qualified`` below), and both are read through their indexes
# (local_albums_title_identity_idx, local_albums_artist_id_idx), so a song every album holds (an "Intro" on many
# albums) never reads its holders. The artist is its row: an album without one links only by its title, never by
# its album artist text alone, which has no index.
# Each an array the index is searched with once, never a join: without statistics a join nested a scan of the
# albums inside every given album, so a pass over many albums grew with their square.
def _titled_albums(titles_sql: str) -> str:
    """The albums of the folded titles the array ``titles_sql`` names, each with its folded title."""
    return f"""
      select related.id, library.duplicate_identity_text(related.title) as title_identity
      from library.local_albums related
      where related.library_id = %(library_id)s
        and library.duplicate_identity_text(related.title) = any({titles_sql})"""


def _artist_albums(album_ids_sql: str, also: str = "") -> str:
    """The albums of the artists of the albums the array ``album_ids_sql`` names, and of the artists ``also`` adds."""
    return f"""
      select related.id from library.local_albums related
      where related.artist_id = any(array(
          select given.artist_id from library.local_albums given
          where given.library_id = %(library_id)s and given.id = any({album_ids_sql})
            and given.artist_id is not null {also}))
        -- "+ 0": the artist's albums are read through the artist index and their library checked on those rows.
        -- As a plain predicate the library has indexes of its own, and without statistics the planner
        -- intersects one of them, read from end to end, with the artist's few albums.
        and related.library_id + 0 = %(library_id)s"""


# The tracks of ``held`` that hold a song of ``songs`` at its place (each names rows with _GIVEN_TRACKS's
# columns). Rows: the holding track's id and album, the song, and ``carried``, one more column of ``held``.
# No join: the songs and those albums' tracks are listed together and each track collects, by a window over
# its own title, number and disc, the songs within 2 seconds of it. A join left the method to the planner's
# row estimates: by 0415's index it read a song's holders in every album of the library, and as a loop over
# those albums' tracks it compared every song with every track.
def _copies_among(songs: str, held: str, carried: str = "") -> str:
    of_song, of_held, of_listed, of_placed = (
        (f", null::bigint as {carried}", f", held.{carried}", f", listed.{carried}", f", placed.{carried}")
        if carried else ("", "", "", ""))
    return f"""
      select distinct placed.id, placed.album_id, placed.title_identity, placed.track_number, placed.disc,
        song.duration_seconds{of_placed}
      from (select listed.id, listed.album_id, listed.title_identity, listed.track_number, listed.disc{of_listed},
              array_agg(listed.duration_seconds) filter (where listed.id is null) over (
                partition by listed.title_identity, listed.track_number, listed.disc
                order by listed.duration_seconds range between 2 preceding and 2 following) as song_lengths
            from (select distinct null::bigint as id, null::bigint as album_id, title_identity, track_number, disc,
                    duration_seconds{of_song}
                  from {songs} songs
                  where track_number is not null and title_identity <> '' and duration_seconds > 0
                  union all
                  select held.id, held.album_id, held.title_identity, held.track_number, held.disc,
                    held.duration_seconds{of_held}
                  from {held} held
                  where held.track_number is not null and held.duration_seconds is not null) listed) placed
      cross join lateral unnest(placed.song_lengths) as song(duration_seconds)
      where placed.id is not null"""


# The folders whose class a change to the given albums can move: those of their files (stale ones too: a
# file that left its folder changes that folder's counts), those files left, and those of the copies elsewhere of
# their songs and of the songs they were (``earlier``). Reads the
# given albums' tracks as ``mine`` and their files as ``mine_files``. A copy elsewhere changes class only when the
# given albums held its one copy outside its folder, so of each song at most 3 other holders are read, in any
# order:
# - if those span two folders, every holder, read or not, has one of them outside its own folder whatever the
#   given albums do, so no folder of the song's holders is affected;
# - if they all sit in one folder, that folder is affected and recounted from its files, which is right even
#   when holders not read would have kept it as it was.
# A song every album holds therefore reads 3 files, never its holders.
# ``mine_copies`` already says whether a live file's song has a live copy in another folder. Where it has none, every
# other holder sits in the file's own folder, which is affected anyway, so only songs with a copy elsewhere and
# songs without a live file are looked up.
_AFFECTED_FOLDERS = f"""
    select library_root_id, folder_key from mine_files where track_id is not null
    union
    select library_root_id, folder_key from earlier where library_root_id > 0
    union
    select holders.library_root_id, holders.folder_key from (
      select title_identity, track_number, disc, duration_seconds from mine_files
      where track_number is not null and title_identity <> ''
        and (not live or file_id in (select file_id from mine_copies where is_copy))
      union
      select title_identity, track_number, disc, duration_seconds from earlier_songs) song
    cross join lateral (
      select min(found.library_root_id) as library_root_id, min(found.folder_key) as folder_key,
        count(distinct (found.library_root_id, found.folder_key)) as folders
      from (select other_files.library_root_id, {_OTHER_FOLDER} as folder_key
            from library.local_tracks other
            join library.local_track_files other_files
              on other_files.track_id = other.id and other_files.scan_cache_stale is false
            where other.track_number is not null and {_COPY_OF.format(mine='song')}
              and (other.album_id = any(%(album_ids)s::bigint[])) is not true
            limit 3) found) holders
    where holders.folders = 1
"""

# A folder's live files and their tracks, through 0088's physical-parent index: a lateral lookup per folder
# (``{folder}`` is its row), never a scan of the library's files.
_FOLDER_TRACKS = f"""
        select files.id as file_id, tracks.id, tracks.album_id,
          library.duplicate_identity_text(tracks.title) as title_identity, tracks.track_number,
          coalesce(nullif(tracks.disc_number, 0), 1) as disc, tracks.duration_seconds
        from library.local_track_files files
        -- The track by its key, its library checked on the row: a library_id predicate in the join let the
        -- planner walk the library's tracks for every folder.
        cross join lateral (select tracks.* from library.local_tracks tracks where tracks.id = files.track_id
                            offset 0) tracks
        where files.library_root_id = {{folder}}.library_root_id and files.scan_cache_stale is false
          and {_FOLDER} = {{folder}}.folder_key and tracks.library_id = %(library_id)s offset 0"""


# Whether another live file in another folder holds the song of each of the rows ``files_sql`` names: one live copy,
# looked up through local_tracks_title_identity_number_idx (0415).
def _elsewhere(files: str, *, unless: str = "") -> str:
    return f"""
      left join lateral (
        select 1 as found from library.local_tracks other
        join library.local_track_files other_files
          on other_files.track_id = other.id and other_files.scan_cache_stale is false
        where {unless}{files}.track_number is not null and {files}.title_identity <> ''
          and other.track_number is not null and other.id <> {files}.id
          and {_COPY_OF.format(mine=files)}
          and not (other_files.library_root_id = {files}.library_root_id
                   and {_OTHER_FOLDER} = {files}.folder_key)
        limit 1) elsewhere on true"""


# Counts each folder ``folders_sql`` names (library_root_id, folder_key) from its live files (0088's
# physical-parent index) into ``counted`` and stores its class (``previous`` is the stored one). A folder
# without live files loses its row. With ``known`` the statement's ``mine_copies`` holds files it looked up already
# (file_id, is_copy); they are not looked up again.
def _classify_ctes(folders_sql: str, *, known: bool = False) -> str:
    known_copy = "folder_files.file_id in (select file_id from mine_copies where is_copy) or " if known else ""
    unless = "folder_files.file_id not in (select file_id from mine_copies) and " if known else ""
    return f"""
    folders as materialized ({folders_sql}
    ), folder_files as materialized (
      select folders.library_root_id, folders.folder_key, files.*
      from folders
      cross join lateral ({_FOLDER_TRACKS.format(folder='folders')}) files
    ), copies as materialized (
      -- Each file, and whether another live file elsewhere holds its song.
      select folder_files.library_root_id, folder_files.folder_key, folder_files.file_id, folder_files.album_id,
        {known_copy}elsewhere.found is not null as is_copy
      from folder_files{_elsewhere("folder_files", unless=unless)}
    ), tallied as (
      -- Grouped, never one CTE joined to another: a CTE has no index, so such a join can loop over it.
      select library_root_id, folder_key, count(file_id)::integer as file_count,
        count(distinct album_id)::integer as album_count, count(*) filter (where is_copy)::integer as copy_file_count
      from (select library_root_id, folder_key, null::bigint as file_id, null::bigint as album_id, false as is_copy
            from folders
            union all
            select library_root_id, folder_key, file_id, album_id, is_copy from copies) placed
      group by library_root_id, folder_key
    ), counted as (
      select tallied.*,
        album_count >= 3 and file_count >= 3 and copy_file_count * 4 >= file_count * 3 as is_copy_container
      from tallied
    ), previous as (
      select folders.library_root_id, folders.folder_key, classes.is_copy_container
      from folders
      cross join lateral (select classes.is_copy_container from library.local_folder_copy_classes classes
                          where classes.library_id = %(library_id)s and classes.library_root_id = folders.library_root_id
                            and classes.folder_key = folders.folder_key offset 0) classes
    ), removed as (
      -- Each emptied folder's row found by its key, then deleted by row id: with statistics, a delete joined
      -- to the CTE was planned as a hash join over every class of the library.
      delete from library.local_folder_copy_classes classes
      where classes.ctid = any(array(
        select found.ctid from counted
        cross join lateral (select emptied.ctid from library.local_folder_copy_classes emptied
                            where emptied.library_id = %(library_id)s
                              and emptied.library_root_id = counted.library_root_id
                              and emptied.folder_key = counted.folder_key offset 0) found
        where counted.file_count = 0))
    ), stored as (
      insert into library.local_folder_copy_classes as classes (
        library_id, library_root_id, folder_key, file_count, album_count, copy_file_count, is_copy_container,
        classified_at)
      select %(library_id)s, library_root_id, folder_key, file_count, album_count, copy_file_count,
        is_copy_container, now()
      from counted where file_count > 0
      on conflict (library_id, library_root_id, folder_key) do update
      set file_count = excluded.file_count, album_count = excluded.album_count,
        copy_file_count = excluded.copy_file_count, is_copy_container = excluded.is_copy_container,
        classified_at = excluded.classified_at
      where (classes.file_count, classes.album_count, classes.copy_file_count, classes.is_copy_container)
        is distinct from (excluded.file_count, excluded.album_count, excluded.copy_file_count,
                          excluded.is_copy_container)
    )"""


_CLASSIFY_SQL = "with " + _classify_ctes(
    "select * from unnest(%(root_ids)s::bigint[], %(folder_keys)s::text[]) as given(library_root_id, folder_key)"
) + "\n    select count(*) from counted"

# Each candidate (the albums ``album_ids_sql`` names) gets its desired link, written where it changed. A folder's
# class is the stored one, or with ``counted`` the one this statement counted where it counted one. The statement
# has read the tracks of the albums ``near_albums`` names, every candidate among them, into ``near_tracks``; other
# albums' are read here.
# Returns the albums whose link changed with the albums they linked to before and after, whose duplicates changed
# too.
def _links_ctes(album_ids_sql: str, *, counted: bool) -> str:
    # The class this statement counted for the file's folder, read from one row holding them all by folder.
    counted_class = ("""((select classes from counted_classes)
                              ->> (copy_files.library_root_id::text || '/' || copy_files.folder_key))::boolean, """
                     if counted else "")
    counted_classes = ("""counted_classes as materialized (
      select coalesce(jsonb_object_agg(library_root_id::text || '/' || folder_key, is_copy_container), '{}'::jsonb)
        as classes
      from counted
    ), """ if counted else "")
    # The album's own entry of ``desired_by_id``: its link, and the album it linked to before.
    link = "nullif(desired_by_id.links -> albums.id::text -> 'link', 'null'::jsonb)"
    return f"""
    {counted_classes}candidates as materialized (
      select albums.id, albums.album_key, albums.release_year,
        library.duplicate_identity_text(albums.title) as title_identity,
        library.duplicate_identity_text(coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name))
          as artist_identity,
        albums.metadata ? 'stray_duplicate_of' as folded
      from library.local_albums albums
      left join lateral (select artists.name from library.local_artists artists
                         where artists.id = albums.artist_id offset 0) artists on true
      where albums.library_id = %(library_id)s and albums.id = any({album_ids_sql})
        and {STRAY_NAMED_ALBUM_SQL}
    ), titled_albums as materialized (
      -- The albums of the candidates' titles, themselves among them.
      {_titled_albums("array(select title_identity from candidates where title_identity <> '')")}
    ), shared_titles as materialized (
      select title_identity from titled_albums group by title_identity having count(*) > 1
    ), linkable as materialized (
      -- The candidates that can link at all: another album has their title, or they have 1 or 2 live tracks and may
      -- link by their artist. No track of the others is compared: their desired link is none.
      -- "is true" keeps each such list a hashed look-up: as a join, without statistics, the planner loops over it.
      select id as album_id from candidates where (title_identity in (select title_identity from shared_titles)) is true
      union
      select album_id from near_tracks where live and (album_id in (select id from candidates)) is true
      group by album_id having count(*) <= 2
    ), copy_tracks as materialized (
      -- Each linkable candidate's live tracks with its album's counts and what the pairing needs of the candidate itself,
      -- which a window over the album hands from the candidate's row to its tracks. No step joins one CTE to
      -- another: a CTE has no index, and as a loop such a join compares every row of one with every row of
      -- the other.
      select placed.*
      from (select listed.id, listed.album_id, listed.title_identity, listed.track_number, listed.disc,
              listed.duration_seconds, count(listed.id) over album as track_count,
              bool_and(listed.track_number is not null and listed.title_identity <> ''
                       and listed.duration_seconds > 0) filter (where listed.id is not null) over album
                as all_placed,
              max(listed.album_title_identity) over album as album_title_identity,
              max(listed.artist_identity) over album as artist_identity,
              max(listed.release_year) over album as release_year, bool_or(listed.folded) over album as folded
            from (select tracks.id, tracks.album_id, tracks.title_identity, tracks.track_number, tracks.disc,
                    tracks.duration_seconds, null::text as album_title_identity, null::text as artist_identity,
                    null::integer as release_year, null::boolean as folded
                  from near_tracks tracks
                  where tracks.live and (tracks.album_id in (select album_id from linkable)) is true
                  union all
                  select null, id, null, null, null, null, title_identity, artist_identity, release_year, folded
                  from candidates where (id in (select album_id from linkable)) is true) listed
            window album as (partition by listed.album_id)) placed
      where placed.id is not null
    ), copy_files as materialized (
      -- The live files of candidates of 1 or 2 tracks, each with its folder and whether the scan labels it a
      -- loose track, worked out once.
      select copy_tracks.album_id, copy_tracks.track_count, files.library_root_id, files.folder_key, files.loose
      from copy_tracks
      cross join lateral (select files.library_root_id, {_FOLDER} as folder_key,
                                 files.metadata #>> '{{scan_cache,file_entry,local_album_membership_problem}}'
                                   = '{LOOSE_TRACK_LABEL}' as loose
                          from library.local_track_files files
                          where files.track_id = copy_tracks.id and files.scan_cache_stale is false offset 0) files
      where copy_tracks.track_count <= 2
    ), artist_linkable as materialized (
      -- A candidate that may link to an album of another title by its artist: of 1 or 2 tracks whose every live
      -- file sits in a container of loose copies, or of one track whose file the scan labels a loose track.
      (select album_id from copy_tracks where track_count <= 2
       except
       select copy_files.album_id from copy_files
       left join lateral (select classes.is_copy_container from library.local_folder_copy_classes classes
                          where classes.library_id = %(library_id)s and classes.library_root_id = copy_files.library_root_id
                            and classes.folder_key = copy_files.folder_key offset 0) classes on true
       where not coalesce({counted_class}classes.is_copy_container, false))
      union
      select album_id from copy_files where track_count = 1 and loose
    ), source_albums as materialized (
      -- A source of another title qualifies only for a copy that may link by its artist (artist_linkable).
      select id from titled_albums where (title_identity in (select title_identity from shared_titles)) is true
      union
      {_artist_albums('array(select album_id from artist_linkable)')}
    ), source_tracks as materialized (
      -- Those albums' live tracks, each with its album's live track count: the tracks read already, and the
      -- other albums' read here.
      select tracks.*, count(*) over (partition by tracks.album_id) as track_count
      from (select * from near_tracks where album_id = any(array(select id from source_albums))
            union all
            ({_tracks_of('array(select id from source_albums except select id from near_albums)')})) tracks
      where tracks.live
    ), source_songs as materialized (
      -- The live tracks holding the candidates' songs in albums of their title or artist (only those qualify)
      -- of more tracks than the smallest candidate, with their album's live track count: only a fuller album can
      -- be a source, so equal copies of one song never pair up.
      select copies.*, source_album.pair_keys
      from ({_copies_among('copy_tracks', 'source_tracks', 'track_count')}) copies
      cross join lateral (
        -- What a copy can be paired with this album by: its title, and its artist (see pair_key below).
        select array_remove(array[
                 't:' || library.duplicate_identity_text(albums.title),
                 'a:' || nullif(library.duplicate_identity_text(
                           coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name)), '')],
                 null) as pair_keys
        from library.local_albums albums
        left join lateral (select artists.name from library.local_artists artists
                           where artists.id = albums.artist_id offset 0) artists on true
        where albums.id = copies.album_id offset 0) source_album
      where copies.track_count > (select min(track_count) from copy_tracks)
    ), matched as materialized (
      -- Per candidate and fuller album, how many of the candidate's songs it holds at their place: each song's
      -- copies and sources meet in one grouped pass, so the work is the pairs themselves. A copy meets only the
      -- sources it could qualify with (below): those of its own title when it has 3 tracks or more, and those
      -- of its artist when it may link by artist (artist_linkable). So a song every album holds (a generated
      -- library's "Track 1") pairs no unrelated albums: the pairs grow with the albums, never with copies
      -- times sources.
      select copy.album_id as copy_id, source.album_id as source_id, source.track_count,
        count(distinct copy.id) as songs, copy.track_count as copy_track_count, copy.all_placed,
        copy.album_title_identity, copy.artist_identity, copy.release_year, copy.folded
      from (select jsonb_agg(placed.copy_track) filter (where placed.copy_track is not null) as copies,
                   jsonb_agg(placed.source_song) filter (where placed.source_song is not null) as sources
            from (select title_identity, track_number, disc, duration_seconds, pair_key,
                         jsonb_build_object('id', id, 'album_id', album_id, 'track_count', track_count,
                                            'all_placed', all_placed, 'album_title_identity', album_title_identity,
                                            'artist_identity', artist_identity, 'release_year', release_year,
                                            'folded', folded) as copy_track,
                         null::jsonb as source_song
                  from copy_tracks
                  cross join lateral unnest(array_remove(array[
                    case when track_count >= 3 then 't:' || album_title_identity end,
                    case when album_id in (select album_id from artist_linkable)
                         then 'a:' || nullif(artist_identity, '') end], null)) as pair_key
                  union all
                  select title_identity, track_number, disc, duration_seconds, pair_key, null,
                         jsonb_build_object('album_id', album_id, 'track_count', track_count)
                  from source_songs cross join lateral unnest(source_songs.pair_keys) as pair_key) placed
            where pair_key is not null
            group by title_identity, track_number, disc, duration_seconds, pair_key) song
      cross join lateral jsonb_to_recordset(song.copies) as copy(
        id bigint, album_id bigint, track_count bigint, all_placed boolean, album_title_identity text,
        artist_identity text, release_year integer, folded boolean)
      cross join lateral jsonb_to_recordset(song.sources) as source(album_id bigint, track_count bigint)
      where source.album_id <> copy.album_id and source.track_count > copy.track_count
      group by copy.album_id, source.album_id, source.track_count, copy.track_count, copy.all_placed,
        copy.album_title_identity, copy.artist_identity, copy.release_year, copy.folded
    ), qualified as materialized (
      select matched.copy_id, sources.id as source_id, sources.album_key as source_key, matched.track_count,
        library.duplicate_identity_text(sources.title) = matched.album_title_identity as same_title
      from matched
      cross join lateral (select sources.* from library.local_albums sources where sources.id = matched.source_id
                          offset 0) sources
      left join lateral (select source_artists.name from library.local_artists source_artists
                         where source_artists.id = sources.artist_id offset 0) source_artists on true
      where matched.all_placed and matched.songs = matched.copy_track_count
        and not matched.folded
        and not (sources.metadata ? 'stray_duplicate_of')
        and (sources.release_year is null or matched.release_year is null
             or sources.release_year = matched.release_year)
        and (
          (matched.copy_track_count >= 3
           and library.duplicate_identity_text(sources.title) = matched.album_title_identity)
          or (matched.copy_id in (select album_id from artist_linkable)
              and library.duplicate_identity_text(sources.title) <> matched.album_title_identity
              and matched.artist_identity <> ''
              and library.duplicate_identity_text(
                    coalesce(nullif(sources.metadata ->> 'album_artist', ''), source_artists.name))
                  = matched.artist_identity)
        )
    ), chosen as materialized (
      select distinct on (copy_id) copy_id, source_id, source_key
      from (select qualified.*, count(*) over (partition by copy_id) as choices from qualified) qualified
      where same_title or choices = 1
      order by copy_id, same_title desc, track_count desc, source_id
    ), desired as materialized (
      -- Every given album, with its chosen link and the link it holds now: grouped, not joined to the CTE.
      select id, (array_agg(link) filter (where link is not null))[1] as link,
        min(previous_owner_id) as previous_owner_id, bool_or(held) as held
      from (select albums.id, null::jsonb as link,
                   (albums.metadata #>> '{{incomplete_copy_of,album_id}}')::bigint as previous_owner_id,
                   true as held
            from library.local_albums albums
            where albums.library_id = %(library_id)s and albums.id = any({album_ids_sql})
            union all
            select copy_id, jsonb_build_object('album_id', source_id, 'album_key', source_key), null, false
            from chosen) given
      group by id
      having bool_or(held)
    ), desired_by_id as materialized (
      -- One row holding every desired link by album id. The update reads its album's entry from it, so it joins
      -- its albums to no CTE.
      select coalesce(jsonb_object_agg(id::text, jsonb_build_object('link', link, 'previous', previous_owner_id)),
                      '{{}}'::jsonb) as links
      from desired
    ), changed as (
      update library.local_albums albums
      set metadata = case when {link} is null
        then coalesce(albums.metadata, '{{}}'::jsonb) - 'incomplete_copy_of'
        else jsonb_set(coalesce(albums.metadata, '{{}}'::jsonb), '{{incomplete_copy_of}}', {link}, true) end
      from desired_by_id
      where albums.id = any(array(select id from desired))
        and albums.library_id = %(library_id)s
        and albums.metadata -> 'incomplete_copy_of' is distinct from {link}
      returning albums.id, ({link} ->> 'album_id')::bigint as owner_id,
        (desired_by_id.links -> albums.id::text ->> 'previous')::bigint as previous_owner_id
    )"""


_LINKED = """
    select id from changed
    union select owner_id from changed where owner_id is not null
    union select previous_owner_id from changed where previous_owner_id is not null"""

# The batch's tracks are asked for by a sub-select, here and in the relation pass's ``mine``: from the list itself
# the planner knows its length, and for a whole batch it may read every track of the library instead of theirs.
_LINKS_SQL = (f"""with near_albums as materialized (
      select unnest(%(album_ids)s::bigint[]) as id
    ), near_tracks as materialized ({_GIVEN_TRACKS.replace('%(album_ids)s::bigint[]',
                                                           'array(select id from near_albums)')}
    ), """ + _links_ctes("%(album_ids)s::bigint[]", counted=False) + _LINKED)

# What the given albums were found by before their changes (library.copy_link_before), read by album and used up by
# the same statement: it works with the library as it is after exactly those changes. A song changed by several writes
# has a row for each: the links stored now were found by one of them. An album's old title needs none: a copy that
# has the title of its source is linked to it, and ``relinked_copies`` finds it by that link.
_EARLIER_CTES = """
    earlier as materialized (
      select held.* from (select distinct unnest(%(album_ids)s::bigint[]) as id) given
      cross join lateral (select stored.ctid as row_id, stored.* from library.copy_link_before stored
                          where stored.library_id = %(library_id)s and stored.album_id = given.id offset 0) held
    ), used_earlier as (
      delete from library.copy_link_before used where used.ctid = any(array(select row_id from earlier))
    ), earlier_songs as materialized (
      select distinct library.duplicate_identity_text(title) as title_identity, track_number,
        coalesce(nullif(disc_number, 0), 1) as disc, duration_seconds
      from earlier where track_id > 0 and track_number is not null and library.duplicate_identity_text(title) <> ''
    )"""

# The relation pass's step, as common table expressions of a statement it sends only for marked albums: the
# folders of the albums ``%(copy_album_ids)s`` names and of their songs' copies are counted and
# stored, then those albums, the albums of folders whose class flipped, the albums holding copies of their songs
# and the copies linked to them are relinked. The relink reads the classes counted here for those folders (the
# statement's own write is not visible to it) and the stored ones elsewhere. ``copy_linked`` names the albums
# whose links changed and the albums linked. It writes only folder classes and albums' links.
_RELINKED_TITLES = """array(
          select library.duplicate_identity_text(given.title) from library.local_albums given
          where given.library_id = %(library_id)s and given.id = any(array(select album_id from relinked))
            and library.duplicate_identity_text(given.title) <> '')"""
_RELINKED_SONGS = """(
        select title_identity, track_number, disc, duration_seconds from near_tracks
        where album_id = any(array(select album_id from relinked))
        union all select title_identity, track_number, disc, duration_seconds from earlier_songs)"""
COPY_LINK_CTES = (f"""{_EARLIER_CTES}, mine as materialized ({_PLACED_TRACKS.format(live="").replace(
        '%(album_ids)s::bigint[]', 'array(select unnest(%(album_ids)s::bigint[]))')}
    ), mine_files as materialized (
      -- Each with its files, read once: the folders they are in, and which of the tracks are live. A track without
      -- a file keeps one row.
      select mine.*, files.file_id, files.track_id, files.library_root_id, files.folder_key,
        coalesce(files.live, false) as live
      from mine
      left join lateral (select files.id as file_id, files.track_id, files.library_root_id, {_FOLDER} as folder_key,
                           files.scan_cache_stale is false as live
                         from library.local_track_files files where files.track_id = mine.id offset 0) files on true
    ), mine_copies as materialized (
      -- Each of their live files, and whether another live file in another folder holds its song.
      select live_files.file_id, elsewhere.found is not null as is_copy
      from (select * from mine_files where live) live_files{_elsewhere("live_files")}
    ), affected as materialized ({_AFFECTED_FOLDERS}
    ), {_classify_ctes("select library_root_id, folder_key from affected", known=True)},
    relinked as materialized (
      select unnest(%(album_ids)s::bigint[]) as album_id
      union
      select tracks.album_id from counted
      left join previous using (library_root_id, folder_key)
      cross join lateral ({_FOLDER_TRACKS.format(folder='counted')}) tracks
      where coalesce(previous.is_copy_container, false) <> counted.is_copy_container
        and tracks.album_id is not null
    ), relinked_related as materialized (
      -- The other albums that can link to them: those of their title, and their artist's of 1 or 2 live tracks (a
      -- larger album links only by its title). So an artist's many albums are counted, never read.
      select titled.id from ({_titled_albums(_RELINKED_TITLES)}) titled
      union
      select small.id
      from ({_artist_albums('array(select album_id from relinked)',
                            'union all select artist_id from earlier where artist_id > 0')} except select album_id from relinked) small
      cross join lateral (
        select count(*) as live_tracks
        from (select 1 from library.local_tracks tracks
              where tracks.album_id = small.id
                and exists (select 1 from library.local_track_files files
                            where files.track_id = tracks.id and files.scan_cache_stale is false offset 0)
              limit 3) counted_tracks offset 0) held
      where held.live_tracks between 1 and 2
    ), relinked_copies as materialized (
      -- The copies linked to them now.
      select linked.id from library.local_albums linked
      where linked.library_id = %(library_id)s
        and linked.metadata #>> '{{incomplete_copy_of,album_id}}' = any(array(select album_id::text from relinked))
    ), near_albums as materialized (
      select album_id as id from relinked union select id from relinked_related union select id from relinked_copies
    ), near_tracks as materialized (
      -- Their tracks: the given albums' as ``mine`` read them, the others' read here.
      -- One row per track from its file rows, never a look into ``mine_files`` per track: a large batch's look was
      -- not hashed, and each track read half the batch's files.
      (select distinct on (id) id, album_id, title_identity, track_number, disc, duration_seconds, live
       from mine_files order by id, live desc)
      union all
      ({_tracks_of('array(select id from near_albums except select unnest(%(album_ids)s::bigint[]))')})
    ), link_candidates as materialized (
      -- Themselves, the albums of their title or artist holding copies of their songs, or of the songs those were (a
      -- copy of a fuller album holds copies of its songs, and so does the fuller album of a copy; only those can
      -- link to them or have them as a source), and the copies linked to them.
      select album_id from relinked
      union
      select other.album_id
      from ({_copies_among(_RELINKED_SONGS, 'near_tracks')}) other
      union
      select id from relinked_copies
    ), {_links_ctes("array(select album_id from link_candidates)", counted=True)},
    copy_linked as ({_LINKED}
    )""").replace("%(album_ids)s", "%(copy_album_ids)s")


def _ids(values: Iterable[object]) -> list[int]:
    return sorted({int(value) for value in values if value and int(value) > 0})


def refresh_all_copy_folders_and_links(
    connection, library_id: int, report: Callable[[str, int, int], None] | None = None,
) -> None:
    """The one-time pass: every folder with live files, then every album, in keyed batches with progress. The marks
    from before it (0948) are used up; a pass that does not end runs again."""
    connection.execute("delete from library.copy_link_marks where library_id = %s", (library_id,))
    connection.execute("delete from library.copy_link_before where library_id = %s", (library_id,))
    # Every folder with live files, and every stored one (a folder whose files all left loses its row).
    folders = [(int(row["library_root_id"]), str(row["folder_key"])) for row in connection.execute(
        f"""select files.library_root_id, {_FOLDER} as folder_key
            from library.local_track_files files
            join library.library_roots roots on roots.id = files.library_root_id and roots.library_id = %(library_id)s
            where files.scan_cache_stale is false
            union
            select library_root_id, folder_key from library.local_folder_copy_classes where library_id = %(library_id)s
            order by 1, 2""", {"library_id": library_id}).fetchall()]
    for start in range(0, len(folders), BATCH):
        batch = folders[start:start + BATCH]
        connection.execute(_CLASSIFY_SQL, {"library_id": library_id, "root_ids": [root for root, _key in batch],
                                           "folder_keys": [key for _root, key in batch]})
        if report:
            report("Copy folders", min(start + BATCH, len(folders)), len(folders))
    album_ids = _ids(row["id"] for row in connection.execute(
        "select id from library.local_albums where library_id = %s order by id", (library_id,)).fetchall())
    for start in range(0, len(album_ids), BATCH):
        connection.execute(_LINKS_SQL, {"library_id": library_id, "album_ids": album_ids[start:start + BATCH]})
        if report:
            report("Copy links", min(start + BATCH, len(album_ids)), len(album_ids))
