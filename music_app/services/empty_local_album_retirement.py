"""Retirement of local album rows that no longer own any track.

A scan or watcher publication moves a track to another album row when its
identity changes (for example an edition or album-key change). The row it
leaves stays behind with zero tracks: it is in no gallery or Problematic Files
projection, but it still counts as an album. Retiring that row belongs to the
same transaction as the move.

A row with no track of any state is retired whatever it holds: the rows that hang on it go with it, by foreign key
or, for rows keyed by its album key, by library.delete_retired_album_key_rows
(migration 0431). Before that, a move carries the album's ratings (album and
disc), its MusicBrainz artist identity and what a person decided about it
(emptied_album_choices) to each successor row its tracks went to, unless the
successor already holds its own. A row that still
holds a track, such as an album whose files are all missing ("Album not
found"), is never touched here.

One move carries nothing: every song of an album joins one album that already held songs of its own (a rename
onto another album's name). That album's row is kept, empty, with all
it holds, and the album the songs joined gets nothing of it (library.local_album_song_returns, migration 0994).
Renamed back, the songs are on their album as it was. The row goes, as any empty row does, with the first move
out of the joined album after which none of those songs is on it any more.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from music_app.services.album_part_carry_over import _DISC_RAW_SQL, DISC_KEY_SQL
from music_app.services.edit_tag_timings import persistence_stage
from music_app.services.emptied_album_choices import HOLDS_SQL, KINDS, UNUSED_MARKS_SQL, carry_choices

# Every table whose foreign key to library.local_albums cascades with the row. Retiring an empty album deletes
# them all, the choices a person made on it included; a move carries those to the
# successor first (below and emptied_album_choices). The live contract test checks that no foreign key is missing here.
ALBUM_CHILD_TABLES = frozenset(
    {
        "library.local_tracks",
        "library.local_album_featured_artists",
        "library.local_album_cover_candidate_snapshots",
        "library.cover_lookup_pasted_images",
        "library.album_cover_save_orders",
        # Derived from the album's own saved cover selection (0381); it goes with the album.
        "library.ordered_cover_sources",
        # Discogs fallback releases (Delivery 2).
        "library.local_album_discogs_releases",
        # Data correction summaries (S4), recomputed from tags and the release decision.
        "library.local_album_musicbrainz_corrections",
        "library.local_album_musicbrainz_correction_rows",
        # The Edits Queue's counts of those rows, one per album and section (0260); keyed to the album itself
        # since 0769, so a count never outlives the album whose rows it counts.
        "library.local_album_musicbrainz_correction_groups",
        # Why a change's last write left its file as it was (0961), with the change's album.
        "library.local_album_musicbrainz_correction_failures",
        # A started write still to be tried for the album (0972): its changes go with the album, and so does the try.
        "library.musicbrainz_write_tries",
        # Album Latin titles (S7, 0256), remade from the title by the background refresh.
        "library.local_album_latin_titles",
        # What Problematic Files proposes for an undecided album (0259), remade by a re-check.
        "library.local_album_artist_suggestions",
        # The matcher's proposals for Edits Queue (0281), remade by the next match.
        "library.local_album_musicbrainz_proposals",
        # Release groups MusicBrainz Info proposes for an undecided album (0427), remade by a re-check.
        "library.local_album_musicbrainz_release_suggestions",
        # Derived display rows, remade by their refreshes: disc-split sets (0279), separation parts (0422),
        # MusicBrainz leftovers (0288), file-name evidence (0285) and the Series tree (0398, 0957).
        "library.album_disc_split_displays",
        "library.album_separation_parts",
        "library.local_album_musicbrainz_leftovers",
        "library.local_album_filename_evidence",
        "library.series_tree_albums",
        "library.series_hidden_editions",
        # Discogs's answer for the album (0272) and the automatic artist lookup it queued (0403).
        "library.local_album_discogs_lookups",
        "ops.metadata_enrichment_jobs",
        # The owner's choices on the album and the matcher's MusicBrainz release decisions.
        "app.album_ratings",
        "library.local_album_additional_artworks",
        "app.album_disc_ratings",
        "library.local_album_artist_identities",
        "library.local_mbid_assertions",
        "library.local_album_musicbrainz_releases",
        "library.musicbrainz_contribution_flags",
        # The library owner's MusicBrainz lookups (S5) and approved data corrections (S4).
        "ops.musicbrainz_lookup_requests",
        "ops.musicbrainz_correction_queue",
        # The library owner's undo, skip and approval of data corrections (S4).
        "library.local_album_musicbrainz_correction_decisions",
        # A difference from the matched release, or an unlink, the user confirmed (0271).
        "library.local_album_tag_exceptions",
        "library.local_album_release_unlinks",
        # The releases picked by hand, each with the album's rows of before, for its Undo (0975).
        "library.musicbrainz_release_choices",
        # The user's choice to keep an Edit Tags merge as one album (0429).
        "library.album_keep_together",
        # The join album separation remembers for the family (0464), remade by the pass.
        "library.album_separation_joins",
        # The album's look-up by sound (0955): what its songs are together, remade for the album the songs went
        # to while that one has no certain match. Each song's own sound (library.track_sounds) hangs on its track
        # and moves with it, so no song is asked again.
        "library.sound_lookups",
        # The songs an album kept empty waits for, and those an album took from one (0994).
        "library.local_album_song_returns",
        # That the album is kept without songs (0994), for the lists of albums.
        "library.local_albums_without_songs",
    }
)

# Tables whose rows stay when their album is retired: the foreign key clears their album key instead of deleting
# them. A move carries nothing of theirs to the successor row.
ALBUM_OUTLIVING_TABLES = frozenset(
    {
        # A finished split or conversion (0769). Without its album it is listed nowhere, but its old files are
        # still settled in the Recycle Bin and its Log History entry is still completed from this row.
        "library.replaced_file_changes",
    }
)

# True when the row (alias `album`) has no track of any state.
_NO_TRACK_SQL = """not exists (
      select 1 from library.local_tracks as track
      where track.album_id = album.id)"""
# True when the row (alias `album`) has no track of any state and is not a bonus album whose songs a bonus-only
# join put on its main album (album_bonus_joins, applied): that row stays, with its id, key and all it holds,
# for the songs to go back to.
_SONG_RETURNS = "library.local_album_song_returns"
# One row per album kept without songs: what the lists of albums read, by the album's key, in place of its songs.
_WITHOUT_SONGS = "library.local_albums_without_songs"
# True when the row (library and key given) is an album kept without songs.
KEPT_WITHOUT_SONGS_SQL = f"""exists (
      select 1 from {_WITHOUT_SONGS} as without_songs
      where without_songs.library_id = {{library_id}} and without_songs.album_key = {{album_key}})"""
# The albums that hold a song again are no longer kept without songs: those given, or every such album.
# A part of the statement that writes a gallery publication (the name of a CTE and its body, to stand after
# "with"): an album that holds a song again is no longer kept without songs. %(held_again_album_ids)s: the
# publication's albums; null: a publication of the whole library. The only place such a row is deleted, beside
# its album's own deletion. It starts from the kept rows and looks up each one's album by its key, so it reads
# nothing while no album is kept; the album is looked up per kept row (offset 0), never joined as a set.
HOLD_SONGS_AGAIN_CTE = f"""held_again as (
      delete from {_WITHOUT_SONGS} as without_songs
      where exists (
        select 1 from library.local_albums as album
        where album.library_id = without_songs.library_id and album.album_key = without_songs.album_key
          and (%(held_again_album_ids)s::bigint[] is null or album.id = any(%(held_again_album_ids)s::bigint[]))
          and exists (select 1 from library.local_tracks as song where song.album_id = album.id)
        offset 0))"""
# True when the row (alias `album`) is kept for songs that joined another album and are still on it.
WAITS_FOR_SONGS_SQL = f"""exists (
      select 1 from {_SONG_RETURNS} as awaited
      join library.local_albums as taker
        on taker.library_id = awaited.library_id and taker.album_key = awaited.joined_album_key
      join library.local_tracks as song on song.id = awaited.local_track_id and song.album_id = taker.id
      where awaited.library_id = album.library_id and awaited.album_key = album.album_key
        and not awaited.origin_only)"""
RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL = f"""{_NO_TRACK_SQL}
    and not exists (
      select 1 from library.album_bonus_joins as joined
      where joined.library_id = album.library_id and joined.bonus_album_key = album.album_key
        and joined.applied_at is not null)
    and not {WAITS_FOR_SONGS_SQL}"""
# True when the row (alias `album`) holds a track, or is kept for songs to come back to: only such a row keeps an
# album's identity.
HOLDS_ALBUM_IDENTITY_SQL = f"(not ({_NO_TRACK_SQL}) or {WAITS_FOR_SONGS_SQL})"


# State a move carries to the successor row: its table, the name that says an album holds some, the columns that
# identify one row beside the album, the value, and the columns copied.
_RATING_COPY = ("provenance", "created_at", "updated_at", "metadata")
_CARRIED_TABLES = (
    ("app.album_ratings", "holds_album_rating", ("account_id",), "rating", _RATING_COPY),
    ("app.album_disc_ratings", "holds_disc_rating", ("account_id", "disc_key"), "rating", _RATING_COPY),
    ("library.local_album_artist_identities", "holds_artist_identity", (), "artist_mbid",
     ("decision_source", "evidence", "tag_differs", "matcher_version", "created_at", "updated_at")),
)
# Vacated rows (alias `album`) with no track left, once with each successor row (alias `successor`), or once without
# any. Beside the rows given: each row kept for songs that joined one of them, which is as empty as any other once
# those songs left that album too.
_VACATED_ALBUMS_SQL = f"""
    from (
      select given.album_id, given.successor_id, false as waited
      from unnest(%(album_ids)s::bigint[], %(successor_ids)s::bigint[]) as given(album_id, successor_id)
      union
      select waiting.id, null::bigint, true
      from library.local_albums as left_by_songs
      join {_SONG_RETURNS} as awaited
        on awaited.library_id = left_by_songs.library_id and awaited.joined_album_key = left_by_songs.album_key
       and not awaited.origin_only
      join library.local_albums as waiting
        on waiting.library_id = awaited.library_id and waiting.album_key = awaited.album_key
      where left_by_songs.id = any(%(album_ids)s::bigint[]) and waiting.id <> all(%(album_ids)s::bigint[])
    ) as move(album_id, successor_id, waited)
    join library.local_albums as album on album.id = move.album_id
    left join library.local_albums as successor on successor.id = move.successor_id
    where {RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL}
"""


# The albums a move emptied, and which state each holds: one read, all that a move which left tracks behind costs.
_EMPTIED_ALBUMS_SQL = "select " + "".join(
    f"exists (select 1 from {table} as state where state.library_id = album.library_id"
    f" and state.album_key = album.album_key) as {holds}, "
    for table, holds, *_carried in _CARRIED_TABLES
) + "album.id, move.waited" + _VACATED_ALBUMS_SQL
# Then, only when there is one: which of the other choices each holds. An album that holds none, and nothing of the
# read before (%(bare_ids)s), has nothing to carry and goes in the same statement.
_CHOICES_HELD = tuple(kind.holds for kind in KINDS)
_EMPTIED_CHOICES_SQL = f"""with emptied as materialized (
      select album.id, successor.album_key as successor_key, successor.artist_id as successor_artist_id, {HOLDS_SQL}
      {_VACATED_ALBUMS_SQL}
    ), gone as (
      delete from library.local_albums as retired using emptied
      where retired.id = emptied.id and emptied.id = any(%(bare_ids)s::bigint[])
        and not ({" or ".join(f"emptied.{holds}" for holds in _CHOICES_HELD)})
    )
    select * from emptied"""


# Keeps the rows of albums whose songs all joined one album that held songs of its own: one row for each song
# that joined, found by its id (a scan names the songs it moved) or by its file (a tag save names the files).
# A song that joined the album it once left for a new name (its ``origin_only`` row) went home: no row is kept for
# it, and its origin is forgotten. An album whose songs all went home is kept for none and is retired.
_KEEP_FOR_SONGS_CTES = f"""moved as (
      select pair.album_id, pair.successor_id, pair.track_id
      from unnest(%(song_album_ids)s::bigint[], %(song_successor_ids)s::bigint[], %(song_ids)s::bigint[])
        as pair(album_id, successor_id, track_id)
      where pair.album_id in (select emptied.id from emptied where not emptied.waited)
      union
      select pair.album_id, pair.successor_id, file.track_id
      from unnest(%(file_album_ids)s::bigint[], %(file_successor_ids)s::bigint[]) as pair(album_id, successor_id)
      join library.local_tracks as song on song.album_id = pair.successor_id
      join library.local_track_files as file on file.track_id = song.id
      where file.private_path = any(%(moved_paths)s::text[])
        and pair.album_id in (select emptied.id from emptied where not emptied.waited)
    ), home as (
      delete from {_SONG_RETURNS} as origin using moved, library.local_albums as successor
      where successor.id = moved.successor_id and origin.library_id = successor.library_id
        and origin.album_key = successor.album_key and origin.local_track_id = moved.track_id and origin.origin_only
    ), kept as (
      insert into {_SONG_RETURNS} (library_id, album_key, joined_album_key, local_track_id)
      select album.library_id, album.album_key, successor.album_key, song.id
      from moved
      join library.local_albums as album on album.id = moved.album_id
      join library.local_albums as successor on successor.id = moved.successor_id
      join library.local_tracks as song on song.id = moved.track_id and song.album_id = successor.id
      where exists (
        select 1 from library.local_tracks as own
        where own.album_id = successor.id and not exists (
          select 1 from moved as came where came.successor_id = own.album_id and came.track_id = own.id))
        -- Read as it was before ``home`` deleted it: the song went home.
        and not exists (
          select 1 from {_SONG_RETURNS} as origin
          where origin.library_id = successor.library_id and origin.album_key = successor.album_key
            and origin.local_track_id = song.id and origin.origin_only)
      on conflict (library_id, album_key, local_track_id)
        do update set joined_album_key = excluded.joined_album_key, origin_only = false
      returning library_id, album_key
    ), without_songs as (
      insert into {_WITHOUT_SONGS} (library_id, album_key)
      select distinct kept.library_id, kept.album_key from kept
      on conflict (library_id, album_key) do nothing
    )"""
# The first read of a move that names its songs: the emptied albums as above, each with whether it is now kept
# for its songs, which the same statement writes. ``emptied`` is read as the rows were before it.
_EMPTIED_AND_KEPT_SQL = f"""with emptied as materialized ({_EMPTIED_ALBUMS_SQL}), {_KEEP_FOR_SONGS_CTES}
    select emptied.*, exists (
      select 1 from kept
      join library.local_albums as album on album.library_id = kept.library_id and album.album_key = kept.album_key
      where album.id = emptied.id) as kept_for_songs
    from emptied"""


# Where the songs of a tag save came from, when they left an album that keeps songs: one row for each, found by
# its file on the album it is on now. A song of several files is one row. A song that went to the album it once
# came from, or to its own album that was kept for it, went home: that row is forgotten and none is written.
SONG_ORIGIN_CTES = f"""origin_moved as materialized (
      select distinct home.library_id, home.album_key, taker.album_key as joined_album_key, song.id as track_id
      from unnest(%(origin_paths)s::text[], %(origin_album_ids)s::bigint[], %(origin_new_album_ids)s::bigint[])
        as given(path, album_id, new_album_id)
      join library.local_albums as home on home.id = given.album_id
      join library.local_albums as taker on taker.id = given.new_album_id and taker.library_id = home.library_id
      join library.local_track_files as file on file.private_path = given.path
      join library.local_tracks as song on song.id = file.track_id and song.album_id = taker.id
      -- Only of an album that keeps songs: one the move emptied is the retirement's.
      where exists (select 1 from library.local_tracks as own where own.album_id = home.id)
    ), origin_went_home as (
      delete from {_SONG_RETURNS} as origin using origin_moved as moved
      where origin.library_id = moved.library_id and origin.album_key = moved.joined_album_key
        and origin.local_track_id = moved.track_id
    ), origin_kept as (
      insert into {_SONG_RETURNS} (library_id, album_key, joined_album_key, local_track_id, origin_only)
      select moved.library_id, moved.album_key, moved.joined_album_key, moved.track_id, true
      from origin_moved as moved
      -- Read as it was before ``origin_went_home`` deleted it.
      where not exists (
        select 1 from {_SONG_RETURNS} as origin
        where origin.library_id = moved.library_id and origin.album_key = moved.joined_album_key
          and origin.local_track_id = moved.track_id)
      on conflict (library_id, album_key, local_track_id)
        do update set joined_album_key = excluded.joined_album_key, origin_only = true
    )"""


def song_origin_parameters(moves: Iterable[tuple[str, int, int]]) -> dict[str, list]:
    """The parameters of SONG_ORIGIN_CTES for ``moves``: (a song's file, the album it left, the album it is on
    now) for the songs a person's rename took from an album. Empty without one."""
    rows = sorted({(str(path), int(album_id), int(new_album_id)) for path, album_id, new_album_id in moves})
    if not rows:
        return {}
    return {"origin_paths": [row[0] for row in rows], "origin_album_ids": [row[1] for row in rows],
            "origin_new_album_ids": [row[2] for row in rows]}


def remember_song_origins(connection: Any, moves: Iterable[tuple[str, int, int]]) -> None:
    """Keeps where the songs of ``moves`` (song_origin_parameters) came from, for those that left an album which
    keeps songs. One statement, and none without such a song."""
    parameters = song_origin_parameters(moves)
    if parameters:
        connection.execute(f"with {SONG_ORIGIN_CTES} select 1", parameters)


def _named_songs(
    successors: Mapping[int, set[int | None]],
    moved_tracks: Mapping[tuple[int, int], Iterable[int]] | None,
    moved_paths: Iterable[str] | None,
) -> dict[str, list]:
    """The parameters that name the songs of each album whose songs all went to one album, by id or by file, for
    the first read to keep the emptied ones among them. Empty when no song is named."""
    pairs = [(album_id, next(iter(targets))) for album_id, targets in sorted(successors.items())
             if len(targets) == 1 and None not in targets]
    paths = sorted({str(path) for path in moved_paths or ()})
    by_song = [(album_id, successor_id, int(track_id)) for album_id, successor_id in pairs
               for track_id in sorted(set((moved_tracks or {}).get((album_id, successor_id), ())))]
    by_file = pairs if paths else []
    if not by_song and not by_file:
        return {}
    return {
        "song_album_ids": [pair[0] for pair in by_song], "song_successor_ids": [pair[1] for pair in by_song],
        "song_ids": [pair[2] for pair in by_song],
        "file_album_ids": [pair[0] for pair in by_file], "file_successor_ids": [pair[1] for pair in by_file],
        "moved_paths": paths,
    }


def _holds_disc_sql(album_id: str, disc_key: str) -> str:
    """Whether a song on the album ``album_id`` is of the disc ``disc_key``."""
    return f"""exists (select 1 from library.local_tracks as tracks
                      left join library.local_track_files as files on files.track_id = tracks.id
                      {_DISC_RAW_SQL}
                      where tracks.album_id = {album_id} and {DISC_KEY_SQL} = {disc_key})"""


# The tracks of the row (alias `vacated`) went to several albums. A disc rating goes to the one with the disc's songs.
_SPLIT_SQL = "vacated.id = any(%(split_ids)s::bigint[])"
# The ratings a retirement drops, as nobody can be asked: those of an album whose tracks went to no album, of a disc
# none of several took, and those a successor holds differently for the same account (and disc): another
# rating, or a row left with none (not rated, by hand), which the carry keeps.
_DROPPED_RATINGS_SQL = f"""
    select vacated.library_id, vacated.id, vacated.title, artists.name as artist, dropped.account_id, dropped.disc_key,
           dropped.rating, kept.rating as kept_rating, kept.held is not null as kept_held, taken.nobody
    from (select album.library_id, album.id, album.album_key, album.title, album.artist_id,
                 successor.id as successor_id, successor.album_key as successor_key
          {_VACATED_ALBUMS_SQL}) as vacated
    left join library.local_artists artists on artists.id = vacated.artist_id
    cross join lateral (
      select account_id, null::text as disc_key, rating from app.album_ratings
      where library_id = vacated.library_id and album_key = vacated.album_key and rating is not null
      union all
      select account_id, disc_key, rating from app.album_disc_ratings
      where library_id = vacated.library_id and album_key = vacated.album_key and rating is not null
    ) as dropped
    left join lateral (
      select rating, true as held from app.album_ratings
      where dropped.disc_key is null and library_id = vacated.library_id and album_key = vacated.successor_key
        and account_id = dropped.account_id
      union all
      select rating, true from app.album_disc_ratings
      where dropped.disc_key is not null and library_id = vacated.library_id and album_key = vacated.successor_key
        and account_id = dropped.account_id and disc_key = dropped.disc_key
    ) as kept on true
    cross join lateral (
      select case when vacated.successor_key is null then true
                  when dropped.disc_key is null or not {_SPLIT_SQL} then false
                  else not exists (
                    select 1 from unnest(%(album_ids)s::bigint[], %(successor_ids)s::bigint[]) as other(album_id, id)
                    where other.album_id = vacated.id and {_holds_disc_sql("other.id", "dropped.disc_key")})
             end as nobody,
             case when dropped.disc_key is null or not {_SPLIT_SQL} then true
                  else {_holds_disc_sql("vacated.successor_id", "dropped.disc_key")} end as here
    ) as taken
    where taken.nobody or taken.here and kept.held and kept.rating is distinct from dropped.rating
    order by vacated.library_id, vacated.title, dropped.disc_key nulls first
"""


def _log_dropped_ratings(connection: Any, parameters: Mapping[str, object]) -> None:
    """One Log History entry for each rating the retirement drops: the album, the rating dropped and the one
    that stayed (once for a disc none of several albums took). Written in the retirement's transaction."""
    from music_app.services.log_history_postgres import append_many

    entries: dict[int, list[dict[str, object]]] = {}
    nobodys: set[tuple[object, ...]] = set()
    for row in connection.execute(_DROPPED_RATINGS_SQL, parameters).fetchall():
        if row["nobody"]:
            rating = (row["id"], row["account_id"], row["disc_key"])
            if rating in nobodys:
                continue
            nobodys.add(rating)
        subject = f"Disc {row['disc_key']} rating" if row["disc_key"] else "Rating"
        stayed = ("no single album took its files" if row["nobody"]
                  else f"{row['kept_rating']} stayed on the album its files joined" if row["kept_rating"] is not None
                  else "the album its files joined is marked not rated")
        entries.setdefault(int(row["library_id"]), []).append({
            "action": "Rating dropped", "event_type": "album_rating_dropped", "source": "library",
            "album": str(row["title"] or ""), "artist": str(row["artist"] or ""), "level": "info",
            "message": f"{subject} {row['rating']} dropped: {stayed}."})
    for library_id, logged in entries.items():
        append_many(connection, library_id, logged)


@dataclass
class EmptiedAlbums:
    """What read_emptied_albums found, for retire_emptied_albums: the emptied albums that are to be retired, where
    each one's tracks went, and ``kept``, the ids of the emptied albums kept for their songs."""
    rows: list[Mapping[str, Any]] = field(default_factory=list)
    successors: dict[int, set[int | None]] = field(default_factory=dict)
    parameters: dict[str, list] = field(default_factory=dict)
    kept: set[int] = field(default_factory=set)


@persistence_stage("vacated_albums")
def retire_vacated_local_albums(
    connection: Any,
    moves: Iterable[tuple[int, int | None]],
    *,
    moved_tracks: Mapping[tuple[int, int], Iterable[int]] | None = None,
    moved_paths: Iterable[str] | None = None,
) -> set[int]:
    """Retire album rows that tracks moved out of and left empty, after carrying their ratings, artist identity
    and what a person decided about them to each successor: read_emptied_albums, then retire_emptied_albums. A
    caller with something to move off the albums that end before their rows go calls the two itself.

    Returns the ids of the emptied albums kept for their songs; every other emptied album is retired.
    """
    emptied = read_emptied_albums(connection, moves, moved_tracks=moved_tracks, moved_paths=moved_paths)
    retire_emptied_albums(connection, emptied)
    return emptied.kept


def read_emptied_albums(
    connection: Any,
    moves: Iterable[tuple[int, int | None]],
    *,
    moved_tracks: Mapping[tuple[int, int], Iterable[int]] | None = None,
    moved_paths: Iterable[str] | None = None,
) -> EmptiedAlbums:
    """The first step of a retirement: which albums the moves emptied. Deletes no album.

    `moves` pairs each vacated album id with the album id a track moved to
    (None when it left the album without a new one). Call inside the
    publication transaction that made those moves.

    A caller whose moves are a person's renames names the songs that moved: ``moved_tracks`` by their ids for
    each pair of albums, or ``moved_paths`` by their files. Only then an album is kept for its songs (above), which
    this statement writes.

    One statement, and none without a move.
    """
    successors: dict[int, set[int | None]] = {}
    for album_id, successor_id in moves:
        successors.setdefault(int(album_id), set()).add(successor_id)
    if not successors:
        return EmptiedAlbums()
    # One row for each successor; one without, for an album whose tracks all left without a new one.
    rows = [(album_id, target) for album_id in sorted(successors)
            for target in sorted(filter(None, successors[album_id])) or [None]]
    parameters = {
        "album_ids": [album_id for album_id, _target in rows],
        "successor_ids": [target for _album_id, target in rows],
    }
    songs = _named_songs(successors, moved_tracks, moved_paths)
    emptied = connection.execute(
        _EMPTIED_AND_KEPT_SQL if songs else _EMPTIED_ALBUMS_SQL, {**parameters, **songs}).fetchall()
    if not emptied:
        return EmptiedAlbums()
    for album_id in sorted({int(row["id"]) for row in emptied if row.get("waited")}):
        # A row kept for songs that have now left the album they joined: its songs went to no album.
        successors[album_id] = {None}
        parameters["album_ids"].append(album_id)
        parameters["successor_ids"].append(None)
    kept = {int(row["id"]) for row in emptied if row.get("kept_for_songs")}
    if kept:
        # Before anything of an emptied album is read or deleted: the kept ones are no longer among them.
        emptied = [row for row in emptied if int(row["id"]) not in kept]
        successors = {album_id: targets for album_id, targets in successors.items() if album_id not in kept}
        left = [(album_id, target) for album_id, target in zip(parameters["album_ids"], parameters["successor_ids"])
                if album_id not in kept]
        parameters["album_ids"] = [album_id for album_id, _target in left]
        parameters["successor_ids"] = [target for _album_id, target in left]
    return EmptiedAlbums(emptied, successors, parameters, kept)


def retire_emptied_albums(connection: Any, found: EmptiedAlbums) -> None:
    """The second step: retires the albums read_emptied_albums found, in the same transaction.

    One statement for emptied albums that hold nothing, and none without an emptied album. Else one more for the
    delete and one for each kind of state held, with one for its ratings to be logged, one that finds the other
    choices dropped (carry_choices) and one that queues the albums a split left to be matched again.
    """
    emptied, successors, parameters = found.rows, found.successors, found.parameters
    if not emptied:
        return
    bare = {row["id"] for row in emptied if not any(row[holds] for _table, holds, *_carried in _CARRIED_TABLES)}
    choices = connection.execute(_EMPTIED_CHOICES_SQL, {**parameters, "bare_ids": sorted(bare)}).fetchall()
    if {row["id"] for row in emptied} <= bare and not any(row[holds] for row in choices for holds in _CHOICES_HELD):
        return
    carry_choices(connection, choices)
    parameters["split_ids"] = [album_id for album_id, targets in sorted(successors.items())
                               if len(targets - {None}) > 1]
    if any(row["holds_album_rating"] or row["holds_disc_rating"] for row in emptied):
        _log_dropped_ratings(connection, parameters)
    for table, holds, keys, value, copied in _CARRIED_TABLES:
        held = sum(row[holds] for row in emptied)
        if holds == "holds_artist_identity":  # one picked by hand went along with the choices above
            held -= sum(row["holds_manual_artist"] for row in choices)
        if not held:
            continue
        columns = ", ".join((*keys, value, *copied))
        source_columns = ", ".join(f"state.{column}" for column in (*keys, value, *copied))
        # Whose album it is by itself, each of several albums is asked again; a disc rating goes with the disc's songs.
        only = {"holds_artist_identity": f"and not {_SPLIT_SQL}",
                "holds_disc_rating": f"""and case when {_SPLIT_SQL}
                  then {_holds_disc_sql("vacated.successor_id", "state.disc_key")} else true end"""}.get(holds, "")
        conflict_columns = "".join(f", {key}" for key in keys)
        connection.execute(
            f"""
            insert into {table} (library_id, album_key, {columns})
            select state.library_id, vacated.successor_key, {source_columns}
            from (select album.id, album.library_id, album.album_key,
                         successor.id as successor_id, successor.album_key as successor_key
                  {_VACATED_ALBUMS_SQL}) as vacated
            join {table} as state
              on state.library_id = vacated.library_id
             and state.album_key = vacated.album_key
            where vacated.successor_key is not null {only}
            on conflict (library_id, album_key{conflict_columns}) do nothing
            """,
            parameters,
        )
    marks = ""
    if any(row["holds_separate_release"] for row in choices):
        marks = (f"with vacated as (select album.id, album.library_id, album.album_key {_VACATED_ALBUMS_SQL}),"
                 f" {UNUSED_MARKS_SQL}")
        parameters["emptied_ids"] = sorted({row["id"] for row in choices})
    connection.execute(
        f"""
        {marks}
        delete from library.local_albums as retired
        using (select album.id {_VACATED_ALBUMS_SQL}) as vacated
        where retired.id = vacated.id
        """,
        parameters,
    )
