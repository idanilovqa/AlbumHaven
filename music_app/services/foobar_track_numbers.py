"""A song's numbers from the reader's imported foobar2000 statistics, as the track queries carry them and a row
shows them. Imports nothing, so every query module can use it."""
from __future__ import annotations

_PLAYS = ("foobar_plays", "undated", "only_foobar", "uncertain", "own_plays")


def track_numbers_sql(track_id: str, account_id: str, track_key: str) -> str:
    """A SQL value: one song's foobar2000 numbers for an account as jsonb, null until its import is accepted or
    while foobar2000 says nothing about the song. The plays foobar2000 counted (with `own_plays`, the listens
    Album Haven itself counted), and `rating`, `loved` or `love_removed` only where foobar2000 says something else
    than the song shows here. The track queries of album details and playlists carry it as `track_foobar`, so those pages
    need no read of their own; the arguments are column references of the query it is placed in (`track_key`
    is the song's file path, the key of its preference)."""
    return f"""(
      select jsonb_strip_nulls(jsonb_build_object(
        'foobar_plays', foobar_song.foobar_plays, 'undated', foobar_song.undated,
        'only_foobar', foobar_song.only_foobar, 'uncertain', foobar_song.uncertain,
        'own_plays', case when foobar_song.track_id is not null then (
          select count(*) from integration.listen_history foobar_listen
          where foobar_listen.track_id = {track_id} and foobar_listen.account_id = foobar_source.account_id
            and foobar_listen.scrobble_status = 'scrobbled') end,
        'rating', case when foobar_taste.rating is not null
                        and foobar_preference.rating is distinct from foobar_taste.rating
                        and (foobar_taste.rating_applied is not null or foobar_preference.rating is not null)
                       then foobar_taste.rating end,
        'loved', case when foobar_taste.loved and foobar_taste.love_applied
                       and coalesce(foobar_preference.love_tier, 'off') = 'off' then true end,
        'love_removed', case when foobar_taste.love_applied and not foobar_taste.loved
                              and coalesce(foobar_preference.love_tier, 'off') <> 'off' then true end))
      from integration.foobar_sources foobar_source
      left join integration.foobar_track_plays foobar_song
        on foobar_song.account_id = foobar_source.account_id and foobar_song.track_id = {track_id}
      left join integration.foobar_track_taste foobar_taste
        on foobar_taste.account_id = foobar_source.account_id and foobar_taste.track_id = {track_id}
      left join app.track_preferences foobar_preference
        on foobar_taste.track_id is not null
       and foobar_preference.account_id = foobar_source.account_id and foobar_preference.track_key = {track_key}
      where foobar_source.account_id = {account_id} and foobar_source.imported_at is not null
        and (foobar_song.track_id is not null or foobar_taste.track_id is not null))"""


def plays_and_taste(numbers: object) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    """A `track_foobar` value as the song's foobar2000 plays, and where its rating or love differs here."""
    if not isinstance(numbers, dict):
        return None, None
    plays = {name: numbers[name] for name in _PLAYS} if "foobar_plays" in numbers else None
    taste = {name: numbers[name] for name in ("rating", "loved", "love_removed") if name in numbers}
    return plays, taste or None
