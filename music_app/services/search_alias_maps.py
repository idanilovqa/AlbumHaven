"""The artist aliases a search needs, read by key (owner, 2026-12-04: "as for aleas by key - do it now").

A search used to load the library's whole alias map (about 19k names on the owner's library) and walk it in
Python. It now reads only:

* the alias and canonical names whose folded identity contains the query, through the 0341 trigram index, and
* the names of the artists its rows, family and chips show, through the 0341 equality index,

each with its whole family (the canonical's alias list and every alias's own entry), so the maps answer any
question about those names exactly as the whole map did. The maps grow in place as the search loads rows: every
caller holding them sees each addition. Names the search never shows are never read.

A bounded in-process cache (32,768 names, 256 queries) sits in front of these reads, keyed by the projection's publication: a name or query
answered once is served from memory until the next relation publication, so a warm request reads no aliases, as it
did when the whole map was cached. It holds answers per name, never the whole map.

The indexes hold Postgres' folding of the names; the application's own matchers keep the final say over the
candidates these reads return.
"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, MutableMapping
import re
import threading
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
          select entries.section, entries.entry_key, entries.payload,
            {_FOLDED_ENTRY_KEY_SQL} as folded_key,
            case
              when entries.section = 'alias_to_canonical' then entries.payload #>> '{{}}'
              else entries.entry_key
            end as canonical
          from library.local_relation_projection_entries entries
          join scope on entries.library_id = scope.library_id
          where entries.section in ('alias_to_canonical', 'canonical_to_aliases')
            and {match}
        ), families as materialized (
          -- Families and members are read by primary key, one probe per name. Joined to the names they follow
          -- from, the planner read every family or alias of the library (6k rows each) on each read (owner,
          -- 2026-12-09); against an array of the names it counted on ten of them and read a table of a few
          -- pages whole. "offset 0" keeps each probe a read of its own.
          select entries.section, entries.entry_key, entries.payload, entries.entry_key as canonical
          from scope
          cross join (select distinct matched.canonical from matched) wanted
          cross join lateral (
            select entry.section, entry.entry_key, entry.payload
            from library.local_relation_projection_entries entry
            where entry.library_id = scope.library_id
              and entry.section = 'canonical_to_aliases'
              and entry.entry_key = wanted.canonical
            offset 0
          ) entries
        ), family_members as materialized (
          select distinct families.canonical, member.name
          from families
          cross join lateral jsonb_array_elements_text(
            case when jsonb_typeof(families.payload) = 'array' then families.payload else '[]'::jsonb end
          ) as member(name)
        ), members as (
          select entries.section, entries.entry_key, entries.payload, family_members.canonical
          from scope
          cross join family_members
          cross join lateral (
            select entry.section, entry.entry_key, entry.payload
            from library.local_relation_projection_entries entry
            where entry.library_id = scope.library_id
              and entry.section = 'alias_to_canonical'
              and entry.entry_key = family_members.name
            offset 0
          ) entries
        )
        select section, entry_key, payload, folded_key, canonical from matched
        union select section, entry_key, payload, null, canonical from families
        union select section, entry_key, payload, null, canonical from members
        -- The publication these entries belong to: the cache keeps an answer only under its own publication.
        union all select 'publication', scope.library_id::text || ':' || (
          select state.last_publication_xid::text from library.local_relation_projection_state state
          where state.library_id = scope.library_id), null, null, null
        from scope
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


def _mapping(row: object) -> Mapping[str, object]:
    return row if isinstance(row, Mapping) else dict(row)


class _AliasAnswerCache:
    """Keyed alias answers of one relation publication: folded name -> its entry rows and families, and query
    patterns -> the rows they matched. Bounded LRU; a new publication empties it. Never the whole map."""

    # 32,768 names: one cold root gallery snapshot reads every name in its membership (about 19k alias names on the
    # owner's library) and must fit without evicting the warm entries. Memory bound: a name answered with a
    # two-member family holds about 1.2 KB (measured), so a full name table is about 40 MB; a name in a family of
    # n aliases holds n + 1 rows. Queries live in their own table, so names never evict them.
    def __init__(self, *, max_names: int = 32768, max_queries: int = 256) -> None:
        self._lock = threading.Lock()
        self._publication: str | None = None
        self._names: OrderedDict[str, tuple[Mapping[str, object], ...]] = OrderedDict()
        self._queries: OrderedDict[tuple[str, ...], tuple[Mapping[str, object], ...]] = OrderedDict()
        self._max_names = max_names
        self._max_queries = max_queries

    def _entries(self, publication: str, table: OrderedDict, key: object) -> object | None:
        if publication != self._publication:
            return None
        rows = table.get(key)
        if rows is not None:
            table.move_to_end(key)
        return rows

    def names(self, publication: str, folded_names: Iterable[str]) -> dict[str, tuple[Mapping[str, object], ...]]:
        with self._lock:
            found = {name: self._entries(publication, self._names, name) for name in folded_names}
        return {name: rows for name, rows in found.items() if rows is not None}

    def query(self, publication: str, patterns: tuple[str, ...]) -> tuple[Mapping[str, object], ...] | None:
        with self._lock:
            return self._entries(publication, self._queries, patterns)

    def _store(self, publication: str, table: OrderedDict, limit: int, answers: Mapping[object, tuple]) -> None:
        if publication != self._publication:
            self._publication = publication
            self._names.clear()
            self._queries.clear()
        for key, rows in answers.items():
            table[key] = rows
            table.move_to_end(key)
        while len(table) > limit:
            table.popitem(last=False)

    def store_names(self, publication: str, answers: Mapping[str, tuple[Mapping[str, object], ...]]) -> None:
        with self._lock:
            self._store(publication, self._names, self._max_names, answers)

    def store_query(self, publication: str, patterns: tuple[str, ...], rows: tuple[Mapping[str, object], ...]) -> None:
        with self._lock:
            self._store(publication, self._queries, self._max_queries, {patterns: rows})

    def clear(self) -> None:
        with self._lock:
            self._publication = None
            self._names.clear()
            self._queries.clear()


ANSWER_CACHE = _AliasAnswerCache()


def _answers_by_name(rows: Iterable[Mapping[str, object]], folded_names: Iterable[str]) -> dict[str, tuple]:
    """Each asked folded name's rows: the entries whose folded key is that name, and their families."""
    matched: dict[str, list[Mapping[str, object]]] = {name: [] for name in folded_names}
    by_canonical: dict[str, list[Mapping[str, object]]] = {}
    for row in rows:
        if row.get("folded_key") is not None:
            matched.setdefault(str(row["folded_key"]), []).append(row)
        by_canonical.setdefault(str(row.get("canonical") or ""), []).append(row)
    answers = {}
    for name, entries in matched.items():
        canonicals = {str(row.get("canonical") or "") for row in entries}
        answers[name] = tuple(entries) + tuple(
            row for canonical in sorted(canonicals) for row in by_canonical.get(canonical, ())
            if row.get("folded_key") is None
        )
    return answers


class KeyedAliasMaps:
    """Alias maps that hold only the names a search asked for, and grow when it asks for more.

    With ``publication`` (the relation projection's last publication, read in the request's own status query),
    answers come from ``ANSWER_CACHE`` first and only misses are read."""

    def __init__(self, connection: Any, *, publication: str | None = None) -> None:
        self._connection = connection
        self._publication = publication or None
        self.alias_to_canonical: dict[str, object] = {}
        self.canonical_to_aliases: dict[str, object] = {}
        self._asked: set[str] = set()
        self.reads = 0

    def _read(self, *, patterns: list[str], folded_names: list[str]) -> tuple[list[Mapping[str, object]], bool]:
        """The entries asked for, and whether they belong to this request's publication (cacheable)."""
        self.reads += 1
        rows = [_mapping(row) for row in self._connection.execute(
            _keyed_alias_entries_sql(by_pattern=bool(patterns)),
            {"patterns": patterns, "folded_names": folded_names},
        ).fetchall()]
        publication = next((row.get("entry_key") for row in rows if row.get("section") == "publication"), None)
        entries = [row for row in rows if row.get("section") != "publication"]
        _merge_rows(entries, self.alias_to_canonical, self.canonical_to_aliases)
        return entries, self._publication is not None and publication == self._publication

    def include_query(self, query: str) -> None:
        """Every alias or canonical name the query can match, with its family."""
        patterns = _query_patterns(query)
        if not patterns:
            return
        key = tuple(patterns)
        if self._publication is not None:
            cached = ANSWER_CACHE.query(self._publication, key)
            if cached is not None:
                _merge_rows(cached, self.alias_to_canonical, self.canonical_to_aliases)
                return
        rows, cacheable = self._read(patterns=patterns, folded_names=[])
        if cacheable:
            ANSWER_CACHE.store_query(self._publication, key, tuple(rows))

    def include_names(self, names: Iterable[object]) -> None:
        """These names' entries, with their families. A name already asked for is not read again."""
        wanted = sorted({folded for name in names for folded in _folded_variants(name)} - self._asked)
        if not wanted:
            return
        self._asked.update(wanted)
        if self._publication is not None:
            cached = ANSWER_CACHE.names(self._publication, wanted)
            for rows in cached.values():
                _merge_rows(rows, self.alias_to_canonical, self.canonical_to_aliases)
            wanted = [name for name in wanted if name not in cached]
            if not wanted:
                return
        rows, cacheable = self._read(patterns=[], folded_names=wanted)
        if cacheable:
            ANSWER_CACHE.store_names(self._publication, _answers_by_name(rows, wanted))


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
