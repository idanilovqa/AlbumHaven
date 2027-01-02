"""Love between Album Haven and Last.fm.

Last.fm keeps one love per artist and title; Album Haven keeps one per song. An imported love turns Love on for
every song of its title, once: a song the user then turns off stays off, and nothing is sent while another of
them is loved. A love set here is sent to Last.fm and marks only that song."""
from __future__ import annotations

from typing import Any

from music_app.services.lastfm import LastfmError, load_saved_lastfm_sessions, set_lastfm_love
from music_app.services.lastfm_history_store import sent_artist_key
from music_app.services.song_names import with_guest_in

LOVE_SEND_JOB_KIND = "lastfm.love_send"
RETRY_SECONDS = 600
_LOVE_IDENTITY = "md5({0}artist || chr(31) || {0}title)"


def apply_new_loves(connection: Any, account_id: int, library_id: int) -> None:
    """Turns Love on for the songs imported loves mark, once each. Obsessed and the song's stars stay as
    they are."""
    connection.execute(
        """with due as (
             select ties.love_id, ties.track_id, files.private_path
             from integration.lastfm_love_tracks ties
             join integration.lastfm_loves loves on loves.id = ties.love_id
             join library.local_track_files files on files.track_id = ties.track_id
             where ties.applied_at is null and ties.removed_here_at is null
               and loves.account_id = %(account_id)s and loves.removed_at is null
           ), saved as (
             insert into app.track_preferences (account_id, library_id, track_key, love_tier, metadata)
             select distinct on (private_path) %(account_id)s, %(library_id)s, private_path, 'loved',
                    '{"source":"lastfm_love_import"}'::jsonb
             from due
             on conflict (account_id, track_key) do update
               set love_tier = case when coalesce(app.track_preferences.love_tier, 'off') = 'off'
                                    then 'loved' else app.track_preferences.love_tier end,
                   updated_at = now()
           )
           update integration.lastfm_love_tracks ties set applied_at = now()
           from due where ties.love_id = due.love_id and ties.track_id = due.track_id""",
        {"account_id": account_id, "library_id": library_id})


def note_love_change(config: Any, connection: Any, account_id: int, track_ref: str, *,
                     loved: bool) -> bool:
    """Records that the user turned a song's Love on or off, in the transaction that saves it, and says whether
    a change now waits to be sent. Nothing is sent for an account that is not connected to Last.fm."""
    song = connection.execute(
        """select tracks.id, tracks.title, coalesce(artists.name, album_artists.name, '') as artist
           from library.local_track_files files
           join library.local_tracks tracks on tracks.id = files.track_id
           left join library.local_artists artists on artists.id = tracks.artist_id
           left join library.local_albums albums on albums.id = tracks.album_id
           left join library.local_artists album_artists on album_artists.id = albums.artist_id
           where files.private_path = %s""", (track_ref,)).fetchone()
    session = song and load_saved_lastfm_sessions(config, connection, [account_id]).get(account_id)
    if not session:
        return False
    ties = connection.execute(
        """update integration.lastfm_love_tracks ties
           set removed_here_at = case when %s then null else now() end, applied_at = coalesce(ties.applied_at, now())
           from integration.lastfm_loves loves
           where ties.track_id = %s and loves.id = ties.love_id and loves.account_id = %s
           returning loves.id, loves.artist, loves.title, loves.removed_at""",
        (loved, song["id"], account_id)).fetchall()
    to_send = []
    if loved and not ties:
        if not song["artist"]:
            return False
        # The names a scrobble of the song has too.
        artist, title = with_guest_in(session.featured_artists, song["artist"], song["title"])
        love = connection.execute(
            f"""insert into integration.lastfm_loves (account_id, artist, title, artist_key, loved_here)
                values (%s, %s, %s, %s, true)
                on conflict (account_id, {_LOVE_IDENTITY.format('')}) do update set seen_at = now()
                returning id, artist, title""",
            (account_id, artist, title, sent_artist_key(artist))).fetchone()
        connection.execute(
            """insert into integration.lastfm_love_tracks (love_id, track_id, applied_at) values (%s, %s, now())
               on conflict (love_id, track_id) do update set removed_here_at = null""", (love["id"], song["id"]))
        to_send.append(love)
    for love in ties:
        if loved:
            # Last.fm already has this love unless it was removed there or its removal still waits to be sent.
            waiting_removal = connection.execute(
                f"""delete from integration.lastfm_love_changes
                    where account_id = %s and not loved
                      and {_LOVE_IDENTITY.format('')} = md5(%s || chr(31) || %s) returning id""",
                (account_id, love["artist"], love["title"])).fetchone()
            if love["removed_at"] is not None or waiting_removal:
                to_send.append(love)
        # Last.fm loses the love only when no song of it is loved here any more.
        elif connection.execute(
                "select 1 from integration.lastfm_love_tracks where love_id = %s and removed_here_at is null limit 1",
                (love["id"],)).fetchone() is None:
            to_send.append(love)
    if not loved and to_send and not _unlove_sends(connection, account_id):
        # The love stays on Last.fm. One set here that still waits to be sent is not sent any more.
        for love in to_send:
            connection.execute(
                f"""delete from integration.lastfm_love_changes
                    where account_id = %s and loved and {_LOVE_IDENTITY.format('')} = md5(%s || chr(31) || %s)""",
                (account_id, love["artist"], love["title"]))
        return False
    for love in to_send:
        if loved:
            # Loved again from here: no longer a love that differs from Last.fm.
            connection.execute("update integration.lastfm_loves set removed_at = null where id = %s", (love["id"],))
        connection.execute(
            f"""insert into integration.lastfm_love_changes (account_id, artist, title, loved)
                values (%s, %s, %s, %s)
                on conflict (account_id, {_LOVE_IDENTITY.format('')})
                do update set loved = excluded.loved, requested_at = now(), last_error = null""",
            (account_id, love["artist"], love["title"], loved))
    return bool(to_send)


def _unlove_sends(connection: Any, account_id: int) -> bool:
    """Whether turning Love off here also removes it on Last.fm: the account's choice, on until it says otherwise."""
    state = connection.execute(
        "select unlove_sends from integration.lastfm_import_state where account_id = %s", (account_id,)).fetchone()
    return state is None or state["unlove_sends"]


def request_love_send(config: Any, account_id: int, *, delay_seconds: float = 0.0) -> None:
    from music_app.worker import enqueue

    enqueue(config, LOVE_SEND_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id},
            delay_seconds=delay_seconds)


def forget_love_changes(config: Any, account_id: int) -> None:
    """Last.fm was disconnected: changes still waiting are not sent to whichever account is connected next."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        connection.execute("delete from integration.lastfm_love_changes where account_id = %s", (account_id,))
        connection.commit()


def run_love_send_job(context) -> None:
    """Sends the account's waiting love changes. One Last.fm could not take right now stays and is sent again
    later; one it refuses is dropped. When it refuses the account itself, all wait for the next connection."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url

    account_id = int(context.payload["account_id"])
    waiting = False
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        session = load_saved_lastfm_sessions(context.config, connection, [account_id]).get(account_id)
        changes = connection.execute(
            "select id, artist, title, loved, requested_at from integration.lastfm_love_changes "
            "where account_id = %s order by id", (account_id,)).fetchall()
        connection.commit()
        if session is None:
            return
        for change in changes:
            context.checkpoint()
            try:
                set_lastfm_love(context.config, session=session, artist=change["artist"], title=change["title"],
                                loved=change["loved"])
            except LastfmError as error:
                context.logger.warning("Last.fm did not take a love change of account %s: %s", account_id, error)
                if error.retryable or error.reauthentication_required:
                    waiting = error.retryable
                    connection.execute("update integration.lastfm_love_changes set last_error = %s where id = %s",
                                       (str(error)[:500], change["id"]))
                else:
                    connection.execute(
                        "delete from integration.lastfm_love_changes where id = %s and requested_at = %s",
                        (change["id"], change["requested_at"]))
                connection.commit()
                if error.reauthentication_required:
                    return
                continue
            # What was sent is what Last.fm now has, so the next read of its loves reports no change.
            if change["loved"]:
                connection.execute(
                    f"""update integration.lastfm_loves set removed_at = null, seen_at = now()
                        where account_id = %s and {_LOVE_IDENTITY.format('')} = md5(%s || chr(31) || %s)""",
                    (account_id, change["artist"], change["title"]))
            else:
                connection.execute(
                    f"""delete from integration.lastfm_loves
                        where account_id = %s and {_LOVE_IDENTITY.format('')} = md5(%s || chr(31) || %s)""",
                    (account_id, change["artist"], change["title"]))
            # A click made while this was being sent stays for the next run.
            connection.execute("delete from integration.lastfm_love_changes where id = %s and requested_at = %s",
                               (change["id"], change["requested_at"]))
            connection.commit()
    if waiting:
        request_love_send(context.config, account_id, delay_seconds=RETRY_SECONDS)
