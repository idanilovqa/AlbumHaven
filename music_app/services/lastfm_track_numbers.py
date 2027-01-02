"""A song's numbers from the reader's imported Last.fm history, as the track queries carry them and a row shows them.
Imports nothing, so every query module can use it."""
from __future__ import annotations

from datetime import date


def track_numbers_sql(track_id: str, account_id: str) -> str:
    """A SQL value: one song's Last.fm numbers for an account as jsonb, null while its history is not imported.
    `plays` is what Last.fm had at the last import plus the plays Album Haven sent since; `estimated` says part of
    it is an estimate; `love_removed_on` is the day a love of the song was found gone from Last.fm. The track
    queries of album details and playlists carry it as `track_lastfm`, so those pages need no read of their
    own; `track_id` and `account_id` are column references of the query it is placed in."""
    return f"""(
      select jsonb_build_object(
        'plays', coalesce(lastfm_song.plays, 0) + coalesce(lastfm_song.estimated, 0) + (
          select count(*) from integration.listen_history lastfm_listen
          where lastfm_listen.track_id = {track_id} and lastfm_listen.account_id = lastfm_state.account_id
            and lastfm_listen.scrobble_status = 'scrobbled'
            and lastfm_listen.played_at > lastfm_state.plays_counted_at),
        'estimated', coalesce(lastfm_song.estimated, 0) > 0,
        'love_removed_on', (
          select case when bool_and(loves.removed_at is not null and loves.listed_at is not null)
                      then max(loves.removed_at)::date end
          from integration.lastfm_love_tracks ties
          join integration.lastfm_loves loves on loves.id = ties.love_id
          where ties.track_id = {track_id} and ties.removed_here_at is null
            and loves.account_id = lastfm_state.account_id))
      from integration.lastfm_import_state lastfm_state
      left join integration.lastfm_track_plays lastfm_song
        on lastfm_song.account_id = lastfm_state.account_id and lastfm_song.track_id = {track_id}
      where lastfm_state.account_id = {account_id} and lastfm_state.plays_counted_at is not null)"""


def plays_of_numbers(numbers: object) -> tuple[int, bool, date | None] | None:
    """A `track_numbers_sql` value as the song's plays, whether part of them is an estimate, and the day its love was
    found removed."""
    if not isinstance(numbers, dict):
        return None
    removed_on = numbers["love_removed_on"]
    return numbers["plays"], numbers["estimated"], removed_on and date.fromisoformat(removed_on)


def lastfm_track_stats(source: object) -> dict[str, object]:
    """What a track row shows from the reader's imported Last.fm history (the track queries' `track_lastfm`):
    the row's `track_stats` plays and whether they are an estimate, and `lastfm_love_removed_on`. Empty
    while no history is imported; the row then keeps Album Haven's own count."""
    numbers = source.get("track_lastfm") if isinstance(source, dict) else getattr(source, "track_lastfm", None)
    if not isinstance(numbers, dict):
        return {}
    return {"track_stats": {"scrobble_count": int(numbers.get("plays") or 0),
                            "estimated": bool(numbers.get("estimated"))},
            "lastfm_love_removed_on": numbers.get("love_removed_on")}
