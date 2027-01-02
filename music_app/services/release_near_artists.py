"""The artists near a library (owner, 2027-01-01): its own, and those Last.fm finds close to the ones its members play."""
from __future__ import annotations

import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from typing import Any

SEEDS_PER_RUN = 60
READ_AGAIN_DAYS = 30
SIMILAR_PER_ARTIST = 30
_MIN_MATCH = 0.2
_PAUSE_SECONDS = 0.3

# Of the 200 artists played most in a year, those never read or read long ago.
_SEEDS_SQL = """
with plays as (
    select h.track_id from integration.listen_history h where h.played_at >= now() - interval '1 year'
    union all
    select p.track_id from integration.recent_lastfm_plays p
), played as (
    select artist.name, library.release_artist_key(artist.name) as seed_key, count(*) as plays
    from plays join library.local_tracks track on track.id = plays.track_id
    join library.local_albums album on album.id = track.album_id
    join library.local_artists artist on artist.id = album.artist_id
    group by 1, 2 order by 3 desc limit 200
)
select name, seed_key from played
where seed_key <> '' and not exists (
    select 1 from integration.similar_artists known
    where known.seed_key = played.seed_key and known.read_at > now() - make_interval(days => %s))
order by plays desc limit %s
"""

_NEAR_SQL = """
select wanted.name from unnest(%s::text[]) as wanted(name)
where exists (select 1 from library.local_artists artist
              where library.release_artist_key(artist.name) = library.release_artist_key(wanted.name))
   or exists (select 1 from integration.similar_artists similar_artist
              where similar_artist.artist_key = library.release_artist_key(wanted.name))
"""

_MARK_SQL = """
with listed as (
    select c.id, c.near_library, exists (
             select 1 from library.local_artists artist
             where library.release_artist_key(artist.name) = library.release_artist_key(c.artist))
           or exists (select 1 from integration.similar_artists similar_artist
                      where similar_artist.artist_key = library.release_artist_key(c.artist)) as near
    from integration.release_catalog c
    where c.hidden_reason = '' and c.release_date >= current_date - 90
)
update integration.release_catalog c set near_library = listed.near
from listed where c.id = listed.id and listed.near <> listed.near_library
"""


def similar_artists(api_root: str, api_key: str, name: str, fetch: Callable[..., Any]) -> list[tuple[str, float]]:
    """Last.fm's answer for one artist; none for an artist it does not know."""
    asked = urllib.parse.urlencode({"method": "artist.getsimilar", "artist": name, "autocorrect": 1,
                                    "limit": SIMILAR_PER_ARTIST, "api_key": api_key, "format": "json"})
    listed = ((fetch(f"{api_root}?{asked}") or {}).get("similarartists") or {}).get("artist") or []
    return [(str(artist["name"]), float(artist.get("match") or 0)) for artist in listed
            if artist.get("name") and float(artist.get("match") or 0) >= _MIN_MATCH]


class NearArtists:
    def __init__(self, connection: Callable[[], Any]):
        self._connection = connection

    def near(self, names: Iterable[str]) -> set[str]:
        """Those of these names that are in a library here or close to an artist its members play."""
        wanted = sorted(set(names))
        if not wanted:
            return set()
        with self._connection() as connection:
            return {row["name"] for row in connection.execute(_NEAR_SQL, (wanted,)).fetchall()}

    def mark_listed(self) -> int:
        with self._connection() as connection:
            return connection.execute(_MARK_SQL).rowcount

    def read_similar(
        self, config: Mapping[str, object], fetch: Callable[..., Any], *,
        checkpoint: Callable[[], None] = lambda: None, pause: Callable[[float], None] = time.sleep,
    ) -> int:
        with self._connection() as connection:
            seeds = connection.execute(_SEEDS_SQL, (READ_AGAIN_DAYS, SEEDS_PER_RUN)).fetchall()
        # Last.fm is asked without a connection held; what it answered is written in one go, also when the run is
        # stopped halfway.
        read: list[tuple[Mapping[str, Any], list[tuple[str, float]]]] = []
        try:
            for seed in seeds:
                checkpoint()
                pause(_PAUSE_SECONDS)
                read.append((seed, similar_artists(
                    str(config["LASTFM_API_ROOT"]), str(config["LASTFM_API_KEY"]), seed["name"], fetch)))
        finally:
            kept = self._keep_similar(read) if read else 0
        return kept

    def _keep_similar(self, read: list[tuple[Mapping[str, Any], list[tuple[str, float]]]]) -> int:
        kept = 0
        with self._connection() as connection:
            for seed, found in read:
                connection.execute("delete from integration.similar_artists where seed_key = %s", (seed["seed_key"],))
                # The artist itself is kept too: it says when it was read, also where Last.fm knows nobody close.
                kept += connection.execute(
                    """insert into integration.similar_artists (seed_key, artist_key, name, match)
                       select distinct on (artist_key) %(seed)s, artist_key, name, match from (
                         select library.release_artist_key(name) as artist_key, name, match
                         from unnest(%(names)s::text[], %(matches)s::real[]) as similar_artist(name, match)) named
                       where artist_key <> '' order by artist_key, match desc""",
                    {"seed": seed["seed_key"], "names": [seed["name"], *(name for name, _match in found)],
                     "matches": [1.0, *(match for _name, match in found)]}).rowcount
        return kept
