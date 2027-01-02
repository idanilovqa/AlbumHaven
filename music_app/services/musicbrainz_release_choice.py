"""Undo of a MusicBrainz release picked by hand for an album.

``record_choice`` runs in the transaction that saves the choice, before it writes: it keeps the album's rows the
choice replaces and writes the Log History entry whose Undo names them. ``undo_choice`` puts those rows back, while
the album still holds that choice. One album's rows by its key; no file, tag or other album is touched.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from music_app.services import musicbrainz_history as history
from music_app.services.log_history_postgres import append_many
from music_app.services.musicbrainz_album_filing import file_album, unfile_album
from music_app.services.musicbrainz_album_unlink import UNLINK_SQL
from music_app.services.musicbrainz_enrichment_postgres import _ARTIST_ENRICHMENT_LOCK_SQL, _row_mapping

UNDO_KIND = "release_choice"
CHANGED_SINCE = "This album's release was changed again since, so this choice cannot be undone."

# What a choice removes or replaces, in an order their references allow.
_TABLES = ("local_album_musicbrainz_releases", "local_album_artist_identities", "local_album_release_unlinks",
           "local_album_tag_exceptions", "local_album_musicbrainz_release_suggestions",
           "local_album_artist_suggestions", "musicbrainz_contribution_flags")
_THIS_ALBUM = "library_id = %(library_id)s and album_key = %(album_key)s"

# The first two are the save's own read (``release_row`` and ``identity_row``).
_BEFORE_SQL = "select jsonb_build_object(" + ", ".join(
    f"'{table}', (select coalesce(jsonb_agg(to_jsonb(kept)), '[]'::jsonb) from library.{table} kept"
    f" where {_THIS_ALBUM})" for table in _TABLES[2:]) + ") as before"
_RECORD_SQL = """
    insert into library.musicbrainz_release_choices (
      library_id, album_key, release_group_mbid, release_mbid, chosen_by_account_id, chosen_at, before)
    values (%(library_id)s, %(album_key)s, %(release_group_mbid)s::uuid, %(release_mbid)s::uuid, %(actor)s,
            %(now)s, %(before)s::jsonb)
    returning id
"""
# The choice with its album, locked, while the album's decision is still the one it made.
_STANDING_SQL = """
    select choices.library_id, choices.album_key, choices.before, albums.id as album_id,
           albums.artist_id as local_artist_id
    from library.musicbrainz_release_choices choices
    join library.local_albums albums
      on albums.library_id = choices.library_id and albums.album_key = choices.album_key
    join library.local_album_musicbrainz_releases decided
      on decided.library_id = choices.library_id and decided.album_key = choices.album_key
    where choices.id = %(id)s and decided.decision_source = 'manual' and decided.decided_at = choices.chosen_at
      and decided.release_group_mbid = choices.release_group_mbid
      and decided.release_mbid is not distinct from choices.release_mbid
    for update of albums
"""
_DROP_SQL = f"delete from library.{{table}} where {_THIS_ALBUM}"
# A row goes back under its own id; the album may have been given another key meanwhile. One about a song that is
# gone stays away.
_RESTORE_SQL = """
    insert into library.{table} overriding system value
    select kept.* from jsonb_array_elements(%(rows)s::jsonb) stored(value)
    cross join lateral jsonb_populate_record(
      null::library.{table}, stored.value || jsonb_build_object('album_key', %(album_key)s::text)) kept
    where nullif(stored.value ->> 'local_track_id', '') is null
       or exists (select 1 from library.local_tracks tracks
                  where tracks.library_id = (stored.value ->> 'library_id')::bigint
                    and tracks.id = (stored.value ->> 'local_track_id')::bigint)
    on conflict do nothing
"""


def record_choice(connection: Any, album: Mapping[str, object], *, state: Mapping[str, object],
                  owners: list[dict[str, Any]], release_group_mbid: str, release_mbid: str | None,
                  title: str, year: int | None, actor_account_id: int, now: datetime) -> None:
    """Before the choice is written: the album's rows as they are, and the entry that offers its Undo. ``state`` and
    ``owners`` (``album_owners``) are what the save read of the album; neither is read again."""
    params = {"library_id": album["library_id"], "album_key": album["album_key"]}
    before = _row_mapping(connection.execute(_BEFORE_SQL, params).fetchone())["before"]
    before = dict(before if isinstance(before, Mapping) else json.loads(before))
    for table, row in zip(_TABLES, ("release_row", "identity_row")):
        before[table] = [state[row]] if state.get(row) else []
    filed = next((owner for owner in owners if owner["filed"]), None)
    before["filed"] = {"artist_mbid": str(state["artist_mbid"]), "name": filed["artist"]["name"]} \
        if filed and state.get("artist_mbid") else None
    choice = _row_mapping(connection.execute(_RECORD_SQL, {
        **params, "release_group_mbid": release_group_mbid, "release_mbid": release_mbid, "actor": actor_account_id,
        "now": now, "before": json.dumps(before)}).fetchone())
    append_many(connection, int(album["library_id"]), [history.entry(
        "musicbrainz_release_choice", undo_ref=f"{UNDO_KIND}:{choice['id']}", message=release_text(title, year),
        album={"album_title": album.get("title"), "artist_name": album.get("local_artist_name")})])


def release_text(title: str, year: int | None) -> str:
    return f"{title} ({year})" if year else str(title)


def undo_choice(connection: Any, choice_id: int, *, actor_account_id: int | None, now: datetime) -> str | None:
    """In the caller's transaction. The reason it cannot be done, or None once the album is as before."""
    choice = _row_mapping(connection.execute(_STANDING_SQL, {"id": choice_id}).fetchone())
    if not choice:
        return CHANGED_SINCE
    connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, {"local_artist_id": choice["local_artist_id"]})
    before = choice["before"] if isinstance(choice["before"], Mapping) else json.loads(str(choice["before"]))
    params = {"library_id": choice["library_id"], "album_key": choice["album_key"]}
    # What the chosen release made of the album ends with it, as an unlink ends it.
    connection.execute(UNLINK_SQL, {**params, "account_id": actor_account_id, "now": now})
    unfile_album(connection, choice["library_id"], choice["album_key"])
    for table in _TABLES:
        connection.execute(_DROP_SQL.format(table=table), params)
    for table in _TABLES:
        if before.get(table):
            connection.execute(_RESTORE_SQL.format(table=table), {
                "rows": json.dumps(before[table]), "album_key": choice["album_key"]})
    if filed := before.get("filed"):
        file_album(connection, choice, filed["artist_mbid"], filed["name"], another_band=True)
    return None
