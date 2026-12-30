"""What was read free of charge about covers, for another database of the same library: the archive's list of a release's
front covers, the other recordings a release group could be mistaken for, and the pictures looked at, with their signatures.
An album is known by its key, a release by its MusicBrainz id, never by a row's id. With them no picture is downloaded only to
be compared again. No cover, artbox or album's state changes, and nothing is asked."""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import datetime

from music_app.services.cover_judgment_postgres import _OF_ALBUM, _PAGE, _url
from music_app.services.postgres_connections import pooled_connection

_FIRST = "00000000-0000-0000-0000-000000000000"
# Each page begins after the last row's key: the columns named ``after_1`` and so on, which stay out of the file.
_EXPORTS = {
    "archive_fronts": ("""
        select entity, mbid::text as mbid, fronts, looked_at, entity as after_1, mbid::text as after_2
        from integration.cover_art_archive_fronts where (entity, mbid) > (%(after_1)s, %(after_2)s::uuid)
        order by entity, mbid limit %(limit)s""", ("", _FIRST)),
    "other_recordings": ("""
        select release_group_mbid::text as release_group_mbid, others, looked_at, release_group_mbid::text as after_1
        from integration.release_group_namesakes where release_group_mbid > %(after_1)s::uuid
        order by release_group_mbid limit %(limit)s""", (_FIRST,)),
    # One that was gone is tried again after a month here; there it is tried once.
    "release_picture": (f"""
        select albums.album_key, pictures.url, pictures.source, pictures.by_id, pictures.entity_id, pictures.album_url, pictures.width,
               pictures.height, pictures.signature, pictures.problem, pictures.only_compared, pictures.id as after_1
        from library.album_cover_pictures pictures {_OF_ALBUM.format("pictures")}
        {_PAGE.format("pictures").replace("%(after)s", "%(after_1)s and pictures.problem is distinct from 'gone'")}""", (0,)),
    # Which ones were added is this library's own.
    "edition_picture": (f"""
        select albums.album_key, pictures.url, pictures.thumbnail_url, pictures.source, pictures.found_by, pictures.year,
               pictures.edition, pictures.album_url, pictures.signature, pictures.problem, pictures.id as after_1
        from library.album_edition_pictures pictures {_OF_ALBUM.format("pictures")}
        {_PAGE.format("pictures").replace("%(after)s", "%(after_1)s")}""", (0,)),
}
FINDINGS = tuple(_EXPORTS)
# A page of rows in one statement. What was looked at later wins; a picture that is known already stays.
_IMPORTS = {
    "archive_fronts": """
        insert into integration.cover_art_archive_fronts as stored (entity, mbid, fronts, looked_at)
        select distinct on (entity, mbid) entity, mbid, fronts, looked_at
        from jsonb_to_recordset(%(rows)s::jsonb) as given(entity text, mbid uuid, fronts jsonb, looked_at timestamptz)
        order by entity, mbid, looked_at desc
        on conflict (entity, mbid) do update set fronts = excluded.fronts, looked_at = excluded.looked_at
        where stored.looked_at < excluded.looked_at""",
    "other_recordings": """
        insert into integration.release_group_namesakes as stored (release_group_mbid, others, looked_at)
        select distinct on (release_group_mbid) release_group_mbid, others, looked_at
        from jsonb_to_recordset(%(rows)s::jsonb) as given(release_group_mbid uuid, others jsonb, looked_at timestamptz)
        order by release_group_mbid, looked_at desc
        on conflict (release_group_mbid) do update set others = excluded.others, looked_at = excluded.looked_at
        where stored.looked_at < excluded.looked_at""",
    "release_picture": """
        insert into library.album_cover_pictures (
          library_id, album_key, url, source, by_id, entity_id, album_url, width, height, signature, problem, only_compared)
        select albums.library_id, albums.album_key, url, source, by_id, entity_id, album_url, width, height, signature, problem,
               only_compared
        from jsonb_to_recordset(%(rows)s::jsonb) as given(album_key text, url text, source text, by_id text, entity_id text,
          album_url text, width integer, height integer, signature text, problem text, only_compared boolean)
        join library.local_albums albums on albums.library_id = %(library_id)s and albums.album_key = given.album_key
        on conflict (library_id, album_key, md5(url)) do nothing""",
    "edition_picture": """
        insert into library.album_edition_pictures (
          library_id, album_key, url, thumbnail_url, source, found_by, year, edition, album_url, signature, problem)
        select albums.library_id, albums.album_key, url, thumbnail_url, source, found_by, year, edition, album_url, signature, problem
        from jsonb_to_recordset(%(rows)s::jsonb) as given(album_key text, url text, thumbnail_url text, source text, found_by text,
          year smallint, edition text, album_url text, signature text, problem text)
        join library.local_albums albums on albums.library_id = %(library_id)s and albums.album_key = given.album_key
        on conflict (library_id, album_key, md5(url)) do nothing""",
}


def export_cover_findings(config: Mapping[str, object], library_id: int, kind: str, *, after: Sequence[object] | None = None,
                          limit: int = 500) -> tuple[list[dict[str, object]], Sequence[object]]:
    """One page of a kind of ``FINDINGS``. The second value is where the next page begins."""
    statement, first = _EXPORTS[kind]
    after = first if after is None else after
    keys = {f"after_{number}": value for number, value in enumerate(after, 1)}
    with pooled_connection(_url(config)) as connection:
        rows = connection.execute(statement, {"library_id": library_id, "limit": limit, **keys}).fetchall()
    return ([{"kind": kind, **{name: value.isoformat() if isinstance(value, datetime) else value
                               for name, value in row.items() if name not in keys}} for row in rows],
            [rows[-1][name] for name in keys] if rows else after)


def import_cover_findings(config: Mapping[str, object], library_id: int, findings: Sequence[Mapping[str, object]]) -> int:
    """Stores a page of exported findings of any kinds and returns how many were new; a second time none is."""
    stored = 0
    with pooled_connection(_url(config)) as connection, connection.transaction():
        for kind, statement in _IMPORTS.items():
            rows = [finding for finding in findings if finding["kind"] == kind]
            if rows:
                stored += connection.execute(statement, {"library_id": library_id, "rows": json.dumps(rows)}).rowcount
    return stored
