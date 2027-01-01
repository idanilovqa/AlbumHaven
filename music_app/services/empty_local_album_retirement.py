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
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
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
        # The user's choice to keep an Edit Tags merge as one album (0429).
        "library.album_keep_together",
        # The join album separation remembers for the family (0464), remade by the pass.
        "library.album_separation_joins",
        # The album's look-up by sound (0955): what its songs are together, remade for the album the songs went
        # to while that one has no certain match. Each song's own sound (library.track_sounds) hangs on its track
        # and moves with it, so no song is asked again.
        "library.sound_lookups",
        # The record a hand-picked release keeps for its Undo (0975): it goes to the successor with that pick.
        "library.musicbrainz_release_choices",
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
RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL = f"""{_NO_TRACK_SQL}
    and not exists (
      select 1 from library.album_bonus_joins as joined
      where joined.library_id = album.library_id and joined.bonus_album_key = album.album_key
        and joined.applied_at is not null)"""
# True when the row (alias `album`) holds a track: only such a row keeps an album's identity.
HOLDS_ALBUM_IDENTITY_SQL = f"not ({_NO_TRACK_SQL})"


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
# any.
_VACATED_ALBUMS_SQL = f"""
    from unnest(%(album_ids)s::bigint[], %(successor_ids)s::bigint[])
      as move(album_id, successor_id)
    join library.local_albums as album on album.id = move.album_id
    left join library.local_albums as successor on successor.id = move.successor_id
    where {RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL}
"""


# The albums a move emptied, and which state each holds: one read, all that a move which left tracks behind costs.
_EMPTIED_ALBUMS_SQL = "select " + "".join(
    f"exists (select 1 from {table} as state where state.library_id = album.library_id"
    f" and state.album_key = album.album_key) as {holds}, "
    for table, holds, *_carried in _CARRIED_TABLES
) + "album.id" + _VACATED_ALBUMS_SQL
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


@persistence_stage("vacated_albums")
def retire_vacated_local_albums(
    connection: Any,
    moves: Iterable[tuple[int, int | None]],
) -> None:
    """Retire album rows that tracks moved out of and left empty, after carrying their ratings, artist identity
    and what a person decided about them to each successor.

    `moves` pairs each vacated album id with the album id a track moved to
    (None when it left the album without a new one). Call inside the
    publication transaction that made those moves.

    One statement when no album was emptied; two for emptied ones that hold nothing. Else one more for the delete and
    one for each kind of state held, with one for its ratings to be logged, one that finds the other choices dropped
    (carry_choices) and one that queues the albums a split left to be matched again.
    """
    successors: dict[int, set[int | None]] = {}
    for album_id, successor_id in moves:
        successors.setdefault(int(album_id), set()).add(successor_id)
    if not successors:
        return
    # One row for each successor; one without, for an album whose tracks all left without a new one.
    rows = [(album_id, target) for album_id in sorted(successors)
            for target in sorted(filter(None, successors[album_id])) or [None]]
    parameters = {
        "album_ids": [album_id for album_id, _target in rows],
        "successor_ids": [target for _album_id, target in rows],
    }
    emptied = connection.execute(_EMPTIED_ALBUMS_SQL, parameters).fetchall()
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
