"""Rows 7–8: the answer to "This edit no longer matches MusicBrainz", applied where the save finishes.

The answer is stored beside the save's intent (ops.tag_edit_match_choices, 0271) when the intent is prepared,
and applied in the transaction that completes the intent, so a save finished by crash recovery applies the
same answer. It acts on the album the edited files belong to after the save: an Edit Tags rename of a whole
album renames its row in place, so the match is already there. A save that merges the album into one that
already held tracks leaves that album's match alone: it is the destination's own.
- continue: each album and album artist change the dialog asked about is kept as a confirmed exception;
- unlink: the album's match is removed (musicbrainz_album_unlink).
The server asks the same question again (asks_first) and records only what it would have asked about.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from music_app.services.musicbrainz_album_unlink import unlink
from music_app.services.musicbrainz_enrichment_postgres import _aware_utc, _row_mapping
from music_app.services.musicbrainz_tag_warnings import asks_first, editor_values

CHOICES = ("continue", "unlink")
_FIELDS = ("album", "album_artist")

RECORD_CHOICE_SQL = """
    insert into ops.tag_edit_match_choices (intent_id, choice, chosen_by_account_id, chosen_at)
    values (%(intent_id)s::uuid, %(choice)s, %(account_id)s, now())
    on conflict (intent_id) do nothing
"""

# The answer, its save's changes, and the matched albums the edited files belong to now: one statement.
_CHOICE_SQL = """
    select choice.choice, choice.chosen_by_account_id, intent.changes,
           coalesce((select jsonb_agg(distinct jsonb_build_object(
                       'library_id', albums.library_id, 'album_key', albums.album_key, 'state', decision.state,
                       'release_title', release.title, 'group_title', release_group.title,
                       'artist_credit', release.artist_credit, 'media', release.media))
                     from library.local_track_files files
                     join library.local_tracks tracks on tracks.id = files.track_id
                     join library.local_albums albums on albums.id = tracks.album_id
                     join library.local_album_musicbrainz_releases decision
                       on decision.library_id = albums.library_id and decision.album_key = albums.album_key
                      and decision.state in ('release', 'release_group')
                     join integration.musicbrainz_release_groups release_group
                       on release_group.mbid = decision.release_group_mbid
                     left join integration.musicbrainz_releases release on release.mbid = decision.release_mbid
                     where files.private_path = any(edited.paths) and files.scan_cache_stale is false
                       -- An album still holding a live file this save did not edit held tracks before it: the
                       -- save merged into it, and its match is its own, not the one the answer is about.
                       and not exists (
                         select 1 from library.local_tracks held
                         join library.local_track_files held_files
                           on held_files.track_id = held.id and held_files.scan_cache_stale is false
                         where held.album_id = albums.id and held_files.private_path <> all(edited.paths))),
                    '[]'::jsonb) as albums
    from ops.tag_edit_match_choices choice
    join library.tag_edit_intents intent on intent.id = choice.intent_id
    cross join lateral (select array_agg(change ->> 'path') as paths
                        from jsonb_array_elements(intent.changes) change) edited
    where choice.intent_id = %(intent_id)s::uuid
"""

_CONFIRM_SQL = """
    insert into library.local_album_tag_exceptions (
      library_id, album_key, field, local_track_id, user_value, musicbrainz_value, release_mbid, origin,
      created_by_account_id, created_at)
    select %(library_id)s, %(album_key)s, %(field)s, null, %(user_value)s, %(musicbrainz_value)s,
           decision.release_mbid, 'confirmed_edit', %(account_id)s, %(now)s
    from library.local_album_musicbrainz_releases decision
    where decision.library_id = %(library_id)s and decision.album_key = %(album_key)s
    on conflict (library_id, album_key, field, coalesce(local_track_id, 0)) do update
    set user_value = excluded.user_value, musicbrainz_value = excluded.musicbrainz_value,
        release_mbid = excluded.release_mbid, origin = excluded.origin,
        created_by_account_id = excluded.created_by_account_id, created_at = excluded.created_at
"""


def _whole_album_values(changes: list[dict[str, object]]) -> dict[str, str]:
    """A field the save set to one value on every edited file."""
    values: dict[str, str] = {}
    for field in _FIELDS:
        found = {str((change.get("requested_values") or {}).get(field) or "") for change in changes
                 if field in (change.get("requested_values") or {})}
        if len(found) == 1 and all(field in (change.get("requested_values") or {}) for change in changes):
            values[field] = found.pop()
    return values


def apply_tag_edit_match_choice(connection: Any, intent_id: str, now: datetime) -> str | None:
    """In the transaction that completes the intent. The choice applied, or None without one."""
    row = connection.execute(_CHOICE_SQL, {"intent_id": str(intent_id)}).fetchone()
    if row is None:
        return None
    found = _row_mapping(row)
    choice, account_id = str(found["choice"]), found.get("chosen_by_account_id")
    for album in found.get("albums") or []:
        if choice == "unlink":
            unlink(connection, int(album["library_id"]), str(album["album_key"]), account_id, now)
            continue
        expected = editor_values(album, ()) or {}
        for field, value in _whole_album_values(list(found.get("changes") or [])).items():
            if asks_first(field, value, expected.get(field)):
                connection.execute(_CONFIRM_SQL, {
                    "library_id": int(album["library_id"]), "album_key": str(album["album_key"]), "field": field,
                    "user_value": value, "musicbrainz_value": expected[field], "account_id": account_id,
                    "now": _aware_utc(now)})
    return choice
