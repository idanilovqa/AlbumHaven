"""An album's song sets that its matched MusicBrainz release lacks (Delivery 2, migration 0288).

The matcher searches the artist's other releases for each set (a folder's songs) and records where it
belongs. A folder can hold several sets, numbered from 1 (0971): a joined bonus album's songs are a set apart from
the others beside them. A set found nowhere stays in its album under the "LOCAL EXTRAS" section and gives the album
the Problematic Files label "MBID: Extra local tracks". Display data only.

Every statement is keyed by the given albums: one write is at most one upsert and one delete, on the
caller's connection and transaction, and a repeat of the same answer changes nothing.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

LOCAL_EXTRAS_SECTION = "LOCAL EXTRAS"
EXTRA_LOCAL_TRACKS_LABEL = "MBID: Extra local tracks"
# other_edition (matcher 12): the set sits among another edition's tracks, each song's place in ``edition_tracks``.
# other_release (0449): no MusicBrainz release holds it; the album's stored Discogs release does.
OUTCOMES = ("edition_disc", "own_release", "other_edition", "other_release", "none", "waiting")
BONUS_FROM_ANOTHER_EDITION_SECTION = "BONUS FROM ANOTHER EDITION"

_FIELDS = ("folder", "outcome", "track_ids", "release_mbid", "release_group_mbid", "disc_position", "signals",
           "diagnostic", "edition_tracks", "discogs_release_id")

# One statement for every given album: rows equal to the stored ones are left alone, and the albums'
# other rows (sets that now pair, or an empty list) are deleted in the same statement.
_WRITE_SQL = """
with given as (
  select * from jsonb_to_recordset(%(rows)s) as given(
    album_key text, folder text, set_number smallint, outcome text, track_ids bigint[], release_mbid uuid,
    release_group_mbid uuid, disc_position integer, signals jsonb, diagnostic text, edition_tracks jsonb,
    discogs_release_id bigint, observed_at timestamptz)
), upserted as (
  insert into library.local_album_musicbrainz_leftovers as stored (
    library_id, album_key, folder, set_number, outcome, track_ids, release_mbid, release_group_mbid, disc_position,
    signals, diagnostic, edition_tracks, discogs_release_id, observed_at, updated_at)
  select %(library_id)s, album_key, folder, set_number, outcome, track_ids, release_mbid, release_group_mbid,
         disc_position, coalesce(signals, '[]'::jsonb), diagnostic, coalesce(edition_tracks, '[]'::jsonb),
         discogs_release_id, observed_at, now()
  from given
  on conflict (library_id, album_key, folder, set_number) do update set
    outcome = excluded.outcome, track_ids = excluded.track_ids, release_mbid = excluded.release_mbid,
    release_group_mbid = excluded.release_group_mbid, disc_position = excluded.disc_position,
    signals = excluded.signals, diagnostic = excluded.diagnostic, edition_tracks = excluded.edition_tracks,
    discogs_release_id = excluded.discogs_release_id, observed_at = excluded.observed_at,
    updated_at = excluded.updated_at
  where (stored.outcome, stored.track_ids, stored.release_mbid, stored.release_group_mbid, stored.disc_position,
         stored.signals, stored.diagnostic, stored.edition_tracks, stored.discogs_release_id)
        is distinct from (excluded.outcome, excluded.track_ids, excluded.release_mbid, excluded.release_group_mbid,
                          excluded.disc_position, excluded.signals, excluded.diagnostic, excluded.edition_tracks,
                          excluded.discogs_release_id)
  returning album_key
), deleted as (
  delete from library.local_album_musicbrainz_leftovers stored
  where stored.library_id = %(library_id)s and stored.album_key = any(%(album_keys)s)
    and not exists (select 1 from given where given.album_key = stored.album_key and given.folder = stored.folder
                      and given.set_number = stored.set_number)
  returning album_key
)
select album_key from upserted union select album_key from deleted order by album_key
"""

_READ_SQL = """
select album_key, folder, outcome, track_ids, release_mbid::text, release_group_mbid::text, disc_position, signals,
       diagnostic, edition_tracks, discogs_release_id, observed_at
from library.local_album_musicbrainz_leftovers
where library_id = %(library_id)s and album_key = any(%(album_keys)s)
order by album_key, folder, set_number
"""


def write_album_leftovers(connection, library_id: int,
                          leftovers_by_album: Mapping[str, Iterable[Mapping[str, object]]]) -> tuple[str, ...]:
    """Make the given albums' stored sets equal to ``leftovers_by_album`` (an empty list clears an album);
    returns the album keys whose rows changed, sorted."""
    album_keys = sorted(str(key) for key in leftovers_by_album)
    if not album_keys:
        return ()
    rows = []
    for album_key in album_keys:
        sets_of_folder: Counter[object] = Counter()
        for entry in leftovers_by_album[album_key]:
            if entry.get("outcome") not in OUTCOMES:
                raise ValueError(f"Unknown leftover outcome: {entry.get('outcome')!r}")
            observed = entry.get("observed_at")
            folder = entry.get("folder")
            sets_of_folder[folder] += 1
            rows.append({"album_key": album_key, **{field: entry.get(field) for field in _FIELDS},
                         "set_number": sets_of_folder[folder],
                         "track_ids": sorted(int(track_id) for track_id in entry.get("track_ids") or []),
                         "signals": list(entry.get("signals") or []),
                         "edition_tracks": list(entry.get("edition_tracks") or []),
                         "observed_at": observed.isoformat() if hasattr(observed, "isoformat") else observed})
    with connection.cursor(row_factory=dict_row) as cursor:
        changed = cursor.execute(_WRITE_SQL, {"library_id": library_id, "rows": Jsonb(rows),
                                              "album_keys": album_keys}).fetchall()
    return tuple(dict.fromkeys(row["album_key"] for row in changed))


def album_leftovers(connection, library_id: int, album_keys: Iterable[str]) -> dict[str, list[dict[str, object]]]:
    """The given albums' stored sets, by album key, each album's in folder order."""
    keys = sorted({str(key) for key in album_keys})
    if not keys:
        return {}
    out: dict[str, list[dict[str, object]]] = {}
    with connection.cursor(row_factory=dict_row) as cursor:
        for row in cursor.execute(_READ_SQL, {"library_id": library_id, "album_keys": keys}).fetchall():
            out.setdefault(row["album_key"], []).append(dict(row))
    return out
