"""The artist aliases a search needs, read by key (owner, 2026-12-04: "as for aleas by key - do it now").

A search used to load the library's whole alias map (about 19k names on the owner's library) and walk it in
Python. It now reads only:

* the alias and canonical names whose folded identity contains the query, through the 0341 trigram index, and
* the names of the artists its rows, family and chips show, through the 0341 equality index,

each with its whole family (the canonical's alias list and every alias's own entry), so the maps answer any
question about those names exactly as the whole map did. The maps grow in place as the search loads rows: every
caller holding them sees each addition. Names the search never shows are never read.

The indexes hold Postgres' folding of the names; the application's own matchers keep the final say over the
candidates these reads return.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, MutableMapping
import re
import unicodedata
from typing import Any

_ALIAS_SECTIONS = ("alias_to_canonical", "canonical_to_aliases")

# The 0341 indexes' expression: whitespace runs collapsed, then library.fold_search_accents.
_FOLDED_ENTRY_KEY_SQL = (
    "library.fold_search_accents(pg_catalog.regexp_replace(entries.entry_key, '\\s+', ' ', 'g'))"
)

_LOCAL_LIBRARY_ID_SQL = """
    select libraries.id
    from app.bootstrap_owners owners
    join library.libraries libraries
      on libraries.owner_account_id = owners.account_id
     and libraries.name = 'Local Library'
     and libraries.library_kind = 'local'
    where owners.owner_key = 'local-bootstrap-owner'
    limit 1
"""


def _keyed_alias_entries_sql(*, by_pattern: bool) -> str:
    match = (
        f"({_FOLDED_ENTRY_KEY_SQL} like any(%(patterns)s::text[])"
        f" or {_FOLDED_ENTRY_KEY_SQL} = any(%(folded_names)s::text[]))"
        if by_pattern
        else f"{_FOLDED_ENTRY_KEY_SQL} = any(%(folded_names)s::text[])"
    )
    return f"""
        /* search_alias_maps */
        with scope as materialized (select ({_LOCAL_LIBRARY_ID_SQL}) as library_id),
        matched as materialized (
          select entries.section, entries.entry_key, entries.payload
          from library.local_relation_projection_entries entries
          join scope on entries.library_id = scope.library_id
          where entries.section in ('alias_to_canonical', 'canonical_to_aliases')
            and {match}
        ), canonicals as (
          select distinct case
            when matched.section = 'alias_to_canonical' then matched.payload #>> '{{}}'
            else matched.entry_key
          end as canonical
          from matched
        ), families as materialized (
          select entries.section, entries.entry_key, entries.payload
          from canonicals
          join scope on true
          join library.local_relation_projection_entries entries
            on entries.library_id = scope.library_id
           and entries.section = 'canonical_to_aliases'
           and entries.entry_key = canonicals.canonical
        ), members as (
          select entries.section, entries.entry_key, entries.payload
          from families
          cross join lateral jsonb_array_elements_text(
            case when jsonb_typeof(families.payload) = 'array' then families.payload else '[]'::jsonb end
          ) as member(name)
          join scope on true
          join library.local_relation_projection_entries entries
            on entries.library_id = scope.library_id
           and entries.section = 'alias_to_canonical'
           and entries.entry_key = member.name
        )
        select section, entry_key, payload from matched
        union select section, entry_key, payload from families
        union select section, entry_key, payload from members
    """


_LATIN_COMBINING_MARKS = re.compile(r"([a-z])[̀-ͯ]+")


def _fold_accents(text: str) -> str:
    if text.isascii():
        return text
    decomposed = unicodedata.normalize("NFD", text)
    return unicodedata.normalize("NFC", _LATIN_COMBINING_MARKS.sub(r"\1", decomposed))


def _folded_variants(value: object) -> set[str]:
    """The folded identities the 0341 indexes may hold for ``value``: Postgres folds case with lower()
    before version 18 and casefold() from 18 on, so both are asked for."""
    collapsed = " ".join(str(value or "").split())
    if not collapsed:
        return set()
    return {_fold_accents(collapsed.lower()), _fold_accents(collapsed.casefold())}


def _query_patterns(query: str) -> list[str]:
    """LIKE patterns over the folded names that match at least every name a search matcher can match.

    A query with LIKE wildcards keeps them (one search matcher applies the query as a LIKE pattern, the others
    as a literal substring, which the wildcard pattern also matches); any other query matches literally."""
    text = str(query or "")
    wildcards = "%" in text or "_" in text
    patterns = set()
    for folded in _folded_variants(text):
        if wildcards:
            patterns.add(f"%{folded}%")
        else:
            patterns.add("%" + folded.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    return sorted(patterns)


def _merge_rows(
    rows: Iterable[object],
    alias_to_canonical: MutableMapping[str, object],
    canonical_to_aliases: MutableMapping[str, object],
) -> None:
    for row in rows:
        payload = row if isinstance(row, Mapping) else dict(row)
        section = str(payload.get("section") or "")
        key = str(payload.get("entry_key") or "")
        if not key:
            continue
        value = payload.get("payload")
        if section == "alias_to_canonical":
            alias_to_canonical[key] = value
        elif section == "canonical_to_aliases":
            canonical_to_aliases[key] = list(value or []) if isinstance(value, (list, tuple)) else value


class KeyedAliasMaps:
    """Alias maps that hold only the names a search asked for, and grow when it asks for more."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection
        self.alias_to_canonical: dict[str, object] = {}
        self.canonical_to_aliases: dict[str, object] = {}
        self._asked: set[str] = set()
        self.reads = 0

    def _read(self, *, patterns: list[str], folded_names: list[str]) -> None:
        self.reads += 1
        rows = self._connection.execute(
            _keyed_alias_entries_sql(by_pattern=bool(patterns)),
            {"patterns": patterns, "folded_names": folded_names},
        ).fetchall()
        _merge_rows(rows, self.alias_to_canonical, self.canonical_to_aliases)

    def include_query(self, query: str) -> None:
        """Every alias or canonical name the query can match, with its family."""
        patterns = _query_patterns(query)
        if patterns:
            self._read(patterns=patterns, folded_names=[])

    def include_names(self, names: Iterable[object]) -> None:
        """These names' entries, with their families. A name already asked for is not read again."""
        wanted = sorted({folded for name in names for folded in _folded_variants(name)} - self._asked)
        if not wanted:
            return
        self._asked.update(wanted)
        self._read(patterns=[], folded_names=wanted)


def include_alias_names(relation_alias_maps: Mapping[str, object] | None, names: Iterable[object]) -> None:
    """Make keyed alias maps hold ``names``; whole maps already do."""
    include: Callable[[Iterable[object]], None] | None = (relation_alias_maps or {}).get("include_names")
    if callable(include):
        include(names)


def row_artist_names(rows: Iterable[object]) -> set[str]:
    """The artist names canonicalization reads from browse rows: each row's artist and its featured credits."""
    import json

    names: set[str] = set()
    for row in rows or []:
        payload = row if isinstance(row, Mapping) else getattr(row, "_asdict", lambda: {})()
        if not isinstance(payload, Mapping):
            continue
        for field in ("artist_name", "album_artist", "canonical_artist_name"):
            if name := str(payload.get(field) or "").strip():
                names.add(name)
        featured = payload.get("album_featured_artists")
        if isinstance(featured, str):
            try:
                featured = json.loads(featured)
            except (TypeError, ValueError):
                featured = None
        for credit in featured if isinstance(featured, list) else []:
            if isinstance(credit, Mapping) and (name := str(credit.get("artist_name") or "").strip()):
                names.add(name)
    return names
