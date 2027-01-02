"""Rows 7–8: the answer to "This edit no longer matches MusicBrainz", applied where the save finishes.

The answer is stored beside the save's intent (ops.tag_edit_match_choices, 0271) when the intent is prepared,
and applied in the transaction that completes the intent, so a save finished by crash recovery applies the
same answer. It acts on the album the edited files belong to after the save: an Edit Tags rename of a whole
album renames its row in place, so the match is already there. A save that merges the album into one that
already held tracks leaves that album's match alone: it is the destination's own.
- continue: each album and album artist change the dialog asked about is kept as a confirmed exception;
- unlink: the album's match is removed (musicbrainz_album_unlink).
The answer for a song's artist or name waits in the intent, and the comparison that follows the save applies it
(apply_song_answers).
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

# The answer, its save's changes, and the matched albums the edited files belong to now: one statement. The albums
# come first, each once, so an album's release and its other files are read once however many of its songs were
# edited. "Continue" on a save that set no album or album artist has nothing to keep here: no album is read.
_CHOICE_SQL = """
    select choice.choice, choice.chosen_by_account_id, intent.changes,
           coalesce((select jsonb_agg(jsonb_build_object(
                       'library_id', albums.library_id, 'album_key', albums.album_key, 'state', decision.state,
                       'release_title', release.title, 'group_title', release_group.title,
                       'artist_credit', release.artist_credit, 'media', release.media) order by albums.id)
                     from (select distinct tracks.album_id
                           from library.local_track_files files
                           join library.local_tracks tracks on tracks.id = files.track_id
                           where files.private_path = any(edited.paths) and files.scan_cache_stale is false) mine
                     join library.local_albums albums on albums.id = mine.album_id
                     join library.local_album_musicbrainz_releases decision
                       on decision.library_id = albums.library_id and decision.album_key = albums.album_key
                      and decision.state in ('release', 'release_group')
                     join integration.musicbrainz_release_groups release_group
                       on release_group.mbid = decision.release_group_mbid
                     left join integration.musicbrainz_releases release on release.mbid = decision.release_mbid
                     where (choice.choice = 'unlink' or edited.names_album)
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
    cross join lateral (select array_agg(change ->> 'path') as paths,
                               bool_or(change -> 'requested_values' ?| array['album', 'album_artist']) as names_album
                        from jsonb_array_elements(intent.changes) change) edited
    where choice.intent_id = %(intent_id)s::uuid
"""

# A kept album name is a Problematic Files label ("MBID: Album name differs"): storing it marks the album for the
# index here, in the save's own transaction.
_CONFIRM_SQL = """
    with stored as (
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
      returning library_id, album_key, field)
    select library.mark_problematic_album_dirty(albums.library_id, albums.id)
    from stored
    join library.local_albums albums on albums.library_id = stored.library_id and albums.album_key = stored.album_key
    where stored.field = 'album'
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


# A song's artist or name is answered for by the background comparison, not by the save: its change waits here until
# then. The mark keeps the name it was stored and indexed under (0314).
SONG_ANSWER = "song_artist_answer"
# A song's field the question asks about, and where ``editor_values`` holds what MusicBrainz has for it.
_SONG_FIELDS = {"artist": "track_artists", "title": "tracks"}


def with_waiting_song_answers(changes: list[dict[str, object]]) -> list[dict[str, object]]:
    """An answered save's changes, each new song artist or name marked as still to be kept or unlinked."""
    return [{**change, SONG_ANSWER: "waiting"} if _SONG_FIELDS.keys() & change["requested_values"].keys() else change
            for change in changes]


# Read by the index of 0314: only answers still waiting, however many saves are stored.
_WAITING_SQL = """
    select id::text as id from library.tag_edit_intents
    where changes @> '[{"song_artist_answer": "waiting"}]' and status = 'completed'
    order by completed_at, id
    limit %(limit)s
"""

# An answer whose files a move is renaming right now is left to the next comparison, which reads their new paths.
_ANSWERED_SQL = """
    update library.tag_edit_intents
    set changes = (select jsonb_agg(change - 'song_artist_answer' order by position)
                   from jsonb_array_elements(changes) with ordinality as kept(change, position))
    where id = (select id from library.tag_edit_intents where id = %(intent_id)s::uuid for update skip locked)
      and changes @> '[{"song_artist_answer": "waiting"}]'
    returning id
"""

# _CHOICE_SQL for the songs: with each album's pairing, and an album the save only edited songs of is the one edited.
_SONG_CHOICE_SQL = """
    select choice.choice, choice.chosen_by_account_id, intent.changes, edited.stays,
           coalesce((select jsonb_agg(jsonb_build_object(
                       'library_id', albums.library_id, 'album_key', albums.album_key, 'state', decision.state,
                       'decided_since', decision.decision_source = 'manual'
                                        and decision.decided_at > intent.completed_at,
                       'release_title', release.title, 'group_title', release_group.title,
                       'release_mbid', decision.release_mbid, 'match_quality', decision.match_quality,
                       'track_pairing', decision.track_pairing, 'track_order_differs', decision.track_order_differs,
                       'disc_position', decision.disc_position,
                       'artist_credit', release.artist_credit, 'media', release.media) order by albums.id)
                     from (select distinct tracks.album_id
                           from library.local_track_files files
                           join library.local_tracks tracks on tracks.id = files.track_id
                           where files.private_path = any(edited.paths) and files.scan_cache_stale is false) mine
                     join library.local_albums albums on albums.id = mine.album_id
                     join library.local_album_musicbrainz_releases decision
                       on decision.library_id = albums.library_id and decision.album_key = albums.album_key
                      and decision.state in ('release', 'release_group')
                     join integration.musicbrainz_release_groups release_group
                       on release_group.mbid = decision.release_group_mbid
                     left join integration.musicbrainz_releases release on release.mbid = decision.release_mbid
                       -- An album still holding a live file this save did not edit held tracks before it: the
                       -- save merged into it, and its match is its own, not the one the answer is about. A save
                       -- that changed no file's album or album artist moved nothing: the album is the one edited,
                       -- unless a song without an album artist followed its new artist there.
                     where ((edited.stays and (select owner.name from library.local_artists owner
                                               where owner.id = albums.artist_id) <> all(edited.artists)) or not exists (
                         select 1 from library.local_tracks held
                         join library.local_track_files held_files
                           on held_files.track_id = held.id and held_files.scan_cache_stale is false
                         where held.album_id = albums.id and held_files.private_path <> all(edited.paths)))),
                    '[]'::jsonb) as albums
    from ops.tag_edit_match_choices choice
    join library.tag_edit_intents intent on intent.id = choice.intent_id
    cross join lateral (select array_agg(change ->> 'path') as paths,
                               not bool_or(change -> 'requested_values' ?| array['album', 'album_artist']) as stays,
                               array_agg(coalesce(change -> 'requested_values' ->> 'artist', '')) as artists
                        from jsonb_array_elements(intent.changes) change) edited
    where choice.intent_id = %(intent_id)s::uuid
"""

# Every song's confirmed artist and name of one album in one statement.
_CONFIRM_SONGS_SQL = """
    insert into library.local_album_tag_exceptions (
      library_id, album_key, field, local_track_id, user_value, musicbrainz_value, release_mbid, origin,
      created_by_account_id, created_at)
    select %(library_id)s, %(album_key)s, kept.field, kept.track_id, kept.user_value, kept.musicbrainz_value,
           decision.release_mbid, 'confirmed_edit', %(account_id)s, %(now)s
    from library.local_album_musicbrainz_releases decision
    cross join unnest(%(fields)s::text[], %(track_ids)s::bigint[], %(user_values)s::text[],
                      %(musicbrainz_values)s::text[]) as kept(field, track_id, user_value, musicbrainz_value)
    where decision.library_id = %(library_id)s and decision.album_key = %(album_key)s
    on conflict (library_id, album_key, field, coalesce(local_track_id, 0)) do update
    set user_value = excluded.user_value, musicbrainz_value = excluded.musicbrainz_value,
        release_mbid = excluded.release_mbid, origin = excluded.origin,
        created_by_account_id = excluded.created_by_account_id, created_at = excluded.created_at
"""

# The album's songs with their files, as Data Correction addresses them (disc, number, title), by the album's key.
_SONGS_SQL = """
    select tracks.id as track_id, tracks.disc_number, tracks.track_number, tracks.title, files.private_path as path
    from library.local_albums albums
    join library.local_tracks tracks on tracks.album_id = albums.id
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s
"""


def waiting_song_answers(connection: Any, limit: int) -> list[str]:
    """The finished saves whose songs' answers are not applied yet, the oldest first."""
    return [str(_row_mapping(row)["id"]) for row in connection.execute(_WAITING_SQL, {"limit": limit}).fetchall()]


def apply_song_answers(connection: Any, intent_id: str, now: datetime) -> None:
    """In one transaction of the comparison: each song artist and name the save set is kept as the user's own, or its
    album is unlinked, once. An album matched by hand since the save keeps that match."""
    if connection.execute(_ANSWERED_SQL, {"intent_id": intent_id}).fetchone() is None:
        return
    row = connection.execute(_SONG_CHOICE_SQL, {"intent_id": intent_id}).fetchone()
    if row is None:
        return
    found = _row_mapping(row)
    account_id = found.get("chosen_by_account_id")
    typed = {field: {str(change.get("path") or ""): str(values[field] or "") for change in found.get("changes") or []
                     if field in (values := change.get("requested_values") or {})} for field in _SONG_FIELDS}
    for album in found.get("albums") or []:
        key = {"library_id": int(album["library_id"]), "album_key": str(album["album_key"])}
        if found["choice"] == "unlink":
            # A save that changed the album too was unlinked as it finished.
            if found.get("stays") and not album.get("decided_since"):
                unlink(connection, key["library_id"], key["album_key"], account_id, now)
            continue
        songs = [_row_mapping(song) for song in connection.execute(_SONGS_SQL, key).fetchall()]
        values = editor_values(album, songs) or {}
        # One row a song and field: a song held as two files is confirmed once.
        kept = {(field, song["track_id"]): (typed[field][song["path"]], theirs)
                for field, held in _SONG_FIELDS.items() for song in songs
                if song["path"] in typed[field]
                and asks_first(field, typed[field][song["path"]], theirs := (values.get(held) or {}).get(song["path"]))}
        if kept:
            connection.execute(_CONFIRM_SONGS_SQL, {
                **key, "fields": [field for field, _ in kept], "track_ids": [track_id for _, track_id in kept],
                "user_values": [value for value, _ in kept.values()],
                "musicbrainz_values": [value for _, value in kept.values()], "account_id": account_id,
                "now": _aware_utc(now)})
