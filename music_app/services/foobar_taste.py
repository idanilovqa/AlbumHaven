"""Ratings and loves from foobar2000.

The account's own choice in Album Haven always wins. The import remembers what it wrote on each song: while the
song still shows that, nobody changed it here and it follows foobar2000. Loves add up and are never taken away by
foobar2000; an imported love is turned on once."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from music_app.services import lastfm_history_store as lastfm_store
from music_app.services.foobar_statistics import FoobarLove
from music_app.services.lastfm_play_matching import PlayMatcher, album_key

_LOVE_IDENTITY = "md5({0}artist || chr(31) || {0}album || chr(31) || {0}title)"
_SOURCE = '{"source":"foobar_import"}'


def save_loves(connection: Any, account_id: int, loves: Sequence[FoobarLove]) -> list[int]:
    """Stores the loves foobar2000 lists now. One it no longer lists is kept as removed there. Says which songs'
    loves were removed or came back."""
    listed = (account_id, [love.artist for love in loves], [love.album for love in loves],
              [love.title for love in loves])
    read = "unnest(%s::text[], %s::text[], %s::text[]) as read(artist, album, title)"
    changed = connection.execute(
        f"""update integration.foobar_loves loves set removed_at = null
            where account_id = %s and removed_at is not null
              and {_LOVE_IDENTITY.format('loves.')} in (select {_LOVE_IDENTITY.format('read.')} from {read})
            returning track_ids""", listed).fetchall()
    connection.execute(
        f"""insert into integration.foobar_loves (account_id, artist, album, title)
            select distinct on (artist, album, title) %s, artist, album, title from {read}
            on conflict (account_id, {_LOVE_IDENTITY.format('')}) do nothing""", listed)
    changed += connection.execute(
        f"""update integration.foobar_loves loves set removed_at = now()
            where account_id = %s and removed_at is null
              and {_LOVE_IDENTITY.format('loves.')} not in (select {_LOVE_IDENTITY.format('read.')} from {read})
            returning track_ids""", listed).fetchall()
    return [track_id for row in changed for track_id in row["track_ids"]]


def _match_loves(connection: Any, account_id: int, library_id: int) -> list[int]:
    """Gives each new love the library songs it marks, and says which songs those are. A title used twice on
    the love's album, or by songs on other albums only, is not guessed."""
    loves = connection.execute(
        """select id, artist, album, title from integration.foobar_loves
           where account_id = %s and evidence is null""", (account_id,)).fetchall()
    if not loves:
        return []
    artist_ids = [row["id"] for row in connection.execute(
        "select id from library.local_artists where library_id = %s and lower(name) = any(%s)",
        (library_id, sorted({love["artist"].lower() for love in loves})))]
    songs, _artists = lastfm_store.read_songs(connection, library_id, artist_ids)
    matcher = PlayMatcher(songs)
    by_id = {song.id: song for song in songs}
    marked: list[int] = []
    for love in loves:
        named = matcher.loved_songs(love["artist"], love["title"])
        on_album = [song_id for song_id in named if album_key(love["album"]) in {
            album_key(by_id[song_id].album), album_key(by_id[song_id].tag_album or by_id[song_id].album)}]
        chosen = on_album or list(named)
        recordings = {matcher.recording(song_id) for song_id in chosen}
        evidence = "not_in_library" if not chosen else "ambiguous" if len(recordings) > 1 else (
            "album" if on_album else "only_song")
        track_ids = chosen if len(recordings) == 1 else []
        marked += track_ids
        connection.execute(
            "update integration.foobar_loves set track_ids = %s, evidence = %s where id = %s",
            (track_ids, evidence, love["id"]))
    return marked


def observe(connection: Any, account_id: int, library_id: int, track_ids: Sequence[int] | None = None) -> None:
    """Notes what foobar2000 now says about these songs (or every song it knows)."""
    loved_tracks = _match_loves(connection, account_id, library_id)
    only = "" if track_ids is None else "and track_id = any(%(track_ids)s)"
    only_loves = "" if track_ids is None else "and track_ids && %(track_ids)s::bigint[]"
    parameters = {"account_id": account_id,
                  "track_ids": None if track_ids is None else sorted({*track_ids, *loved_tracks})}
    connection.execute(
        f"""with seen as (
              select track_id, max(rating) as rating, bool_or(loved) as loved
              from (select track_id, rating, loved from integration.foobar_records
                    where account_id = %(account_id)s and track_id is not null {only}
                    union all
                    select unnest(track_ids), null, true from integration.foobar_loves
                    where account_id = %(account_id)s and removed_at is null {only_loves}) both_kinds
              group by track_id)
            insert into integration.foobar_track_taste as taste (account_id, track_id, rating, loved)
            select %(account_id)s, track_id, rating, loved from seen where rating is not null or loved
            on conflict (account_id, track_id) do update set rating = excluded.rating, loved = excluded.loved
            where (taste.rating, taste.loved) is distinct from (excluded.rating, excluded.loved)""", parameters)
    if track_ids is not None:
        # A song foobar2000 no longer rates or loves at all: what was written from it stays, the note goes.
        connection.execute(
            """update integration.foobar_track_taste taste set rating = null, loved = false
               where account_id = %(account_id)s and track_id = any(%(track_ids)s) and (rating is not null or loved)
                 and not exists (select 1 from integration.foobar_records records
                                 where records.track_id = taste.track_id and records.account_id = taste.account_id
                                   and (records.rating is not null or records.loved))
                 and not exists (select 1 from integration.foobar_loves loves
                                 where loves.account_id = taste.account_id and loves.removed_at is null
                                   and loves.track_ids @> array[taste.track_id])""", parameters)


def apply(connection: Any, account_id: int, library_id: int) -> None:
    """Writes foobar2000's ratings and loves on the songs nobody changed here (read by the rows still to apply)."""
    parameters = {"account_id": account_id, "library_id": library_id}
    connection.execute(
        f"""with due as (
              select taste.track_id, taste.rating, files.private_path
              from integration.foobar_track_taste taste
              join library.local_track_files files on files.track_id = taste.track_id
              left join app.track_preferences preferences
                on preferences.account_id = taste.account_id and preferences.track_key = files.private_path
              where taste.account_id = %(account_id)s and taste.rating is not null
                and taste.rating is distinct from taste.rating_applied
                and ((taste.rating_applied is null and preferences.rating is null)
                     or preferences.rating = taste.rating_applied)
            ), saved as (
              insert into app.track_preferences (account_id, library_id, track_key, rating, love_tier, metadata)
              select distinct on (private_path) %(account_id)s, %(library_id)s, private_path, rating, 'off',
                     '{_SOURCE}'::jsonb
              from due
              on conflict (account_id, track_key) do update
                set rating = excluded.rating, updated_at = now(),
                    metadata = app.track_preferences.metadata || excluded.metadata
            )
            update integration.foobar_track_taste taste set rating_applied = due.rating
            from due where taste.account_id = %(account_id)s and taste.track_id = due.track_id""", parameters)
    # A love is turned on once; Loved or Obsessed set here is left as it is.
    connection.execute(
        f"""with due as (
              select taste.track_id, files.private_path
              from integration.foobar_track_taste taste
              join library.local_track_files files on files.track_id = taste.track_id
              where taste.account_id = %(account_id)s and taste.loved and not taste.love_applied
            ), saved as (
              insert into app.track_preferences (account_id, library_id, track_key, love_tier, metadata)
              select distinct on (private_path) %(account_id)s, %(library_id)s, private_path, 'loved',
                     '{_SOURCE}'::jsonb
              from due
              on conflict (account_id, track_key) do update
                set love_tier = 'loved', updated_at = now(),
                    metadata = app.track_preferences.metadata || excluded.metadata
                where coalesce(app.track_preferences.love_tier, 'off') = 'off'
            )
            update integration.foobar_track_taste taste set love_applied = true
            from due where taste.account_id = %(account_id)s and taste.track_id = due.track_id""", parameters)


def undo(connection: Any, account_id: int) -> None:
    """Takes back what the import wrote, where the song still shows it and nobody saved the song here since."""
    connection.execute(
        f"""update app.track_preferences preferences
            set rating = case when preferences.rating = taste.rating_applied then null else preferences.rating end,
                love_tier = case when taste.love_applied and preferences.love_tier = 'loved'
                                      and not exists (select 1 from integration.lastfm_love_tracks ties
                                                      join integration.lastfm_loves loves on loves.id = ties.love_id
                                                      where ties.track_id = taste.track_id
                                                        and loves.account_id = taste.account_id
                                                        and ties.applied_at is not null
                                                        and ties.removed_here_at is null)
                                 then 'off' else preferences.love_tier end,
                updated_at = now()
            from integration.foobar_track_taste taste
            join library.local_track_files files on files.track_id = taste.track_id
            where taste.account_id = %s and preferences.account_id = taste.account_id
              and preferences.track_key = files.private_path
              and preferences.metadata @> '{_SOURCE}'::jsonb
              and (preferences.rating = taste.rating_applied
                   or (taste.love_applied and preferences.love_tier = 'loved'))""", (account_id,))


def read_differences(connection: Any, account_id: int, library_id: int,
                     track_refs: Sequence[str]) -> dict[str, dict[str, object]]:
    """Where foobar2000 says something else than the song shows here, by file path (read by the songs' keys).
    Shown as a note only; nothing is changed by it."""
    found: dict[str, dict[str, object]] = defaultdict(dict)
    for row in connection.execute(
            """select files.private_path, taste.rating,
                      taste.rating is not null and preferences.rating is distinct from taste.rating
                        and (taste.rating_applied is not null or preferences.rating is not null) as rating_differs,
                      taste.loved and taste.love_applied
                        and coalesce(preferences.love_tier, 'off') = 'off' as love_differs
               from integration.foobar_sources sources
               join library.local_track_files files on files.private_path = any(%s)
               join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = %s
               join integration.foobar_track_taste taste
                 on taste.account_id = sources.account_id and taste.track_id = tracks.id
               left join app.track_preferences preferences
                 on preferences.account_id = sources.account_id and preferences.track_key = files.private_path
               where sources.account_id = %s and sources.imported_at is not null""",
            (list(track_refs), library_id, account_id)):
        if row["rating_differs"]:
            found[row["private_path"]]["rating"] = row["rating"]
        if row["love_differs"]:
            found[row["private_path"]]["loved"] = True
    return dict(found)
