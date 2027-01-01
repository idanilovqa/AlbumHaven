"""Which online provider a downloaded cover file came from (owner 2026-11-17).

A cover the save downloads becomes an ordinary album file. Its provider is recorded per file, so Album
Details can still show the provider badge when the album page setting "Display provider badge for local
covers" is on. The badge links to the provider's page for that album when the provider gave one (owner
2026-12-05); a cover recorded before that takes the page from the candidate it was downloaded from while that
candidate is still stored. Reads are bounded to one open album's selected covers (at most three files).
"""
from __future__ import annotations

import re
from typing import Mapping
from uuid import UUID

from music_app.services.postgres_connections import pooled_connection


def _database_url(config: Mapping[str, object]) -> str:
    return str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")


_ALBUM_URL = re.compile(r"https?://\S+", re.IGNORECASE)


def _album_page_url(value: object) -> str | None:
    """The provider's album page as given, if it is an http(s) link that fits the column."""
    url = str(value or "").strip()
    return url if _ALBUM_URL.fullmatch(url) and len(url) <= 2048 else None


def record_local_cover_provenance(
    config: Mapping[str, object], *, library_id: int, provenance: Mapping[str, Mapping[str, object]],
    connect=None,
) -> None:
    """Remember the provider of each file this save downloaded; a later download of the same path wins."""
    rows = []
    for path, item in provenance.items():
        source = str(item.get("source") or "").strip()
        if not path or not source:
            continue
        try:
            lookup_task_id = str(UUID(str(item.get("lookup_task_id") or "")))
        except ValueError:
            lookup_task_id = None
        rows.append((
            library_id, str(path), source, str(item.get("source_label") or "")[:120],
            lookup_task_id, str(item.get("candidate_id") or "")[:256] or None,
            _album_page_url(item.get("album_url")), str(item.get("edition") or "")[:120] or None,
        ))
    if not rows:
        return
    with (connect or pooled_connection)(_database_url(config)) as connection:
        for row in rows:
            connection.execute(
                """/* local_cover_provenance_record */
                insert into library.local_cover_provenance
                    (library_id, path, source, source_label, lookup_task_id, candidate_id, album_url, edition)
                values (%s, %s, %s, %s, %s, %s, %s, %s)
                on conflict (library_id, path) do update set
                    source = excluded.source, source_label = excluded.source_label,
                    lookup_task_id = excluded.lookup_task_id, candidate_id = excluded.candidate_id,
                    album_url = excluded.album_url, edition = excluded.edition, created_at = now()""",
                row,
            )


def load_local_cover_sources(
    config: Mapping[str, object], *, library_id: int, paths: list[str], album_id: int | None = None, connect=None,
) -> dict[str, dict[str, str]]:
    """Provider of each given file that a save downloaded: {path: {source, source_label[, album_url][, edition]}}.

    A file saved before its album page was recorded (0351) names the candidate it was downloaded from: that
    candidate's own album page, still held by the album's candidate snapshot or by its lookup task, is the
    page (COVER-BADGES-01). Both are read by key: the snapshot by album, the task by its unique key.
    """
    paths = [path for path in dict.fromkeys(str(path) for path in paths if path)][:3]
    if not paths:
        return {}
    with (connect or pooled_connection)(_database_url(config)) as connection:
        rows = connection.execute(
            """/* local_cover_provenance_load */
            select provenance.path, provenance.source, provenance.source_label, provenance.edition,
                   coalesce(provenance.album_url, (
                       select candidate ->> 'album_url'
                       from (
                           select snapshot.candidates
                           from library.local_album_cover_candidate_snapshots as snapshot
                           where snapshot.album_id = %s and snapshot.search_generation = provenance.lookup_task_id
                           union all
                           select coalesce(task.metadata -> 'source_payload' -> 'possible_matches',
                                           task.provider_payload -> 'possible_matches')
                           from ops.cover_lookup_tasks as task
                           where task.task_key = replace(provenance.lookup_task_id::text, '-', '')
                             and task.library_id = provenance.library_id
                       ) as recorded(candidates)
                       cross join lateral jsonb_array_elements(
                           case when jsonb_typeof(recorded.candidates) = 'array'
                                then recorded.candidates else '[]'::jsonb end
                       ) as candidate
                       where candidate ->> 'id' = provenance.candidate_id
                         and coalesce(candidate ->> 'album_url', '') <> ''
                       limit 1
                   )) as album_url
            from library.local_cover_provenance as provenance
            where provenance.library_id = %s and provenance.path = any(%s)""",
            (album_id, library_id, paths),
        ).fetchall()
    sources = {}
    for row in rows:
        album_url = _album_page_url(row.get("album_url"))
        sources[str(row["path"])] = {
            "source": str(row["source"]), "source_label": str(row["source_label"] or ""),
            **({"album_url": album_url} if album_url else {}),
            **({"edition": str(row["edition"])} if row.get("edition") else {}),
        }
    return sources


def attach_local_cover_sources(
    config: Mapping[str, object], album: dict[str, object], *, library_id: object, remote_read_allowed: bool,
    load_selection=None, load_sources=None,
) -> dict[str, object]:
    """Add each downloaded local cover's provider (and album page, when known) to Album Details' cover slots.

    Only for actors who may see online covers, like the save response's provenance.
    """
    slots = album.get("selected_covers")
    album_id = album.get("selected_covers_album_id")
    if (not remote_read_allowed or album.get("selected_covers_loaded") is not True or not isinstance(slots, list)
            or not any(isinstance(slot, dict) and slot.get("kind") == "local" for slot in slots)
            or type(album_id) is not int or type(library_id) is not int):
        return album
    if load_selection is None:
        from music_app.services.cache import load_cover_selections_for_config

        def load_selection(album_ids):
            return load_cover_selections_for_config(dict(config), album_ids)
    selection = (load_selection({album_id}) or {}).get(album_id) or {}
    paths = {
        str(item.get("selection_id")): str(item.get("path") or "")
        for item in selection.get("selected_covers", [])
        if item.get("kind") == "local"
    }
    sources = (load_sources or load_local_cover_sources)(
        config, library_id=library_id, paths=list(paths.values()), album_id=album_id,
    )
    for slot in slots:
        if isinstance(slot, dict) and slot.get("kind") == "local":
            source = sources.get(paths.get(str(slot.get("selection_id")), ""))
            if source:
                slot.update(source)
    return album
