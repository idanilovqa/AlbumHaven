"""The server's catalogue of new and upcoming releases, and the albums a library's members added from it.

Reads are bounded by release date (the rolling year before today, or today onward) or keyed by id; writes come
from the daily refresh job (`release_refresh.py`) and from Add to Library.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta
from typing import Any

from music_app.services.added_release_gallery import publish_added_release
from music_app.services.postgres_connections import pooled_connection as _connect

GENRES = ("Prog", "Metal", "Rock", "Folk", "World", "Jazz", "Electronic", "Pop")
NEW_RELEASE_DAYS = 365
RELEASE_PAGE_LIMIT = 600
SHOP_LINK_LIMIT = 2000
REVIEW_PAGE_LIMIT = 300
REVIEW_KEEP_DAYS = 365
MEMBER_SITE_LIMIT = 50
MEMBER_SITES_PER_RUN = 500
# A shop row not seen by a refresh for this long has left the shop's feed.
SHOP_LINK_KEEP_DAYS = 14
NEWSLETTER_READS = 3
NEWSLETTER_READ_AGAIN_DAYS = 10

_LIST_SQL = """
select c.id, c.artist, c.title, c.release_date, c.date_precision, c.release_type, c.genre, c.label,
       c.track_count, c.length_seconds, c.cover_url <> '' as has_cover,
       added.release_id is not null as added, added.added_by_account_id
from integration.release_catalog c
left join library.added_releases added on added.release_id = c.id and added.library_id = %(library_id)s
where c.hidden_reason = '' and c.release_date >= %(from)s and c.release_date < %(until)s
  and (%(genres)s::text[] is null or c.genre = any(%(genres)s::text[]))
order by c.release_date {direction}, c.artist, c.title, c.id
limit %(limit)s
"""

_DETAIL_SQL = """
select c.id, c.artist, c.title, c.release_date, c.date_precision, c.release_type, c.genre, c.label,
       c.track_count, c.length_seconds, c.cover_url <> '' as has_cover, c.tracks,
       added.release_id is not null as added, added.added_by_account_id
from integration.release_catalog c
left join library.added_releases added on added.release_id = c.id and added.library_id = %(library_id)s
where c.id = %(id)s
"""

_UPSERT_SQL = """
insert into integration.release_catalog
  (identity_key, release_group_mbid, release_mbid, artist, title, release_date, date_precision, release_type,
   genre, cover_url, cover_thumbnail_url)
values (%(identity_key)s, %(release_group_mbid)s, %(release_mbid)s, %(artist)s, %(title)s, %(release_date)s,
        %(date_precision)s, %(release_type)s, %(genre)s, %(cover_url)s, %(cover_thumbnail_url)s)
on conflict (identity_key) do update set
  release_group_mbid = coalesce(integration.release_catalog.release_group_mbid, excluded.release_group_mbid),
  release_mbid = coalesce(excluded.release_mbid, integration.release_catalog.release_mbid),
  release_date = excluded.release_date,
  date_precision = excluded.date_precision,
  cover_url = case when excluded.cover_url <> '' then excluded.cover_url else integration.release_catalog.cover_url end,
  cover_thumbnail_url = case when excluded.cover_thumbnail_url <> '' then excluded.cover_thumbnail_url
                             else integration.release_catalog.cover_thumbnail_url end,
  -- A changed edition has other tracks: look its details up again.
  details_checked_at = case when excluded.release_mbid is distinct from integration.release_catalog.release_mbid
                            then null else integration.release_catalog.details_checked_at end,
  updated_at = now()
where (integration.release_catalog.release_date, integration.release_catalog.date_precision,
       integration.release_catalog.cover_url, integration.release_catalog.release_mbid)
      is distinct from
      (excluded.release_date, excluded.date_precision,
       case when excluded.cover_url <> '' then excluded.cover_url else integration.release_catalog.cover_url end,
       coalesce(excluded.release_mbid, integration.release_catalog.release_mbid))
  -- What a news post says never replaces what MusicBrainz lists.
  and (excluded.release_group_mbid is not null or integration.release_catalog.release_group_mbid is null)
"""

_SHOP_UPSERT_SQL = """
insert into integration.release_shop_links
  (edition_key, shop, url, identity_key, artist, title, format, edition_name, release_date, listed_date,
   image_url, preorder, site_id)
values (%(edition_key)s, %(shop)s, %(url)s, %(identity_key)s, %(artist)s, %(title)s, %(format)s,
        %(edition_name)s, %(release_date)s, %(listed_date)s, %(image_url)s, %(preorder)s, %(site_id)s)
on conflict (edition_key, shop) do update set
  url = excluded.url, release_date = coalesce(excluded.release_date, integration.release_shop_links.release_date),
  listed_date = coalesce(integration.release_shop_links.listed_date, excluded.listed_date),
  image_url = case when excluded.image_url <> '' then excluded.image_url else integration.release_shop_links.image_url end,
  preorder = excluded.preorder, seen_at = now()
"""

_SHOP_LIST_SQL = """
select id, edition_key, shop, url, identity_key, artist, title, format, edition_name, release_date, listed_date,
       image_url <> '' as has_image, preorder
from integration.release_shop_links link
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
order by coalesce(release_date, listed_date) desc nulls last, identity_key, edition_key, shop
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

_REVIEW_LIST_SQL = f"""
select review.id, review.site_name, review.url, review.artist, review.title, review.verdict, review.posted,
       (review.image_url <> '' or coalesce(album.cover_url, '') <> '') as has_image
from integration.release_reviews review
left join integration.release_catalog album on album.identity_key = review.identity_key
where {_REVIEW_VISIBLE}
order by review.posted desc, review.id desc
limit %(limit)s
"""

_REVIEW_UPSERT_SQL = """
insert into integration.release_reviews
  (source, site_id, site_name, url, identity_key, artist, title, verdict, image_url, posted)
values (%(source)s, %(site_id)s, %(site_name)s, %(url)s, %(identity_key)s, %(artist)s, %(title)s, %(verdict)s,
        %(image_url)s, %(posted)s)
on conflict (source, url) do update set
  identity_key = excluded.identity_key, artist = excluded.artist, title = excluded.title, verdict = excluded.verdict,
  image_url = case when excluded.image_url <> '' then excluded.image_url else integration.release_reviews.image_url end,
  site_name = excluded.site_name, seen_at = now()
where (integration.release_reviews.artist, integration.release_reviews.title, integration.release_reviews.verdict,
       integration.release_reviews.site_name)
      is distinct from (excluded.artist, excluded.title, excluded.verdict, excluded.site_name)
"""


def _release_payload(row: Mapping[str, Any], *, account_id: int, may_remove: bool) -> dict[str, object]:
    release_id = int(row["id"])
    cover = f"/home/releases/{release_id}/cover" if row["has_cover"] else ""
    added = bool(row["added"])
    return {
        "id": release_id, "artist": row["artist"], "title": row["title"],
        "date": row["release_date"].isoformat(), "date_precision": row["date_precision"],
        "type": row["release_type"], "genre": row["genre"], "label": row["label"],
        "track_count": row["track_count"], "length_seconds": row["length_seconds"],
        "cover_thumbnail_url": f"{cover}?size=thumb" if cover else "", "cover_url": cover,
        "added": added,
        # Whoever added an album may take it back; anyone else needs the removal action.
        "can_remove": added and (may_remove or row["added_by_account_id"] == account_id),
    }


class PostgresReleaseCatalog:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None):
        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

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
            "library_id": library_id, "genres": chosen or None, "limit": RELEASE_PAGE_LIMIT,
            "from": today if upcoming else today - timedelta(days=NEW_RELEASE_DAYS),
            "until": date.max if upcoming else today,
        }
        with self._connection() as connection:
            rows = connection.execute(
                _LIST_SQL.format(direction="asc" if upcoming else "desc"), parameters
            ).fetchall()
        return [_release_payload(row, account_id=account_id, may_remove=may_remove) for row in rows]

    def release(self, release_id: int, *, library_id: int, account_id: int, may_remove: bool) -> dict[str, object] | None:
        with self._connection() as connection:
            row = connection.execute(_DETAIL_SQL, {"id": release_id, "library_id": library_id}).fetchone()
        if row is None:
            return None
        payload = _release_payload(row, account_id=account_id, may_remove=may_remove)
        payload["tracks"] = row["tracks"] if isinstance(row["tracks"], list) else []
        return payload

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

    def shop_editions(self, *, account_id: int) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(_SHOP_LIST_SQL, {"account_id": account_id, "limit": SHOP_LINK_LIMIT}).fetchall()
        albums: dict[str, dict[str, object]] = {}
        editions: dict[tuple[str, str], dict[str, object]] = {}
        for row in rows:
            album = albums.get(row["identity_key"])
            if album is None:
                album = albums[row["identity_key"]] = {
                    "artist": row["artist"], "title": row["title"], "date": "", "listed_date": "",
                    "image_url": "", "preorder": False, "editions": [],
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
            edition["shops"].append({"shop": row["shop"], "url": row["url"]})
        return list(albums.values())

    # --- reviews and a member's own sites ----------------------------------------------------------------------

    def list_reviews(self, *, account_id: int) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(_REVIEW_LIST_SQL, {"account_id": account_id, "limit": REVIEW_PAGE_LIMIT}).fetchall()
        return [{
            "id": int(row["id"]), "site": row["site_name"], "url": row["url"], "artist": row["artist"],
            "title": row["title"], "verdict": row["verdict"], "date": row["posted"].isoformat(),
            "image_url": f"/home/reviews/{int(row['id'])}/image" if row["has_image"] else "",
        } for row in rows]

    def review_image_source(self, review_id: int, *, account_id: int) -> str:
        with self._connection() as connection:
            row = connection.execute(
                f"""
                select coalesce(nullif(album.cover_thumbnail_url, ''), nullif(album.cover_url, ''), review.image_url) as url
                from integration.release_reviews review
                left join integration.release_catalog album on album.identity_key = review.identity_key
                where review.id = %(id)s and {_REVIEW_VISIBLE}
                """,
                {"id": review_id, "account_id": account_id},
            ).fetchone()
        return str(row["url"] or "") if row else ""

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

    # --- Add to Library ----------------------------------------------------------------------------------------

    def add_to_library(self, release_id: int, *, library_id: int, account_id: int) -> bool:
        """False when the release does not exist. Adding one that is already there keeps who added it.
        The library's gallery shows the album with this commit (`added_release_gallery`)."""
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
                publish_added_release(connection, self._config, library_id, release_id)
        return row is not None

    def remove_from_library(self, release_id: int, *, library_id: int, account_id: int, may_remove: bool) -> str:
        """'removed', 'absent' (nothing to remove) or 'forbidden' (someone else's, without the removal action)."""
        with self._connection() as connection:
            row = connection.execute(
                """
                delete from library.added_releases
                where library_id = %s and release_id = %s and (%s or added_by_account_id = %s)
                returning release_id
                """,
                (library_id, release_id, may_remove, account_id),
            ).fetchone()
            if row is not None:
                publish_added_release(connection, self._config, library_id, release_id)
                return "removed"
            still_there = connection.execute(
                "select 1 from library.added_releases where library_id = %s and release_id = %s",
                (library_id, release_id),
            ).fetchone()
        return "forbidden" if still_there else "absent"

    # --- refresh writes ----------------------------------------------------------------------------------------

    def upsert_releases(self, releases: Iterable[Mapping[str, object]]) -> int:
        changed = 0
        with self._connection() as connection:
            for release in releases:
                changed += connection.execute(_UPSERT_SQL, dict(release)).rowcount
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

    def releases_needing_details(self, limit: int) -> list[dict[str, object]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                select id, release_mbid::text as release_mbid from integration.release_catalog
                where details_checked_at is null and release_mbid is not null
                order by release_date desc limit %s
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def save_details(
        self, release_id: int, *, tracks: list[dict[str, object]] | None, label: str, hidden_reason: str = "",
    ) -> None:
        length = sum(int(track.get("length_seconds") or 0) for track in tracks or [])
        with self._connection() as connection:
            connection.execute(
                """
                update integration.release_catalog
                set details_checked_at = now(), updated_at = now(), label = %s, hidden_reason = %s,
                    tracks = %s::jsonb, track_count = %s, length_seconds = %s
                where id = %s
                """,
                (label, hidden_reason, json.dumps(tracks) if tracks else None, len(tracks) if tracks else None,
                 length or None, release_id),
            )

    def upsert_shop_links(self, links: Iterable[Mapping[str, object]]) -> int:
        count = 0
        with self._connection() as connection:
            for link in links:
                count += connection.execute(_SHOP_UPSERT_SQL, {"site_id": None, **link}).rowcount
            connection.execute(
                "delete from integration.release_shop_links where seen_at < now() - make_interval(days => %s)",
                (SHOP_LINK_KEEP_DAYS,),
            )
        return count

    def upsert_reviews(self, reviews: Iterable[Any], *, site_id: int | None = None) -> int:
        count = 0
        with self._connection() as connection:
            for review in reviews:
                count += connection.execute(_REVIEW_UPSERT_SQL, {
                    "source": review.source, "site_id": site_id, "site_name": review.site_name, "url": review.url,
                    "identity_key": review.identity_key, "artist": review.artist, "title": review.title,
                    "verdict": review.verdict, "image_url": review.image_url, "posted": review.posted,
                }).rowcount
            connection.execute(
                "delete from integration.release_reviews where posted < current_date - %s::integer", (REVIEW_KEEP_DAYS,)
            )
        return count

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
