"""The album titles a user set in Edit Tags (migration 0494), and their one reader: the title-typo rule.

An Edit Tags save that changes a file's album title records the new title, with its album artist and edition, in
the save's own transaction. A build that persists albums reads the rows of the titles it is building, once, and
holds them for that build: ``join_title_typos`` leaves an album whose title is among them apart from a title one
letter away. Nothing here reads a tag as a choice; only the save writes.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from music_app.services.album_title_typos import TitleIdentity, titles_set_by_user

_LIBRARY_SQL = """(
  select libraries.id from app.bootstrap_owners as owners
  join library.libraries as libraries
    on libraries.owner_account_id = owners.account_id and libraries.name = 'Local Library'
   and libraries.library_kind = 'local'
  where owners.owner_key = 'local-bootstrap-owner' limit 1)"""

_RECORD_SQL = f"""
    insert into library.user_titled_albums (library_id, title_key, artist_key, edition_key, account_id)
    select library.id, titled.title_key, titled.artist_key, titled.edition_key, %(account_id)s
    from {_LIBRARY_SQL} as library(id),
         unnest(%(titles)s::text[], %(artists)s::text[], %(editions)s::text[])
           as titled(title_key, artist_key, edition_key)
    on conflict (library_id, title_key, artist_key, edition_key)
    do update set set_at = now(), account_id = excluded.account_id
"""

# One keyed read: the primary key leads with (library_id, title_key).
_READ_SQL = f"""
    select titled.artist_key, titled.title_key, titled.edition_key
    from library.user_titled_albums as titled
    where titled.library_id = {_LIBRARY_SQL} and titled.title_key = any(%(titles)s::text[])
"""


def title_identity(entry: Mapping[str, object]) -> TitleIdentity:
    """The builder's own folding of a file's album artist, album title and edition."""
    from music_app.services.library import _album_bucket_metadata, _normalize_artist_key

    title, edition = _album_bucket_metadata(entry.get("album"), entry.get("edition"))
    return _normalize_artist_key(entry.get("album_artist") or entry.get("artist")), title, edition


def record_titles_set_by_a_save(
    connection: Any, previous: Mapping[str, Mapping[str, object]], updated: Mapping[str, Mapping[str, object]],
    *, account_id: int | None,
) -> int:
    """Records the album title of each file whose title this save changed. Returns the titles recorded."""
    titles = sorted({
        identity for path, entry in updated.items()
        if (identity := title_identity(entry))[1] and identity[1] != title_identity(previous.get(path) or {})[1]})
    if titles:
        connection.execute(_RECORD_SQL, {
            "account_id": account_id, "artists": [artist for artist, _title, _edition in titles],
            "titles": [title for _artist, title, _edition in titles],
            "editions": [edition for _artist, _title, edition in titles]})
    return len(titles)


@contextmanager
def titles_set_by_user_for_build(connection: Any, entries: Iterable[Mapping[str, object]]) -> Iterator[None]:
    """Holds, for the build inside it, which of these files' album titles a user set."""
    titles = sorted({title for entry in entries if (title := title_identity(entry)[1])})
    rows = connection.execute(_READ_SQL, {"titles": titles}).fetchall() if titles else ()
    found = frozenset(
        tuple(str(value) for value in (
            (row["artist_key"], row["title_key"], row["edition_key"]) if isinstance(row, Mapping) else row[:3]))
        for row in rows)
    token = titles_set_by_user.set(found)
    try:
        yield
    finally:
        titles_set_by_user.reset(token)
