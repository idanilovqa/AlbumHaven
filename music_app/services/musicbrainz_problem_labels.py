"""The owner's MusicBrainz album labels in Problematic Files, stored in the persisted index (migration 0393).

"MusicBrainz has no info" (an automatic album flag), "MBID: Extra local tracks" (a leftover song set MusicBrainz
has on no release) and "Data Correction Needed" (an album in the stored "needed" correction group) are read here
for the albums one index batch evaluates, and written into their items: a page reads them with its items and
adds no statement. A flagged album with no other problem is listed by its labels alone. 0393's triggers mark an
album whenever one of these inputs changes. Only the library owner sees them: ``owner_view`` takes them out of
an item for anyone else, and ``PAGE_OWNER_FILTER`` keeps the label-only items off their pages.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.album_local_extras import EXTRA_LOCAL_TRACKS_LABEL
from music_app.services.musicbrainz_corrections import DATA_CORRECTION_LABEL
from music_app.services.musicbrainz_corrections_postgres import NEEDED_SECTION
from music_app.services.musicbrainz_enrichment_postgres import MUSICBRAINZ_HAS_NO_INFO_LABEL

LABELS = frozenset({MUSICBRAINZ_HAS_NO_INFO_LABEL, EXTRA_LOCAL_TRACKS_LABEL, DATA_CORRECTION_LABEL})
ALBUM_ITEM_KEY_PREFIX = "musicbrainz-album:"
ALBUM_ENTITY_KIND = "musicbrainz_album"
_LABEL_FIELDS = ("musicbrainz_album_key", "musicbrainz_correction")
_CORRECTION_FIELDS = ("correction_count", "auto_count", "review_count", "review_whole")

# An album's labels, each read by key (0191's flag index, 0288's and 0196's primary keys).
_ALBUM_LABELS_ROW_SQL = f"""
    select albums.id as album_id, albums.album_key, albums.title as album_title, albums.release_year as year,
           albums.cover_path, artists.id as local_artist_id, artists.name as artist_name,
           exists (select 1 from library.local_tracks tracks
                   where tracks.library_id = albums.library_id and tracks.album_id = albums.id) as has_tracks,
           array(
             select found.label from (
               select %(no_info)s::text as label, 0 as position
               from library.musicbrainz_contribution_flags flags
               where flags.library_id = albums.library_id and flags.album_key = albums.album_key
                 and flags.target_kind = 'album' and flags.source = 'automatic'
                 and flags.reason = 'missing_from_musicbrainz'
               union
               select %(extra)s::text, 1
               from library.local_album_musicbrainz_leftovers leftovers
               where leftovers.library_id = albums.library_id and leftovers.album_key = albums.album_key
                 and leftovers.outcome = 'none'
             ) found order by found.position) as labels,
           exists (select 1 from library.local_album_musicbrainz_correction_groups groups
                   where groups.library_id = albums.library_id and groups.album_key = albums.album_key
                     and groups.section = '{NEEDED_SECTION}') as needs_correction,
           stored.correction_count, stored.auto_count, stored.review_count, stored.review_whole
    from library.local_albums albums
    left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    left join library.local_album_musicbrainz_corrections stored
      on stored.library_id = albums.library_id and stored.album_key = albums.album_key
"""
# For the index backfill (once, with its progress): the albums listed by a label alone.
LABELLED_ALBUM_IDS_SQL = """
    select albums.id as album_id
    from library.local_albums albums
    where albums.library_id = %(library_id)s and (
      exists (select 1 from library.musicbrainz_contribution_flags flags
              where flags.library_id = albums.library_id and flags.album_key = albums.album_key
                and flags.target_kind = 'album' and flags.source = 'automatic'
                and flags.reason = 'missing_from_musicbrainz')
      or exists (select 1 from library.local_album_musicbrainz_leftovers leftovers
                 where leftovers.library_id = albums.library_id and leftovers.album_key = albums.album_key
                   and leftovers.outcome = 'none'))
"""
# The owner's first page counts the albums needing a correction (its filter offers them) in its own statement:
# the stored totals, one row per group (0260).
CORRECTION_ALBUM_COUNT_SQL = f"""(
    select coalesce(sum(counts.album_count), 0)::integer from library.musicbrainz_correction_group_counts counts
    where counts.library_id = ({{library}}) and counts.section = '{NEEDED_SECTION}')"""
# Only the owner's pages list the items a label alone lists.
PAGE_OWNER_FILTER = f"""
          and (%(musicbrainz_owner)s or items.item ->> 'entity_kind' is distinct from '{ALBUM_ENTITY_KIND}')"""


# The parameters ``album_labels_column`` reads with.
LABEL_PARAMETERS = {"no_info": MUSICBRAINZ_HAS_NO_INFO_LABEL, "extra": EXTRA_LOCAL_TRACKS_LABEL}


def album_labels_column(*, library_id: str, album_id: str) -> str:
    """A column of an index batch's own statement: the album's labels as one JSON object, null when it has none.
    The batch adds no statement for them (the bounded maintenance contract)."""
    return f"""(
      select to_jsonb(labelled) from ({_ALBUM_LABELS_ROW_SQL}
        where albums.library_id = {library_id} and albums.id = {album_id}) labelled
      where cardinality(labelled.labels) > 0 or labelled.needs_correction)"""


def labels_by_album(rows: Iterable[Mapping[str, object]], column: str = "musicbrainz_labels",
                    ) -> dict[int, dict[str, object]]:
    """The labelled albums of a batch's rows (``album_labels_column``), by album id."""
    return {int(labels["album_id"]): dict(labels) for row in rows if isinstance(labels := row.get(column), Mapping)}


def correction_payload(album: Mapping[str, object]) -> dict[str, object]:
    """The correction a listed album carries: its key and counts (its rows come with the album's detail)."""
    return {"album_key": str(album["album_key"]),
            **{field: album.get(field) for field in _CORRECTION_FIELDS if field in album}}


def label_item(item: dict[str, object], album: Mapping[str, object]) -> dict[str, object]:
    """An album's item with its labels: the flags after its own problems, then a needed correction."""
    reasons = list(item.get("problem_reasons") or [])
    added = [*(album.get("labels") or ()), *((DATA_CORRECTION_LABEL,) if album.get("needs_correction") else ())]
    labelled = {**item, "problem_reasons": [*reasons, *(label for label in added if label not in reasons)]}
    if album.get("labels"):
        labelled["musicbrainz_album_key"] = str(album["album_key"])
    if album.get("needs_correction"):
        labelled["musicbrainz_correction"] = correction_payload(album)
    return labelled


def album_item(album: Mapping[str, object]) -> dict[str, object]:
    """An album listed by its flags alone, as a summary row; its detail is the row itself."""
    album_key = str(album["album_key"])
    return {
        "key": f"{ALBUM_ITEM_KEY_PREFIX}{album_key}",
        "entity_kind": ALBUM_ENTITY_KIND,
        "musicbrainz_album_key": album_key,
        "local_artist_id": album.get("local_artist_id"),
        "name": str(album.get("album_title") or "").strip() or "Unknown Album",
        "album_artist": str(album.get("artist_name") or "").strip() or "Unknown Artist",
        "year": album.get("year"),
        "cover_path": album.get("cover_path") or None,
        "problem_reasons": list(album.get("labels") or [MUSICBRAINZ_HAS_NO_INFO_LABEL]),
        "detail_loaded": False,
    }


def labelled_items(items: list[tuple[int | None, dict[str, object]]], albums: Mapping[int, Mapping[str, object]],
                   ) -> list[tuple[int, dict[str, object]]]:
    """``items`` (album id, item) with their albums' labels, and an item of its own for each flagged album
    with tracks that has none."""
    listed = set()
    result = []
    for album_id, item in items:
        album = albums.get(album_id) if album_id is not None and item.get("entity_kind") is None else None
        if album is not None:
            listed.add(album_id)
            item = label_item(item, album)
        result.append((album_id, item))
    result.extend((album_id, album_item(album)) for album_id, album in albums.items()
                  if album_id not in listed and album.get("labels") and album.get("has_tracks"))
    return result


def owner_view(item: dict[str, object], owner: bool) -> dict[str, object]:
    """``item`` as the actor may see it: without the labels unless the actor owns the library."""
    if owner or not (LABELS & set(item.get("problem_reasons") or ()) or any(field in item for field in _LABEL_FIELDS)):
        return item
    return {**{key: value for key, value in item.items() if key not in _LABEL_FIELDS},
            "problem_reasons": [reason for reason in item.get("problem_reasons") or () if reason not in LABELS]}


def owner_reasons(reasons: Iterable[str], owner: bool) -> list[str]:
    """The filter reasons the actor may see or ask for."""
    return [reason for reason in reasons if owner or reason not in LABELS]


def carry_labels(item: Mapping[str, object], detail: dict[str, object]) -> dict[str, object]:
    """The opened first album's detail with its row's labels: the client spreads the detail over the row."""
    reasons = list(detail.get("problem_reasons") or [])
    carried = {**detail, "problem_reasons": [*reasons, *(label for label in item.get("problem_reasons") or ()
                                                        if label in LABELS and label not in reasons)]}
    carried.update({field: item[field] for field in _LABEL_FIELDS if field in item})
    return carried
