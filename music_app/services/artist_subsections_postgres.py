"""An artist's custom subsections inside the fixed album sections (MusicBrainz Delivery 6, migration 0601).

One layout per library and artist, shared by everyone who browses it. A layout is
``{"artist_id", "revision", "sections": [{"id", "parent", "name"}], "albums": {release_key: section id}}``: an
album's place inside a subsection is not stored (it follows the release order), and an assignment whose album now
belongs to another fixed section is kept and left for the user to decide.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _row_mapping, _transaction
from music_app.services.postgres_connections import pooled_connection

# The fixed sections an album can be in, as 0601's check lists them. "Unknown type" takes no subsections.
PARENT_SECTIONS = frozenset({
    "studio_ep", "live", "compilation", "boxset", "split", "demo", "single", "soundtrack", "remix", "dj_mix",
    "mixtape_street", "spokenword", "interview", "audiobook", "broadcast", "other",
})

_LAYOUT_SQL = _active_library_cte() + """
    select artists.artist_key, artists.id as artist_id, coalesce(layouts.revision, 0) as revision,
           coalesce((select jsonb_agg(jsonb_build_object(
                              'id', sections.id, 'parent', sections.parent_section, 'name', sections.name)
                              order by sections.id)
                     from library.artist_subsections sections
                     where sections.library_id = artists.library_id and sections.local_artist_id = artists.id),
                    '[]'::jsonb) as sections,
           coalesce((select jsonb_object_agg(placed.release_key, placed.subsection_id)
                     from library.artist_subsection_albums placed
                     where placed.library_id = artists.library_id and placed.local_artist_id = artists.id),
                    '{}'::jsonb) as albums
    from active_library
    join library.local_artists artists on artists.library_id = active_library.library_id
    left join library.artist_section_layouts layouts
      on layouts.library_id = artists.library_id and layouts.local_artist_id = artists.id
    where artists.artist_key = any(%(artist_keys)s::text[]) or artists.id = %(artist_id)s::bigint;
"""


class LayoutRejected(ValueError):
    """The save asks for something no layout may hold; the message is for the user. ``release_keys`` are the
    placements that caused it."""

    def __init__(self, message: str, release_keys: Sequence[str] = ()):
        super().__init__(message)
        self.release_keys = list(release_keys)


def _layout(row: Mapping[str, object]) -> dict[str, object]:
    return {field: row[field] for field in ("artist_id", "revision", "sections", "albums")}


def read_layouts(connection: Any, artist_keys: Sequence[str]) -> dict[str, dict[str, object]]:
    """The layouts of the named artists the library has, by artist key (revision 0 before an artist's first save)."""
    return {str(row["artist_key"]): _layout(row) for row in map(_row_mapping, connection.execute(
        _LAYOUT_SQL, {"artist_keys": list(artist_keys), "artist_id": None}).fetchall())}


def read_layout(connection: Any, *, artist_id: int) -> dict[str, object]:
    """The layout of an artist known to exist."""
    return _layout(_row_mapping(connection.execute(
        _LAYOUT_SQL, {"artist_keys": [], "artist_id": artist_id}).fetchone()))


# The artist's layout row, made on the first save, locked: saves of one artist run one after another.
_LOCK_SQL = (
    _active_library_cte() + """
    insert into library.artist_section_layouts (library_id, local_artist_id)
    select artists.library_id, artists.id
    from active_library
    join library.local_artists artists
      on artists.library_id = active_library.library_id and artists.id = %(artist_id)s
    on conflict (library_id, local_artist_id) do nothing;
""",
    _active_library_cte() + """
    select layouts.library_id, layouts.revision
    from active_library
    join library.artist_section_layouts layouts on layouts.library_id = active_library.library_id
     and layouts.local_artist_id = %(artist_id)s
    for update of layouts;
""")
_REMOVE_SECTIONS_SQL = """
    delete from library.artist_subsections
    where library_id = %(library_id)s and local_artist_id = %(artist_id)s and not (id = any(%(kept)s::bigint[]));
"""
# Runs twice for one save, first with names no user can give, so two sections may swap names.
_RENAME_SQL = """
    update library.artist_subsections sections set name = named.name, updated_at = now()
    from unnest(%(ids)s::bigint[], %(names)s::text[]) named(id, name)
    where sections.library_id = %(library_id)s and sections.local_artist_id = %(artist_id)s
      and sections.id = named.id and sections.name <> named.name;
"""
_ADD_SECTIONS_SQL = """
    insert into library.artist_subsections (library_id, local_artist_id, parent_section, name, created_by)
    select %(library_id)s, %(artist_id)s, added.parent, added.name, %(account_id)s
    from unnest(%(parents)s::text[], %(names)s::text[]) with ordinality added(parent, name, place)
    order by added.place
    returning id, parent_section, name;
"""
# The placements this save names that no album of the subsection's fixed section backs: an album never moves across
# fixed sections, whatever the client sent. The types are named by the keys themselves too: by the join alone the
# planner may read every album's type.
_MISPLACED_SQL = """
    select placed.release_key
    from unnest(%(release_keys)s::text[], %(section_ids)s::bigint[]) placed(release_key, section_id)
    left join library.artist_subsections sections
      on sections.id = placed.section_id and sections.library_id = %(library_id)s
     and sections.local_artist_id = %(artist_id)s
    where not exists (
      select 1 from library.local_album_types types
      where types.library_id = %(library_id)s and types.release_key = any(%(release_keys)s::text[])
        and types.release_key = placed.release_key
        and types.parent_section = sections.parent_section);
"""
_PLACE_SQL = """
    insert into library.artist_subsection_albums as stored
      (library_id, local_artist_id, release_key, subsection_id, assigned_by)
    select %(library_id)s, %(artist_id)s, placed.release_key, placed.section_id, %(account_id)s
    from unnest(%(release_keys)s::text[], %(section_ids)s::bigint[]) placed(release_key, section_id)
    on conflict (library_id, local_artist_id, release_key) do update
      set subsection_id = excluded.subsection_id, assigned_by = excluded.assigned_by, assigned_at = now()
      where stored.subsection_id <> excluded.subsection_id;
"""
_UNPLACE_SQL = """
    delete from library.artist_subsection_albums
    where library_id = %(library_id)s and local_artist_id = %(artist_id)s and release_key = any(%(release_keys)s::text[]);
"""
_ADVANCE_SQL = """
    update library.artist_section_layouts set revision = revision + 1, updated_by = %(account_id)s, updated_at = now()
    where library_id = %(library_id)s and local_artist_id = %(artist_id)s;
"""


def save_layout(config: Mapping[str, object], *, artist_id: int, revision: int, sections: list[Mapping[str, object]],
                albums: Mapping[str, int | str | None], account_id: int,
                connect: Callable[[str], Any] | None = None) -> tuple[bool, dict[str, object] | None]:
    """Save the artist's whole list of subsections and the placements that changed, all or none.

    ``sections`` are ``{"id", "parent", "name"}``; a new one's id is any text of the client's. ``albums`` maps a
    release key to a section id of that list, or None for no subsection. Returns (saved, the stored layout): not
    saved when the layout has another revision than ``revision``, and (False, None) for no such artist."""
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    params = {"artist_id": artist_id, "account_id": account_id}
    with (connect or pooled_connection)(database_url) as connection:
        with _transaction(connection):
            make_row, lock_row = _LOCK_SQL
            connection.execute(make_row, params)
            layout = _row_mapping(connection.execute(lock_row, params).fetchone())
            if not layout:
                return False, None
            if int(layout["revision"]) != revision:
                return False, read_layout(connection, artist_id=artist_id)
            params["library_id"] = layout["library_id"]
            stored = {row["id"]: row for row in read_layout(connection, artist_id=artist_id)["sections"]}
            kept = [section for section in sections if isinstance(section["id"], int)]
            if any(section["id"] not in stored or stored[section["id"]]["parent"] != section["parent"]
                   for section in kept):
                raise LayoutRejected("A subsection stays in its own section.")
            connection.execute(_REMOVE_SECTIONS_SQL, {**params, "kept": [section["id"] for section in kept]})
            renamed = [section for section in kept if section["name"] != stored[section["id"]]["name"]]
            for names in ([f"\u2060{section['id']}" for section in renamed], [section["name"] for section in renamed]):
                if renamed:
                    connection.execute(_RENAME_SQL, {**params, "ids": [section["id"] for section in renamed],
                                                     "names": names})
            ids = {section["id"]: section["id"] for section in kept}
            if added := [section for section in sections if section["id"] not in ids]:
                new_ids = {(row["parent_section"], row["name"]): row["id"] for row in map(_row_mapping, connection.execute(
                    _ADD_SECTIONS_SQL, {**params, "parents": [section["parent"] for section in added],
                                        "names": [section["name"] for section in added]}).fetchall())}
                ids.update({section["id"]: new_ids[section["parent"], section["name"]] for section in added})
            unplaced = [key for key, section in albums.items() if section is None]
            placed = {key: ids[section] for key, section in albums.items() if section is not None}
            if unplaced:
                connection.execute(_UNPLACE_SQL, {**params, "release_keys": unplaced})
            if placed:
                placements = {**params, "release_keys": list(placed), "section_ids": list(placed.values())}
                if misplaced := connection.execute(_MISPLACED_SQL, placements).fetchall():
                    raise LayoutRejected("An album can only join a subsection of its own section.",
                                         [_row_mapping(row)["release_key"] for row in misplaced])
                connection.execute(_PLACE_SQL, placements)
            connection.execute(_ADVANCE_SQL, params)
            return True, read_layout(connection, artist_id=artist_id)
