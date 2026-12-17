"""Copies of an album's songs that the stray rule does not fold, kept per changed album.

A song's copy is a live track of the same folded title, disc and track number within 2 s (a missing track
number never matches), found through 0415's index. Two things follow from it:

- A folder of loose copies (a container): files of at least 3 albums, at least 3 files, and at least 75 %
  of them copies of a song in another folder. One row per folder in ``library.local_folder_copy_classes``.
- ``metadata.incomplete_copy_of`` on an album that is an incomplete copy of a fuller one (more tracks, years
  that agree, every one of its songs a song of the fuller album at its place). Of the same folded title when
  it has 3 or more tracks; of another title, by the same album artist, only for 1 or 2 tracks in container
  folders and when exactly one album qualifies. An album folded as a stray copy gets no such link. The link
  never folds a card: the duplicate results read it as they read ``stray_duplicate_of``.

Everything is keyed: the relation pass hands in the albums it publishes, and the folders, copies and fuller
albums are read through their indexes. Only the one-time pass (``refresh_all_copy_folders_and_links``, with
the duplicate results' backfill) walks the library, in batches.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable

from music_app.services.album_local_membership import physical_album_folder_sql
from music_app.services.scoped_relation_projection import STRAY_NAMED_ALBUM_SQL

BATCH = 500
_FOLDER = physical_album_folder_sql("files.private_path")
_OTHER_FOLDER = physical_album_folder_sql("other_files.private_path")

# Every track of the given albums, with what a copy is compared by. Gone ones too: a song that left still had
# copies whose folders and albums it changes.
_GIVEN_TRACKS = """
          select tracks.id, tracks.album_id, library.duplicate_identity_text(tracks.title) as title_identity,
            tracks.track_number, coalesce(nullif(tracks.disc_number, 0), 1) as disc, tracks.duration_seconds
          from library.local_tracks tracks
          where tracks.album_id = any(%(album_ids)s::bigint[])
"""
# Those with a live file.
_LIVE_TRACKS = _GIVEN_TRACKS + """            and exists (select 1 from library.local_track_files files
                        where files.track_id = tracks.id and files.scan_cache_stale is false)
"""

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


# The tracks holding the distinct songs of ``tracks`` (a CTE with title_identity, track_number, disc and
# duration_seconds), those tracks among them: a song held by many albums is looked up once, so the rows grow with
# its holders, never with holders times holders. Rows: the holding track's id and album, and the song.
def _copies_of(tracks: str) -> str:
    return f"""
      select distinct other.id, other.album_id, song.title_identity, song.track_number, song.disc,
        song.duration_seconds
      from (select distinct title_identity, track_number, disc, duration_seconds from {tracks}
            where track_number is not null and title_identity <> '') song
      join library.local_tracks other on {_COPY_OF.format(mine='song')}"""


# The folders whose class a change to the given albums can move: those of their files (stale ones too: a
# file that left its folder changes that folder's counts) and those of their songs' copies elsewhere. Reads the
# given albums' tracks as ``mine``.
_AFFECTED_FOLDERS = f"""
    select files.library_root_id, {_FOLDER} as folder_key
    from library.local_tracks tracks
    join library.local_track_files files on files.track_id = tracks.id
    where tracks.album_id = any(%(album_ids)s::bigint[])
    union
    select other_files.library_root_id, {_OTHER_FOLDER}
    from ({_copies_of('mine')}) other
    join library.local_track_files other_files
      on other_files.track_id = other.id and other_files.scan_cache_stale is false
"""

# Counts each folder ``folders_sql`` names (library_root_id, folder_key) from its live files (0088's
# physical-parent index) into ``counted`` and stores its class (``previous`` is the stored one). A folder
# without live files loses its row.
def _classify_ctes(folders_sql: str) -> str:
    return f"""
    folders as materialized ({folders_sql}
    ), folder_files as materialized (
      select folders.library_root_id, folders.folder_key, files.id as file_id, tracks.id, tracks.album_id,
        library.duplicate_identity_text(tracks.title) as title_identity, tracks.track_number,
        coalesce(nullif(tracks.disc_number, 0), 1) as disc, tracks.duration_seconds
      from folders
      join library.local_track_files files
        on files.library_root_id = folders.library_root_id and files.scan_cache_stale is false
       and {_FOLDER} = folders.folder_key
      join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = %(library_id)s
    ), copies as materialized (
      select folder_files.file_id from folder_files
      where folder_files.track_number is not null and folder_files.title_identity <> ''
        and exists (
          select 1 from library.local_tracks other
          join library.local_track_files other_files
            on other_files.track_id = other.id and other_files.scan_cache_stale is false
          where other.id <> folder_files.id and {_COPY_OF.format(mine='folder_files')}
            and not (other_files.library_root_id = folder_files.library_root_id
                     and {_OTHER_FOLDER} = folder_files.folder_key))
    ), tallied as (
      select folders.library_root_id, folders.folder_key, count(folder_files.file_id)::integer as file_count,
        count(distinct folder_files.album_id)::integer as album_count, count(copies.file_id)::integer as copy_file_count
      from folders
      left join folder_files using (library_root_id, folder_key)
      left join copies on copies.file_id = folder_files.file_id
      group by folders.library_root_id, folders.folder_key
    ), counted as (
      select tallied.*,
        album_count >= 3 and file_count >= 3 and copy_file_count * 4 >= file_count * 3 as is_copy_container
      from tallied
    ), previous as (
      select classes.library_root_id, classes.folder_key, classes.is_copy_container
      from library.local_folder_copy_classes classes
      join folders using (library_root_id, folder_key)
      where classes.library_id = %(library_id)s
    ), removed as (
      delete from library.local_folder_copy_classes classes using counted
      where classes.library_id = %(library_id)s and classes.library_root_id = counted.library_root_id
        and classes.folder_key = counted.folder_key and counted.file_count = 0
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
# class is the stored one, or with ``counted`` the one this statement counted where it counted one. Returns the
# albums whose link changed with the albums they linked to before and after, whose duplicates changed too.
def _links_ctes(album_ids_sql: str, *, counted: bool) -> str:
    counted_join = ("""left join counted on counted.library_root_id = copy_files.library_root_id
        and counted.folder_key = copy_files.folder_key""" if counted else "")
    counted_class = "counted.is_copy_container, " if counted else ""
    return f"""
    candidates as materialized (
      select albums.id, albums.album_key, albums.release_year,
        library.duplicate_identity_text(albums.title) as title_identity,
        library.duplicate_identity_text(coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name))
          as artist_identity,
        albums.metadata ? 'stray_duplicate_of' as folded
      from library.local_albums albums
      left join library.local_artists artists on artists.id = albums.artist_id
      where albums.library_id = %(library_id)s and albums.id = any({album_ids_sql})
        and {STRAY_NAMED_ALBUM_SQL}
    ), copy_tracks as materialized ({_LIVE_TRACKS.replace('%(album_ids)s::bigint[]', 'array(select id from candidates)')}
    ), copy_sizes as materialized (
      select album_id, count(*) as track_count, bool_and(track_number is not null and title_identity <> ''
                                                         and duration_seconds > 0) as all_placed
      from copy_tracks group by album_id
    ), copy_files as materialized (
      -- The live files of candidates of 1 or 2 tracks, each with its folder, worked out once.
      select copy_tracks.album_id, files.library_root_id, {_FOLDER} as folder_key
      from copy_sizes
      join copy_tracks on copy_tracks.album_id = copy_sizes.album_id
      join library.local_track_files files on files.track_id = copy_tracks.id and files.scan_cache_stale is false
      where copy_sizes.track_count <= 2
    ), in_containers as materialized (
      -- A candidate of 1 or 2 tracks whose every live file sits in a container of loose copies.
      select album_id from copy_sizes where track_count <= 2
      except
      select copy_files.album_id from copy_files
      left join library.local_folder_copy_classes classes on classes.library_id = %(library_id)s
        and classes.library_root_id = copy_files.library_root_id and classes.folder_key = copy_files.folder_key
      {counted_join}
      where not coalesce({counted_class}classes.is_copy_container, false)
    ), copy_songs as materialized (
      -- The live tracks holding the candidates' songs (theirs too: ``matched`` skips a candidate's own album).
      select copies.* from ({_copies_of('copy_tracks')}) copies
      where copies.album_id is not null and exists (
        select 1 from library.local_track_files other_files
        where other_files.track_id = copies.id and other_files.scan_cache_stale is false)
    ), source_sizes as materialized (
      -- The live track count of each album holding them, kept where it is more than the smallest candidate's:
      -- only a fuller album can be a source, so equal copies of one song never pair up.
      select sources.album_id, count(*) as track_count
      from (select distinct album_id from copy_songs) sources
      join library.local_tracks tracks on tracks.album_id = sources.album_id
      where exists (select 1 from library.local_track_files files
                    where files.track_id = tracks.id and files.scan_cache_stale is false)
      group by sources.album_id
      having count(*) > (select min(track_count) from copy_sizes)
    ), matched as materialized (
      -- Per candidate and fuller album, how many of the candidate's songs it holds at their place.
      select copy_tracks.album_id as copy_id, copy_songs.album_id as source_id, source_sizes.track_count,
        count(distinct copy_tracks.id) as songs
      from source_sizes
      join copy_songs on copy_songs.album_id = source_sizes.album_id
      join copy_tracks on copy_tracks.album_id <> copy_songs.album_id
        and (copy_tracks.title_identity, copy_tracks.track_number, copy_tracks.disc, copy_tracks.duration_seconds)
          = (copy_songs.title_identity, copy_songs.track_number, copy_songs.disc, copy_songs.duration_seconds)
      join copy_sizes on copy_sizes.album_id = copy_tracks.album_id and source_sizes.track_count > copy_sizes.track_count
      group by copy_tracks.album_id, copy_songs.album_id, source_sizes.track_count
    ), qualified as materialized (
      select candidates.id as copy_id, sources.id as source_id, sources.album_key as source_key,
        matched.track_count, library.duplicate_identity_text(sources.title) = candidates.title_identity
          as same_title
      from candidates
      join copy_sizes on copy_sizes.album_id = candidates.id and copy_sizes.all_placed
      join matched on matched.copy_id = candidates.id and matched.songs = copy_sizes.track_count
      join library.local_albums sources on sources.id = matched.source_id
      left join library.local_artists source_artists on source_artists.id = sources.artist_id
      where not candidates.folded
        and not (sources.metadata ? 'stray_duplicate_of')
        and (sources.release_year is null or candidates.release_year is null
             or sources.release_year = candidates.release_year)
        and (
          (copy_sizes.track_count >= 3
           and library.duplicate_identity_text(sources.title) = candidates.title_identity)
          or (candidates.id in (select album_id from in_containers)
              and library.duplicate_identity_text(sources.title) <> candidates.title_identity
              and candidates.artist_identity <> ''
              and library.duplicate_identity_text(
                    coalesce(nullif(sources.metadata ->> 'album_artist', ''), source_artists.name))
                  = candidates.artist_identity)
        )
    ), chosen as materialized (
      select distinct on (copy_id) copy_id, source_id, source_key
      from qualified
      where same_title or (select count(*) from qualified other where other.copy_id = qualified.copy_id) = 1
      order by copy_id, same_title desc, track_count desc, source_id
    ), desired as materialized (
      select albums.id,
        case when chosen.source_id is null then null
          else jsonb_build_object('album_id', chosen.source_id, 'album_key', chosen.source_key) end as link
      from library.local_albums albums
      left join chosen on chosen.copy_id = albums.id
      where albums.library_id = %(library_id)s and albums.id = any({album_ids_sql})
    ), changed as (
      update library.local_albums albums
      set metadata = case when desired.link is null
        then coalesce(albums.metadata, '{{}}'::jsonb) - 'incomplete_copy_of'
        else jsonb_set(coalesce(albums.metadata, '{{}}'::jsonb), '{{incomplete_copy_of}}', desired.link, true) end
      from desired
      join library.local_albums previous on previous.id = desired.id
      where albums.id = desired.id and albums.library_id = %(library_id)s
        and albums.metadata -> 'incomplete_copy_of' is distinct from desired.link
      returning albums.id, (desired.link ->> 'album_id')::bigint as owner_id,
        (previous.metadata #>> '{{incomplete_copy_of,album_id}}')::bigint as previous_owner_id
    )"""


_LINKED = """
    select id from changed
    union select owner_id from changed where owner_id is not null
    union select previous_owner_id from changed where previous_owner_id is not null"""

_LINKS_SQL = "with " + _links_ctes("%(album_ids)s::bigint[]", counted=False) + _LINKED

# The relation pass's step, as common table expressions the pass puts in a statement of its own (it adds no
# statement): the folders of the albums ``%(copy_album_ids)s`` names and of their songs' copies are counted and
# stored, then those albums, the albums of folders whose class flipped, the albums holding copies of their songs
# and the copies linked to them are relinked. The relink reads the classes counted here for those folders (the
# statement's own write is not visible to it) and the stored ones elsewhere. ``copy_linked`` names the albums
# whose links changed and the albums linked. It writes only folder classes and albums' links.
COPY_LINK_CTES = (f"""
    mine as materialized ({_GIVEN_TRACKS}
    ), affected as materialized ({_AFFECTED_FOLDERS}
    ), {_classify_ctes("select library_root_id, folder_key from affected")},
    relinked as materialized (
      select unnest(%(album_ids)s::bigint[]) as album_id
      union
      select tracks.album_id from counted
      left join previous using (library_root_id, folder_key)
      join library.local_track_files files
        on files.library_root_id = counted.library_root_id and files.scan_cache_stale is false
       and {_FOLDER} = counted.folder_key
      join library.local_tracks tracks on tracks.id = files.track_id
      where coalesce(previous.is_copy_container, false) <> counted.is_copy_container
        and tracks.library_id = %(library_id)s and tracks.album_id is not null
    ), relinked_tracks as materialized ({_GIVEN_TRACKS.replace('%(album_ids)s::bigint[]', 'array(select album_id from relinked)')}
    ), link_candidates as materialized (
      -- Themselves, the albums holding copies of their songs (a copy of a fuller album holds copies of its
      -- songs, and so does the fuller album of a copy), and the copies linked to them.
      select album_id from relinked
      union
      select other.album_id from ({_copies_of('relinked_tracks')}) other
      where other.album_id is not null
      union
      select linked.id from library.local_albums linked
      where linked.library_id = %(library_id)s
        and linked.metadata #>> '{{incomplete_copy_of,album_id}}' = any(array(select album_id::text from relinked))
    ), {_links_ctes("array(select album_id from link_candidates)", counted=True)},
    copy_linked as ({_LINKED}
    )""").replace("%(album_ids)s", "%(copy_album_ids)s")


def _ids(values: Iterable[object]) -> list[int]:
    return sorted({int(value) for value in values if value and int(value) > 0})


def refresh_all_copy_folders_and_links(
    connection, library_id: int, report: Callable[[str, int, int], None] | None = None,
) -> None:
    """The one-time pass: every folder with live files, then every album, in keyed batches with progress."""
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
