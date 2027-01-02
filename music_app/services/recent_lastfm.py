"""The plays Home's Recent takes from Last.fm: read every few minutes in the background and when Home is opened,
only what is new since the last read.

Album Haven records its own plays (`integration.listen_history`); songs played in another player reach it through
the account's Last.fm. Each scrobble is matched to the library's own song by artist and title and kept by key.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

from music_app.services.client_layout_preferences import _owner
from music_app.services.lastfm import (
    LastfmScrobble, get_lastfm_scrobbles_between, get_saved_lastfm_session, lastfm_api_enabled,
)
from music_app.services.postgres_connections import pooled_connection as _connect

_DAY = 24 * 60 * 60
FIRST_READ_DAYS = 30
KEEP_DAYS = 366
# A player that was offline sends its plays late, with the time they were heard: each read looks back this far again.
LATE_SCROBBLE_SECONDS = 2 * _DAY
MAX_PAGES = 5
MIN_SECONDS_BETWEEN_READS = 15
RECENT_LASTFM_JOB_KIND = "recent-lastfm-plays"
READ_INTERVAL_SECONDS = 5 * 60
NEXT_ACCOUNT_SECONDS = 1
IDLE_SECONDS = 60

# Takes the turn to read, or returns nothing when another page load just did.
_CLAIM_SQL = """
insert into integration.recent_lastfm_reads (account_id, library_id) values (%(account_id)s, %(library_id)s)
on conflict (account_id, library_id) do update set checked_at = now()
  where integration.recent_lastfm_reads.checked_at < now() - make_interval(secs => %(wait)s)
returning read_to
"""

# A connected account is read before it ever opens Home.
_ADD_CONNECTED_SQL = """
insert into integration.recent_lastfm_reads (account_id, library_id, checked_at)
select member.account_id, min(member.library_id), 'epoch'
from integration.lastfm_sessions s join library.library_memberships member on member.account_id = s.account_id
where s.is_active and not exists (
    select 1 from integration.recent_lastfm_reads reads where reads.account_id = s.account_id)
group by member.account_id
on conflict (account_id, library_id) do nothing
"""

# Of whoever is connected to Last.fm, the account unread the longest, when it is due. It counts as
# tried at once, so one that fails never keeps the others waiting, and stays free for the read itself to claim.
_NEXT_ACCOUNT_SQL = """
update integration.recent_lastfm_reads due set checked_at = now() - make_interval(secs => %(wait)s)
from (
    select reads.account_id, reads.library_id from integration.recent_lastfm_reads reads
    where reads.checked_at < now() - make_interval(secs => %(interval)s)
      and exists (select 1 from integration.lastfm_sessions s where s.account_id = reads.account_id and s.is_active)
    order by reads.checked_at limit 1
) longest
where due.account_id = longest.account_id and due.library_id = longest.library_id
returning due.account_id, due.library_id
"""

# Songs are compared by the library's own key for names (no case, accents or punctuation). Of several albums with
# the song, the one the scrobble names wins.
_STORE_SQL = """
with heard as materialized (
    select played_at, library.release_artist_key(artist) as artist_key,
           library.release_artist_key(title) as title_key, library.release_artist_key(album) as album_key
    from unnest(%(times)s::bigint[], %(artists)s::text[], %(titles)s::text[], %(albums)s::text[])
      as scrobble(played_at, artist, title, album)
), artists as materialized (
    select wanted.artist_key, artist.id
    from (select distinct artist_key from heard where artist_key <> '') wanted
    join library.local_artists artist
      on library.release_artist_key(artist.name) = wanted.artist_key and artist.library_id = %(library_id)s
), songs as materialized (
    select artists.artist_key, track.id, track.title, track.album_id
    from artists join library.local_tracks track on track.artist_id = artists.id
    where track.library_id = %(library_id)s and track.album_id is not null
    union
    select artists.artist_key, track.id, track.title, track.album_id
    from artists join library.local_albums album on album.artist_id = artists.id
    join library.local_tracks track on track.album_id = album.id
    where track.library_id = %(library_id)s
), keyed as materialized (
    select songs.artist_key, songs.id, library.release_artist_key(songs.title) as title_key,
           library.release_artist_key(album.title) as album_key
    from songs join library.local_albums album on album.id = songs.album_id
)
insert into integration.recent_lastfm_plays (account_id, library_id, played_at, track_id)
select distinct on (heard.played_at, heard.artist_key, heard.title_key)
       %(account_id)s, %(library_id)s, heard.played_at, keyed.id
from heard join keyed on keyed.artist_key = heard.artist_key and keyed.title_key = heard.title_key
where heard.title_key <> ''
order by heard.played_at, heard.artist_key, heard.title_key, (keyed.album_key = heard.album_key) desc, keyed.id
on conflict do nothing
"""


_READ_FROM_SQL = """
select read_from from integration.recent_lastfm_reads
where account_id = %(account_id)s and library_id = %(library_id)s
"""
_SAVE_READ_FROM_SQL = """
update integration.recent_lastfm_reads set read_from = %(read_from)s
where account_id = %(account_id)s and library_id = %(library_id)s
"""


class RecentLastfmPlays:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None):
        self._config = dict(config)
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

    def refresh(self, *, account_id: int, library_id: int) -> int:
        """Reads the account's new scrobbles and returns how many new plays Recent now has."""
        account_id, library_id = _owner(account_id), _owner(library_id)
        session = get_saved_lastfm_session(self._config, account_id=account_id) if lastfm_api_enabled(self._config) else None
        if session is None:
            return 0
        scope = {"account_id": account_id, "library_id": library_id}
        with self._connect(self._database_url) as connection:
            turn = connection.execute(_CLAIM_SQL, {**scope, "wait": MIN_SECONDS_BETWEEN_READS}).fetchone()
        if turn is None:
            return 0
        now = int(time.time())
        after = turn["read_to"] - LATE_SCROBBLE_SECONDS if turn["read_to"] else now - FIRST_READ_DAYS * _DAY
        scrobbles: list[LastfmScrobble] = []
        # No connection is held while Last.fm answers.
        for page in range(1, MAX_PAGES + 1):
            listed, pages = get_lastfm_scrobbles_between(
                self._config, session=session, after=after, before=now + 1, page=page)
            scrobbles.extend(listed)
            if page >= pages:
                break
        with self._connect(self._database_url) as connection:
            added = self._keep(connection, scope, scrobbles)
            connection.execute(
                "update integration.recent_lastfm_reads set read_to = %(now)s"
                " where account_id = %(account_id)s and library_id = %(library_id)s", {**scope, "now": now})
            connection.execute(
                "delete from integration.recent_lastfm_plays where account_id = %(account_id)s"
                " and library_id = %(library_id)s and played_at < %(before)s", {**scope, "before": now - KEEP_DAYS * _DAY})
        return max(0, added)

    @staticmethod
    def _keep(connection: Any, scope: Mapping[str, int], scrobbles: list[LastfmScrobble]) -> int:
        if not scrobbles:
            return 0
        # Every read of the library here is by key, also while its tables are small or not analyzed yet.
        connection.execute("set local enable_seqscan = off")
        return connection.execute(_STORE_SQL, {
            **scope, "times": [play.timestamp for play in scrobbles], "artists": [play.artist for play in scrobbles],
            "titles": [play.track for play in scrobbles], "albums": [play.album for play in scrobbles],
        }).rowcount

    def read_older(self, *, account_id: int, library_id: int, checkpoint: Callable[[], None]) -> int:
        """Once per account: the plays of the whole year, newest first, a page at a time. Each page is saved with how
        far back it reached, so a stopped read goes on from there. Returns how many pages were read."""
        account_id, library_id = _owner(account_id), _owner(library_id)
        session = get_saved_lastfm_session(self._config, account_id=account_id) if lastfm_api_enabled(self._config) else None
        if session is None:
            return 0
        scope = {"account_id": account_id, "library_id": library_id}
        with self._connect(self._database_url) as connection:
            row = connection.execute(_READ_FROM_SQL, scope).fetchone()
        now = int(time.time())
        oldest, reached, read = now - KEEP_DAYS * _DAY, (row["read_from"] if row else None) or now + 1, 0
        while row and reached > oldest:
            checkpoint()
            listed, pages = get_lastfm_scrobbles_between(self._config, session=session, after=oldest, before=reached)
            first = min((play.timestamp for play in listed), default=oldest)
            # The plays of the second a page ends in may go on, on the next one.
            following = first + 1 if first + 1 < reached else first
            reached = oldest if pages <= 1 or not listed else following
            with self._connect(self._database_url) as connection:
                self._keep(connection, scope, listed)
                connection.execute(_SAVE_READ_FROM_SQL, {**scope, "read_from": reached})
            read += 1
        return read

    def next_account(self) -> tuple[int, int] | None:
        with self._connect(self._database_url) as connection:
            connection.execute(_ADD_CONNECTED_SQL)
            row = connection.execute(
                _NEXT_ACCOUNT_SQL, {"wait": MIN_SECONDS_BETWEEN_READS + 1, "interval": READ_INTERVAL_SECONDS}).fetchone()
        return (row["account_id"], row["library_id"]) if row else None


def run_recent_lastfm_job(context) -> None:
    """Reads one connected account's new plays, then queues the next run (the dedupe key keeps one waiting job)."""
    from music_app.worker import connection_factory, enqueue

    connect, account = connection_factory(context.config), None
    try:
        plays = RecentLastfmPlays(context.config, connect=lambda _url: connect())
        account = plays.next_account()
        if account is not None:
            plays.refresh(account_id=account[0], library_id=account[1])
            plays.read_older(account_id=account[0], library_id=account[1], checkpoint=context.checkpoint)
    except Exception as error:  # one account's Last.fm must not hold up the others
        context.logger.warning("[Home] Last.fm plays of an account could not be read (%s).", type(error).__name__)
    finally:
        enqueue(context.config, RECENT_LASTFM_JOB_KIND, dedupe_key="next",
                delay_seconds=NEXT_ACCOUNT_SECONDS if account else IDLE_SECONDS)


def ensure_recent_lastfm_queued(config: Mapping[str, object]) -> None:
    """Called once at startup: one waiting job exists from then on, where Last.fm is set up."""
    from music_app.worker import enqueue

    if lastfm_api_enabled(config):
        enqueue(config, RECENT_LASTFM_JOB_KIND, dedupe_key="next", delay_seconds=30.0)
