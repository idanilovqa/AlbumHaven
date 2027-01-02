from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from typing import Any

from music_app.services.postgres_connections import leased_connection as _leased_connection


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_ALLOWED_IMPORT_SOURCES = frozenset({"file_tag_scan", "explicit_import"})


class PostgresAlbumRatingsService:
    def __init__(
        self,
        config: Mapping[str, object] | None,
        *,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        config_payload = config if isinstance(config, Mapping) else {}
        self._database_url = str(config_payload.get(_APP_DATABASE_URL_KEY) or "").strip()
        self._connect = connect or _connect

    def load_album_ratings(
        self,
        album_keys: Iterable[object],
        *,
        connection: Any | None = None,
    ) -> dict[str, dict[str, object]]:
        return _ratings_by_key(self._load_owner_rows(_load_album_ratings_sql(), album_keys, connection))

    def load_account_album_ratings(
        self, album_keys: Iterable[object], *, account_id: int, library_id: int,
    ) -> dict[str, dict[str, object]]:
        """One member's own ratings; load_album_ratings reads the library owner's."""
        keys = _normalized_album_keys(album_keys)
        if not keys:
            return {}
        with self._connect_to_database() as connection:
            return _ratings_by_key(connection.execute(
                _load_account_album_ratings_sql(), (account_id, library_id, keys),
            ).fetchall())

    def save_album_rating(
        self, album_key: object, rating: int | None, *, account_id: int, library_id: int,
    ) -> bool:
        """Stores one member's choice. A cleared rating keeps its row, so a scan never fills it
        from file tags again. False when the library has no such album."""
        with self._connect_to_database() as connection, _transaction(connection):
            row = _first_row(connection.execute(
                _save_album_rating_sql(), (account_id, rating, library_id, _album_key(album_key)),
            ))
        return row is not None

    def load_album_disc_ratings(
        self,
        album_keys: Iterable[object],
        *,
        connection: Any | None = None,
    ) -> dict[str, list[dict[str, object]]]:
        """Read after the same albums' ``load_album_ratings``, which has checked the owner context."""
        disc_ratings: dict[str, list[dict[str, object]]] = {}
        for row in self._load_owner_rows(
            _load_album_disc_ratings_sql(), album_keys, connection, context_checked=True,
        ):
            payload = _row_mapping(row, ("album_key", "disc_key", "rating"))
            album_key = _album_key(payload.get("album_key"))
            if album_key:
                disc_ratings.setdefault(album_key, []).append(
                    {
                        "disc_key": payload.get("disc_key"),
                        "rating": payload.get("rating"),
                    }
                )
        return disc_ratings

    def seed_missing_album_ratings_in_transaction(
        self,
        connection: Any,
        candidates: Iterable[object],
        *,
        source: str,
    ) -> dict[str, int]:
        if source not in _ALLOWED_IMPORT_SOURCES:
            raise ValueError(
                "Album rating seed source must be 'file_tag_scan' or 'explicit_import'."
            )

        valid_candidates, invalid_count = _seed_candidates(candidates)
        if not valid_candidates:
            return {"created": 0, "authority_skipped": 0, "failed": invalid_count}

        album_keys = [album_key for album_key, _rating in valid_candidates]
        ratings = [rating for _album_key, rating in valid_candidates]
        row = _first_row(
            connection.execute(
                _seed_missing_album_ratings_sql(),
                (album_keys, ratings, source, source),
            )
        )
        counts = _write_counts(row)
        counts["failed"] += invalid_count
        return counts

    def seed_missing_album_disc_ratings_in_transaction(
        self,
        connection: Any,
        candidates: Iterable[Mapping[str, object]],
        *,
        source: str,
    ) -> dict[str, int]:
        if source not in _ALLOWED_IMPORT_SOURCES:
            raise ValueError(
                "Album disc rating seed source must be 'file_tag_scan' or 'explicit_import'."
            )
        rows = [
            (candidate["album_key"], candidate["disc_key"], candidate["rating"])
            for candidate in candidates
        ]
        if not rows:
            return {"created": 0, "authority_skipped": 0, "failed": 0}
        album_keys, disc_keys, ratings = (list(column) for column in zip(*rows))
        return _write_counts(
            _first_row(
                connection.execute(
                    _seed_missing_album_disc_ratings_sql(),
                    (album_keys, disc_keys, ratings, source, source),
                )
            )
        )

    def _load_owner_rows(
        self,
        sql: str,
        album_keys: Iterable[object],
        connection: Any | None,
        *,
        context_checked: bool = False,
    ) -> list[object]:
        normalized_keys = _normalized_album_keys(album_keys)
        if not normalized_keys:
            return []
        connection_context = (
            self._connect_to_database()
            if connection is None
            else nullcontext(connection)
        )
        with connection_context as ratings_connection:
            if not context_checked:
                _ensure_bootstrap_context(ratings_connection)
            return list(ratings_connection.execute(sql, (normalized_keys,)).fetchall())

    def _connect_to_database(self) -> Any:
        if not self._database_url:
            raise RuntimeError(
                "ALBUM_HAVEN_APP_DATABASE_URL is required for Postgres album ratings."
            )
        return self._connect(self._database_url)


class _NoopTransaction:
    def __enter__(self) -> "_NoopTransaction":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        pass


def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


def _transaction(connection: Any) -> Any:
    transaction = getattr(connection, "transaction", None)
    if callable(transaction):
        return transaction()
    return _NoopTransaction()


def _album_key(value: object) -> str:
    return str(value or "").strip()


def _ratings_by_key(rows: Iterable[object]) -> dict[str, dict[str, object]]:
    ratings: dict[str, dict[str, object]] = {}
    for row in rows:
        payload = _row_mapping(row, ("album_key", "rating", "provenance"))
        album_key = _album_key(payload.get("album_key"))
        if album_key:
            ratings[album_key] = {
                "rating": payload.get("rating"),
                "provenance": payload.get("provenance"),
            }
    return ratings


def _normalized_album_keys(values: Iterable[object]) -> list[str]:
    return list(dict.fromkeys(key for value in values if (key := _album_key(value))))


def _seed_candidates(candidates: Iterable[object]) -> tuple[list[tuple[str, int]], int]:
    normalized: dict[str, int] = {}
    failed = 0
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            failed += 1
            continue
        album_key = _album_key(candidate.get("album_key"))
        rating = candidate.get("tag_album_rating")
        if rating is None or rating == 0:  # 0 means "not rated"
            continue
        if not album_key or type(rating) is not int or not 1 <= rating <= 10:
            failed += 1
            continue
        normalized.setdefault(album_key, rating)
    return list(normalized.items()), failed


def album_disc_key(disc_number_raw: object, disc_number: object) -> str:
    """The disc's identity within its album, matching getTrackDiscRatingKey in
    the album-details runtime and the disc_key expression in the import SQL."""
    raw = " ".join(str(disc_number_raw or "").split("/")[0].split()).lower()
    if raw.isascii() and raw.isdigit():
        return str(int(raw))
    if raw:
        return raw
    return str(disc_number) if type(disc_number) is int and disc_number >= 1 else ""


def tag_disc_rating_candidates(albums: Iterable[object]) -> list[dict[str, object]]:
    """Discs of a multi-disc album whose tracks share one valid tag rating that
    differs from the album's valid tag rating."""
    candidates: list[dict[str, object]] = []
    for album in albums:
        album_key = _album_key(getattr(album, "key", ""))
        album_rating = _valid_rating(getattr(album, "album_rating", None))
        if not album_key or album_rating is None:
            continue
        ratings_by_disc: dict[str, set[int | None]] = {}
        for track in getattr(album, "tracks", None) or []:
            disc_key = album_disc_key(
                getattr(track, "disc_number_raw", None),
                getattr(track, "disc_number", None),
            )
            ratings_by_disc.setdefault(disc_key, set()).add(
                _valid_rating(getattr(track, "album_rating", None))
            )
        if len(ratings_by_disc) < 2:
            continue
        for disc_key, ratings in sorted(ratings_by_disc.items()):
            rating = next(iter(ratings)) if len(ratings) == 1 else None
            if disc_key and rating is not None and rating != album_rating:
                candidates.append(
                    {"album_key": album_key, "disc_key": disc_key, "rating": rating}
                )
    return candidates


def _valid_rating(value: object) -> int | None:
    return value if type(value) is int and 1 <= value <= 10 else None


def _row_mapping(row: object, fields: tuple[str, ...]) -> dict[str, object]:
    if isinstance(row, Mapping):
        return {str(key): value for key, value in row.items()}
    if isinstance(row, (tuple, list)):
        return {field: row[index] for index, field in enumerate(fields) if index < len(row)}
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _first_row(cursor: object) -> object | None:
    fetchone = getattr(cursor, "fetchone", None)
    if callable(fetchone):
        return fetchone()
    fetchall = getattr(cursor, "fetchall", None)
    rows = list(fetchall()) if callable(fetchall) else []
    return rows[0] if rows else None


def _write_counts(row: object | None) -> dict[str, int]:
    payload = _row_mapping(row, ("created", "authority_skipped", "failed"))
    return {
        "created": int(payload.get("created") or 0),
        "authority_skipped": int(payload.get("authority_skipped") or 0),
        "failed": int(payload.get("failed") or 0),
    }


def _ensure_bootstrap_context(connection: Any) -> None:
    if _first_row(connection.execute(_bootstrap_context_ready_sql())) is None:
        raise RuntimeError(
            "Postgres album ratings require the bootstrap local library context."
        )


def _bootstrap_context_sql() -> str:
    return """
        with bootstrap_context as (
          select
            app.bootstrap_owners.account_id,
            library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
    """


def _bootstrap_context_ready_sql() -> str:
    return _bootstrap_context_sql() + " select 1 as bootstrap_context_ready from bootstrap_context;"


def _load_album_ratings_sql() -> str:
    return (
        _bootstrap_context_sql()
        + """
        select
          app.album_ratings.album_key,
          app.album_ratings.rating,
          app.album_ratings.provenance
        from app.album_ratings
        join bootstrap_context
          on app.album_ratings.account_id = bootstrap_context.account_id
         and app.album_ratings.library_id = bootstrap_context.library_id
        where app.album_ratings.album_key = any(%s::text[]);
    """
    )


def _load_account_album_ratings_sql() -> str:
    return """
        select album_key, rating, provenance
        from app.album_ratings
        where account_id = %s and library_id = %s and album_key = any(%s::text[]);
    """


def _save_album_rating_sql() -> str:
    return """
        insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
        select %s, album.library_id, album.album_key, %s::smallint, 'user'
        from library.local_albums album
        where album.library_id = %s and album.album_key = %s
        on conflict (account_id, library_id, album_key) do update
          set rating = excluded.rating, provenance = excluded.provenance, updated_at = now()
        returning 1;
    """


def _load_album_disc_ratings_sql() -> str:
    return (
        _bootstrap_context_sql()
        + """
        select
          app.album_disc_ratings.album_key,
          app.album_disc_ratings.disc_key,
          app.album_disc_ratings.rating
        from app.album_disc_ratings
        join bootstrap_context
          on app.album_disc_ratings.account_id = bootstrap_context.account_id
         and app.album_disc_ratings.library_id = bootstrap_context.library_id
        where app.album_disc_ratings.album_key = any(%s::text[])
        order by app.album_disc_ratings.album_key, app.album_disc_ratings.disc_key;
    """
    )


def valid_tag_rating_sql(value: str) -> str:
    return f"""
        case
          when jsonb_typeof({value}) = 'number'
           and ({value} #>> '{{}}') ~ '^[0-9]+$'
           and ({value} #>> '{{}}')::numeric between 1 and 10
            then ({value} #>> '{{}}')::smallint
        end
    """


def _seed_missing_album_disc_ratings_sql() -> str:
    return (
        _bootstrap_context_sql()
        + """
        , candidates as (
          select candidate.album_key, candidate.disc_key, candidate.rating
          from unnest(%s::text[], %s::text[], %s::smallint[])
            as candidate(album_key, disc_key, rating)
        ),
        eligible as (
          select
            bootstrap_context.account_id,
            bootstrap_context.library_id,
            library.local_albums.album_key,
            candidates.disc_key,
            candidates.rating
          from candidates
          cross join bootstrap_context
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and library.local_albums.album_key = candidates.album_key
        ),
        inserted as (
          insert into app.album_disc_ratings (
            account_id,
            library_id,
            album_key,
            disc_key,
            rating,
            provenance,
            metadata
          )
          select
            eligible.account_id,
            eligible.library_id,
            eligible.album_key,
            eligible.disc_key,
            eligible.rating,
            %s::text,
            jsonb_build_object('source', %s::text)
          from eligible
          on conflict (account_id, library_id, album_key, disc_key) do update
            set rating = excluded.rating, updated_at = now()
            -- A rating that came from the file tag follows the tag; one set or cleared in the app never does.
            where app.album_disc_ratings.provenance = 'file_tag_scan' and excluded.provenance = 'file_tag_scan'
              and app.album_disc_ratings.rating is distinct from excluded.rating
          returning 1
        )
        select
          (select count(*) from inserted)::integer as created,
          (
            (select count(*) from eligible)
            - (select count(*) from inserted)
          )::integer as authority_skipped,
          (
            (select count(*) from candidates)
            - (select count(*) from eligible)
          )::integer as failed;
    """
    )


def _seed_missing_album_ratings_sql() -> str:
    return (
        _bootstrap_context_sql()
        + """
        , candidates as (
          select candidate.album_key, candidate.rating
          from unnest(%s::text[], %s::smallint[]) as candidate(album_key, rating)
        ),
        eligible as (
          select
            bootstrap_context.account_id,
            bootstrap_context.library_id,
            library.local_albums.album_key,
            candidates.rating
          from candidates
          cross join bootstrap_context
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and library.local_albums.album_key = candidates.album_key
        ),
        inserted as (
          insert into app.album_ratings (
            account_id,
            library_id,
            album_key,
            rating,
            provenance,
            metadata
          )
          select
            eligible.account_id,
            eligible.library_id,
            eligible.album_key,
            eligible.rating,
            %s::text,
            jsonb_build_object('source', %s::text)
          from eligible
          on conflict (account_id, library_id, album_key) do update
            set rating = excluded.rating, updated_at = now()
            -- A rating that came from the file tag follows the tag; one set or cleared in the app never does.
            where app.album_ratings.provenance = 'file_tag_scan' and excluded.provenance = 'file_tag_scan'
              and app.album_ratings.rating is distinct from excluded.rating
          returning 1
        )
        select
          (select count(*) from inserted)::integer as created,
          (
            (select count(*) from eligible)
            - (select count(*) from inserted)
          )::integer as authority_skipped,
          (
            (select count(*) from candidates)
            - (select count(*) from eligible)
          )::integer as failed;
    """
    )
