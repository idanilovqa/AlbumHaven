"""Retirement of local album rows that no longer own any track.

A scan or watcher publication moves a track to another album row when its
identity changes (for example an edition or album-key change). The row it
leaves stays behind with zero tracks: it is in no gallery or Problematic Files
projection, but it still counts as an album. Retiring that row belongs to the
same transaction as the move.

A row is retired only when nothing on it records a user decision. Rows that
carry one are kept, so no manual choice is lost or reassigned by inference.
Ratings (album and disc) and the album's MusicBrainz artist identity are never
dropped: when every moved track went to one successor row, each is carried
there unless the successor already holds its own, and the row is retired only
when the successor holds an equal one for every one. Otherwise the row is kept.
Additional artwork keeps its album row and is never reassigned by inference.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# Tables whose foreign key to library.local_albums holds rows that live and
# die with the album row: scan-derived rows, and Cover Look Up's pasted images
# (owner, 2026-11-29: an empty album's retirement deletes them, as 0309's
# cascade does), and the order of the album's cover saves (0322): it only ranks
# saves of this row's cover, and the choice itself is the cover_selection guard
# below, so a row that holds a user's cover is never retired. Deleting the album
# cascades them.
ALBUM_OWNED_CHILD_TABLES = frozenset(
    {
        "library.local_tracks",
        "library.local_album_featured_artists",
        "library.local_album_cover_candidate_snapshots",
        "library.cover_lookup_pasted_images",
        "library.album_cover_save_orders",
        # Automatic MusicBrainz release decisions and Discogs fallback releases (Delivery 2);
        # a library owner's manual release choice is guarded below.
        "library.local_album_discogs_releases",
        # Data correction summaries (S4), recomputed from tags and the release decision.
        "library.local_album_musicbrainz_corrections",
        "library.local_album_musicbrainz_correction_rows",
        # Album Latin titles (S7, 0256), remade from the title by the background refresh.
        "library.local_album_latin_titles",
        # What Problematic Files proposes for an undecided album (0259), remade by a re-check.
        "library.local_album_artist_suggestions",
        # The matcher's proposals for Edits Queue (0281), remade by the next match.
        "library.local_album_musicbrainz_proposals",
        # Release groups MusicBrainz Info proposes for an undecided album (0427), remade by a re-check.
        "library.local_album_musicbrainz_release_suggestions",
        # An album's leftover song sets (0288), remade by the next match.
        "library.local_album_musicbrainz_leftovers",
        # Disc-split display rows (0279), as album or as target: the Edits Queue item holds the
        # choice, and the display's own writer drops a row whose album or target left the library.
        "library.album_disc_split_displays",
        # The Series tree's derived rows (0398); its trigger keeps the counts.
        "library.series_tree_albums",
        # The parts an album's folders separate into (0422), decided from its tracks.
        "library.album_separation_parts",
        # Names parsed from files and folders (0285), and the album's automatic Discogs lookup (0272).
        "library.local_album_filename_evidence",
        "library.local_album_discogs_lookups",
        # The album's queued enrichment jobs (0403); a later match queues them again.
        "ops.metadata_enrichment_jobs",
    }
)
# Tables whose foreign key to library.local_albums may hold a user decision;
# a named guard below checks each one.
GUARDED_ALBUM_CHILD_TABLES = frozenset(
    {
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
        # A difference from MusicBrainz the user confirmed, and an album the user unlinked (0271).
        "library.local_album_tag_exceptions",
        "library.local_album_release_unlinks",
    }
)

# Each guard is true when the album row (alias `album`) lacks that kind of
# state. A row is retirable only when every guard holds.
RETIREMENT_GUARDS: tuple[tuple[str, str], ...] = (
    # Any track row, active or stale: a missing album keeps its history.
    ("has_tracks", """not exists (
      select 1 from library.local_tracks as track
      where track.album_id = album.id)"""),
    # Ambiguous legacy `user` origins count as a cover choice too.
    ("cover_selection", """coalesce(album.metadata ->> 'cover_selection_origin', '') <> 'user'
      and coalesce(album.metadata ->> 'cover_selection_provenance', '') <> 'explicit'"""),
    ("additional_artwork", """not exists (
      select 1 from library.local_album_additional_artworks as artwork
      where artwork.album_id = album.id)"""),
    # `missing` is the automatic no-evidence classification.
    ("mbid_decision", """album.mbid is null
      and album.evidence_source is null
      and album.mbid_assertion_state in ('unreviewed', 'missing')
      and not exists (
        select 1 from library.local_mbid_assertions as assertion
        where assertion.album_id = album.id)"""),
    # Any rating, whatever its provenance; a move carries it first (below).
    ("rating", """not exists (
      select 1 from app.album_ratings as rating
      where rating.library_id = album.library_id
        and rating.album_key = album.album_key)"""),
    ("disc_rating", """not exists (
      select 1 from app.album_disc_ratings as rating
      where rating.library_id = album.library_id
        and rating.album_key = album.album_key)"""),
    ("artist_identity", """not exists (
      select 1 from library.local_album_artist_identities as identity
      where identity.library_id = album.library_id
        and identity.album_key = album.album_key)"""),
    # Automatic release decisions go with the row; a library owner's choice keeps it.
    ("musicbrainz_release_decision", """not exists (
      select 1 from library.local_album_musicbrainz_releases as release_decision
      where release_decision.library_id = album.library_id
        and release_decision.album_key = album.album_key
        and release_decision.decision_source = 'manual')"""),
    # An album the library owner marked "MBID: Remote info update needed" keeps its row.
    ("contribution_flag", """not exists (
      select 1 from library.musicbrainz_contribution_flags as flag
      where flag.library_id = album.library_id
        and flag.album_key = album.album_key
        and flag.source = 'manual')"""),
    ("version_decision", """not exists (
      select 1 from library.manual_versions as version
      where version.library_id = album.library_id
        and album.album_key in (version.child_key, version.parent_key))
      and not exists (
        select 1 from library.ignored_versions as ignored
        where ignored.library_id = album.library_id
          and ignored.version_key = album.album_key)"""),
    ("separate_release", """not exists (
      select 1 from library.separate_releases as separate_release
      where separate_release.library_id = album.library_id
        and separate_release.release_key = album.album_key)"""),
    # A lookup the library owner asked for that has not finished; a finished one is batch history
    # and goes with the row.
    ("musicbrainz_lookup_request", """not exists (
      select 1 from ops.musicbrainz_lookup_requests as lookup_request
      where lookup_request.library_id = album.library_id
        and lookup_request.album_key = album.album_key
        and lookup_request.state in ('queued', 'running'))"""),
    # A data correction the library owner added to the Edits Queue.
    ("musicbrainz_correction", """not exists (
      select 1 from ops.musicbrainz_correction_queue as correction
      where correction.library_id = album.library_id
        and correction.album_key = album.album_key)"""),
    # An undo, skip or approval of a data correction.
    ("musicbrainz_correction_decision", """not exists (
      select 1 from library.local_album_musicbrainz_correction_decisions as correction_decision
      where correction_decision.library_id = album.library_id
        and correction_decision.album_key = album.album_key)"""),
    ("musicbrainz_tag_exception", """not exists (
      select 1 from library.local_album_tag_exceptions as tag_exception
      where tag_exception.library_id = album.library_id
        and tag_exception.album_key = album.album_key)"""),
    ("musicbrainz_release_unlink", """not exists (
      select 1 from library.local_album_release_unlinks as release_unlink
      where release_unlink.library_id = album.library_id
        and release_unlink.album_key = album.album_key)"""),
    ("cover_lookup_task", """not exists (
      select 1 from ops.cover_lookup_tasks as cover_task
      where cover_task.library_id = album.library_id
        and cover_task.album_key = album.album_key)"""),
)

RETIRABLE_EMPTY_ALBUM_PREDICATE_SQL = "\n      and ".join(
    f"({clause})" for _name, clause in RETIREMENT_GUARDS
)
# True when the row (alias `album`) holds tracks or a user decision. A row kept only because its key names a
# separate release or a cover task holds neither: no album keeps its identity in it.
HOLDS_ALBUM_IDENTITY_SQL = "not (" + "\n      and ".join(
    f"({clause})" for name, clause in RETIREMENT_GUARDS
    if name not in {"separate_release", "cover_lookup_task"}
) + ")"


# State a move carries to the successor row, by guard: its table, the columns that
# identify one row beside the album, the value that must match, and the columns copied.
_RATING_COPY = ("provenance", "created_at", "updated_at", "metadata")
_CARRIED_TABLES = {
    "rating": ("app.album_ratings", ("account_id",), "rating", _RATING_COPY),
    "disc_rating": ("app.album_disc_ratings", ("account_id", "disc_key"), "rating", _RATING_COPY),
    "artist_identity": ("library.local_album_artist_identities", (), "artist_mbid",
                        ("decision_source", "evidence", "tag_differs", "matcher_version", "created_at", "updated_at")),
}
_UNRATED_GUARDS_SQL = "\n      and ".join(
    f"({clause})" for name, clause in RETIREMENT_GUARDS if name not in _CARRIED_TABLES
)
# Vacated rows (alias `album`) that pass every guard but the carried ones,
# with their single successor row (alias `successor`), when there is one.
_VACATED_ALBUMS_SQL = f"""
    from unnest(%(album_ids)s::bigint[], %(successor_ids)s::bigint[])
      as move(album_id, successor_id)
    join library.local_albums as album on album.id = move.album_id
    left join library.local_albums as successor on successor.id = move.successor_id
    where {_UNRATED_GUARDS_SQL}
"""


def retire_vacated_local_albums(
    connection: Any,
    moves: Iterable[tuple[int, int | None]],
) -> None:
    """Retire album rows that tracks moved out of, keeping user state.

    `moves` pairs each vacated album id with the album id a track moved to
    (None when it left the album without a new one). Call inside the
    publication transaction that made those moves.
    """
    successors: dict[int, set[int | None]] = {}
    for album_id, successor_id in moves:
        successors.setdefault(int(album_id), set()).add(successor_id)
    if not successors:
        return
    album_ids = sorted(successors)
    parameters = {
        "album_ids": album_ids,
        "successor_ids": [
            next(iter(targets)) if len(targets) == 1 else None
            for targets in (successors[album_id] for album_id in album_ids)
        ],
    }
    uncarried = []
    for table, keys, value, copied in _CARRIED_TABLES.values():
        columns = ", ".join((*keys, value, *copied))
        source_columns = ", ".join(f"state.{column}" for column in (*keys, value, *copied))
        conflict_columns = "".join(f", {key}" for key in keys)
        same_keys = "".join(f"and carried.{key} = state.{key} " for key in keys)
        connection.execute(
            f"""
            insert into {table} (library_id, album_key, {columns})
            select state.library_id, vacated.successor_key, {source_columns}
            from (select album.library_id, album.album_key,
                         successor.album_key as successor_key
                  {_VACATED_ALBUMS_SQL}) as vacated
            join {table} as state
              on state.library_id = vacated.library_id
             and state.album_key = vacated.album_key
            where vacated.successor_key is not null
            on conflict (library_id, album_key{conflict_columns}) do nothing
            """,
            parameters,
        )
        # Retired only when the successor holds an equal value for every one.
        uncarried.append(f"""not exists (
            select 1 from {table} as state
            where state.library_id = retired.library_id
              and state.album_key = retired.album_key
              and not exists (
                select 1 from {table} as carried
                where carried.library_id = state.library_id
                  and carried.album_key = vacated.successor_key
                  {same_keys}and carried.{value} is not distinct from state.{value}))""")
    connection.execute(
        f"""
        delete from library.local_albums as retired
        using (select album.id, successor.album_key as successor_key
               {_VACATED_ALBUMS_SQL}) as vacated
        where retired.id = vacated.id
          and {' and '.join(uncarried)}
        """,
        parameters,
    )
