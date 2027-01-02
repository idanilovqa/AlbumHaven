"""The server's catalogue of new and upcoming releases, and the albums a library's members added from it.

Reads are bounded by release date (the rolling year before today, or today onward) or keyed by id; writes come
from the daily refresh job (`release_refresh.py`) and from Add to Library.
"""
from __future__ import annotations

import unicodedata
from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta
from typing import Any

from music_app.services.added_release_gallery import load_finished_wants, publish_added_release
from music_app.services.postgres_connections import pooled_connection as _connect
from music_app.services.release_near_artists import NearArtists
from music_app.services.release_identity import release_identity_key
from music_app.services.release_listen_links import LISTEN_SERVICES
from music_app.services.release_met_albums import PostgresMetAlbums
from music_app.services.release_reviews import SEVERAL_ALBUMS, names_several_albums

GENRES = ("Prog", "Metal", "Rock", "Folk", "World", "Jazz", "Electronic", "Pop")
NEW_RELEASE_DAYS = 365
RELEASE_PAGE_LIMIT = 600
SHOP_LINK_LIMIT = 2000
REVIEW_PAGE_LIMIT = 60
MEMBER_SITE_LIMIT = 50
MEMBER_SITES_PER_RUN = 500
# A shop row not seen by a refresh for this long has left the shop's feed.
SHOP_LINK_KEEP_DAYS = 14
NEWSLETTER_READS = 3
NEWSLETTER_READ_AGAIN_DAYS = 10

# An album met under a name the app already knows it by belongs to that album.
_KNOWN_KEY = """coalesce(
  (select album.identity_key from integration.release_names other
   join integration.release_catalog album on album.id = other.release_id
   where other.identity_key = %(identity_key)s::text), %(identity_key)s::text)"""
# A feed names its album by MusicBrainz id first; a row of its own comes before another name of an album.
_ANNOUNCED_KEY = f"""coalesce(
  (select identity_key from integration.release_catalog where release_group_mbid = %(release_group_mbid)s::uuid),
  (select identity_key from integration.release_catalog where identity_key = %(identity_key)s::text), {_KNOWN_KEY})"""

_LIST_SQL = """
select c.id, c.artist, c.title, c.release_date, c.date_precision, c.release_type, c.genre, c.genre_names, c.label,
       c.track_count, c.length_seconds, c.cover_url <> '' as has_cover, c.source, c.release_group_mbid,
       mine.release_id is not null as added, listed.release_id is not null as listed
from integration.release_catalog c
left join library.release_wants mine on mine.release_id = c.id and mine.library_id = %(library_id)s
 and mine.account_id = %(account_id)s
left join library.added_releases listed on listed.release_id = c.id and listed.library_id = %(library_id)s
where c.hidden_reason = '' and c.release_date >= %(from)s and c.release_date < %(until)s
  -- An album is under every filter its exact genres belong to; one nobody knows closer is under its main genre.
  and (%(genres)s::text[] is null or coalesce(nullif(c.filter_genres, '{{}}'), array[c.genre]) && %(genres)s::text[])
order by c.release_date {direction}, c.near_library desc, c.artist, c.title, c.id
limit %(limit)s
"""

_DETAIL_SQL = """
select c.id, c.artist, c.title, c.release_date, c.date_precision, c.release_type, c.genre, c.genre_names, c.label,
       c.track_count, c.length_seconds, c.cover_url <> '' as has_cover, c.source, c.release_group_mbid, c.tracks, c.discogs_release_id,
       (select min(link.id) from integration.release_shop_links link
        where c.cover_url = '' and link.identity_key = c.identity_key and link.image_url <> '') as shop_picture,
       mine.release_id is not null as added, listed.release_id is not null as listed,
       c.hidden_reason <> 'page' or c.details_checked_at is not null as facts_known
from integration.release_catalog c
left join library.release_wants mine on mine.release_id = c.id and mine.library_id = %(library_id)s
 and mine.account_id = %(account_id)s
left join library.added_releases listed on listed.release_id = c.id and listed.library_id = %(library_id)s
where c.id = %(id)s
"""

_UPSERT_SQL = f"""
insert into integration.release_catalog
  (identity_key, release_group_mbid, release_mbid, artist, title, release_date, date_precision, release_type,
   genre, genre_names, filter_genres, cover_url, cover_thumbnail_url, source)
values ({_ANNOUNCED_KEY}, %(release_group_mbid)s, %(release_mbid)s, %(artist)s, %(title)s, %(release_date)s,
        %(date_precision)s, %(release_type)s, %(genre)s, %(genre_names)s::text[], %(filter_genres)s::text[], %(cover_url)s, %(cover_thumbnail_url)s, %(source)s)
on conflict (identity_key) do update set
  release_group_mbid = coalesce(integration.release_catalog.release_group_mbid, excluded.release_group_mbid),
  release_mbid = coalesce(excluded.release_mbid, integration.release_catalog.release_mbid),
  release_date = excluded.release_date,
  date_precision = excluded.date_precision,
  -- An album known only from a shop or a review ('page') is listed once a source announces it.
  hidden_reason = case when integration.release_catalog.hidden_reason = 'page' then '' else integration.release_catalog.hidden_reason end,
  genre = case when integration.release_catalog.hidden_reason = 'page' then excluded.genre else integration.release_catalog.genre end,
  genre_names = coalesce(nullif(integration.release_catalog.genre_names, '{{}}'), excluded.genre_names,
                         integration.release_catalog.genre_names),
  filter_genres = coalesce(nullif(integration.release_catalog.filter_genres, '{{}}'), excluded.filter_genres),
  release_type = case when integration.release_catalog.hidden_reason = 'page' then excluded.release_type
                      else integration.release_catalog.release_type end,
  source = case when excluded.source <> '' then excluded.source else integration.release_catalog.source end,
  -- A cover whose picture is stored stays.
  -- A review's picture gives way to the cover a source names.
  cover_ready_at = case when excluded.cover_url <> '' and integration.release_catalog.cover_provisional
                        then null else integration.release_catalog.cover_ready_at end,
  cover_provisional = integration.release_catalog.cover_provisional and excluded.cover_url = '',
  cover_url = case when excluded.cover_url <> '' and (integration.release_catalog.cover_ready_at is null or integration.release_catalog.cover_provisional)
                   then excluded.cover_url else integration.release_catalog.cover_url end,
  cover_thumbnail_url = case when excluded.cover_thumbnail_url <> '' and (integration.release_catalog.cover_ready_at is null or integration.release_catalog.cover_provisional)
                             then excluded.cover_thumbnail_url else integration.release_catalog.cover_thumbnail_url end,
  -- A changed edition has other tracks: look its details up again.
  details_checked_at = case when excluded.release_mbid is distinct from integration.release_catalog.release_mbid
                            then null else integration.release_catalog.details_checked_at end,
  lookup_due_at = case when excluded.release_mbid is distinct from integration.release_catalog.release_mbid
                       then now() else integration.release_catalog.lookup_due_at end,
  updated_at = now()
where (integration.release_catalog.hidden_reason = 'page'
       or (integration.release_catalog.source = '' and excluded.source <> '')
       or (coalesce(integration.release_catalog.genre_names, '{{}}') = '{{}}' and excluded.genre_names <> '{{}}')
       or (integration.release_catalog.release_date, integration.release_catalog.date_precision,
           integration.release_catalog.cover_url, integration.release_catalog.release_mbid)
          is distinct from
          (excluded.release_date, excluded.date_precision,
           case when excluded.cover_url <> '' and (integration.release_catalog.cover_ready_at is null or integration.release_catalog.cover_provisional)
                then excluded.cover_url else integration.release_catalog.cover_url end,
           coalesce(excluded.release_mbid, integration.release_catalog.release_mbid)))
  -- What a news post says never replaces what MusicBrainz lists.
  and (excluded.release_group_mbid is not null or integration.release_catalog.release_group_mbid is null)
"""

_HIDE_DOUBLES_SQL = """
with shown as materialized (
    select c.id, split_part(c.identity_key, '|', 1) as artist_key, split_part(c.identity_key, '|', 2) as title_key,
           c.release_date, c.track_count, c.length_seconds, length(c.title) as size,
           not exists (select 1 from library.added_releases listed where listed.release_id = c.id) as unwanted
    from integration.release_catalog c
    where c.hidden_reason = '' and c.date_precision = 'day' and c.release_date >= %(since)s
), pairs as materialized (
    select extra.id, (
        select kept.id from shown kept
        where kept.artist_key = extra.artist_key and kept.release_date = extra.release_date
          and (kept.unwanted, kept.size, kept.id) < (extra.unwanted, extra.size, extra.id)
          and ((kept.track_count > 1 and kept.track_count = extra.track_count
                and kept.length_seconds > 0 and kept.length_seconds = extra.length_seconds)
               or extra.title_key = kept.artist_key || ' ' || kept.title_key
               or kept.title_key = extra.artist_key || ' ' || extra.title_key)
        order by kept.unwanted, kept.size, kept.id limit 1) as kept_id
    from shown extra where extra.unwanted
), learned as (
    -- Reviews and shops that use the hidden name lead to the album that is shown.
    insert into integration.release_names (identity_key, release_id)
    select c.identity_key, pairs.kept_id from pairs join integration.release_catalog c on c.id = pairs.id
    where pairs.kept_id is not null
    on conflict (identity_key) do update set release_id = excluded.release_id
)
update integration.release_catalog c set hidden_reason = 'double', updated_at = now()
from pairs where c.id = pairs.id and pairs.kept_id is not null
"""

_SHOP_UPSERT_SQL = f"""
insert into integration.release_shop_links
  (edition_key, shop, url, identity_key, artist, title, format, edition_name, release_date, listed_date,
   image_url, preorder, site_id, price, currency)
values (%(edition_key)s, %(shop)s, %(url)s, {_KNOWN_KEY}, %(artist)s, %(title)s, %(format)s,
        %(edition_name)s, %(release_date)s, %(listed_date)s, %(image_url)s, %(preorder)s, %(site_id)s, %(price)s, %(currency)s)
on conflict (edition_key, shop) do update set
  url = excluded.url, release_date = coalesce(excluded.release_date, integration.release_shop_links.release_date),
  listed_date = coalesce(integration.release_shop_links.listed_date, excluded.listed_date),
  image_url = case when excluded.image_url <> '' then excluded.image_url else integration.release_shop_links.image_url end,
  -- Another picture is stored anew.
  picture_ready_at = case when excluded.image_url in ('', integration.release_shop_links.image_url)
                          then integration.release_shop_links.picture_ready_at end,
  preorder = excluded.preorder, price = excluded.price, currency = excluded.currency, seen_at = now()
"""

_SHOP_LIST_SQL = """
select link.id, link.edition_key, link.shop, link.url, link.identity_key,
       coalesce(album.artist, link.artist) as artist, coalesce(album.title, link.title) as title, link.format,
       link.edition_name, link.release_date, link.listed_date, link.image_url <> '' as has_image, link.preorder, link.price, link.currency,
       round(link.price / asked.per_euro * dollar.per_euro, 2) as price_usd,
       album.id as release_id, coalesce(album.cover_url, '') <> '' as has_cover
from integration.release_shop_links link
left join integration.release_catalog album on album.identity_key = link.identity_key
left join integration.exchange_rates asked on asked.currency = link.currency
left join integration.exchange_rates dollar on dollar.currency = 'USD'
where (
    (link.site_id is null and not exists (
       select 1 from integration.release_site_switches off
       where off.account_id = %(account_id)s and off.source = 'shop:' || link.shop))
    or (link.site_id is not null
        and exists (select 1 from integration.release_member_site_members mine
                    where mine.account_id = %(account_id)s and mine.site_id = link.site_id)
        and not exists (select 1 from integration.release_site_switches off
                        where off.account_id = %(account_id)s and off.source = 'site:' || link.site_id))
  )
order by coalesce(link.release_date, link.listed_date) desc nulls last, link.identity_key, link.edition_key, link.shop
limit %(limit)s
"""

# A member sees the built-in sites they did not switch off, and their own sites.
_REVIEW_VISIBLE = """(
    (review.site_id is null and not exists (
       select 1 from integration.release_site_switches off
       where off.account_id = %(account_id)s and off.source = review.source))
    or (review.site_id is not null
        and exists (select 1 from integration.release_member_site_members mine
                    where mine.account_id = %(account_id)s and mine.site_id = review.site_id)
        and not exists (select 1 from integration.release_site_switches off
                        where off.account_id = %(account_id)s and off.source = 'site:' || review.site_id))
  )"""

_REVIEW_ORDERS = {
    "newest": "review.posted desc, review.id desc",
    "oldest": "review.posted, review.id",
    # By the average of all the album's reviews; on one site's page, by that site's own.
    "rating": "review.album_score desc nulls last, review.posted desc, review.id desc",
    "lowest": "review.album_score nulls last, review.posted desc, review.id desc",
    "site-rating": "review.score desc nulls last, review.posted desc, review.id desc",
    "site-lowest": "review.score nulls last, review.posted desc, review.id desc",
}
_REVIEW_LIST_SQL = f"""
select review.id, review.site_name, review.url, coalesce(album.artist, review.artist) as artist,
       coalesce(album.title, review.title) as title, review.verdict, review.score,
       review.score_by, review.posted, review.identity_key,
       (select count(*) from integration.release_reviews later where later.identity_key = review.identity_key
          and {_REVIEW_VISIBLE.replace("review.", "later.")}) as sites,
       album.id as release_id, coalesce(album.cover_url, '') <> '' as has_cover, album.release_date, album.date_precision,
       coalesce(album.genre, '') as genre, album.genre_names,
       mine.release_id is not null as added, listed.release_id is not null as listed
from integration.release_reviews review
left join integration.release_catalog album on album.identity_key = review.identity_key
left join library.release_wants mine on mine.release_id = album.id and mine.library_id = %(library_id)s
 and mine.account_id = %(account_id)s
left join library.added_releases listed on listed.release_id = album.id and listed.library_id = %(library_id)s
where {_REVIEW_VISIBLE}
  {{filters}}
  -- One card for an album: its newest review that the filters keep (owner, 2027-01-01).
  and not exists (
    select 1 from integration.release_reviews later
    where later.identity_key = review.identity_key and (later.posted, later.id) > (review.posted, review.id)
      and {_REVIEW_VISIBLE.replace("review.", "later.")} {{later}})
order by {{order}}
limit %(limit)s offset %(offset)s
"""

_REVIEW_UPSERT_SQL = f"""
insert into integration.release_reviews
  (source, site_id, site_name, url, identity_key, artist, title, verdict, score, score_by, image_url, posted)
values (%(source)s, %(site_id)s, %(site_name)s, %(url)s, {_KNOWN_KEY}, %(artist)s, %(title)s, %(verdict)s,
        %(score)s, %(score_by)s, %(image_url)s, %(posted)s)
on conflict (source, url) do update set
  identity_key = excluded.identity_key, artist = excluded.artist, title = excluded.title,
  -- What the review's own page said stands where the feed says nothing.
  verdict = case when excluded.verdict <> '' then excluded.verdict else integration.release_reviews.verdict end,
  score = case when excluded.verdict <> '' then excluded.score else integration.release_reviews.score end,
  score_by = case when excluded.verdict <> '' then excluded.score_by else integration.release_reviews.score_by end,
  image_url = case when excluded.image_url <> '' then excluded.image_url else integration.release_reviews.image_url end,
  site_name = excluded.site_name, seen_at = now()
where (integration.release_reviews.artist, integration.release_reviews.title, integration.release_reviews.site_name)
      is distinct from (excluded.artist, excluded.title, excluded.site_name)
   or (excluded.verdict <> '' and (integration.release_reviews.verdict, integration.release_reviews.score)
                                  is distinct from (excluded.verdict, excluded.score::smallint))
"""

# One album of an article that reviews several.
_REVIEW_PART_SQL = f"""
insert into integration.release_reviews
  (source, site_id, site_name, url, identity_key, artist, title, verdict, score, score_by, image_url, posted, page_checked_at)
select article.source, article.site_id, article.site_name, %(url)s, {_KNOWN_KEY}, %(artist)s, %(title)s, %(verdict)s,
       %(score)s::smallint, case when %(score)s::smallint is null then '' else 'site' end, %(image_url)s, article.posted, now()
from integration.release_reviews article where article.id = %(id)s
on conflict (source, url) do update set verdict = excluded.verdict, score = excluded.score, score_by = excluded.score_by,
  image_url = excluded.image_url, seen_at = now()
"""

# The albums only a shop or a review names, as catalogue rows of their own: they open, take a cover and can be added
# like any other release, and are listed nowhere. Their facts are looked up afterwards.
_PAGE_ROWS_SQL = """
with named as (
  select distinct on (identity_key) identity_key, artist, title, released, date_precision from (
    select review.identity_key, review.artist, review.title, review.posted as released, 'year' as date_precision, 1 as rank
    from integration.release_reviews review
    where review.artist <> %(several)s and not exists (select 1 from integration.release_catalog known where known.identity_key = review.identity_key)
    union all
    select link.identity_key, link.artist, link.title, coalesce(link.release_date, link.listed_date, current_date),
           case when link.release_date > current_date then 'day' else 'year' end, 0
    from integration.release_shop_links link
    where not exists (select 1 from integration.release_catalog known where known.identity_key = link.identity_key)
  ) found
  order by identity_key, rank, released desc
)
insert into integration.release_catalog
  (identity_key, artist, title, release_date, date_precision, release_type, genre, hidden_reason)
select identity_key, artist, title, released, date_precision, 'Album', '', 'page' from named
on conflict (identity_key) do nothing
"""

# The library's albums of these artists, by the artist's name without accents and case (local_artists_release_key_idx).
_LOCAL_ALBUMS_SQL = """
select albums.album_key, albums.title, wanted.name as artist
from unnest(%(artists)s::text[]) as wanted(name)
join library.local_artists artists on library.release_artist_key(artists.name) = library.release_artist_key(wanted.name)
 and artists.library_id = %(library_id)s
join library.local_albums albums on albums.artist_id = artists.id and albums.library_id = artists.library_id
where exists (select 1 from library.local_tracks tracks join library.local_track_files files on files.track_id = tracks.id
              where tracks.album_id = albums.id)
order by length(albums.title), albums.album_key
"""


def _local_album_keys(connection: Any, rows: Iterable[Mapping[str, Any]], library_id: int | None) -> dict[str, str]:
    """The library's own album for each of these rows' identities, so a card opens the files where there are any."""
    wanted = {str(row["identity_key"]): str(row["artist"]) for row in rows}
    if not wanted or library_id is None:
        return {}
    held: dict[str, str] = {}
    for album in connection.execute(
        _LOCAL_ALBUMS_SQL, {"artists": sorted(set(wanted.values())), "library_id": library_id}
    ).fetchall():
        held.setdefault(release_identity_key(album["artist"], album["title"]), str(album["album_key"]))
    return {key: held[key] for key in wanted if key in held}


def _folded(word: str) -> str:
    """As library.fold_search_accents folds the stored names."""
    return "".join(char for char in unicodedata.normalize("NFD", word.casefold()) if not unicodedata.combining(char))


def _review_payload(row: Mapping[str, Any]) -> dict[str, object]:
    return {
        "id": int(row["id"]), "site": row["site_name"], "url": row["url"], "artist": row["artist"], "title": row["title"],
        "verdict": row["verdict"], "score": row["score"], "score_by": row["score_by"], "date": row["posted"].isoformat(),
    }


def _may_take_out(row: Mapping[str, Any], may_remove: bool) -> bool:
    """A member's own want is theirs to take back; what only others want needs the removal action."""
    return bool(row["added"] or (may_remove and row["listed"]))


def _genres(row: Mapping[str, Any]) -> list[str]:
    """What MusicBrainz or Discogs call the music; the filter's own word only where they say nothing."""
    return list(row["genre_names"] or ()) or ([row["genre"].lower()] if row["genre"] else [])


def _release_payload(row: Mapping[str, Any], *, may_remove: bool) -> dict[str, object]:
    release_id = int(row["id"])
    cover, group = f"/home/releases/{release_id}/cover" if row["has_cover"] else "", row["release_group_mbid"]
    return {
        "id": release_id, "artist": row["artist"], "title": row["title"],
        "date": row["release_date"].isoformat(), "date_precision": row["date_precision"],
        "type": row["release_type"], "genre": row["genre"], "genres": _genres(row), "label": row["label"],
        "track_count": row["track_count"], "length_seconds": row["length_seconds"],
        "cover_thumbnail_url": f"{cover}?size=thumb" if cover else "", "cover_url": cover,
        "source": row["source"] or ("MusicBrainz" if group else ""),
        "source_url": f"https://musicbrainz.org/release-group/{group}" if group and not row["source"] else "",
        "added": bool(row["added"]), "can_remove": _may_take_out(row, may_remove),
    }


class PostgresReleaseCatalog:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None):
        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

    def met_albums(self) -> PostgresMetAlbums:
        return PostgresMetAlbums(self._connection)

    def _connection(self):
        if not self._database_url:
            raise RuntimeError("An application database is required.")
        return self._connect(self._database_url)

    # --- reads -----------------------------------------------------------------------------------------------

    def list_releases(
        self, *, tab: str, genres: Iterable[str], library_id: int, account_id: int, may_remove: bool, today: date,
    ) -> list[dict[str, object]]:
        if tab not in {"new", "upcoming"}:
            raise ValueError("Invalid releases tab.")
        chosen = [genre for genre in genres if genre in GENRES]
        upcoming = tab == "upcoming"
        parameters = {
            "library_id": library_id, "account_id": account_id, "genres": chosen or None, "limit": RELEASE_PAGE_LIMIT,
            "from": today if upcoming else today - timedelta(days=NEW_RELEASE_DAYS),
            "until": date.max if upcoming else today,
        }
        with self._connection() as connection:
            rows = connection.execute(
                _LIST_SQL.format(direction="asc" if upcoming else "desc"), parameters
            ).fetchall()
        return [_release_payload(row, may_remove=may_remove) for row in rows]

    def release(self, release_id: int, *, library_id: int, account_id: int, may_remove: bool) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(_DETAIL_SQL, {
                "id": release_id, "library_id": library_id, "account_id": account_id}).fetchone()
        if row is None:
            return None
        payload = _release_payload(row, may_remove=may_remove)
        payload["tracks"] = row["tracks"] if isinstance(row["tracks"], list) else []
        payload["facts_known"] = row["facts_known"]
        # Owner (2027-01-01): an album that is not in the library names its pages at the databases that know it.
        payload["external_links"] = [
            {"provider": provider, "url": f"{address}/{known}"} for provider, address, known in (
                ("musicbrainz", "https://musicbrainz.org/release-group", row["release_group_mbid"]),
                ("discogs", "https://www.discogs.com/release", row["discogs_release_id"])) if known]
        if row["shop_picture"]:
            payload["cover_url"] = payload["cover_thumbnail_url"] = f"/home/shop-editions/{int(row['shop_picture'])}/image"
        payload["listen_links"] = self.listen_links(release_id)
        return payload

    # --- where an album can be listened to (release_listen_links.py) -------------------------------------------

    def listen_links(self, release_id: int) -> dict[str, object]:
        """The kept pages of one album: the album's own, or its songs' while no service has the album."""
        with self._connection() as connection:
            rows = connection.execute(
                "select service, track_title, url from integration.release_listen_links where release_id = %s",
                (release_id,)).fetchall()
        rows = sorted(rows, key=lambda row: LISTEN_SERVICES.index(row["service"]))
        songs: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            if row["track_title"]:
                songs.setdefault(row["track_title"], []).append({"service": row["service"], "url": row["url"]})
        return {"album": [{"service": row["service"], "url": row["url"]} for row in rows if not row["track_title"]],
                "songs": songs}

    def listen_links_due(self, limit: int) -> list[dict[str, object]]:
        """Albums the services were never asked about, the newest first; then the ones to ask about again."""
        columns = "id, artist, title, release_mbid, release_date, tracks"
        with self._connection() as connection:
            rows = connection.execute(
                f"""select {columns} from integration.release_catalog where listen_checked_at is null
                    order by release_date desc nulls last, id limit %s""", (limit,)).fetchall()
            if len(rows) < limit:
                rows += connection.execute(
                    f"""select {columns} from integration.release_catalog where listen_again_at <= now()
                        order by listen_again_at limit %s""", (limit - len(rows),)).fetchall()
        return [dict(row) for row in rows]

    def save_listen_links(
        self, release_id: int, album: Mapping[str, str], songs: Mapping[str, Mapping[str, str]], *, ask_again: bool,
    ) -> None:
        """Keeps what the services answered. Songs are kept only while no service has the album itself."""
        kept = [(service, "", url) for service, url in album.items()] or [
            (service, title, url) for title, links in songs.items() for service, url in links.items()]
        with self._connection() as connection:
            connection.execute("delete from integration.release_listen_links where release_id = %s", (release_id,))
            if kept:
                connection.execute(
                    """insert into integration.release_listen_links (release_id, service, track_title, url)
                       select %s, * from unnest(%s::text[], %s::text[], %s::text[])""",
                    (release_id, *(list(column) for column in zip(*kept))))
            connection.execute(
                """update integration.release_catalog set listen_checked_at = now(),
                     listen_again_at = case when %s then now() + interval '7 days' end where id = %s""",
                (ask_again and not album, release_id))

    def cover_source(self, release_id: int, *, thumbnail: bool) -> str:
        column = "cover_thumbnail_url" if thumbnail else "cover_url"
        with self._connection() as connection:
            row = connection.execute(
                f"select coalesce(nullif({column}, ''), cover_url) as url from integration.release_catalog where id = %s",
                (release_id,),
            ).fetchone()
        return str(row["url"] or "") if row else ""

    def shop_image_source(self, link_id: int) -> str:
        with self._connection() as connection:
            row = connection.execute(
                "select image_url from integration.release_shop_links where id = %s", (link_id,)
            ).fetchone()
        return str(row["image_url"] or "") if row else ""

    def shop_editions(self, *, account_id: int, library_id: int | None = None) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(_SHOP_LIST_SQL, {"account_id": account_id, "limit": SHOP_LINK_LIMIT}).fetchall()
            local = _local_album_keys(connection, rows, library_id)
        albums: dict[str, dict[str, object]] = {}
        editions: dict[tuple[str, str], dict[str, object]] = {}
        for row in rows:
            album = albums.get(row["identity_key"])
            if album is None:
                album = albums[row["identity_key"]] = {
                    "artist": row["artist"], "title": row["title"], "date": "", "listed_date": "",
                    # The row shows the edition the shop sells; the album's page shows the album's cover.
                    "image_url": "", "cover": f"/home/releases/{row['release_id']}/cover?size=thumb" if row["has_cover"] else "",
                    "preorder": False, "editions": [], "release_id": row["release_id"],
                    "album_key": local.get(row["identity_key"], ""),
                }
            for field, value in (("date", row["release_date"]), ("listed_date", row["listed_date"])):
                if value and not album[field]:
                    album[field] = value.isoformat()
            if row["has_image"] and not album["image_url"]:
                album["image_url"] = f"/home/shop-editions/{int(row['id'])}/image"
            album["preorder"] = bool(album["preorder"] or row["preorder"])
            key = (row["identity_key"], row["edition_key"])
            edition = editions.get(key)
            if edition is None:
                edition = editions[key] = {"format": row["format"], "name": row["edition_name"], "shops": []}
                album["editions"].append(edition)
            edition["shops"].append({"shop": row["shop"], "url": row["url"],
                                     "price": str(row["price"]) if row["price"] else "", "currency": row["currency"],
                                     "price_usd": str(row["price_usd"]) if row["price_usd"] else ""})
        for album in albums.values():
            cover = album.pop("cover")
            album["image_url"] = album["image_url"] or cover
        return list(albums.values())

    # --- reviews and a member's own sites ----------------------------------------------------------------------

    def list_reviews(
        self, *, account_id: int, library_id: int | None = None, may_remove: bool = False, query: str = "",
        site: str = "", year: int | None = None, sort: str = "newest", offset: int = 0,
    ) -> dict[str, object]:
        """One page of the reviews this member sees, with whether more follow."""
        filters, parameters = [], {
            "account_id": account_id, "library_id": library_id, "limit": REVIEW_PAGE_LIMIT + 1, "offset": max(0, offset)}
        for word in query.split()[:6]:
            name = f"word{len(filters)}"
            filters.append(f"and library.fold_search_accents(review.artist || ' ' || review.title) like %({name})s")
            escaped = _folded(word).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            parameters[name] = f"%{escaped}%"
        if site:
            filters.append("and review.source = %(site)s")
            parameters["site"] = site
        if year is not None:
            filters.append("and review.posted >= %(from)s and review.posted < %(until)s")
            parameters.update({"from": date(year, 1, 1), "until": date(year + 1, 1, 1)})
        kept = " ".join(part for part in filters if "review.source" in part or "review.posted" in part)
        order = _REVIEW_ORDERS[f"site-{sort}" if site and sort in {"rating", "lowest"} else sort]
        with self._connection() as connection:
            rows = connection.execute(_REVIEW_LIST_SQL.format(
                filters=" ".join(filters), later=kept.replace("review.", "later."), order=order), parameters).fetchall()
            more, rows = len(rows) > REVIEW_PAGE_LIMIT, rows[:REVIEW_PAGE_LIMIT]
            local = _local_album_keys(connection, rows, library_id)
        return {"more": more, "reviews": [{
            **_review_payload(row), "more_sites": int(row["sites"]) - 1, "release_id": row["release_id"], "album_key": local.get(row["identity_key"], ""),
            "added": row["added"], "can_remove": _may_take_out(row, may_remove), "genres": _genres(row),
            "release_date": row["release_date"].isoformat() if row["date_precision"] == "day" else "",
            "image_url": f"/home/releases/{row['release_id']}/cover?size=thumb" if row["has_cover"] else "",
        } for row in rows]}

    def review_facets(self, *, account_id: int) -> dict[str, object]:
        """The sites and years this member's reviews come from, for the filters."""
        with self._connection() as connection:
            rows = connection.execute(
                f"""select review.source, min(review.site_name) as name, extract(year from review.posted)::int as year
                    from integration.release_reviews review where {_REVIEW_VISIBLE} group by 1, 3""",
                {"account_id": account_id},
            ).fetchall()
        sites = {row["source"]: row["name"] for row in rows}
        return {
            "sites": [{"key": key, "name": name} for key, name in sorted(sites.items(), key=lambda site: site[1].casefold())],
            "years": sorted({row["year"] for row in rows}, reverse=True),
        }

    def album_reviews(self, identity_key: str, *, account_id: int) -> list[dict[str, object]]:
        """Every review of one album this member sees (release_reviews_identity_idx)."""
        with self._connection() as connection:
            rows = connection.execute(
                f"""select review.id, review.site_name, review.url, review.artist, review.title, review.verdict,
                           review.score, review.score_by, review.posted
                    from integration.release_reviews review
                    where review.identity_key = {_KNOWN_KEY} and {_REVIEW_VISIBLE}
                    order by review.score desc nulls last, review.posted desc limit 20""",
                {"identity_key": identity_key, "account_id": account_id},
            ).fetchall()
        return [_review_payload(row) for row in rows]

    def member_sites(self, account_id: int) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                select site.id, site.address, site.name, site.kind, site.reader, site.read_url, site.status,
                       site.reason, site.checked_at
                from integration.release_member_sites site
                join integration.release_member_site_members mine on mine.site_id = site.id
                where mine.account_id = %s
                order by lower(site.name), site.id
                """,
                (account_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def add_member_site(self, account_id: int, address: str, name: str) -> dict[str, object] | None:
        """The site at this address, shared by everyone who adds it. None when the member has the most allowed."""
        with self._connection() as connection:
            held = connection.execute(
                "select count(*) as held from integration.release_member_site_members where account_id = %s", (account_id,)
            ).fetchone()["held"]
            if held >= MEMBER_SITE_LIMIT:
                return None
            site = connection.execute(
                """
                insert into integration.release_member_sites (address, name) values (%s, %s)
                on conflict (address) do update set address = excluded.address
                returning id, address, name, kind, reader, read_url, status, reason, checked_at
                """,
                (address, name),
            ).fetchone()
            connection.execute(
                """
                insert into integration.release_member_site_members (account_id, site_id) values (%s, %s)
                on conflict do nothing
                """,
                (account_id, site["id"]),
            )
        return dict(site)

    def remove_member_site(self, account_id: int, site_id: int) -> bool:
        with self._connection() as connection:
            removed = connection.execute(
                "delete from integration.release_member_site_members where account_id = %s and site_id = %s",
                (account_id, site_id),
            ).rowcount
            connection.execute(
                "delete from integration.release_site_switches where account_id = %s and source = %s",
                (account_id, f"site:{site_id}"),
            )
            # The site, its reviews and its editions go with its last member.
            connection.execute(
                """
                delete from integration.release_member_sites site where site.id = %s and not exists (
                  select 1 from integration.release_member_site_members held where held.site_id = site.id)
                """,
                (site_id,),
            )
        return bool(removed)

    def site_switches(self, account_id: int) -> set[str]:
        with self._connection() as connection:
            rows = connection.execute(
                "select source from integration.release_site_switches where account_id = %s", (account_id,)
            ).fetchall()
        return {row["source"] for row in rows}

    def set_site_switch(self, account_id: int, source: str, *, enabled: bool) -> None:
        with self._connection() as connection:
            if enabled:
                connection.execute(
                    "delete from integration.release_site_switches where account_id = %s and source = %s",
                    (account_id, source),
                )
            else:
                connection.execute(
                    """
                    insert into integration.release_site_switches (account_id, source) values (%s, %s)
                    on conflict do nothing
                    """,
                    (account_id, source),
                )

    def member_genres(self, account_id: int) -> list[str]:
        """The genres this member is interested in, in the order of the list; empty means all."""
        with self._connection() as connection:
            rows = connection.execute(
                "select genre from integration.release_member_genres where account_id = %s", (account_id,)
            ).fetchall()
        chosen = {row["genre"] for row in rows}
        return [genre for genre in GENRES if genre in chosen]

    def set_member_genre(self, account_id: int, genre: str, *, chosen: bool) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                insert into integration.release_member_genres (account_id, genre) values (%s, %s)
                on conflict do nothing
                """ if chosen else
                "delete from integration.release_member_genres where account_id = %s and genre = %s",
                (account_id, genre),
            )

    # --- Add to Library ----------------------------------------------------------------------------------------

    def add_to_library(self, release_id: int, *, library_id: int, account_id: int) -> bool:
        """Puts the release on this member's want list; False when it does not exist. The library's gallery shows
        the album with this commit (`added_release_gallery`)."""
        with self._connection() as connection:
            row = connection.execute(
                """
                insert into library.added_releases (library_id, release_id, added_by_account_id)
                select %s, c.id, %s from integration.release_catalog c where c.id = %s
                on conflict (library_id, release_id) do update set added_at = library.added_releases.added_at
                returning release_id
                """,
                (library_id, account_id, release_id),
            ).fetchone()
            if row is not None:
                connection.execute(
                    "insert into library.release_wants (library_id, account_id, release_id) values (%s, %s, %s)"
                    " on conflict do nothing", (library_id, account_id, release_id))
                publish_added_release(connection, self._config, library_id, release_id)
        return row is not None

    def remove_from_library(self, release_id: int, *, library_id: int, account_id: int, may_remove: bool) -> str:
        """Takes the release off this member's want list, or, when only others want it, off everyone's.
        'removed', 'absent' (nothing to remove) or 'forbidden' (only others want it, without the removal action)."""
        with self._connection() as connection:
            # The lock makes a member adding the album meanwhile wait, so theirs is never the want that is lost.
            if connection.execute(
                "select 1 from library.added_releases where library_id = %s and release_id = %s for update",
                (library_id, release_id),
            ).fetchone() is None:
                return "absent"
            own = connection.execute(
                "delete from library.release_wants where library_id = %s and account_id = %s and release_id = %s",
                (library_id, account_id, release_id),
            ).rowcount
            if not own and not may_remove:
                return "forbidden"
            self._drop_unwanted(connection, library_id, release_id, whoever_wants_it=not own)
        return "removed"

    def _drop_unwanted(
        self, connection: Any, library_id: int, release_id: int, *, whoever_wants_it: bool = False,
    ) -> None:
        """The library's gallery stops showing an album nobody wants any more."""
        if connection.execute(
            """
            delete from library.added_releases added
            where added.library_id = %s and added.release_id = %s and (%s or not exists (
              select 1 from library.release_wants wants
              where wants.library_id = added.library_id and wants.release_id = added.release_id))
            """,
            (library_id, release_id, whoever_wants_it),
        ).rowcount:
            publish_added_release(connection, self._config, library_id, release_id)

    def remove_finished_wants(self) -> int:
        """Takes the albums a member has listened to and rated off that member's want list."""
        with self._connection() as connection:
            finished = load_finished_wants(connection)
        return sum(
            self.remove_from_library(release_id, library_id=library_id, account_id=account_id, may_remove=False)
            == "removed" for library_id, account_id, release_id in finished)

    def released_albums(self, library_id: int, account_id: int, today: date) -> list[dict[str, object]]:
        """The albums this member wants that came out since they added them, until their notice is dismissed."""
        with self._connection() as connection:
            rows = connection.execute(
                """
                select c.id, c.artist, c.title, c.release_date, c.cover_url <> '' as has_cover
                from library.release_wants added
                join integration.release_catalog c on c.id = added.release_id
                where added.library_id = %s and added.account_id = %s and added.released_seen_at is null and c.date_precision = 'day'
                  and c.release_date <= %s and c.release_date > added.added_at::date
                order by c.release_date desc, c.id limit 20
                """,
                (library_id, account_id, today),
            ).fetchall()
        return [{
            "id": int(row["id"]), "artist": row["artist"], "title": row["title"],
            "date": row["release_date"].isoformat(),
            "image_url": f"/home/releases/{int(row['id'])}/cover" if row["has_cover"] else "",
        } for row in rows]

    def dismiss_released_album(self, release_id: int, library_id: int, account_id: int) -> None:
        with self._connection() as connection:
            connection.execute(
                "update library.release_wants set released_seen_at = now()"
                " where library_id = %s and account_id = %s and release_id = %s",
                (library_id, account_id, release_id),
            )

    # --- refresh writes ----------------------------------------------------------------------------------------

    def upsert_releases(self, releases: Iterable[Mapping[str, object]]) -> int:
        changed = 0
        with self._connection() as connection:
            for release in releases:
                changed += connection.execute(_UPSERT_SQL, {"source": "", "genre_names": None, "filter_genres": None, **release}).rowcount
        return changed

    def listed_by_musicbrainz(self, identity_keys: Iterable[str]) -> set[str]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                select identity_key from integration.release_catalog
                where identity_key = any(%s) and release_group_mbid is not null
                """,
                (list(identity_keys),),
            ).fetchall()
        return {row["identity_key"] for row in rows}

    def listed_keys(self, identity_keys: Iterable[str]) -> set[str]:
        """Those of these albums that New and Upcoming already list, or that were taken out of them."""
        with self._connection() as connection:
            rows = connection.execute(
                "select identity_key from integration.release_catalog where identity_key = any(%s) and hidden_reason <> 'page'",
                (list(identity_keys),)).fetchall()
        return {row["identity_key"] for row in rows}

    @property
    def near_artists(self) -> NearArtists:
        return NearArtists(self._connection)

    def upsert_shop_links(self, links: Iterable[Mapping[str, object]]) -> int:
        count = 0
        with self._connection() as connection:
            for link in links:
                count += connection.execute(_SHOP_UPSERT_SQL, {"site_id": None, "price": None, "currency": "", **link}).rowcount
            connection.execute(
                "delete from integration.release_shop_links where seen_at < now() - make_interval(days => %s)",
                (SHOP_LINK_KEEP_DAYS,),
            )
            # The page was read just now and no longer names this edition, or names it otherwise.
            connection.execute(
                """delete from integration.release_shop_links old using integration.release_shop_links new
                   where new.seen_at = now() and new.shop = old.shop and new.url = old.url and old.seen_at < now()""")
        return count

    def upsert_reviews(self, reviews: Iterable[Any], *, site_id: int | None = None) -> int:
        count = 0
        with self._connection() as connection:
            for review in reviews:
                if names_several_albums(review.artist) and connection.execute(
                    "select 1 from integration.release_reviews where source = %s and starts_with(url, %s || '#') limit 1",
                    (review.source, review.url)).fetchone():
                    continue  # its albums are listed one by one
                count += connection.execute(_REVIEW_UPSERT_SQL, {
                    "source": review.source, "site_id": site_id, "site_name": review.site_name, "url": review.url,
                    "identity_key": review.identity_key, "artist": review.artist, "title": review.title,
                    "verdict": review.verdict, "score": review.score, "score_by": "site" if review.score is not None else "",
                    "image_url": review.image_url, "posted": review.posted,
                }).rowcount
        return count

    def reviews_to_check(self, sources: Iterable[str], limit: int) -> list[dict[str, object]]:
        """Reviews without a rating whose own page may print one and was not read yet, the newest first."""
        with self._connection() as connection:
            rows = connection.execute(
                """select id, url, site_id, artist, title from integration.release_reviews
                   where page_checked_at is null and verdict = ''
                     and (source = any(%s) or site_id is not null or artist = %s)
                   order by posted desc, id desc limit %s""", (list(sources), SEVERAL_ALBUMS, limit)).fetchall()
        return [dict(row) for row in rows]

    def split_review(self, review_id: int, parts: Iterable[Mapping[str, object]]) -> None:
        """An article's own row gives way to one for each album it reviews. With none told apart it stays, read."""
        with self._connection() as connection:
            for part in parts:
                connection.execute(_REVIEW_PART_SQL, {**part, "id": review_id})
            connection.execute(
                """delete from integration.release_reviews article where article.id = %(id)s and exists (
                     select 1 from integration.release_reviews part
                     where part.source = article.source and starts_with(part.url, article.url || '#'))""", {"id": review_id})
            connection.execute("update integration.release_reviews set page_checked_at = now() where id = %s", (review_id,))

    def save_page_verdict(self, review_id: int, verdict: str, score: int | None) -> None:
        with self._connection() as connection:
            connection.execute(
                """update integration.release_reviews set page_checked_at = now(),
                     verdict = case when %(verdict)s <> '' then %(verdict)s else verdict end,
                     score = coalesce(%(score)s, score),
                     score_by = case when %(score)s::smallint is null then score_by else 'site' end
                   where id = %(id)s""", {"id": review_id, "verdict": verdict, "score": score})

    def reviews_to_estimate(
        self, rated_on_page: Iterable[str], limit: int, never: Iterable[str] = (),
    ) -> list[dict[str, object]]:
        """Reviews that print no rating, not yet asked about, the newest first. One whose own page may still print a
        rating waits until that page was read. A review of a source in ``never`` is not among them."""
        with self._connection() as connection:
            rows = connection.execute(
                """select id, url, site_id, artist, title from integration.release_reviews
                   where estimate_checked_at is null and verdict = '' and score is null and artist <> %s
                     and (page_checked_at is not null or not (source = any(%s) or site_id is not null))
                     and not (source = any(%s))
                   order by posted desc, id desc limit %s""",
                (SEVERAL_ALBUMS, list(rated_on_page), list(never), limit)).fetchall()
        return [dict(row) for row in rows]

    def albums_reviewed_by(self, sources: Iterable[str], album_ids: Iterable[int]) -> set[int]:
        """Which of these albums have a review of one of the sources."""
        with self._connection() as connection:
            rows = connection.execute(
                """select album.id from integration.release_catalog album
                   where album.id = any(%s) and exists (
                     select 1 from integration.release_reviews review
                     where review.identity_key = album.identity_key and review.source = any(%s))""",
                (list(album_ids), list(sources))).fetchall()
        return {int(row["id"]) for row in rows}

    def save_estimate(self, review_id: int, estimate: tuple[str, int] | None) -> None:
        """Keeps the estimate unless the site's own rating came in meanwhile."""
        verdict, score = estimate or ("", None)
        with self._connection() as connection:
            connection.execute(
                """update integration.release_reviews set estimate_checked_at = now(), verdict = %(verdict)s,
                     score = %(score)s, score_by = case when %(score)s::smallint is null then '' else 'claude' end
                   where id = %(id)s and verdict = '' and score is null""",
                {"id": review_id, "verdict": verdict, "score": score})

    # --- older reviews, read once ------------------------------------------------------------------------------

    def archive_states(self) -> dict[str, dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute("select * from integration.release_review_archives").fetchall()
        return {row["source"]: dict(row) for row in rows}

    def save_archive_page(
        self, source: str, *, page: int, found: int, oldest: date | None, finished: bool, last_page: bool = False,
    ) -> None:
        with self._connection() as connection:
            connection.execute(
                """insert into integration.release_review_archives as archive
                     (source, next_page, pages_read, reviews_found, oldest, finished_at, last_page_reached)
                   values (%(source)s, %(page)s + 1, 1, %(found)s, %(oldest)s, case when %(finished)s then now() end,
                           %(last_page)s)
                   on conflict (source) do update set
                     next_page = excluded.next_page, pages_read = archive.pages_read + 1,
                     reviews_found = archive.reviews_found + excluded.reviews_found,
                     oldest = least(archive.oldest, excluded.oldest), finished_at = excluded.finished_at,
                     last_page_reached = excluded.last_page_reached, failed_reads = 0, updated_at = now()""",
                {"source": source, "page": page, "found": found, "oldest": oldest, "finished": finished,
                 "last_page": last_page})

    def note_archive_failure(self, source: str) -> None:
        with self._connection() as connection:
            connection.execute(
                """insert into integration.release_review_archives as archive (source, failed_reads) values (%s, 1)
                   on conflict (source) do update set failed_reads = least(archive.failed_reads + 1, 1000), updated_at = now()""",
                (source,))

    # --- an older year of reviews, asked for by a member (0928) ------------------------------------------------

    def ask_review_year(self, year: int, account_id: int) -> None:
        with self._connection() as connection:
            connection.execute(
                "insert into integration.release_review_year_requests (year, account_id) values (%s, %s)"
                " on conflict do nothing", (year, account_id))

    def review_years_asked(self, account_id: int | None = None) -> list[int]:
        """The years asked for: one member's, or everyone's (a handful of rows either way)."""
        with self._connection() as connection:
            rows = connection.execute(
                "select distinct year from integration.release_review_year_requests"
                " where %(account_id)s::bigint is null or account_id = %(account_id)s order by year desc limit 100",
                {"account_id": account_id}).fetchall()
        return [int(row["year"]) for row in rows]

    def forget_review_year(self, year: int, account_id: int) -> None:
        with self._connection() as connection:
            connection.execute(
                "delete from integration.release_review_year_requests where account_id = %s and year = %s",
                (account_id, year))

    # --- albums known only from a shop or a review -------------------------------------------------------------

    def add_page_rows(self) -> int:
        with self._connection() as connection:
            # A name nothing uses any more and no database knew is not an album worth asking about again.
            connection.execute(
                """delete from integration.release_catalog c
                   where c.hidden_reason = 'page' and c.release_group_mbid is null and c.discogs_release_id is null
                     and c.track_count is null
                     and not exists (select 1 from integration.release_reviews r where r.identity_key = c.identity_key)
                     and not exists (select 1 from integration.release_shop_links l where l.identity_key = c.identity_key)
                     and not exists (select 1 from library.added_releases added where added.release_id = c.id)""")
            return connection.execute(_PAGE_ROWS_SQL, {"several": SEVERAL_ALBUMS}).rowcount

    def pictures_to_store(self, limit: int) -> list[dict[str, object]]:
        """Covers whose card picture is not stored, or soon leaves its store (30 days); the listed albums first."""
        with self._connection() as connection:
            rows = connection.execute(
                """select id, artist, title, coalesce(nullif(cover_thumbnail_url, ''), cover_url) as url,
                          cover_tried_at is null as untried,
                          array(select cover.url from integration.release_covers cover
                                where cover.release_id = c.id and cover.url <> c.cover_url
                                order by cover.position) as others
                   from integration.release_catalog c
                   where cover_url <> '' and hidden_reason in ('', 'page')
                     and (cover_ready_at is null or cover_ready_at < now() - interval '25 days')
                     and (cover_tried_at is null or cover_tried_at < now() - interval '12 hours')
                   order by hidden_reason, abs(release_date - current_date), id limit %s""", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def source_pictures_to_try(self, limit: int) -> list[dict[str, object]]:
        """Albums without a cover whose reviews show a picture not tried yet (release_catalog_source_picture_idx)."""
        with self._connection() as connection:
            rows = connection.execute(
                """select c.id, array(select review.image_url from integration.release_reviews review
                                      where review.identity_key = c.identity_key and review.image_url <> ''
                                      order by review.posted desc limit 3) as pictures
                   from integration.release_catalog c
                   where c.cover_url = '' and c.source_picture_at is null and c.hidden_reason in ('', 'page')
                     and exists (select 1 from integration.release_reviews review
                                 where review.identity_key = c.identity_key and review.image_url <> '')
                   order by c.hidden_reason, c.id limit %s""", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def save_source_picture(self, release_id: int, url: str) -> None:
        """The stored picture of a review stands in for the cover; '' when none of them is one."""
        with self._connection() as connection:
            connection.execute(
                """update integration.release_catalog set source_picture_at = now(),
                     cover_provisional = case when cover_url = '' then %(url)s <> '' else cover_provisional end,
                     cover_ready_at = case when cover_url = '' and %(url)s <> '' then now() else cover_ready_at end,
                     cover_url = case when cover_url = '' then %(url)s else cover_url end
                   where id = %(id)s""", {"id": release_id, "url": url})

    def save_review_picture(self, review_id: int, url: str) -> None:
        """The picture a review's own page shows, where its feed named none."""
        with self._connection() as connection:
            connection.execute(
                "update integration.release_reviews set image_url = %s where id = %s and image_url = '' and %s <> ''",
                (url[:2048], review_id, url))

    def shop_pictures_to_store(self, limit: int) -> list[dict[str, object]]:
        """The same for the shops' own pictures of their editions."""
        with self._connection() as connection:
            rows = connection.execute(
                """select link.id, link.image_url as url from integration.release_shop_links link
                   where link.image_url <> ''
                     and (link.picture_ready_at is null or link.picture_ready_at < now() - interval '25 days')
                     and (link.picture_tried_at is null or link.picture_tried_at < now() - interval '1 hour')
                   order by link.id desc limit %s""", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def save_shop_picture_stored(self, link_id: int, *, stored: bool) -> None:
        with self._connection() as connection:
            connection.execute(
                """update integration.release_shop_links set picture_tried_at = now(),
                     picture_ready_at = case when %s then now() else picture_ready_at end where id = %s""", (stored, link_id))

    def save_picture_stored(self, release_id: int, *, stored: bool, other_url: str = "") -> None:
        """The card's picture is stored, or could not be read; `other_url` is where another copy of it was found."""
        with self._connection() as connection:
            connection.execute(
                """update integration.release_catalog set cover_tried_at = now(),
                     cover_ready_at = case when %(stored)s then now() else cover_ready_at end,
                     cover_url = case when %(url)s <> '' then %(url)s else cover_url end,
                     cover_thumbnail_url = case when %(url)s <> '' then '' else cover_thumbnail_url end
                   where id = %(id)s""", {"id": release_id, "stored": stored, "url": other_url})

    def hide_doubles(self) -> int:
        """One card for an album listed twice under slightly different names (owner, 2026-12-30): the same artist and
        day, and the same tracks and length, or a title that only adds the artist's name. The wanted one stays, else
        the one with the shorter title."""
        with self._connection() as connection:
            return connection.execute(_HIDE_DOUBLES_SQL, {"since": date.today() - timedelta(days=NEW_RELEASE_DAYS)}).rowcount

    def member_sites_to_read(self) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                select id, address, name, kind, reader, read_url from integration.release_member_sites
                order by checked_at nulls first, id limit %s
                """,
                (MEMBER_SITES_PER_RUN,),
            ).fetchall()
        return [dict(row) for row in rows]

    def save_member_site_read(self, site_id: int, read: Mapping[str, object]) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                update integration.release_member_sites
                set name = %(name)s, kind = %(kind)s, reader = %(reader)s, read_url = %(read_url)s,
                    status = %(status)s, reason = %(reason)s, checked_at = now()
                where id = %(id)s
                """,
                {**read, "id": site_id},
            )

    def newsletters_to_read(self, message_ids: Iterable[str]) -> set[str]:
        """The mails never read, and those due another look: MusicBrainz often lists an album weeks after its mail."""
        wanted = list(message_ids)
        with self._connection() as connection:
            rows = connection.execute(
                """
                select message_id from integration.release_newsletter_mail
                where message_id = any(%s) and (times_read >= %s or read_at > now() - make_interval(days => %s))
                """,
                (wanted, NEWSLETTER_READS, NEWSLETTER_READ_AGAIN_DAYS),
            ).fetchall()
        return set(wanted) - {row["message_id"] for row in rows}

    def record_newsletter(self, message_id: str, *, sender: str, received_at: Any, found: int) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                insert into integration.release_newsletter_mail (message_id, sender, received_at, found_count)
                values (%s, %s, %s, %s)
                on conflict (message_id) do update set
                  read_at = now(), times_read = integration.release_newsletter_mail.times_read + 1,
                  found_count = greatest(integration.release_newsletter_mail.found_count, excluded.found_count)
                """,
                (message_id, sender, received_at, found),
            )

    def keep_exchange_rates(self, day: str, rates: Mapping[str, str]) -> int:
        with self._connection() as connection:
            return connection.execute(
                """
                insert into integration.exchange_rates (currency, per_euro, rate_date)
                select currency, per_euro::numeric, %(day)s::date
                from unnest(%(currencies)s::text[], %(rates)s::text[]) as given(currency, per_euro)
                on conflict (currency) do update set per_euro = excluded.per_euro, rate_date = excluded.rate_date
                """,
                {"day": day, "currencies": list(rates), "rates": list(rates.values())},
            ).rowcount

    def record_refresh(self, source: str, *, status: str, error_class: str = "", item_count: int = 0) -> None:
        with self._connection() as connection:
            connection.execute(
                """
                insert into integration.release_refresh_state
                  (source, last_started_at, last_finished_at, last_status, last_error_class, item_count)
                values (%s, now(), now(), %s, %s, %s)
                on conflict (source) do update set
                  last_finished_at = now(), last_status = excluded.last_status,
                  last_error_class = excluded.last_error_class, item_count = excluded.item_count
                """,
                (source, status, error_class, item_count),
            )

    def source_states(self) -> dict[str, dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                "select source, last_status, last_finished_at, item_count from integration.release_refresh_state"
            ).fetchall()
        return {row["source"]: dict(row) for row in rows}

    def last_refresh(self) -> Any:
        with self._connection() as connection:
            row = connection.execute(
                "select max(last_finished_at) as finished from integration.release_refresh_state where last_status = 'ok'"
            ).fetchone()
        return row["finished"] if row else None
