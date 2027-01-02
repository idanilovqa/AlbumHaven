"""A song's numbers from the reader's imported Last.fm history, as the track queries carry them and a row shows them.
Imports nothing, so every query module can use it."""
from __future__ import annotations


def track_numbers_sql(track_id: str, account_id: str) -> str:
    """A SQL value: one song's Last.fm numbers as jsonb, null when it has none. The account's own (see
    _imported_sql) are there once its history is imported; `listens` is everyone's plays of the song, with
    `listens_estimated` and the 0-100 `popularity`, there once a number is stored: unknown, never zero;
    `listens_composer` is how many of them stand under the composer's name."""
    return f"""nullif(coalesce({_imported_sql(track_id, account_id)}, '{{}}'::jsonb) || coalesce((
      select jsonb_build_object('listens', everyone.plays, 'listens_estimated', everyone.estimated,
                                'popularity', everyone.score) || case when everyone.composer_plays is null
        then '{{}}'::jsonb else jsonb_build_object('listens_composer', everyone.composer_plays) end
      from integration.lastfm_popularity everyone
      where everyone.kind = 'track' and everyone.local_id = {track_id} and everyone.plays is not null),
      '{{}}'::jsonb), '{{}}'::jsonb)"""


def album_numbers_sql(album_id: str) -> str:
    """A SQL value: everyone's plays of one album as jsonb (`plays`, `listeners`, `estimated`), null while no
    number is stored. Read by primary key."""
    return f"""(select jsonb_build_object('plays', everyone.plays, 'listeners', everyone.listeners,
                                         'estimated', everyone.estimated)
      from integration.lastfm_popularity everyone
      where everyone.kind = 'album' and everyone.local_id = {album_id})"""


def album_popularity(numbers: object) -> dict[str, object]:
    """The album payload's `album_popularity` from album_numbers_sql's value; empty without one."""
    if not isinstance(numbers, dict):
        return {}
    return {"album_popularity": {
        "is_visible": True, "scrobble_count": int(numbers.get("plays") or 0),
        "listener_count": numbers.get("listeners"), "estimated": bool(numbers.get("estimated")),
        "matched_track_count": None, "total_track_count": None, "available_sort_metrics": [],
        "freshness_state": "fresh"}}


def _imported_sql(track_id: str, account_id: str) -> str:
    """One song's numbers from an account's imported history as jsonb, null while it is not imported.
    `love_shared` says Last.fm's love of the song also stands for other recordings of its title.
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
        'estimated', coalesce(lastfm_song.estimated, 0) > 0) || (
          select jsonb_build_object(
            'love_removed_on', case when bool_and(loves.removed_at is not null and loves.listed_at is not null)
                                    then max(loves.removed_at)::date end,
            'love_shared', coalesce(bool_or(ties.shared and loves.removed_at is null), false))
          from integration.lastfm_love_tracks ties
          join integration.lastfm_loves loves on loves.id = ties.love_id
          where ties.track_id = {track_id} and ties.removed_here_at is null
            and loves.account_id = lastfm_state.account_id)
      from integration.lastfm_import_state lastfm_state
      left join integration.lastfm_track_plays lastfm_song
        on lastfm_song.account_id = lastfm_state.account_id and lastfm_song.track_id = {track_id}
      where lastfm_state.account_id = {account_id} and lastfm_state.plays_counted_at is not null)"""


def lastfm_track_stats(source: object) -> dict[str, object]:
    """What a track row shows from Last.fm (the track queries' `track_lastfm`, or the numbers themselves): what
    to add to the row's `track_stats`, `lastfm_love_removed_on` and `lastfm_love_shared`. The reader's plays and
    whether they are an estimate are there once their history is imported, else the row keeps Album Haven's own
    count; `listens` once a number is stored."""
    numbers = source.get("track_lastfm", source) if isinstance(source, dict) \
        else getattr(source, "track_lastfm", None)
    if not isinstance(numbers, dict):
        return {}
    stats: dict[str, object] = {}
    shown: dict[str, object] = {}
    if "plays" in numbers:
        stats.update(scrobble_count=int(numbers.get("plays") or 0), estimated=bool(numbers.get("estimated")))
        shown["lastfm_love_removed_on"] = numbers.get("love_removed_on")
        shown["lastfm_love_shared"] = bool(numbers.get("love_shared"))
    if "listens" in numbers:
        stats.update(listens=int(numbers["listens"]), listens_estimated=bool(numbers.get("listens_estimated")))
        if numbers.get("listens_composer") is not None:
            stats["listens_composer"] = int(numbers["listens_composer"])
        if numbers.get("popularity") is not None:
            stats["popularity"] = int(numbers["popularity"])
    return {"track_stats": stats, **shown} if stats else {}
