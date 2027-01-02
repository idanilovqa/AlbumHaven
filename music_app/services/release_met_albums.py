"""The albums and artists the app has met: each is looked up once, in the background, and what was found is kept.

A new row of `integration.release_catalog` is due at once. When its tracks and a cover are known it is never asked
about again; what nobody knew is asked again after 1, 3, 7, 30, then every 90 days. A source that does not answer
costs the album nothing: it is due again in an hour. Two rows that turn out to be one album become one.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from music_app.services.release_album_facts import SourceBusy, album_facts, find_covers, is_good_cover, is_live_release
from music_app.services.release_identity import artist_identity, title_without_colour

_DUE_SQL = """
select c.id, c.artist, c.title, c.release_mbid, c.release_group_mbid,
       (c.track_count is null or c.artist_id is null or c.details_checked_at is null
        or c.genre_names is null) as needs_facts, (c.cover_url = '' or c.cover_provisional) as needs_cover,
       c.release_date as released, c.track_count as tracks, c.release_type as kind, c.cover_choices_judged,
       -- A shop shows its edition, a box or a coloured record: never the album's cover (owner, 2027-01-01).
       array(select image_url from integration.release_reviews review
             where review.identity_key = c.identity_key and image_url <> '') as pictures
from integration.release_catalog c
where c.hidden_reason in ('', 'page') and c.lookup_due_at <= now()
order by (c.cover_url <> ''), c.hidden_reason, c.lookup_due_at, c.id limit %s
"""

# Only an album a shop or a review named takes its date and type from the databases: a listed one has them. Their genres
# are trusted over what a site says (owner, 2027-01-01).
_FACTS_SQL = """
update integration.release_catalog set updated_at = now(),
  -- The album's own spelling, never the capitals of a site's headline (owner, 2027-01-01).
  artist = case when hidden_reason = 'page' then coalesce(nullif(%(credited)s::text, ''), artist) else artist end,
  title = case when hidden_reason = 'page' then coalesce(nullif(%(title)s::text, ''), title) else title end,
  release_group_mbid = coalesce(release_group_mbid, %(release_group_mbid)s::uuid),
  release_mbid = coalesce(release_mbid, %(release_mbid)s::uuid),
  discogs_release_id = coalesce(discogs_release_id, %(discogs_release_id)s::bigint),
  label = coalesce(nullif(%(label)s::text, ''), label),
  genre = coalesce(nullif(%(genre)s::text, ''), genre),
  genre_names = coalesce(nullif(%(genre_names)s::text[], '{}'), genre_names),
  filter_genres = coalesce(nullif(%(filter_genres)s::text[], '{}'), filter_genres),
  release_type = case when hidden_reason = 'page' then coalesce(%(release_type)s::text, release_type) else release_type end,
  date_precision = case when hidden_reason = 'page' and %(release_date)s::date is not null
                        then %(date_precision)s::text else date_precision end,
  release_date = case when hidden_reason = 'page' then coalesce(%(release_date)s::date, release_date) else release_date end,
  tracks = coalesce(%(tracks)s::jsonb, tracks), track_count = coalesce(%(track_count)s::integer, track_count),
  length_seconds = coalesce(%(length_seconds)s::integer, length_seconds),
  hidden_reason = case when hidden_reason = '' and %(live)s then 'live' else hidden_reason end
where id = %(id)s
"""

# An album not out yet is asked about again on the day after its release at the latest.
_NEXT_LOOKUP_SQL = """
update integration.release_catalog set
  cover_choices_judged = coalesce(nullif(%(judged)s::text, ''), cover_choices_judged),
  details_checked_at = case when %(asked_facts)s and not %(busy)s then now() else details_checked_at end,
  genre_names = case when %(asked_facts)s and not %(busy)s then coalesce(genre_names, '{}') else genre_names end,
  lookup_misses = case when not %(busy)s and %(asked_cover)s and (track_count is null or cover_url = '' or cover_provisional)
                       then least(lookup_misses + 1, 5) else lookup_misses end,
  lookup_due_at = case
    when track_count is not null and cover_url <> '' and not cover_provisional and not %(busy)s then null
    when %(busy)s then now() + interval '1 hour'
    when not %(asked_cover)s then lookup_due_at
    else least(now() + make_interval(days => (array[1, 3, 7, 30, 90])[least(lookup_misses + 1, 5)]),
               case when release_date > current_date then (release_date + 1)::timestamptz end) end
where id = %(id)s
"""


@dataclass(frozen=True)
class Lookup:
    """What one lookup brought: `facts` and `covers` are None when they were not asked for or nobody knows them."""
    facts: Mapping[str, object] | None = None
    covers: tuple[Mapping[str, str], ...] = ()
    asked_facts: bool = False
    asked_cover: bool = False
    busy: bool = False
    judged: str = ""  # the albums Claude was shown for the cover (release_cover_choice)


def look_up_facts(config: Mapping[str, object], album: Mapping[str, object]) -> Lookup:
    try:
        artist, title = str(album["artist"]), str(album["title"])
        facts = album_facts(config, artist, title, release_mbid=album["release_mbid"])
        if facts is None and title_without_colour(title) != title:
            facts = album_facts(config, artist, title_without_colour(title))
    except SourceBusy:
        return Lookup(asked_facts=True, busy=True)
    return Lookup(facts=facts, asked_facts=True, busy=bool(facts and facts["incomplete"]))


def look_up_album(
    config: Mapping[str, object], album: Mapping[str, object], *, fetch: Callable[[str], bytes | None],
    search: Callable[[str, str], object | None],
    choose: Callable[[Mapping[str, object]], tuple[str, str]] = lambda _album: ("", ""),
) -> Lookup:
    """What the album still lacks, and nothing it has. `choose` is asked last, for a cover under a doubtful name."""
    found = look_up_facts(config, album) if album["needs_facts"] else Lookup()
    group = (found.facts or {}).get("release_group_mbid") or album["release_group_mbid"]
    if not album["needs_cover"] or (found.busy and not group):
        return found  # without its id the cover would be searched for by name: that waits until the id can be asked
    covers = find_covers(
        str(album["artist"]), str(album["title"]), release_group_mbid=group, pictures=album["pictures"],
        fetch=fetch, search=search)
    url, judged = ("", "") if covers else choose(album)
    if url and is_good_cover(fetch(url)):
        covers = [{"url": url, "thumbnail_url": "", "source": "search"}]
    return Lookup(found.facts, tuple(covers), found.asked_facts, True, found.busy, judged)


class PostgresMetAlbums:
    def __init__(self, connection: Callable[[], Any]):
        self._connection = connection

    def due(self, limit: int) -> list[dict[str, object]]:
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(_DUE_SQL, (limit,)).fetchall()]

    def album(self, release_id: int) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(
                "select id, artist, title, release_mbid from integration.release_catalog where id = %s", (release_id,)
            ).fetchone()
        return dict(row) if row else None

    def remember_lookup(self, release_id: int, lookup: Lookup) -> int:
        """Returns the id the album has from now on: another one when it turned out to be an album already known."""
        with self._connection() as connection:
            row = connection.execute(
                "select id, artist, release_group_mbid, artist_id from integration.release_catalog where id = %s for update",
                (release_id,)).fetchone()
            if row is None:
                return release_id
            facts = dict(lookup.facts or {})
            group = facts.get("release_group_mbid")
            if group and row["release_group_mbid"] is None:
                other = connection.execute(
                    "select id from integration.release_catalog where release_group_mbid = %s::uuid", (group,)).fetchone()
                if other is not None:
                    kept = _become_one(connection, release_id, int(other["id"]))
                    if kept is None:
                        facts["release_group_mbid"] = None  # both are in a library: each keeps its own row
                    else:
                        release_id = kept
            if lookup.asked_facts and not lookup.busy or facts:
                _save_artist(connection, release_id, str(row["artist"]), facts)
            if facts:
                _save_facts(connection, release_id, facts)
            _save_covers(connection, release_id, lookup.covers)
            connection.execute(_NEXT_LOOKUP_SQL, {
                "id": release_id, "busy": lookup.busy, "asked_facts": lookup.asked_facts, "asked_cover": lookup.asked_cover,
                "judged": lookup.judged})
        return release_id


def _save_artist(connection: Any, release_id: int, credited: str, facts: Mapping[str, object]) -> None:
    mbid, discogs_id = facts.get("artist_mbid"), facts.get("discogs_artist_id")
    name = str(facts.get("artist_name") or credited)
    key = artist_identity(name)
    identity = f"mbid:{mbid}" if mbid else f"discogs:{discogs_id}" if discogs_id else f"name:{key}"
    artist_id = connection.execute(
        """insert into integration.release_artists (identity, name, name_key, mbid, discogs_id)
           values (%s, %s, %s, %s::uuid, %s::bigint)
           on conflict (identity) do update set name = excluded.name, name_key = excluded.name_key returning id""",
        (identity, name, key, mbid, None if mbid else discogs_id)).fetchone()["id"]
    before = connection.execute(
        "select artist_id from integration.release_catalog where id = %s", (release_id,)).fetchone()["artist_id"]
    connection.execute("update integration.release_catalog set artist_id = %s where id = %s", (artist_id, release_id))
    if before is not None and before != artist_id:
        # Known by name until its id was found: that row goes once no album uses it.
        connection.execute(
            """delete from integration.release_artists artist where artist.id = %s
               and not exists (select 1 from integration.release_catalog c where c.artist_id = artist.id)""", (before,))


def _save_facts(connection: Any, release_id: int, facts: Mapping[str, object]) -> None:
    tracks = facts.get("tracks") or []
    connection.execute(_FACTS_SQL, {
        **{key: facts.get(key) for key in (
            "release_group_mbid", "release_mbid", "discogs_release_id", "release_type", "release_date", "date_precision")},
        **{key: facts.get(key) or "" for key in ("label", "genre", "credited", "title")}, "id": release_id,
        "genre_names": list(facts.get("genre_names") or []), "filter_genres": list(facts.get("filter_genres") or []),
        "tracks": json.dumps(tracks) if tracks else None, "track_count": len(tracks) or None,
        "length_seconds": sum(int(track.get("length_seconds") or 0) for track in tracks) or None,
        "live": is_live_release(tracks)})


def _save_covers(connection: Any, release_id: int, covers: Iterable[Mapping[str, str]]) -> None:
    covers = list(covers)
    for position, cover in enumerate(covers):
        connection.execute(
            """insert into integration.release_covers (release_id, url, thumbnail_url, source, position)
               values (%s, %s, %s, %s, %s) on conflict (release_id, url) do update set position = excluded.position""",
            (release_id, cover["url"], cover["thumbnail_url"], cover["source"], position))
    if covers:
        connection.execute(
            """update integration.release_catalog set cover_url = %(url)s, cover_thumbnail_url = %(thumbnail)s, cover_tried_at = null,
                 cover_ready_at = case when cover_url = %(url)s then cover_ready_at end, cover_provisional = false
               where id = %(id)s and (cover_url = '' or cover_provisional)""",
            {"id": release_id, "url": covers[0]["url"], "thumbnail": covers[0]["thumbnail_url"]})


def _become_one(connection: Any, one_id: int, other_id: int) -> int | None:
    """Two rows of one album: the one in a library stays, else the listed one. None when both are in a library."""
    rows = connection.execute(
        """select c.id, c.identity_key, c.hidden_reason, exists (
             select 1 from library.added_releases added where added.release_id = c.id) as added
           from integration.release_catalog c where c.id = any(%s) order by c.id for update of c""",
        ([one_id, other_id],)).fetchall()
    if len(rows) < 2 or all(row["added"] for row in rows):
        return None
    kept, gone = sorted(
        rows, key=lambda row: (not row["added"], row["hidden_reason"] == "page", row["hidden_reason"] != "", row["id"]))
    keys = {"kept": kept["identity_key"], "gone": gone["identity_key"], "kept_id": kept["id"], "gone_id": gone["id"]}
    for statement in (
        "update integration.release_reviews set identity_key = %(kept)s where identity_key = %(gone)s",
        "update integration.release_shop_links set identity_key = %(kept)s where identity_key = %(gone)s",
        "update integration.release_names set release_id = %(kept_id)s where release_id = %(gone_id)s",
        """insert into integration.release_covers (release_id, url, thumbnail_url, source, position, found_at)
           select %(kept_id)s, url, thumbnail_url, source, position, found_at from integration.release_covers
           where release_id = %(gone_id)s on conflict do nothing""",
        """insert into integration.release_names (identity_key, release_id) values (%(gone)s, %(kept_id)s)
           on conflict (identity_key) do update set release_id = excluded.release_id""",
    ):
        connection.execute(statement, keys)
    # The unique ids are free for the kept row only once the other row is gone.
    lost = connection.execute(
        "delete from integration.release_catalog where id = %(gone_id)s returning *", keys).fetchone()
    connection.execute(
        """update integration.release_catalog set
             release_group_mbid = coalesce(release_group_mbid, %(release_group_mbid)s),
             release_mbid = coalesce(release_mbid, %(release_mbid)s),
             source = coalesce(nullif(source, ''), %(source)s),
             genre_names = coalesce(nullif(genre_names, '{}'), %(genre_names)s),
             filter_genres = coalesce(nullif(filter_genres, '{}'), %(filter_genres)s),
             cover_thumbnail_url = case when cover_url = '' then %(cover_thumbnail_url)s else cover_thumbnail_url end,
             cover_ready_at = case when cover_url = '' then %(cover_ready_at)s::timestamptz else cover_ready_at end,
             cover_provisional = case when cover_url = '' then %(cover_provisional)s else cover_provisional end,
             cover_url = coalesce(nullif(cover_url, ''), %(cover_url)s) where id = %(kept_id)s""",
        {**lost, **keys})
    if kept["hidden_reason"] == "page" and gone["hidden_reason"] == "":
        connection.execute(
            """update integration.release_catalog set hidden_reason = '', release_date = %(release_date)s,
                 date_precision = %(date_precision)s, release_type = %(release_type)s, genre = %(genre)s
               where id = %(kept_id)s""", {**lost, **keys})
    return int(kept["id"])
