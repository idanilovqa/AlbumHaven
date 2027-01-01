"""MusicBrainz's official genre list and the classification of every stored tag (migration 0412).

Only the explicit refresh job (scripts/refresh_musicbrainz_genres.py) replaces the list: it reads
the mirror's genre/all page by page, stores each genre as a row, and then reclassifies the stored
tags against the new list in keyed batches, reporting progress. Day to day, a tag is classified
once, by key, when an enrichment write first stores it (the 0412 trigger); nothing here runs on a
request, on startup or on a save.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from music_app.services.postgres_connections import pooled_connection

_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_PAGE_SIZE = 100
# genre/all lists about 2,200 genres; a list far past that is a mirror fault, not a list to store.
_MAX_GENRES = 20_000

Progress = Callable[[Mapping[str, object]], None]


def _connect(database_url: str) -> Any:
    return pooled_connection(database_url, workload="background")


class MusicBrainzGenreCatalogPostgres:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get(_DATABASE_URL_KEY) or "").strip()
        if not self._database_url:
            raise ValueError(f"{_DATABASE_URL_KEY} is required.")
        self._connect = connect or _connect

    def refresh(self, client: Any, *, now: datetime, progress: Progress | None = None,
                batch_size: int = 500) -> dict[str, int]:
        """Replaces the stored list with the mirror's and reclassifies every stored tag."""
        report = progress or (lambda _step: None)
        genres = self._read_genre_list(client, report)
        with self._connect(self._database_url) as connection:
            with connection.transaction():
                self._store_genres(connection, genres, now)
        tags = self._reclassify_tags(batch_size=max(1, int(batch_size)), now=now, report=report)
        releases = self._rename_discogs_genres(batch_size=max(1, int(batch_size)), report=report)
        report({"phase": "done", "done": tags, "total": tags})
        return {"genres": len(genres), "tags": tags, "discogs_releases": releases}

    @staticmethod
    def _read_genre_list(client: Any, report: Progress) -> list[dict[str, object]]:
        genres: list[dict[str, object]] = []
        offset = 0
        while True:
            page = client.list_genres(offset=offset, limit=_PAGE_SIZE)
            if page.get("classification") != "complete":
                raise RuntimeError(f"genre/all page at {offset} failed: {page.get('classification')}")
            rows = list(page.get("genres") or [])
            genres.extend(rows)
            total = int(page.get("count") or 0)
            # A mirror may answer with fewer rows than asked; the next page starts after these.
            offset += len(rows)
            report({"phase": "genres", "done": len(genres), "total": total})
            if not rows or offset >= total or len(genres) >= _MAX_GENRES:
                break
        if not genres:
            raise RuntimeError("genre/all returned no genres.")
        return genres

    @staticmethod
    def _store_genres(connection: Any, genres: list[dict[str, object]], now: datetime) -> None:
        ids = [str(genre["id"]) for genre in genres]
        names = [str(genre["name"]) for genre in genres]
        disambiguations = [str(genre.get("disambiguation") or "") or None for genre in genres]
        connection.execute("""
            delete from integration.musicbrainz_genres genres
            where not (genres.mbid = any(%(ids)s::uuid[]))
        """, {"ids": ids})
        # One upsert for the whole list; a genre whose name is unchanged keeps its row.
        connection.execute("""
            insert into integration.musicbrainz_genres (mbid, name, disambiguation, normal_form, refreshed_at)
            select rows.mbid, rows.name, rows.disambiguation, integration.musicbrainz_tag_normal_form(rows.name),
                   %(now)s
            from unnest(%(ids)s::uuid[], %(names)s::text[], %(disambiguations)s::text[])
              as rows(mbid, name, disambiguation)
            on conflict (mbid) do update
              set name = excluded.name, disambiguation = excluded.disambiguation,
                  normal_form = excluded.normal_form, refreshed_at = excluded.refreshed_at
              where (integration.musicbrainz_genres.name, integration.musicbrainz_genres.disambiguation)
                is distinct from (excluded.name, excluded.disambiguation)
        """, {"ids": ids, "names": names, "disambiguations": disambiguations, "now": now})
        alias_genres = [str(genre["id"]) for genre in genres for _alias in genre.get("aliases") or []]
        aliases = [str(alias) for genre in genres for alias in genre.get("aliases") or []]
        connection.execute("delete from integration.musicbrainz_genre_aliases")
        connection.execute("""
            insert into integration.musicbrainz_genre_aliases (genre_mbid, alias, normal_form)
            select rows.genre_mbid, rows.alias, integration.musicbrainz_tag_normal_form(rows.alias)
            from unnest(%(genres)s::uuid[], %(aliases)s::text[]) as rows(genre_mbid, alias)
            where integration.musicbrainz_tag_normal_form(rows.alias) <> ''
            on conflict do nothing
        """, {"genres": alias_genres, "aliases": aliases})
        connection.execute("""
            update integration.musicbrainz_genre_catalog_state
            set genres_refreshed_at = %(now)s, genre_count = %(count)s where id = 1
        """, {"now": now, "count": len(genres)})

    def _reclassify_tags(self, *, batch_size: int, now: datetime, report: Progress) -> int:
        """Every stored tag, in keyed batches on one connection, one transaction each; a reviewed
        class is never touched."""
        done = 0
        after = ""
        with self._connect(self._database_url) as connection:
            total = int(connection.execute(_TAG_COUNT_SQL).fetchone()["total"])
            while True:
                with connection.transaction():
                    rows = connection.execute(_RECLASSIFY_BATCH_SQL, {
                        "after": after, "limit": batch_size, "now": now}).fetchall()
                if not rows:
                    break
                done += len(rows)
                after = max(str(row["tag_normalized"]) for row in rows)
                report({"phase": "tags", "done": done, "total": total})
            connection.execute("""
                update integration.musicbrainz_genre_catalog_state
                set tags_classified_at = %(now)s, tag_count = %(count)s where id = 1
            """, {"now": now, "count": done})
        return done


    def _rename_discogs_genres(self, *, batch_size: int, report: Progress) -> int:
        """The names cards show for stored Discogs releases (0966) follow the new list: every stored release, in
        keyed batches on one connection, one transaction each; a release whose names stay is not written."""
        done = 0
        after = 0
        with self._connect(self._database_url) as connection:
            total = int(connection.execute(
                "select count(*) as total from integration.discogs_releases").fetchone()["total"])
            while True:
                with connection.transaction():
                    row = connection.execute(_RENAME_DISCOGS_GENRES_BATCH_SQL, {
                        "after": after, "limit": batch_size}).fetchone()
                if not row["read"]:
                    break
                done += int(row["read"])
                after = int(row["last_id"])
                report({"phase": "discogs genres", "done": done, "total": total})
        return done


_RENAME_DISCOGS_GENRES_BATCH_SQL = """
    with batch as (
      select id, integration.discogs_genre_pill_names(genres, styles) as names
      from integration.discogs_releases where id > %(after)s order by id limit %(limit)s
    ), renamed as (
      update integration.discogs_releases releases set genre_pill_names = batch.names
      from batch where releases.id = batch.id and releases.genre_pill_names is distinct from batch.names
    )
    select count(*) as read, max(id) as last_id from batch
"""
_STORED_TAGS_SQL = """
    select tag_normalized from integration.musicbrainz_tag_classes
    union select tag_normalized from integration.musicbrainz_artist_tags
"""
_TAG_COUNT_SQL = f"select count(*) as total from ({_STORED_TAGS_SQL}) tags"
# A class research found (0500) holds while the rules still leave its tag unclassified.
_RESEARCHED_SQL = "(tag_classes.rule = 'research' and excluded.computed_class = 'unclassified')"
_RECLASSIFY_BATCH_SQL = f"""
    with batch as (
      select tag_normalized from ({_STORED_TAGS_SQL}) tags
      where tag_normalized > %(after)s
      order by tag_normalized limit %(limit)s
    )
    insert into integration.musicbrainz_tag_classes as tag_classes (
      tag_normalized, computed_class, computed_genre_name, rule, classified_at)
    select batch.tag_normalized, classified.tag_class, classified.genre_name, classified.rule, %(now)s
    from batch cross join lateral integration.classify_musicbrainz_tag(batch.tag_normalized) classified
    on conflict (tag_normalized) do update
      set computed_class = case when {_RESEARCHED_SQL} then tag_classes.computed_class else excluded.computed_class end,
          computed_genre_name = case when {_RESEARCHED_SQL} then tag_classes.computed_genre_name
                                     else excluded.computed_genre_name end,
          rule = case when {_RESEARCHED_SQL} then tag_classes.rule else excluded.rule end,
          classified_at = excluded.classified_at
    returning tag_normalized
"""
