"""Publish relation changes from indexed album facts, without a library snapshot."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from time import perf_counter

from music_app.services import foreground_requests
from music_app.services.relation_projection_builder import (
    COMPATIBILITY_SEMANTICS_SQL, CURRENT_ALIAS_POLICY, LEGACY_ALIAS_POLICY,
    _album_facts, _display_choice, _is_va_name, _low_value_artist_key,
    _normalize_key, build_component_relation_views, build_postgres_relation_views, serialized_family_key,
)
from music_app.services.edit_tag_timings import persistence_stage
from music_app.services.keyset_pages import pages_by_key
from music_app.services.relation_projection_postgres import _first_row

_LIST_KEYS = {'artists': None, 'artists_sidebar': 'artist', 'sidebar_families': 'family'}
_MAP_KEYS = ('alias_to_canonical', 'canonical_to_aliases', 'family_to_artists', 'folder_related')
_CONTEXT = """
    select libraries.id as library_id,
      libraries.metadata #> '{scan_cache,relation_projection}' as metadata,
      libraries.metadata #>> '{scan_cache,relations_last_built}' as relations_last_built,
      libraries.metadata ->> 'inventory_mutation_revision' as inventory_mutation_revision,
      libraries.metadata -> 'relation_compatibility_backfill' as compatibility_backfill,
      state.builder_version as normalized_builder_version,
      state.source_fingerprint as normalized_source_fingerprint,
      state.last_publication_xid::text as normalized_publication_xid,
      gallery.generation as gallery_generation,
      gallery.last_invalidation_xid=pg_current_xact_id_if_assigned() as gallery_owned,
      compatibility.library_id is not null as compatibility_present,
      compatibility.legacy_semantics as compatibility_legacy_semantics,
      compatibility.current_semantics as compatibility_current_semantics,
      compatibility.source_fingerprint as compatibility_source_fingerprint,
      compatibility.relations_last_built as compatibility_relations_last_built,
      compatibility.pending_scan_receipt as compatibility_pending_scan_receipt,
      compatibility.pending_scan_xid::text as compatibility_pending_scan_transaction,
      compatibility.last_publication_xid::text as compatibility_publication_xid
    from app.bootstrap_owners owners
    join library.libraries on libraries.owner_account_id=owners.account_id
      and libraries.name='Local Library' and libraries.library_kind='local'
    left join library.local_relation_projection_state state on state.library_id=libraries.id
    left join library.gallery_projection_state gallery on gallery.library_id=libraries.id
    left join library.local_relation_compatibility_state compatibility on compatibility.library_id=libraries.id
    where owners.owner_key='local-bootstrap-owner'
"""
_COMPATIBILITY_FIELDS = ('legacy_semantics', 'current_semantics', 'source_fingerprint', 'relations_last_built',
                         'pending_scan_receipt', 'pending_scan_transaction', 'publication_xid')


def _jsonb(value):
    from music_app.services.relation_projection_postgres import _jsonb as adapt
    return adapt(value)


def _low_value(name):
    return _is_va_name(name) or _normalize_key(name) in {'', 'unknown artist', 'unknown'}


def _fact_records(rows, album_keys):
    grouped = defaultdict(list)
    for row in rows:
        grouped[int(row['album_id'])].append(dict(row))
    records = []
    for fact in _album_facts(rows):
        foreground_requests.give_way()
        names = set((fact.album_artist, *fact.artists)) - {''}
        connections = {
            prefix + key for name in names if not _low_value(name)
            for prefix, key in (('artist:', _normalize_key(name)), ('signature:', _low_value_artist_key(name)))
            if key
        }
        connections.update('container:' + serialized_family_key(location.library_root_id, location.relative_parts[:2])
                           for location in fact.locations)
        low_names = sorted(name for name in names if _low_value(name))
        records.append({
            'album_id': fact.album_id, 'album_key': album_keys[fact.album_id],
            'source_rows': sorted(grouped[fact.album_id], key=lambda row: json.dumps(row, sort_keys=True, default=str)),
            'connection_keys': sorted(connections),
            'low_value_keys': sorted({_normalize_key(name) for name in low_names}),
            'low_value_artists': [{'name': name, 'key': _normalize_key(name)} for name in low_names],
        })
    return records


def _view_entries(views):
    result = []
    for section, member in _LIST_KEYS.items():
        for value in views.get(section, []):
            foreground_requests.give_way()
            key = str(value if member is None else value[member])
            names = value.get('artists', []) if section == 'sidebar_families' else [key]
            result.append({'section': section, 'entry_key': key, 'payload': value, 'artist_names': sorted(set(names)),
                           'low_value_keys': sorted({_normalize_key(name) for name in names if _low_value(name)})})
    for section in _MAP_KEYS:
        for key, value in views.get(section, {}).items():
            foreground_requests.give_way()
            values = [value] if isinstance(value, str) else sorted(value) if isinstance(value, set) else list(value)
            names = values if section == 'family_to_artists' else [key] if section == 'folder_related' else [key, *values]
            result.append({'section': section, 'entry_key': key, 'payload': values if isinstance(value, set) else value,
                           'artist_names': sorted(set(names)),
                           'low_value_keys': sorted({_normalize_key(name) for name in [*names, *values] if _low_value(name)})})
    for entry in result:
        foreground_requests.give_way()
        entry['sort_key'] = str(entry['payload'].get('label') or entry['entry_key']).casefold() if entry['section'] == 'sidebar_families' else entry['entry_key'].casefold()
        if entry['section'] in {'family_to_artists', 'sidebar_families'}:
            family = json.loads(entry['entry_key'])
            entry['connection_keys'] = ['container:' + json.dumps(family[:3], ensure_ascii=False, separators=(',', ':'))]
            entry['artist_names'] = [name for name in entry['artist_names'] if not _low_value(name)]
        else:
            entry['connection_keys'] = sorted({'low:' + _normalize_key(name) for name in entry['artist_names'] if _low_value(name)})
    return result


def _upsert_facts(connection, library_id, records):
    connection.execute("""insert into library.local_relation_album_facts
        (library_id,album_id,album_key,source_rows,connection_keys,low_value_keys,low_value_artists)
        select %(library_id)s, album_id, album_key, source_rows, connection_keys, low_value_keys, low_value_artists
        from jsonb_to_recordset(%(rows)s::jsonb) as r(album_id bigint,album_key text,source_rows jsonb,
          connection_keys text[],low_value_keys text[],low_value_artists jsonb)
        on conflict (library_id,album_id) do update set album_key=excluded.album_key,
          source_rows=excluded.source_rows,connection_keys=excluded.connection_keys,
          low_value_keys=excluded.low_value_keys,low_value_artists=excluded.low_value_artists""",
        {'library_id': library_id, 'rows': _jsonb(records)})


def _entry_table(compatibility):
    return ('library.local_relation_compatibility_entries' if compatibility
            else 'library.local_relation_projection_entries')


def _holding_sql(columns, table, column, values, library_id, conditions=''):
    """Rows of ``table`` in library ``library_id`` whose array ``column`` holds any of ``values``, one GIN lookup
    per value. The lookup is a lateral the planner cannot flatten (``offset 0``) and tests the library without
    its btree (``library_id + 0``): a single ``&&`` test became a pass over every row of the library whenever
    the table had no statistics yet or the value list was long. A row holding two values comes back twice."""
    return f"""select held.* from unnest({values}) as wanted(value) cross join lateral (
          select {columns} from {table}
          where library_id + 0 = {library_id}{conditions} and {column} @> array[wanted.value] offset 0) held"""


def _entries_naming_sql(columns, table, sections=''):
    """Entries of library %s naming any of the names %s or holding any of the connection keys %s, each once
    (``_holding_sql``)."""
    searched = '(select {} from searched)'.format
    return f"""with searched as materialized (
          select %s::bigint as library_id, %s::text[] as names, %s::text[] as connections)
        select distinct on (section, entry_key) {columns} from (
          {_holding_sql('*', table, 'artist_names', searched('names'), searched('library_id'), sections)}
          union all
          {_holding_sql('*', table, 'connection_keys', searched('connections'), searched('library_id'), sections)}
        ) entry"""


def _upsert_entries(connection, library_id, entries, *, compatibility=False):
    connection.execute(f"""insert into {_entry_table(compatibility)}
        (library_id,section,entry_key,payload,sort_key,artist_names,connection_keys,low_value_keys)
        select %(library_id)s,section,entry_key,payload,sort_key,artist_names,connection_keys,low_value_keys
        from jsonb_to_recordset(%(rows)s::jsonb) as r(section text,entry_key text,payload jsonb,sort_key text,artist_names text[],connection_keys text[],low_value_keys text[])
        on conflict (library_id,section,entry_key) do update
          set payload=excluded.payload,sort_key=excluded.sort_key,artist_names=excluded.artist_names,connection_keys=excluded.connection_keys,low_value_keys=excluded.low_value_keys""",
        {'library_id': library_id, 'rows': _jsonb(entries)})


_FACT_COLUMNS = ('album_id bigint', 'album_key text', 'source_rows jsonb', 'connection_keys text[]',
                 'low_value_keys text[]', 'low_value_artists jsonb')
_ENTRY_COLUMNS = ('section text', 'entry_key text', 'payload jsonb', 'sort_key text', 'artist_names text[]',
                  'connection_keys text[]', 'low_value_keys text[]')


# A full publication reads and writes its tables in pages of at most this many rows and characters. As one parameter,
# the facts of a large library took one statement of 4 s, and requests beside it waited up to 1.4 s.
_PAGE_ROWS = 500
_PAGE_CHARACTERS = 256 * 1024


def _json_pages(records):
    """``records`` as JSON arrays, one per page. A record larger than a page is a page of its own."""
    texts, characters = [], 0
    for record in foreground_requests.giving_way(records):
        text = json.dumps(record)
        if texts and (len(texts) >= _PAGE_ROWS or characters + len(text) > _PAGE_CHARACTERS):
            yield '[' + ','.join(texts) + ']'
            texts, characters = [], 0
        texts.append(text)
        characters += len(text)
    if texts:
        yield '[' + ','.join(texts) + ']'


def _delete_undesired_rows(connection, table, key, library_id, desired):
    """Delete the library's stored rows whose key no record has; the stored keys are read by page, in key order.
    Returns the row id of each stored row that stays, by key, for `_write_changed_rows_sql`.

    A row is deleted at its row id, and only while it has an undesired key. One that moved since its page was read is
    not there: when fewer rows than asked for are deleted, the page is deleted again by key."""
    names = ','.join(name for name, _type in key)
    unwanted = f"unnest({','.join(f'%({name})s::{kind}[]' for name, kind in key)}) as undesired({names})"
    wanted = {tuple(record[name] for name, _type in key) for record in foreground_requests.giving_way(desired)}
    undesired, kept = [], {}
    for page in pages_by_key(connection, table, {'library_id': library_id}, key, _PAGE_ROWS, ('ctid',)):
        foreground_requests.give_way()
        for row in page:
            row_key = tuple(row[name] for name, _type in key)
            if row_key in wanted:
                kept[row_key] = str(row['ctid'])
            else:
                undesired.append((str(row['ctid']), *row_key))
    for start in range(0, len(undesired), _PAGE_ROWS):
        row_ids, *columns = zip(*undesired[start:start + _PAGE_ROWS])
        parameters = {'library_id': library_id, **{name: list(values) for (name, _type), values in zip(key, columns)}}
        # `+ 0` and `is true` leave the row ids as the only way in: an index would read the library for every page.
        deleted = connection.execute(f"""delete from {table} where ctid = any(%(row_ids)s::tid[])
              and library_id + 0 = %(library_id)s and (({names}) in (select {names} from {unwanted})) is true""",
            {**parameters, 'row_ids': list(row_ids)})
        if deleted.rowcount < len(row_ids):
            connection.execute(f"""delete from {table} where ctid = any(array(
                  select (select stored.ctid from {table} stored where stored.library_id=%(library_id)s
                    and {' and '.join(f'stored.{name}=undesired.{name}' for name, _type in key)})
                  from {unwanted}))""", parameters)
    return kept


def _write_changed_rows_sql(table, columns, key):
    """Write the rows of one page that differ from the stored ones (U6.3b). Unchanged rows are filtered out before
    ``on conflict``, which would lock (and log) them even when an update ``where`` refuses them. The stored row is read
    at its row id (``stored_at``): by its key, a table whose statistics are older than its rows was read whole for
    every record. A row that moved is not there, and one with another key does not compare equal: both are written.
    The library and the key are compared with the values, not in the subquery's ``where``, so no index is chosen."""
    names = [name for name, _type in columns]
    key_names = [name for name, _type in key]
    compared = [name for name in names if name not in key_names]
    return f"""insert into {table} (library_id,{','.join(names)})
        select %(library_id)s,{','.join('desired.' + name for name in names)}
        from jsonb_to_recordset(%(rows)s::jsonb) as desired({','.join(f'{name} {kind}' for name, kind in columns)},stored_at tid)
        where (select (stored.library_id,{','.join('stored.' + name for name in names)})
              is not distinct from (%(library_id)s,{','.join('desired.' + name for name in names)})
            from {table} stored where stored.ctid=desired.stored_at) is not true
        on conflict (library_id,{','.join(key_names)}) do update
          set {','.join(f'{name}=excluded.{name}' for name in compared)}"""


def _write_table_diff(connection, table, columns, key, library_id, records):
    """Make the library's rows of ``table`` equal ``records``: delete the rows no record names, then write only the
    records that differ from the stored rows, a page at a time in the caller's transaction."""
    kept = _delete_undesired_rows(connection, table, key, library_id, records)
    write = _write_changed_rows_sql(table, columns, key)
    keyed = ((kept.get(tuple(record[name] for name, _type in key)), record) for record in records)
    for rows in _json_pages(record if stored_at is None else {**record, 'stored_at': stored_at}
                            for stored_at, record in keyed):
        connection.execute(write, {'library_id': library_id, 'rows': rows})


_FACT_KEY = (('album_id', 'bigint'),)
_FACT_COLUMNS = (*_FACT_KEY, ('album_key', 'text'), ('source_rows', 'jsonb'), ('connection_keys', 'text[]'),
                 ('low_value_keys', 'text[]'), ('low_value_artists', 'jsonb'))
_ENTRY_KEY = (('section', 'text'), ('entry_key', 'text'))
_ENTRY_COLUMNS = (*_ENTRY_KEY, ('payload', 'jsonb'), ('sort_key', 'text'), ('artist_names', 'text[]'),
                  ('connection_keys', 'text[]'), ('low_value_keys', 'text[]'))


def _write_facts_diff(connection, library_id, records):
    _write_table_diff(connection, 'library.local_relation_album_facts', _FACT_COLUMNS, _FACT_KEY, library_id, records)


def _write_entries_diff(connection, library_id, entries, *, compatibility=False):
    _write_table_diff(connection, _entry_table(compatibility), _ENTRY_COLUMNS, _ENTRY_KEY, library_id, entries)


def replace_scoped_relation_projection(connection, rows, views, *, metadata, relations_last_built=None):
    """Seed during explicit full publication; never called by an interactive edit. Every table is computed in
    full and written as a diff: only rows that changed are written or deleted."""
    from music_app.services.relation_projection_postgres import RELATION_PROJECTION_BUILDER_VERSION
    from music_app.services.cache import serialize_relation_views
    context = _first_row(connection.execute(_CONTEXT))
    if context is None:
        raise RuntimeError('Relation publication could not resolve the local library.')
    library_id = context['library_id']
    ids = sorted({int(row['album_id']) for row in rows})
    keys = {row['id']: row['album_key'] for row in connection.execute(
        'select id,album_key from library.local_albums where library_id=%s and id=any(%s)', (library_id, ids)).fetchall()}
    _write_facts_diff(connection, library_id, _fact_records(rows, keys))
    _write_entries_diff(connection, library_id, _view_entries(serialize_relation_views(views)))
    connection.execute("""insert into library.local_relation_projection_state(library_id,builder_version,source_fingerprint,last_publication_xid)
        values (%s,%s,%s,pg_current_xact_id()) on conflict(library_id) do update
        set builder_version=excluded.builder_version,source_fingerprint=excluded.source_fingerprint,
          last_publication_xid=excluded.last_publication_xid,initialized_at=now()""",
        (library_id, RELATION_PROJECTION_BUILDER_VERSION, metadata['source_fingerprint']))

    legacy_views = build_postgres_relation_views(rows, alias_policy=LEGACY_ALIAS_POLICY)
    _write_entries_diff(connection, library_id, _view_entries(legacy_views), compatibility=True)
    stamp = float(relations_last_built or context.get('relations_last_built') or 0)
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.artist_family_postgres import replace_artist_family_projection_in_transaction
    relations.replace_artist_search_projection_in_transaction(
        connection, legacy_views, metadata=metadata, relations_last_built=stamp, legacy=True)
    replace_artist_family_projection_in_transaction(
        connection, legacy_views, relations_last_built=stamp, legacy=True)
    _store_compatibility_state(connection, library_id, metadata, stamp)


def _names(records):
    return {name for record in records for fact in _album_facts(record['source_rows'])
            for name in (fact.album_artist, *fact.artists) if name}


def _restore_low_value_counts(connection, library_id, views, keys):
    if not keys:
        return {}
    rows = connection.execute("""select artist.name,artist.key,count(*) as count
        from library.local_relation_album_facts facts
        cross join lateral jsonb_to_recordset(facts.low_value_artists) as artist(name text,key text)
        where facts.library_id=%s and facts.low_value_keys && %s::text[] and artist.key=any(%s::text[])
        group by artist.name,artist.key""", (library_id, sorted(keys), sorted(keys))).fetchall()
    groups = defaultdict(Counter)
    for row in rows:
        groups[row['key']][row['name']] = int(row['count'])
    for section in ('alias_to_canonical', 'canonical_to_aliases', 'folder_related'):
        views[section] = {name: value for name, value in views[section].items() if _normalize_key(name) not in keys}
    views['artists'] = [name for name in views['artists'] if _normalize_key(name) not in keys]
    views['artists_sidebar'] = [row for row in views['artists_sidebar'] if _normalize_key(row['artist']) not in keys]
    canonical_names = {}
    for key, counts in groups.items():
        canonical = _display_choice(list(counts), counts)
        canonical_names[key] = canonical
        views['artists'].append(canonical)
        views['artists_sidebar'].append({'artist': canonical, 'count': sum(counts.values())})
        views['canonical_to_aliases'][canonical] = sorted(counts, key=str.casefold)
        views['alias_to_canonical'].update({name: canonical for name in counts})
    for section in ('family_to_artists', 'folder_related'):
        views[section] = {
            (canonical_names.get(_normalize_key(name), name) if section == 'folder_related' else name):
            {canonical_names.get(_normalize_key(member), member) for member in members}
            for name, members in views[section].items()
        }
    for row in views['sidebar_families']:
        row['artists'] = sorted({canonical_names.get(_normalize_key(name), name) for name in row['artists']}, key=str.casefold)
        row['count'] = len(row['artists'])
    return canonical_names


def _refresh_low_value_family_references(connection, library_id, views, canonical_names, *, compatibility=False):
    if not canonical_names:
        return []
    previous = connection.execute(f"""select section,entry_key,payload from {_entry_table(compatibility)}
        where library_id=%s and section in ('family_to_artists','sidebar_families','folder_related')
          and low_value_keys && %s::text[]""", (library_id, sorted(canonical_names))).fetchall()
    related = {name: set() for name in canonical_names.values()}
    changed = []
    for row in previous:
        section, key, payload = row['section'], row['entry_key'], row['payload']
        members = payload['artists'] if section == 'sidebar_families' else payload
        renamed = sorted({canonical_names.get(_normalize_key(name), name) for name in members}, key=str.casefold)
        if section == 'family_to_artists':
            for name in related:
                if name in renamed:
                    related[name].update(set(renamed) - {name})
        if renamed != sorted(members, key=str.casefold):
            changed.append(row)
            if section == 'sidebar_families':
                replacement = {**payload, 'artists': renamed, 'count': len(renamed)}
                views[section] = [entry for entry in views[section] if entry['family'] != key] + [replacement]
            else:
                views[section][key] = set(renamed)
    views['folder_related'].update({name: members for name, members in related.items() if members})
    return changed


def _artist_connection_keys(names):
    return {prefix + key for name in names if not _low_value(name)
            for prefix, key in (('artist:', _normalize_key(name)), ('signature:', _low_value_artist_key(name)))
            if key}


def _load_affected_component(connection, library_id, old, new, cancel_requested, *, include_compatibility=False):
    """Coappearance supplies counts; only aliases and actual families propagate."""
    from music_app.services import relation_projection_postgres as relations
    names = _names([*old, *new])
    component = {row['album_id']: row for row in new}
    containers = {key for row in [*old, *new] for key in row['connection_keys'] if key.startswith('container:')}
    searched = set()
    queried = None
    while True:
        relations._raise_if_projection_cancelled(cancel_requested)
        if queried == (names, containers):
            # Last round read the entries of these names and containers and searched their keys: nothing is left.
            break
        queried = (set(names), set(containers))
        # Removed alias/family edges need their surviving owners refreshed too.
        searched_entries = (library_id, sorted(names), sorted(containers))
        alias_sections = " and section in ('canonical_to_aliases','family_to_artists')"
        previous = connection.execute(_entries_naming_sql(
            'artist_names', _entry_table(False), alias_sections), searched_entries).fetchall()
        if include_compatibility:
            previous.extend(connection.execute(_entries_naming_sql(
                'artist_names', _entry_table(True), alias_sections), searched_entries).fetchall())
        names.update(name for entry in previous for name in entry['artist_names'])
        keys = _artist_connection_keys(names) | containers
        batch = keys - searched
        if not batch:
            break
        searched.update(batch)
        holding = _holding_sql('album_id', 'library.local_relation_album_facts', 'connection_keys',
                               '(select keys from searched)', '(select library_id from searched)')
        related = connection.execute(f"""with searched as materialized (
              select %s::bigint as library_id, %s::text[] as keys)
            select * from library.local_relation_album_facts
            where library_id = (select library_id from searched) and album_id = any(array({holding}))""",
            (library_id, sorted(batch))).fetchall()
        component.update((row['album_id'], row) for row in related)
        views = build_component_relation_views(
            [source for record in component.values() for source in record['source_rows']],
            cooperate=(lambda: relations._cooperate_with_foreground(cancel_requested)) if cancel_requested is not None else None)
        alias_views = [views]
        if include_compatibility:
            alias_views.append(build_component_relation_views(
                [source for record in component.values() for source in record['source_rows']],
                alias_policy=LEGACY_ALIAS_POLICY,
                cooperate=(lambda: relations._cooperate_with_foreground(cancel_requested)) if cancel_requested is not None else None))
        for policy_views in alias_views:
            for canonical, aliases in policy_views['canonical_to_aliases'].items():
                if names.intersection([canonical, *aliases]):
                    names.update([canonical, *aliases])
            for members in policy_views['family_to_artists'].values():
                if names.intersection(members):
                    names.update(members)
        # Loading a soundtrack for A's count must not walk B's discography.
        target_keys = _artist_connection_keys(names)
        for record in component.values():
            if target_keys.intersection(record['connection_keys']):
                containers.update(key for key in record['connection_keys'] if key.startswith('container:'))
    views = build_component_relation_views(
        [source for record in component.values() for source in record['source_rows']],
        cooperate=(lambda: relations._cooperate_with_foreground(cancel_requested)) if cancel_requested is not None else None)
    _restrict_component_views(views, names)
    return component, names, searched, views


def _restrict_component_views(views, names):
    canonical_names = {views['alias_to_canonical'].get(name, name) for name in names}
    views['artists'] = [name for name in views['artists'] if name in canonical_names]
    views['artists_sidebar'] = [entry for entry in views['artists_sidebar'] if entry['artist'] in canonical_names]
    views['alias_to_canonical'] = {name: canonical for name, canonical in views['alias_to_canonical'].items() if canonical in canonical_names}
    views['canonical_to_aliases'] = {name: aliases for name, aliases in views['canonical_to_aliases'].items() if name in canonical_names}
    views['folder_related'] = {name: members for name, members in views['folder_related'].items() if name in canonical_names}
    views['family_to_artists'] = {key: members for key, members in views['family_to_artists'].items() if canonical_names.intersection(members)}
    views['sidebar_families'] = [entry for entry in views['sidebar_families'] if entry['family'] in views['family_to_artists']]
    return views


def published_aliases(connection, library_id, names):
    """The published alias-to-canonical entries of exactly `names`, read by key on `connection`."""
    if not names:
        return {}
    # The folded match changes nothing (a key's folding equals its own name's) but lets the 0341 folded index,
    # which leads with library_id and section, narrow by key too: a planner without statistics picked it and
    # scanned the whole alias section through it (the never-analysed save contract read every album's alias).
    # Planned for its own names at every call (prepare=False): the plan the server keeps for a repeated statement
    # knows neither how many names come nor which, and read 2,000 names twice as slowly.
    rows = connection.execute("""select entry_key,payload from library.local_relation_projection_entries
        where library_id=%(library_id)s and section='alias_to_canonical' and entry_key=any(%(names)s::text[])
          and library.fold_search_accents(pg_catalog.regexp_replace(entry_key, '\\s+', ' ', 'g')) = any(array(
            select library.fold_search_accents(pg_catalog.regexp_replace(name, '\\s+', ' ', 'g'))
            from unnest(%(names)s::text[]) name))""",
        {"library_id": library_id, "names": sorted(names)}, prepare=False).fetchall()
    return {row['entry_key']: row['payload'] for row in rows}


def _scan_journal_receipt(connection, library_id):
    return _first_row(connection.execute("""select coalesce(jsonb_agg(to_jsonb(dirty)
      order by album_id), '[]'::jsonb) as journal
      from library.local_relation_dirty_albums dirty where library_id=%s""", (library_id,)))['journal']


def _relation_views_equal(left, right):
    if not isinstance(left, dict) or not isinstance(right, dict) or left.keys() != right.keys():
        return False
    if left.keys() != (set(_LIST_KEYS) | set(_MAP_KEYS)):
        return False
    def members(values):
        if not isinstance(values, (list, tuple, set)) or not all(isinstance(value, str) for value in values):
            raise TypeError('Relation members must be text collections')
        return sorted(values, key=lambda value: (value.casefold(), value))
    def canonical(views):
        # Preserve every field and duplicate; only unordered member collections move.
        if not all(isinstance(views[section], dict) for section in _MAP_KEYS):
            raise TypeError('Relation mappings must be objects')
        for section in ('artists_sidebar', 'sidebar_families'):
            if not isinstance(views[section], list) or not all(isinstance(row, dict) for row in views[section]):
                raise TypeError('Relation sidebar rows must be objects')
        result = {**views, 'artists': members(views['artists'])}
        for section in ('family_to_artists', 'folder_related', 'canonical_to_aliases'):
            result[section] = {key: members(values) for key, values in views[section].items()}
        result['sidebar_families'] = [
            {**row, 'artists': members(row['artists'])} for row in views['sidebar_families']]
        return result
    try:
        return canonical(left) == canonical(right)
    except (AttributeError, KeyError, TypeError):
        return False


def pending_scan_baseline(connection):
    """Retain the proven legacy contract before a native scan changes sources."""
    context = _first_row(connection.execute(_CONTEXT))
    if not context or not context.get('normalized_builder_version'):
        return None
    state = _compatibility_state(connection, context['library_id'])
    if state is None:
        return None
    if (state['source_fingerprint'] != context.get('normalized_source_fingerprint')
            or state['publication_xid'] != context.get('normalized_publication_xid')):
        raise RuntimeError('Pending scan baseline is not proven.')
    if state.get('pending_scan_receipt') is not None:
        raise RuntimeError('Pending scan must be reconciled before publishing another scan.')
    return {'library_id': context['library_id'],
            # 0312: the receipt keeps the retained legacy contract's digest instead of a copy in the library row.
            'legacy_digest': _legacy_views_digest(connection, context['library_id']),
            'baseline_fingerprint': state['source_fingerprint'],
            'baseline_publication_xid': state['publication_xid'],
            'current_semantics': state['current_semantics'], 'legacy_semantics': state['legacy_semantics']}


def record_pending_scan_receipt(connection, baseline, metadata):
    """Bind the final dirty journal to this native scan's atomic publication."""
    if baseline is None or metadata.get('status') != 'stale':
        return
    if (metadata.get('rebuild_reason') != 'scan_inventory_changed'
            or metadata.get('built_from_fingerprint') != baseline['baseline_fingerprint']):
        raise RuntimeError('Pending scan does not retain its proven baseline.')
    journal = _scan_journal_receipt(connection, baseline['library_id'])
    if not journal:
        raise RuntimeError('Pending scan has no dirty journal evidence.')
    receipt = dict(baseline)
    receipt.update(source_fingerprint=metadata['source_fingerprint'], journal=journal,
                   capture_xid=_first_row(connection.execute('select pg_current_xact_id()::text as xid'))['xid'])
    connection.execute('update library.local_relation_compatibility_state set pending_scan_receipt=%s,pending_scan_xid=pg_current_xact_id() where library_id=%s',
                       (_jsonb(receipt), baseline['library_id']))


def _validate_pending_scan_receipt(connection, context, state, metadata):
    receipt = state.get('pending_scan_receipt') if state else None
    expected = {
        'library_id': context['library_id'],
        'baseline_fingerprint': context['normalized_source_fingerprint'],
        'baseline_publication_xid': context['normalized_publication_xid'],
        'current_semantics': CURRENT_ALIAS_POLICY, 'legacy_semantics': LEGACY_ALIAS_POLICY,
        'source_fingerprint': metadata.get('source_fingerprint'),
        'journal': _scan_journal_receipt(connection, context['library_id']),
    }
    capture_xid = str(receipt.get('capture_xid', '')) if isinstance(receipt, dict) else ''
    if (not capture_xid or capture_xid != str(state.get('pending_scan_transaction'))
            or not isinstance(receipt, dict)
            or not expected['journal']
            or any(receipt.get(key) != value for key, value in expected.items())
            or float(context.get('relations_last_built') or 0) != state['relations_last_built']
            or metadata.get('rebuild_reason') != 'scan_inventory_changed'
            or metadata.get('built_from_fingerprint') != expected['baseline_fingerprint']):
        raise RuntimeError('Pending scan receipt does not match retained publication evidence.')
    if receipt.get('legacy_digest') != _legacy_views_digest(connection, context['library_id']):
        raise RuntimeError('Retained legacy relations differ from the pending scan baseline.')


def _legacy_views_digest(connection, library_id):
    return _first_row(connection.execute(
        'select md5(library.local_relation_compatibility_views(%s)::text) as digest', (library_id,)))['digest']


# The stray-copy rule, over any scoped_albums and active_tracks: the stored ones at publication,
# the proposed ones for a save that has not been written (stray_fold_decision).
# An album without an artist row (a compilation) is in the rule only when its album artist names one:
# a blank or punctuation-only identity must never equal another, and the tie compares identities with "=".
STRAY_NAMED_ALBUM_SQL = """(albums.artist_id is not null
            or (library.duplicate_identity_text(albums.metadata ->> 'album_artist') collate "und-x-icu")
                 ~ '[[:alnum:]]')"""

STRAY_RULE_CTES = """        ), paired_albums as materialized (
          -- Only an album that shares its title identity with another scoped album can be a stray or a
          -- source. Pairing first keeps the rule's joins to those few albums: over every scoped album, a
          -- plan without statistics nested its CTE scans and grew with the cube of a journaled batch.
          select titled.* from (
            select scoped_albums.*, count(*) over (partition by scoped_albums.title_identity) as same_title
            from scoped_albums
          ) titled
          where titled.same_title > 1
        ), album_sizes as materialized (
          select album_id, count(*) as track_count
          from active_tracks
          where album_id = any(array(select id from paired_albums))
          group by album_id
        ), possible_strays as materialized (
          -- The albums the two branches below can fold: at most two tracks, or a twin of the same title,
          -- artist, year and size. Pairing every same-title album with every other grew with the square
          -- of the albums sharing a title (1,000 of them: 773 ms a save); a stray's sources stay all of them.
          select sized.id, sized.title_identity, sized.artist_identity, sized.release_year from (
            select paired_albums.id, paired_albums.title_identity, paired_albums.artist_identity,
              paired_albums.release_year, album_sizes.track_count,
              count(*) over (
                partition by paired_albums.title_identity, paired_albums.artist_identity,
                  paired_albums.release_year, album_sizes.track_count
              ) as same_size_twins
            from paired_albums
            join album_sizes on album_sizes.album_id=paired_albums.id
          ) sized
          where sized.track_count <= 2 or sized.same_size_twins > 1
        ), candidate_sources as materialized (
          select small.id as stray_album_id, source.id as source_album_id,
            source.album_key as source_album_key, source_sizes.track_count
          from possible_strays small
            join album_sizes small_sizes on small_sizes.album_id=small.id
          join paired_albums source on source.id <> small.id
            and source.title_identity=small.title_identity
          join album_sizes source_sizes on source_sizes.album_id=source.id
            where (
              (
                small_sizes.track_count <= 2
                and source_sizes.track_count > small_sizes.track_count
              )
              or (
                source_sizes.track_count = small_sizes.track_count
                and source.id < small.id
                and source.artist_identity=small.artist_identity
                and source.release_year is not distinct from small.release_year
              )
            )
            and not exists (
            select 1 from active_tracks stray_track
            where stray_track.album_id=small.id
              and not exists (
                select 1 from active_tracks source_track
                where source_track.album_id=source.id
                and (
                  (
                    source_sizes.track_count > small_sizes.track_count
                    and stray_track.title_identity <> ''
                    and source_track.title_identity=stray_track.title_identity
                    -- A separate file still carries its track number: the song is a copy
                    -- at its own place on the album only; a missing number never matches.
                    and source_track.track_number=stray_track.track_number
                    and source_track.disc=stray_track.disc
                    and stray_track.duration_seconds > 0
                    and source_track.duration_seconds > 0
                    and abs(source_track.duration_seconds-stray_track.duration_seconds) <= 2
                  )
                  or (
                    source_sizes.track_count = small_sizes.track_count
                    and source_track.track_position=stray_track.track_position
                    and stray_track.title_identity <> ''
                    and (
                      source_track.title_identity=stray_track.title_identity
                      or starts_with(source_track.title_identity, stray_track.title_identity || ' (')
                      or starts_with(stray_track.title_identity, source_track.title_identity || ' (')
                    )
                    and stray_track.duration_seconds > 0
                    and source_track.duration_seconds > 0
                    and abs(source_track.duration_seconds-stray_track.duration_seconds) <= 3
                  )
                )
              )
          )
        ), chosen_sources as materialized (
          select distinct on (stray_album_id)
            stray_album_id, source_album_id, source_album_key
          from candidate_sources
          order by stray_album_id, track_count desc, source_album_id
        ), desired as materialized (
          select scoped_albums.id,
            case when chosen_sources.source_album_id is null then null
              else jsonb_build_object(
                'album_id', chosen_sources.source_album_id,
                'album_key', chosen_sources.source_album_key
              )
            end as ownership
          from scoped_albums
          left join chosen_sources
            on chosen_sources.stray_album_id=scoped_albums.id
"""


def _refresh_stray_duplicate_ownership(connection, library_id, album_ids):
    album_ids = sorted({int(value) for value in album_ids if value and int(value) > 0})
    if not album_ids:
        return set()
    rows = connection.execute("""
        with seed_albums as materialized (
          select albums.id, library.duplicate_identity_text(albums.title) as title_identity
          from library.local_albums albums
          where albums.library_id=%(library_id)s
            and (
              albums.id=any(%(album_ids)s::bigint[])
              or albums.metadata #>> '{stray_duplicate_of,album_id}'
                   = any(%(album_id_texts)s::text[])
            )
        ), title_identities as materialized (
          select distinct title_identity from seed_albums where title_identity <> ''
        ), scoped_albums as materialized (
            select albums.id, albums.album_key, albums.title, albums.release_year,
                   library.duplicate_identity_text(albums.title) as title_identity,
                   library.duplicate_identity_text(
                     coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name)
                   ) as artist_identity
          from library.local_albums albums
            left join library.local_artists artists on artists.id=albums.artist_id
          join title_identities
            on title_identities.title_identity=library.duplicate_identity_text(albums.title)
          where albums.library_id=%(library_id)s
            and """ + STRAY_NAMED_ALBUM_SQL + """
        ), active_tracks as materialized (
          select tracks.id, tracks.album_id,
            library.duplicate_identity_text(tracks.title) as title_identity,
            tracks.duration_seconds, tracks.track_number, coalesce(nullif(tracks.disc_number, 0), 1) as disc,
            row_number() over (
              partition by tracks.album_id
              order by coalesce(tracks.disc_number, 1),
                coalesce(tracks.track_number, 2147483647), tracks.id
            ) as track_position
          from library.local_tracks tracks
          -- Through the scoped albums' tracks: a join lets the planner read every track
          -- and file in the library for the few albums a save touches. The album ids already
          -- belong to this library: a library_id filter here would match a library_id-prefixed
          -- index that, without statistics, looks as selective as album_id and walks every track.
          where tracks.album_id = any(array(select id from scoped_albums))
            and (
              select true from library.local_track_files files
              where files.track_id=tracks.id and files.scan_cache_stale is false
              limit 1
            )
""" + STRAY_RULE_CTES + """        ), changed as (
          update library.local_albums albums
          set metadata=case when desired.ownership is null
            then coalesce(albums.metadata, '{}'::jsonb)-'stray_duplicate_of'
            else jsonb_set(
              coalesce(albums.metadata, '{}'::jsonb),
              '{stray_duplicate_of}', desired.ownership, true
            ) end
          from desired
            join library.local_albums previous on previous.id=desired.id
          where albums.id=desired.id
            and albums.library_id=%(library_id)s
            and albums.metadata -> 'stray_duplicate_of' is distinct from desired.ownership
          returning albums.id,
            (desired.ownership ->> 'album_id')::bigint as owner_id,
            (previous.metadata #>> '{stray_duplicate_of,album_id}')::bigint as previous_owner_id
        )
        -- The input albums, those whose ownership changed, and the owners a stray joined or left (their
        -- duplicates changed, SMALL-SOUNDTRACK-GUEST): an unchanged same-title album needs no republication.
        select unnest(%(album_ids)s::bigint[]) as id
        union select id from changed
        union select owner_id from changed where owner_id is not null
        union select previous_owner_id from changed where previous_owner_id is not null
    """, {
        'library_id': library_id,
        'album_ids': album_ids,
        'album_id_texts': [str(value) for value in album_ids],
    }).fetchall()
    return {int(row['id']) for row in rows}


# The marks (0948) of the albums a publication names: [{album_id, marked_xid}]. Read by key; one row of the statement,
# never one per mark.
_COPY_LINK_MARKS = """(select coalesce(jsonb_agg(jsonb_build_object('album_id', marks.album_id,
              'marked_xid', marks.marked_xid::text)), '[]'::jsonb)
          from library.copy_link_marks marks
          where marks.library_id=%(library_id)s and marks.album_id=any(%(album_ids)s::bigint[]))"""


def _refresh_marked_copy_links(connection, library_id: int, album_ids, marks) -> list[dict]:
    """Works out the copy links of the albums and deletes the marks they were found by, in one statement: a mark another
    writer adds meanwhile stays. One row for each album whose link changed or that is linked now, or was: its id
    (``linked_id``) with its stored facts, null where it has none."""
    from music_app.services.copy_folder_links import COPY_LINK_CTES

    return connection.execute(f"""with {COPY_LINK_CTES}, used as (
          delete from library.copy_link_marks marks where marks.ctid = any(array(
            select found.ctid from unnest(%(mark_albums)s::bigint[], %(mark_xids)s::text[]) as read(album_id, marked_xid)
            cross join lateral (select held.ctid from library.copy_link_marks held
              where held.library_id=%(library_id)s and held.album_id=read.album_id
                and held.marked_xid=read.marked_xid::xid8 offset 0) found))
        )
        select copy_linked.id as linked_id, facts.* from copy_linked
        left join lateral (select stored.* from library.local_relation_album_facts stored
          where stored.library_id=%(library_id)s and stored.album_id=copy_linked.id offset 0) facts on true""",
        {'library_id': library_id, 'copy_album_ids': sorted(album_ids),
         'mark_albums': [mark['album_id'] for mark in marks],
         'mark_xids': [mark['marked_xid'] for mark in marks]}).fetchall()


def _work_off_copy_link_marks(connection, library_id: int) -> None:
    """One batch of marks no journaled album brings: a full publication empties the journal without working the links
    out, and a library-wide replay leaves them to these batches. The albums whose links changed, and those they link
    to or did, are journaled: the replay's next batch publishes them."""
    marks = connection.execute("""select album_id, marked_xid::text as marked_xid from library.copy_link_marks
        where library_id=%s order by album_id, marked_xid limit %s""", (library_id, REPLAY_BATCH_ALBUMS)).fetchall()
    linked = sorted({row['linked_id'] for row in _refresh_marked_copy_links(
        connection, library_id, {mark['album_id'] for mark in marks}, marks)}) if marks else []
    if linked:
        connection.execute(
            'select library.mark_relation_albums_dirty(%s::bigint[], %s::bigint[], %s::text[])',
            ([library_id] * len(linked), linked, [None] * len(linked)))


def separation_tracks_select(batch_ids: str, *, whole_journal: bool) -> str:
    """The facts read's column of the batch's separation tracks (album_separation_postgres), as one JSON array;
    null for a replay of the whole journal, which may name every album of the library and leaves separation to
    the one-time regroup backfill."""
    if whole_journal:
        return "null::jsonb"
    from music_app.services.album_separation_postgres import separation_tracks_sql
    return f"(select coalesce(jsonb_agg(to_jsonb(tracks)), '[]'::jsonb) from ({separation_tracks_sql(batch_ids)}) tracks)"


# The albums a write names by id, by key or by a file's path, each a keyed read. The paths' tracks are read by
# key (a path names one file) and their library checked on those rows: a tracks.library_id predicate let the
# planner, without statistics, AND in the library_id-prefixed index and walk the library even with no path given.
# With ``with_journal`` also the albums the relation journal holds, by their ids and keys there, and one row for each
# journal row: its album, which may be deleted, and its keys (``journaled_keys``, null on every other row).
_NAMED_ALBUMS = """with path_tracks as materialized (
          select track.library_id, track.album_id from library.local_track_files files
          cross join lateral (select keyed.library_id, keyed.album_id from library.local_tracks keyed
            where keyed.id=files.track_id offset 0) track
          where files.private_path=any(%(paths)s::text[])),
        journaled as materialized (
          select album_id, album_keys from library.local_relation_dirty_albums
          where %(with_journal)s::boolean and library_id=%(library_id)s and album_id>0)
        select id,album_key,null::text[] as journaled_keys from library.local_albums
        where library_id=%(library_id)s
          and id=any(array(select unnest(%(album_ids)s::bigint[]) union select album_id from journaled))
        union select id,album_key,null from library.local_albums
        where library_id=%(library_id)s
          and album_key=any(array(select unnest(%(album_keys)s::text[]) union select unnest(album_keys) from journaled))
        union select albums.id,albums.album_key,null from path_tracks
          cross join lateral (select keyed.id,keyed.album_key from library.local_albums keyed
            where keyed.id=path_tracks.album_id offset 0) albums
          where path_tracks.library_id=%(library_id)s
        union all select album_id,null,album_keys from journaled"""


def publish_affected_relation_projection(connection, *, album_ids=(), album_keys=(), track_paths=(), reason='structural_tag_edit', config=None, cancel_requested=None, expected_gallery_generation=None, prepare_compatibility=False, compatibility_preparer=None, keyed_only=False, replay_batch_albums=None, context=None):
    """``context`` is ``_CONTEXT`` as the caller read it in this transaction, under both publication locks."""
    from music_app.services import relation_projection_postgres as relations
    context = context if context is not None else _first_row(connection.execute(_CONTEXT))
    if context is None or context.get('normalized_builder_version') != relations.RELATION_PROJECTION_BUILDER_VERSION:
        raise RuntimeError('Library relation index is not ready. Finish library startup before editing tags.')
    library_id = context['library_id']
    compatibility_state = _compatibility_state(connection, library_id, context=context)
    if compatibility_state is None and not prepare_compatibility:
        raise relations.RelationReconciliationRequired('Relation compatibility preparation is required before editing tags.')
    if compatibility_state is not None and not prepare_compatibility and (
        compatibility_state['source_fingerprint'] != context.get('normalized_source_fingerprint')
        or compatibility_state['publication_xid'] != context.get('normalized_publication_xid')
    ):
        raise relations.RelationReconciliationRequired('Relation compatibility evidence changed; explicit preparation is required.')
    metadata = dict(context.get('metadata') or {})
    normalized_fingerprint = context.get('normalized_source_fingerprint')
    fingerprint_changed = normalized_fingerprint is not None and (
        metadata.get('source_fingerprint') != normalized_fingerprint
        or metadata.get('built_from_fingerprint') != normalized_fingerprint
    )
    replay_pending = reason == 'pending_source_changes'
    if fingerprint_changed and not replay_pending:
        raise relations.RelationReconciliationRequired('Library source evidence changed; explicit startup reconciliation is required.')
    if metadata.get('builder_version') != relations.RELATION_PROJECTION_BUILDER_VERSION:
        raise relations.RelationReconciliationRequired('Library relation index requires startup reconciliation before editing tags.')
    stamp = float(context.get('relations_last_built') or 0)
    ids = set(album_ids)
    keys = set(album_keys)
    legacy_views = None
    whole_journal = False
    if replay_pending:
        # A batch of the journal by key; a library-wide replay (a marker, changed evidence) proves the whole of it.
        batch = replay_batch_albums and not (fingerprint_changed or prepare_compatibility)
        dirty = connection.execute(
            'select * from library.local_relation_dirty_albums where library_id=%s'
            + (' order by album_id limit %s for update' if batch else ' for update'),
            (library_id, replay_batch_albums) if batch else (library_id,)).fetchall()
        if batch and dirty and dirty[0]['album_id'] < 0:
            # A library-wide marker (album -1) sorts first in the batch: the replay takes the whole journal.
            dirty = connection.execute('select * from library.local_relation_dirty_albums where library_id=%s for update',
                                       (library_id,)).fetchall()
        ids.update(row['album_id'] for row in dirty)
        keys.update(key for row in dirty for key in row['album_keys'])
        whole_journal = bool(fingerprint_changed or any(row['album_id'] < 0 for row in dirty) or prepare_compatibility)
        if whole_journal:
            if keyed_only:
                # The reconciliation job replays by key only; proving the legacy contract is the backfill's.
                raise relations.RelationReconciliationRequired(
                    'Journaled changes need the compatibility backfill before they can be replayed.')
            # A legacy full publication is a token plus a complete canonical
            # contract, not permission to trust an arbitrary checksum. Capture
            # that contract before touching indexed facts and verify it again
            # against the scoped rebuild before acknowledging any journal row.
            legacy = relations._relation_projection_scan_cache_from_row(
                _first_row(connection.execute(relations._load_relation_projection_sql())))
            legacy['relation_views'] = _stored_legacy_views(connection, library_id)
            stale = metadata.get('status') == 'stale'
            # Older structural saves marked the index stale without touching the
            # legacy contract; their album journal rows carry all pending work,
            # and the replay below still proves that contract before publishing.
            journaled_edit = stale and metadata.get('rebuild_reason') == 'structural_tag_edit'
            native_pending = stale and not journaled_edit
            if journaled_edit:
                key = relations.RELATION_PROJECTION_METADATA_KEY
                legacy[key] = {**(legacy.get(key) or {}), 'status': 'ready'}
            if native_pending:
                _validate_pending_scan_receipt(connection, context, compatibility_state, metadata)
            invalid = None if native_pending else relations.relation_projection_stale_reason(legacy)
            if not invalid and not prepare_compatibility:
                current_snapshot = dict(legacy)
                current_snapshot['relation_views'] = _first_row(connection.execute(
                    'select library.local_relation_views(%s,true) as views', (library_id,)))['views']
                current_snapshot[relations.RELATION_PROJECTION_METADATA_KEY] = {
                    **metadata, 'status': 'ready', 'source_fingerprint': normalized_fingerprint,
                    'built_from_fingerprint': normalized_fingerprint,
                }
                current_snapshot['relations_last_built'] = compatibility_state['relations_last_built']
                invalid = relations.artist_search_projection_stale_reason(current_snapshot)
            if invalid:
                raise RuntimeError('Legacy publication cannot be replayed safely: ' + invalid)
            if native_pending:
                metadata['built_from_fingerprint'] = metadata['source_fingerprint']
            else:
                legacy_views = legacy['relation_views']
    # One indexed lookup per kind of reference: an OR across them read every album of the library.
    # Gallery headers stay at the first unpublished generation until every journaled album is published, so earlier
    # album changes join a save (a replay has read its journal rows above).
    named_albums = connection.execute(_NAMED_ALBUMS + """
        union all select 0,null,null where exists (
          select 1 from path_tracks where library_id=%(library_id)s and album_id is null)""",
        {'library_id': library_id, 'with_journal': not replay_pending, 'album_ids': sorted(ids), 'album_keys': sorted(keys),
         'paths': sorted({variant for path in track_paths for variant in (str(path), str(Path(path)))})}).fetchall()
    ids.update(row['id'] for row in named_albums)
    keys.update(key for row in named_albums for key in row['journaled_keys'] or ())
    ids.update(_refresh_stray_duplicate_ownership(connection, library_id, ids))
    from music_app.services.album_separation_postgres import (
        BATCH_FILES_CTE, matching_parameters, separable_albums_ctes, store_album_separation_parts)

    # The last row, whose facts are null, carries the marks of the albums whose copy links may have changed (0948)
    # and the tracks of the batch's albums that can separate (0422), decided from the tracks alone; an album in
    # one folder with nothing stored cannot, and most are, so the families of the others are read only. A replay of the
    # whole journal (a library-wide marker, changed evidence) may name every album: it leaves separation to the
    # one-time regroup backfill, so no read aggregates the library's tracks.
    batch_ids = "array(select unnest(%(album_ids)s::bigint[]))"
    separable = "" if whole_journal else f"with {BATCH_FILES_CTE}, {separable_albums_ctes(batch_ids, 'batch_files')}"
    separation_tracks = separation_tracks_select("array(select id from separable)", whole_journal=whole_journal)
    rows = connection.execute(f"""{separable}
        select facts.*, null::jsonb as copy_link_marks, null::jsonb as separation_tracks
        from library.local_relation_album_facts facts
        where facts.library_id=%(library_id)s and (facts.album_key=any(%(album_keys)s::text[])
          or facts.album_id=any({batch_ids}))
        union all
        select (null::library.local_relation_album_facts).*, {_COPY_LINK_MARKS}, {separation_tracks}""",
        {'library_id': library_id, 'album_ids': sorted(ids), 'album_keys': sorted(keys),
         **matching_parameters(config)}).fetchall()
    old = [{key: value for key, value in row.items() if key not in ('copy_link_marks', 'separation_tracks')}
           for row in rows if row['copy_link_marks'] is None]
    last = next(row for row in rows if row['copy_link_marks'] is not None)
    marks = last['copy_link_marks']
    if last['separation_tracks'] is not None and (
            changed := store_album_separation_parts(connection, library_id, last['separation_tracks'])):
        # The albums whose parts changed, a part album its tracks were moved to included, are published with
        # this batch: the journal rows the move wrote are consumed here, not left for another drain, and so are the
        # marks its songs made.
        ids.update(row['id'] for row in connection.execute(
            'select id from library.local_albums where library_id=%s and album_key=any(%s::text[])',
            (library_id, list(changed))).fetchall())
        marks = _first_row(connection.execute(f'select {_COPY_LINK_MARKS} as marks', {
            'library_id': library_id, 'album_ids': sorted(ids)}))['marks']
    # The copy links (copy_folder_links) of the marked albums only: no other change moves one. Unmarked batches, most
    # of them, never plan that statement. A library-wide marker does not say what changed: its replay, which may
    # name every album, marks them all, and the replay's own batches work the marks off.
    if whole_journal:
        connection.execute("""insert into library.copy_link_marks (library_id, album_id)
            select %s, named.id from unnest(%s::bigint[]) as named(id) where named.id > 0
            on conflict (library_id, album_id, marked_xid) do nothing""", (library_id, sorted(ids)))
    elif marks:
        with persistence_stage('relation_publication.copy_links'):
            linked = _refresh_marked_copy_links(connection, library_id, {mark['album_id'] for mark in marks}, marks)
        # The albums whose links changed are published with this batch.
        ids.update(row['linked_id'] for row in linked)
        known = {row['album_key'] for row in old}
        old.extend({key: value for key, value in row.items() if key != 'linked_id'}
                   for row in linked if row['album_key'] is not None and row['album_key'] not in known)
    ids.update(row['album_id'] for row in old)
    keys.update(row['album_key'] for row in old)
    if not replay_pending:
        # Album changes another writer journals after the read above stay queued
        # for the next publication; only a library-wide change needs a full one.
        unrelated = _first_row(connection.execute("""select 1 from library.local_relation_dirty_albums
            where library_id=%s and album_id<=0
              and not (album_id=0 and first_change_xid is not distinct from pg_current_xact_id()) limit 1""", (library_id,)))
        if unrelated is not None:
            pending = connection.execute("""select album_id,first_inventory_revision,
                first_gallery_generation,first_change_xid::text,
                pg_current_xact_id()::text as publication_xid
                from library.local_relation_dirty_albums where library_id=%s and album_id<=0
                  and not (album_id=0 and first_change_xid is not distinct from pg_current_xact_id())
                order by album_id limit 5""", (library_id,)).fetchall()
            logging.getLogger(__name__).warning(
                'Scoped publication deferred: reason=%s library=%s expected_generation=%s affected_count=%s affected_sample=%s pending=%s',
                reason, library_id, expected_gallery_generation, len(ids), sorted(ids)[:5], pending)
            raise RuntimeError('Library changes are still being reconciled. Retry this edit when library preparation finishes.')
        dirty = connection.execute("""select * from library.local_relation_dirty_albums
            where library_id=%s and (album_id=any(%s::bigint[])
              or (album_id=0 and first_change_xid=pg_current_xact_id())) for update""", (library_id, sorted(ids))).fetchall()
        keys.update(key for row in dirty for key in row['album_keys'])
    prior_generations = [row['first_gallery_generation'] for row in dirty if row.get('first_gallery_generation') is not None]
    if expected_gallery_generation is not None:
        prior_generations.append(expected_gallery_generation)
    with persistence_stage('relation_publication.album_facts'):
        # A library-wide marker alone (album 0 or -1) names no album: nothing to load.
        rows = relations.load_scoped_relation_source_rows(connection, ids) if ids else []
        current_keys = {row['id']: row['album_key'] for row in connection.execute(
            'select id,album_key from library.local_albums where library_id=%s and id=any(%s::bigint[])',
            (library_id, sorted(ids))).fetchall()}
        new = _fact_records(rows, current_keys)
        connection.execute('delete from library.local_relation_album_facts where library_id=%s and album_id=any(%s::bigint[])',
                           (library_id, sorted(ids)))
        _upsert_facts(connection, library_id, new)

    comparable = ('album_id', 'source_rows', 'connection_keys', 'low_value_keys', 'low_value_artists')
    old_values = {row['album_id']: {key: row[key] for key in comparable} for row in old}
    if old_values == {row['album_id']: {key: row[key] for key in comparable} for row in new}:
        names = _names(new)
        aliases = published_aliases(connection, library_id, names)
        result = {
            'projection_mode': 'targeted', 'relation_view_patch': {'remove': {}, 'upsert': {}},
            'processed_relation_album_ids': [row['album_id'] for row in dirty],
            'copy_links_left': whole_journal,
            'relations_last_built': stamp, 'relation_patch_revision': int(context.get('inventory_mutation_revision') or 0),
            'first_gallery_generation': min(prior_generations) if prior_generations else None,
            'orphaned_source_artists': [], 'affected_relation_album_ids': sorted(ids),
            'affected_relation_album_keys': sorted(keys | set(current_keys.values())),
            'affected_relation_aliases': aliases,
            # Every published alias of these names is in ``aliases``: the gallery patch need not read them again.
            'affected_relation_alias_names': names,
        }
        return _finish_publication(connection, context, metadata, result, reason=reason, config=config,
                                   legacy_views=legacy_views, prepare_compatibility=prepare_compatibility,
                                   compatibility_preparer=compatibility_preparer)

    with persistence_stage('relation_publication.component_load'):
        component, affected_names, _, views = _load_affected_component(
            connection, library_id, old, new, cancel_requested,
            include_compatibility=compatibility_state is not None)
    with persistence_stage('relation_publication.entry_contract'):
        previous_entries, low_display_albums = _patch_entry_contract(
            connection, library_id, views, affected_names)
    if compatibility_state is not None:
        with persistence_stage('relation_publication.compatibility_patch'):
            legacy_component = _restrict_component_views(build_component_relation_views(
                [source for record in component.values() for source in record['source_rows']],
                alias_policy=LEGACY_ALIAS_POLICY,
            ), affected_names)
            _patch_entry_contract(connection, library_id, legacy_component, affected_names, compatibility=True)
            _patch_family_links(connection, legacy_component, affected_names, stamp, legacy=True)
            _patch_search_rows(connection, legacy_component, affected_names, metadata, stamp, legacy=True)
    with persistence_stage('relation_publication.family_and_search'):
        _patch_family_links(connection, views, affected_names | set(views['folder_related']), stamp)
        _patch_search_rows(connection, views, affected_names, metadata, stamp)
    removals = defaultdict(list)
    for entry in previous_entries:
        removals[entry['section']].append(entry['entry_key'])
    result = {
        'projection_mode': 'targeted', 'relation_view_patch': {'remove': dict(removals), 'upsert': views},
        'processed_relation_album_ids': [row['album_id'] for row in dirty],
        'copy_links_left': whole_journal,
        'relations_last_built': stamp,
        'relation_patch_revision': int(context.get('inventory_mutation_revision') or 0),
        'first_gallery_generation': min(prior_generations) if prior_generations else None,
        'orphaned_source_artists': sorted(affected_names - set(views['alias_to_canonical'])),
        'affected_relation_aliases': views['alias_to_canonical'],
        'affected_relation_album_ids': sorted(ids | set(component) | {row['album_id'] for row in low_display_albums}),
        'affected_relation_album_keys': sorted(keys | {row['album_key'] for row in component.values()} | {row['album_key'] for row in low_display_albums}),
    }
    return _finish_publication(connection, context, metadata, result, reason=reason, config=config,
                               legacy_views=legacy_views, prepare_compatibility=prepare_compatibility,
                               compatibility_preparer=compatibility_preparer)


def publish_affected_relation_projection_or_defer(connection, **options):
    """A user's write publishes its own albums when it can, and is never lost because it can't (owner,
    2026-11-22: "Any edits user makes should be saved despite any background indexing or rescanning").

    The publication runs in a savepoint of the write's own transaction, on its own connection. An
    indexing-state failure (another transaction's library-wide marker, an unready or changed baseline,
    sources changed meanwhile) rolls back the savepoint only: the write's rows and the albums its triggers
    journaled commit, and the journal's single owner publishes them afterwards (rows A1-A10, R1). Its drain
    takes the inventory publication lock this transaction holds, so it runs after the commit.
    """
    import psycopg

    try:
        with connection.transaction():
            return publish_affected_relation_projection(connection, **options)
    except Exception as error:
        # A gone connection or a cancelled statement is not an indexing state; a lock or deadlock timeout is:
        # another writer holds these albums, and the savepoint has rolled back.
        if isinstance(error, psycopg.OperationalError) and not isinstance(
                error, (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected)):
            raise
        logging.getLogger(__name__).warning(
            'Relation publication deferred to the journal owner: reason=%s error=%s',
            options.get('reason'), type(error).__name__, exc_info=True)
        if options.get('config'):
            from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

            _publish_own_gallery_membership(connection, options)
            queue_journaled_relation_drain(options['config'])
        return {'relation_publication_deferred': True}


def _publish_own_gallery_membership(connection, options):
    """A deferred write still shows its own albums in the gallery (FTC-TAGS-045).

    The membership patch normally rides inside the relation publication the savepoint just rolled back. Here
    it runs for the write's own albums only, keyed per album, in the write's transaction (its own savepoint),
    with no relation views: each album shows under its own album artist, and family and alias grouping settle
    when the journal's owner replays the albums. A refusal leaves the membership to that replay.
    """
    from music_app.services.gallery_projection_postgres import patch_membership_per_header_in_transaction

    album_ids = {int(value) for value in options.get('album_ids') or () if value}
    album_keys = {str(value) for value in options.get('album_keys') or () if value}
    track_paths = sorted({str(path) for path in options.get('track_paths') or () if path})
    try:
        with connection.transaction():
            context = _first_row(connection.execute(_CONTEXT))
            if context is None:
                return
            library_id = context['library_id']
            # By key: one condition over all three made the planner read every album of the library.
            rows = connection.execute(_NAMED_ALBUMS, {
                'library_id': library_id, 'with_journal': False, 'album_ids': sorted(album_ids),
                'album_keys': sorted(album_keys), 'paths': track_paths}).fetchall()
            album_ids.update(int(row['id']) for row in rows)
            album_keys.update(str(row['album_key']) for row in rows if row['album_key'])
            # The keys these albums had before the write (a vacated album is gone from local_albums): its
            # triggers journaled them, so the patch also clears the albums' previous membership rows.
            for row in connection.execute(
                    'select album_keys from library.local_relation_dirty_albums '
                    'where library_id=%s and album_id=any(%s::bigint[])', (library_id, sorted(album_ids))).fetchall():
                album_keys.update(str(key) for key in row['album_keys'] or () if key)
            floor = _first_row(connection.execute(
                'select min(first_gallery_generation) as floor from library.local_relation_dirty_albums '
                'where library_id=%s', (library_id,)))
            patch_membership_per_header_in_transaction(
                connection, options['config'], affected_album_ids=album_ids, affected_album_keys=album_keys,
                alias_to_canonical={}, journal_floor_generation=(floor or {}).get('floor'),
            )
    except Exception as error:
        logging.getLogger(__name__).warning(
            'Gallery membership of a deferred write waits for the journal replay: error=%s',
            type(error).__name__, exc_info=True)


def _patch_entry_contract(connection, library_id, views, affected_names, *, compatibility=False):
    low_keys = {_normalize_key(name) for name in affected_names if _low_value(name)}
    entry_connections = {'low:' + key for key in low_keys}
    previous_entries = connection.execute(
        _entries_naming_sql('section,entry_key,payload,artist_names', _entry_table(compatibility)),
        (library_id, sorted(affected_names), sorted(entry_connections)),
    ).fetchall()
    # Previous canonical choices can differ from the current source spelling.
    affected_names.update(name for entry in previous_entries for name in entry['artist_names'])
    canonical_low_names = _restore_low_value_counts(connection, library_id, views, low_keys)
    previous_low_names = {_normalize_key(entry['entry_key']): entry['entry_key'] for entry in previous_entries
                          if entry['section'] == 'canonical_to_aliases' and _low_value(entry['entry_key'])}
    changed_low_keys = [key for key, name in canonical_low_names.items() if previous_low_names.get(key) != name]
    low_display_albums = connection.execute(f"""select album_id,album_key from library.local_relation_album_facts
        where library_id=%s and low_value_keys && %s::text[]""", (library_id, changed_low_keys)).fetchall() if changed_low_keys else []
    entries = _view_entries(views)
    affected_names.update(name for entry in entries for name in entry['artist_names'])
    table = _entry_table(compatibility)
    # Each found key is matched as a one-value list, which only a primary-key lookup per found entry can
    # serve: as plain equalities under a library test, the delete hashed every entry of the library whenever
    # the planner took the table for nearly empty. A concurrently changed entry is still rechecked by key.
    columns = 'library_id,section,entry_key'
    connection.execute(f"""delete from {table} entry using (
          {_holding_sql(columns, table, 'artist_names', '%(names)s::text[]', '%(library_id)s')}
          union
          {_holding_sql(columns, table, 'connection_keys', '%(connections)s::text[]', '%(library_id)s')}) doomed
        where entry.library_id=any(array[doomed.library_id]) and entry.section=any(array[doomed.section])
          and entry.entry_key=any(array[doomed.entry_key])""",
        {'library_id': library_id, 'names': sorted(affected_names), 'connections': sorted(entry_connections)})
    _upsert_entries(connection, library_id, entries, compatibility=compatibility)
    previous_entries.extend(_refresh_low_value_family_references(connection, library_id, views, canonical_low_names, compatibility=compatibility))
    _upsert_entries(connection, library_id, _view_entries(views), compatibility=compatibility)
    return previous_entries, low_display_albums



def _stored_legacy_views(connection, library_id):
    """The published legacy contract. 0312: its indexed compatibility entries are the only copy once they
    exist; the library row's frozen relation_views is read only to prepare a library that has none yet."""
    row = _first_row(connection.execute("""select case when exists(
          select 1 from library.local_relation_compatibility_state where library_id=%(id)s)
        then library.local_relation_compatibility_views(%(id)s)
        else (select metadata #> '{scan_cache,relation_views}' from library.libraries where id=%(id)s) end as views""",
        {'id': library_id}))
    return row.get('views') if row else None


def _compatibility_state(connection, library_id, *, context=None):
    """The library's compatibility state; from ``context`` when it carries the columns (``_CONTEXT`` does)."""
    if context is not None and 'compatibility_present' in context:
        state = ({'library_id': library_id, **{field: context['compatibility_' + field] for field in _COMPATIBILITY_FIELDS}}
                 if context.get('compatibility_present') else None)
    else:
        state = _first_row(connection.execute(
            'select *, pending_scan_xid::text as pending_scan_transaction, last_publication_xid::text as publication_xid from library.local_relation_compatibility_state where library_id=%s',
            (library_id,)))
    if state is not None and (
        state['legacy_semantics'] != LEGACY_ALIAS_POLICY
        or state['current_semantics'] != CURRENT_ALIAS_POLICY
    ):
        raise RuntimeError('Unknown relation compatibility semantics; journal retained.')
    return state


def _store_compatibility_state(connection, library_id, metadata, relations_last_built, *, gallery_context=False):
    """Upsert the library's compatibility state; with ``gallery_context``, also return the gallery projection
    context (gallery_projection_context) as it stands after the upsert, which changes no gallery row."""
    from music_app.services.gallery_projection_postgres import GALLERY_PROJECTION_CONTEXT_SQL

    returning = (f""" returning (select to_jsonb(context) from ({GALLERY_PROJECTION_CONTEXT_SQL}) context)
        as gallery_context""" if gallery_context else "")
    cursor = connection.execute("""insert into library.local_relation_compatibility_state
      (library_id,legacy_semantics,current_semantics,source_fingerprint,relations_last_built,last_publication_xid)
      values (%s,%s,%s,%s,%s,pg_current_xact_id())
      on conflict(library_id) do update set
        legacy_semantics=excluded.legacy_semantics,current_semantics=excluded.current_semantics,
        source_fingerprint=excluded.source_fingerprint,relations_last_built=excluded.relations_last_built,last_publication_xid=excluded.last_publication_xid,
        pending_scan_receipt=NULL,pending_scan_xid=NULL""" + returning,
      (library_id, LEGACY_ALIAS_POLICY, CURRENT_ALIAS_POLICY, metadata['source_fingerprint'], relations_last_built))
    if not gallery_context:
        return None
    row = _first_row(cursor) if cursor is not None else None
    return (row or {}).get('gallery_context') if isinstance(row, Mapping) else (row[0] if row else None)


def _prepare_compatibility_in_transaction(connection, context, metadata, captured_legacy_views, *, cancel_requested=None, progress=None):
    from music_app.services.cache import serialize_relation_views
    from music_app.services import relation_projection_postgres as relations

    step = progress or (lambda _phase: None)
    cooperate = (lambda: relations._cooperate_with_foreground(cancel_requested)) if cancel_requested is not None else None
    library_id = context['library_id']
    records = connection.execute(
        'select source_rows from library.local_relation_album_facts where library_id=%s order by album_id',
        (library_id,)).fetchall()
    rows = [source for record in records for source in record['source_rows']]
    step('Building current relations')
    current = serialize_relation_views(build_postgres_relation_views(rows, cooperate=cooperate))
    step('Building legacy relations')
    legacy = serialize_relation_views(build_postgres_relation_views(rows, alias_policy=LEGACY_ALIAS_POLICY, cooperate=cooperate))
    step('Checking both relation contracts')
    normalized = _first_row(connection.execute(
        'select library.local_relation_views(%s,true) as views', (library_id,)))
    if not normalized or not _relation_views_equal(normalized['views'], current):
        raise RuntimeError('Cached source facts differ from current normalized relations; journal retained.')
    if not _relation_views_equal(captured_legacy_views, legacy):
        # The pending writes changed the sources since the legacy publication: only the explicit initialization
        # can prove a new contract, so the reconciliation owner parks this instead of retrying it.
        from music_app.services.relation_projection_postgres import RelationInitializationRequired
        raise RelationInitializationRequired('Legacy publication differs from the frozen legacy source rebuild; journal retained.')
    step('Writing compatibility evidence')
    connection.execute('delete from library.local_relation_compatibility_entries where library_id=%s', (library_id,))
    _upsert_entries(connection, library_id, _view_entries(legacy), compatibility=True)
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.artist_family_postgres import replace_artist_family_projection_in_transaction
    stamp = float(context.get('relations_last_built') or 0)
    for views, legacy_policy in ((current, False), (legacy, True)):
        relations.replace_artist_search_projection_in_transaction(
            connection, views, metadata=metadata, relations_last_built=stamp, legacy=legacy_policy)
        replace_artist_family_projection_in_transaction(
            connection, views, relations_last_built=stamp, legacy=legacy_policy)
    _store_compatibility_state(connection, library_id, metadata, stamp)


def _finish_publication(connection, context, metadata, result, *, reason, config, legacy_views=None, prepare_compatibility=False, compatibility_preparer=None):
    library_id = context['library_id']
    if prepare_compatibility:
        # The library-wide compatibility build runs only for the explicit preparation that hands it in, never
        # for a write's publication (6.5, BI-04): a write's path cannot reach it.
        if compatibility_preparer is None:
            raise RuntimeError('Compatibility preparation runs only from prepare_relation_compatibility.')
        compatibility_preparer(connection, context, metadata, legacy_views)
    if legacy_views is not None:
        rebuilt = _first_row(connection.execute('select library.local_relation_compatibility_views(%s) as views', (library_id,)))
        if not rebuilt or not _relation_views_equal(rebuilt['views'], legacy_views):
            raise RuntimeError('Legacy publication differs from the scoped source rebuild; journal retained.')
    metadata['status'] = 'ready'
    connection.execute('update library.local_relation_projection_state set source_fingerprint=%s,last_publication_xid=pg_current_xact_id() where library_id=%s',
                       (metadata['source_fingerprint'], library_id))
    gallery_context = _store_compatibility_state(
        connection, library_id, metadata, result['relations_last_built'], gallery_context=config is not None)
    bridge_started = perf_counter()
    # 0312: the relation views live only in their indexed rows. The library row keeps just the projection
    # marker, written when a replay changes it; a save that leaves it as it was never rewrites the row.
    if metadata != (context.get('metadata') or {}):
        # Its gallery triggers may move the generation: the context is read again below.
        gallery_context = None
        connection.execute("""update library.libraries set metadata=jsonb_set(metadata,
            '{scan_cache,relation_projection}',%(metadata)s::jsonb),updated_at=now() where id=%(library_id)s""",
            {'library_id': library_id, 'metadata': _jsonb(metadata)})
    baseline_ready = keep_journal = False
    membership = None
    if config is not None:
        from music_app.services.gallery_projection_postgres import (
            gallery_membership_baseline,
            gallery_membership_baseline_ready,
            gallery_membership_headers_behind,
        )
        # Read once: the checks below and the patch that follows share these headers.
        membership = gallery_membership_baseline(connection, context=gallery_context)
        baseline_ready = gallery_membership_baseline_ready(
            connection, result['first_gallery_generation'], baseline=membership)
        # R3: the journal is never emptied ahead of the headers. A save leaves these albums journaled when a
        # header is behind the journal's floor; the journal's owner (this replay) realigns it below instead.
        keep_journal = reason != 'pending_source_changes' and not baseline_ready and (
            gallery_membership_headers_behind(connection, result['first_gallery_generation'], baseline=membership))
    if not keep_journal:
        connection.execute('delete from library.local_relation_dirty_albums where library_id=%s and album_id=any(%s::bigint[])',
                           (library_id, result['processed_relation_album_ids']))
    result['relation_compatibility_bridge_ms'] = (perf_counter() - bridge_started) * 1000
    if config is not None:
        from music_app.services.gallery_membership_catch_up import (
            catch_up_lagging_headers, change_log_params, log_published_albums,
        )
        from music_app.services.gallery_projection_postgres import (
            GalleryPublicationConflict,
            patch_gallery_membership_in_transaction,
            patch_membership_per_header_in_transaction,
        )
        if result['first_gallery_generation'] is None:
            raise RuntimeError('Affected library changes have no gallery publication journal.')
        target_generation = None
        if context.get('gallery_generation') is not None:
            start = int(context['gallery_generation'])
            # The membership baseline just read the generation; only a changed one needs its owner.
            current = membership['context'] if membership is not None else None
            if current is None or int(current['generation']) != start:
                current = _first_row(connection.execute("""select generation,
                    last_invalidation_xid=pg_current_xact_id_if_assigned() as owned
                    from library.gallery_projection_state where library_id=%s""", (library_id,)))
            target_generation = int(current['generation'])
            if target_generation != start and not (
                not context.get('gallery_owned') and current.get('owned')
                and target_generation == start + 1
            ):
                raise GalleryPublicationConflict('Library sources changed during scoped publication; retry reconciliation.')
        # Logged in the statement that patches the headers, so a lagging header's catch-up below includes this
        # publication's albums; a publication that patched no header logs them in a statement of its own.
        change_log = None if target_generation is None else change_log_params(
            library_id, target_generation,
            result['affected_relation_album_ids'], result['affected_relation_album_keys'])
        if baseline_ready:
            with persistence_stage('relation_publication.gallery_membership'):
                patch_gallery_membership_in_transaction(
                    connection, config, affected_album_ids=result['affected_relation_album_ids'],
                    affected_album_keys=result['affected_relation_album_keys'],
                    alias_to_canonical=result['affected_relation_aliases'],
                    resolved_alias_names=result.get('affected_relation_alias_names'),
                    expected_generation=result['first_gallery_generation'],
                    expected_target_generation=target_generation, baseline=membership, change_log=change_log,
                )
        else:
            # Edits always save (R3/R4): headers at different generations are each patched from their own.
            # One behind the journal's floor (a restored database, an interrupted startup) keeps the
            # journal, and the owner's drain realigns it.
            with persistence_stage('relation_publication.gallery_membership'):
                lagging = patch_membership_per_header_in_transaction(
                    connection, config, affected_album_ids=result['affected_relation_album_ids'],
                    affected_album_keys=result['affected_relation_album_keys'],
                    alias_to_canonical=result['affected_relation_aliases'],
                    resolved_alias_names=result.get('affected_relation_alias_names'),
                    journal_floor_generation=result['first_gallery_generation'],
                    expected_target_generation=target_generation, baseline=membership, change_log=change_log,
                )
        if change_log is not None and not change_log.get('written'):
            with persistence_stage('relation_publication.gallery_change_log'):
                log_published_albums(
                    connection, library_id, target_generation,
                    result['affected_relation_album_ids'], result['affected_relation_album_keys'],
                )
        if not baseline_ready:
            if lagging and reason == 'pending_source_changes':
                # By key from the change log, or handed to the batched background catch-up (0344): never a
                # whole-scope snapshot in the drain (owner, 12-04).
                with persistence_stage('relation_publication.gallery_catch_up'):
                    result['gallery_catch_up'] = catch_up_lagging_headers(connection, config)
            elif lagging:
                result['gallery_headers_behind_journal'] = lagging
    return result


def tag_edit_baseline_ready(config, *, connect=None, track_paths=()):
    """Read only projection markers before any physical media write.

    Pending journal rows for other albums are published with the edit; only a
    pending change to an edited album, detached tracks, or the library refuses.
    """
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.gallery_projection_postgres import BUILDER_VERSION
    with (connect or relations._connect)(config['ALBUM_HAVEN_APP_DATABASE_URL']) as connection:
        row = _first_row(connection.execute("""select
            context.normalized_builder_version=%(relation_version)s
            and context.metadata->>'status'='ready'
            and context.metadata->>'builder_version'=%(relation_version)s
            and state.source_fingerprint=context.metadata->>'source_fingerprint'
          and exists(select 1 from library.local_relation_compatibility_state compatibility
            where compatibility.library_id=state.library_id
              and """ + COMPATIBILITY_SEMANTICS_SQL + """
              and compatibility.source_fingerprint=state.source_fingerprint
              and compatibility.last_publication_xid=state.last_publication_xid)
            and not exists(select 1 from library.local_relation_dirty_albums dirty
              where dirty.library_id=context.library_id and (dirty.album_id<=0 or dirty.album_id in (
                select tracks.album_id from library.local_track_files files
                join library.local_tracks tracks on tracks.id=files.track_id
                where tracks.library_id=context.library_id and files.private_path=any(%(paths)s::text[]))))
            and exists(select 1 from library.gallery_membership_headers header
              where header.library_id=context.library_id and header.builder_version=%(gallery_version)s)
            and not exists(select 1 from library.gallery_membership_headers header
              join library.gallery_projection_state gallery on gallery.library_id=header.library_id
              where header.library_id=context.library_id and header.builder_version=%(gallery_version)s
                and header.source_generation<>coalesce((select min(dirty.first_gallery_generation)
                  from library.local_relation_dirty_albums dirty where dirty.library_id=context.library_id),
                  gallery.generation)) as ready
            from (""" + _CONTEXT + """) context
            join library.local_relation_projection_state state on state.library_id=context.library_id""",
            {'relation_version': relations.RELATION_PROJECTION_BUILDER_VERSION, 'gallery_version': BUILDER_VERSION,
             'paths': sorted({variant for path in track_paths for variant in (str(path), str(Path(path)))})}))
    return bool(row and row.get('ready'))



def prepare_relation_compatibility(config, *, connect=None, cancel_requested=None, progress=None):
    """Prove both contracts from cached facts before enabling mixed-version writes.

    Whole-library work: only the one-time compatibility backfill (run_relation_compatibility_backfill) calls it,
    never a request, a save or the job's keyed replay."""
    from functools import partial
    from music_app.services import relation_projection_postgres as relations

    step = progress or (lambda _phase: None)
    preparer = partial(_prepare_compatibility_in_transaction, cancel_requested=cancel_requested, progress=step)
    connector = connect or relations._connect
    with connector(config['ALBUM_HAVEN_APP_DATABASE_URL']) as connection, relations._cancel_active_connection_on_request(connection, cancel_requested):
        connection.execute(relations.inventory_publication_advisory_lock_sql(caller="relation_upgrade"))
        connection.execute(relations.relation_projection_advisory_lock_sql())
        context = _first_row(connection.execute(_CONTEXT))
        if not context or context.get('normalized_builder_version') != relations.RELATION_PROJECTION_BUILDER_VERSION:
            raise RuntimeError('Current normalized relation index is required for compatibility preparation.')
        library_id = context['library_id']
        state = _compatibility_state(connection, library_id)
        pending = _first_row(connection.execute(
            'select 1 from library.local_relation_dirty_albums where library_id=%s limit 1', (library_id,)))
        if pending:
            step('Replaying journaled albums')
            result = publish_affected_relation_projection(
                connection, reason='pending_source_changes', config=config,
                cancel_requested=cancel_requested, prepare_compatibility=True,
                compatibility_preparer=preparer)
            result['compatibility_prepared'] = True
            return result
        step('Reading the published relations')
        snapshot = relations._relation_projection_scan_cache_from_row(
            _first_row(connection.execute(relations._load_relation_projection_sql())))
        snapshot['relation_views'] = _stored_legacy_views(connection, library_id)
        if relations.relation_projection_stale_reason(snapshot):
            raise relations.RelationInitializationRequired('Legacy publication is not ready for compatibility preparation.')
        metadata = dict(context.get('metadata') or {})
        if (metadata.get('source_fingerprint') != context.get('normalized_source_fingerprint')
                or metadata.get('built_from_fingerprint') != context.get('normalized_source_fingerprint')):
            raise relations.RelationInitializationRequired('Source fingerprint changed without journal evidence; compatibility preparation refused.')
        legacy_views = snapshot.get('relation_views')
        if (state is not None and state['source_fingerprint'] == context.get('normalized_source_fingerprint')
                and state['publication_xid'] == context.get('normalized_publication_xid')):
            shadow = _first_row(connection.execute(
                'select library.local_relation_compatibility_views(%s) as views', (library_id,)))
            if not shadow or not _relation_views_equal(shadow['views'], legacy_views):
                raise RuntimeError('Legacy publication differs from proven compatibility entries; journal retained.')
            return {'compatibility_prepared': False}
        preparer(connection, context, metadata, legacy_views)
        connection.execute(
            'update library.local_relation_projection_state set last_publication_xid=pg_current_xact_id() where library_id=%s',
            (library_id,))
        return {'compatibility_prepared': True}


def relation_reconciliation_plan(config, *, connect=None):
    """What the reconciliation job does next, from keyed reads only (no snapshot decode):

    - ``none``: nothing journaled and the compatibility evidence matches the published index;
    - ``replay``: the evidence is current and journaled albums wait: they replay by key;
    - ``backfill``: the evidence is missing, does not match the published index, or a library-wide change
      waits: only the one-time compatibility backfill proves it. ``evidence`` names that state, and
      ``attempted`` is the backfill already recorded for it (it never runs twice for one state).
    """
    from music_app.services import relation_projection_postgres as relations
    with (connect or relations._connect)(config['ALBUM_HAVEN_APP_DATABASE_URL']) as connection:
        context = _first_row(connection.execute(_CONTEXT))
        if context is None or context.get('normalized_builder_version') != relations.RELATION_PROJECTION_BUILDER_VERSION:
            return {'action': 'none'}
        library_id = context['library_id']
        journal = _first_row(connection.execute("""select
              exists(select 1 from library.local_relation_dirty_albums where library_id=%(id)s) as pending,
              exists(select 1 from library.local_relation_dirty_albums where library_id=%(id)s and album_id<0) as library_wide""",
            {'id': library_id}))
        state = _compatibility_state(connection, library_id)
    fingerprint = context.get('normalized_source_fingerprint')
    metadata = context.get('metadata') or {}
    evidence_current = state is not None and (
        state['source_fingerprint'] == fingerprint and state['publication_xid'] == context.get('normalized_publication_xid'))
    if evidence_current and not journal['pending']:
        return {'action': 'none'}
    # The same conditions that make a pending replay prove the legacy contract (publish_affected_relation_projection).
    legacy_replay = journal['library_wide'] or (fingerprint is not None and (
        metadata.get('source_fingerprint') != fingerprint or metadata.get('built_from_fingerprint') != fingerprint))
    if evidence_current and not legacy_replay:
        return {'action': 'replay'}
    evidence = {'source_fingerprint': fingerprint, 'publication_xid': context.get('normalized_publication_xid')}
    attempt = context.get('compatibility_backfill') or {}
    attempted = attempt if all(attempt.get(key) == value for key, value in evidence.items()) else None
    return {'action': 'backfill', 'evidence': evidence, 'attempted': attempted}


def relation_reconciliation_due(config, *, connect=None):
    """Whether tag edits would refuse for want of reconciliation (keyed reads only)."""
    return relation_reconciliation_plan(config, connect=connect)['action'] != 'none'


_SAME_BACKFILL_STATE = """coalesce(metadata,'{}'::jsonb) ? 'relation_compatibility_backfill'
    and metadata->'relation_compatibility_backfill'->>'source_fingerprint' is not distinct from %(fingerprint)s
    and metadata->'relation_compatibility_backfill'->>'publication_xid' is not distinct from %(xid)s"""


def _update_backfill_record(config, connect, evidence, assignment, guard, record=None):
    from music_app.services import relation_projection_postgres as relations
    with (connect or relations._connect)(config['ALBUM_HAVEN_APP_DATABASE_URL']) as connection:
        row = _first_row(connection.execute(
            'update library.libraries set metadata=' + assignment + ',updated_at=now()'
            ' where id=(select context.library_id from (' + _CONTEXT + ') context) and ' + guard + ' returning id',
            {'record': _jsonb(record), 'fingerprint': evidence.get('source_fingerprint'),
             'xid': evidence.get('publication_xid')}))
    return row is not None


def _record_compatibility_backfill(config, connect, evidence, *, status, claim=False, **details):
    """Persist the backfill's outcome for one evidence state on its own committed connection. With ``claim``
    it records the start only when no attempt is recorded for that state, and returns whether it did."""
    record = {**evidence, 'status': status, 'recorded_at': datetime.now(timezone.utc).isoformat(), **details}
    return _update_backfill_record(
        config, connect, evidence,
        "coalesce(metadata,'{}'::jsonb)||jsonb_build_object('relation_compatibility_backfill',%(record)s::jsonb)",
        ('not (' + _SAME_BACKFILL_STATE + ')') if claim else _SAME_BACKFILL_STATE, record)


def _forget_compatibility_backfill(config, connect, evidence):
    """A cancelled backfill (shutdown) rolled back: the next start may run it for the same state."""
    _update_backfill_record(
        config, connect, evidence, "metadata-'relation_compatibility_backfill'",
        "metadata->'relation_compatibility_backfill'->>'status'='running' and " + _SAME_BACKFILL_STATE)


def forget_compatibility_backfill_attempt(config, *, connect=None):
    """The owner's retry: the recorded backfill attempt no longer stops a run for the same evidence state."""
    _update_backfill_record(config, connect, {}, "metadata-'relation_compatibility_backfill'",
                            "coalesce(metadata,'{}'::jsonb) ? 'relation_compatibility_backfill'")


# Reading or replaying, both builds, the contract check and the evidence write.
BACKFILL_STEPS = 6


def run_relation_compatibility_backfill(config, evidence, *, attempted=None, connect=None, cancel_requested=None, progress=None):
    """The one-time compatibility backfill: whole-library preparation and the shadow-equality check, run by the
    reconciliation job only when the evidence is missing or does not match the published index.

    At most once per evidence state: the attempt is recorded (committed) before the work, so a retry, a later
    request or a restart for the same state parks at once. Any failure parks with
    ``RelationInitializationRequired`` (no backoff retry); a shutdown cancels it cooperatively and forgets the
    attempt, since nothing was written. Each phase reports through ``progress`` for /status.
    """
    from music_app.services import relation_projection_postgres as relations

    report = progress or (lambda _update: None)
    if attempted is not None or not _record_compatibility_backfill(
            config, connect, evidence, status='running', claim=True, started_at=datetime.now(timezone.utc).isoformat()):
        earlier = (attempted or {}).get('error') or (attempted or {}).get('status') or 'another process'
        raise relations.RelationInitializationRequired(
            f'The compatibility backfill already ran for this library state ({earlier}); journal retained.')
    started = perf_counter()
    phases = []

    def elapsed_ms():
        return round((perf_counter() - started) * 1000)

    def step(phase):
        relations._raise_if_projection_cancelled(cancel_requested)
        phases.append(phase)
        report({'state': 'running', 'phase': phase, 'step': len(phases), 'steps': BACKFILL_STEPS,
                'elapsed_ms': elapsed_ms()})

    try:
        result = prepare_relation_compatibility(config, connect=connect, cancel_requested=cancel_requested,
                                                progress=step)
    except Exception as error:
        last_phase = phases[-1] if phases else ''
        if isinstance(error, InterruptedError) or (cancel_requested is not None and cancel_requested.is_set()):
            _forget_compatibility_backfill(config, connect, evidence)
            report({'state': 'cancelled', 'phase': last_phase, 'elapsed_ms': elapsed_ms()})
            raise InterruptedError('The compatibility backfill was cancelled.') from error
        message = str(error) or type(error).__name__
        _record_compatibility_backfill(config, connect, evidence, status='parked', error=message,
                                       phase=last_phase, duration_ms=elapsed_ms())
        report({'state': 'parked', 'phase': last_phase, 'error': message, 'elapsed_ms': elapsed_ms()})
        if isinstance(error, relations.RelationInitializationRequired):
            raise
        raise relations.RelationInitializationRequired(
            f'The compatibility backfill failed ({type(error).__name__}: {message}); journal retained.') from error
    duration_ms = elapsed_ms()
    _record_compatibility_backfill(config, connect, evidence, status='completed', duration_ms=duration_ms)
    report({'state': 'completed', 'phase': 'Done', 'step': BACKFILL_STEPS, 'steps': BACKFILL_STEPS,
            'elapsed_ms': duration_ms})
    return result


# Journaled albums one replay transaction publishes (2026-12-01): a replay of all 14,671 albums of the
# synthetic-large library ran over 2 h as one transaction, holding the inventory lock that every save waits for.
REPLAY_BATCH_ALBUMS = 250


def _replayed(result, replayed, progress):
    if progress is not None:
        progress({'state': 'completed', 'step': replayed['albums'], 'steps': replayed['albums']})
    return {'initialized': True, 'updated': True, **result, 'replayed': replayed}


def ensure_pending_relation_projection_ready(config, *, connect=None, cancel_requested=None, keyed_only=False,
                                             progress=None):
    """Replay journaled old-writer changes through the same atomic scoped path, a batch of albums at a time.

    Each batch is its own short transaction under the inventory and relation locks, takes the next
    ``REPLAY_BATCH_ALBUMS`` journaled albums by key and acknowledges only those, so a save waits at most one
    batch; the replay steps aside for requests in flight between batches and reports each batch to
    ``progress``. A library-wide marker or changed source evidence still replays the whole journal at once:
    proving the legacy contract needs all of it. Copy-link marks left without a journaled album are worked off after the
    journal, a batch of ``REPLAY_BATCH_ALBUMS`` marks in a transaction of its own."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.foreground_requests import step_aside

    connector = connect or relations._connect
    replayed = {'batches': 0, 'albums': 0}
    result = None
    # One connection; each batch commits its own transaction, which releases both locks before the next.
    with connector(config['ALBUM_HAVEN_APP_DATABASE_URL']) as connection, relations._cancel_active_connection_on_request(connection, cancel_requested):
        while True:
            connection.execute(relations.inventory_publication_advisory_lock_sql(caller="relation_replay"))
            connection.execute(relations.relation_projection_advisory_lock_sql())
            held_from = perf_counter()  # every save waits for these two locks: the line below says how long
            # The journal's size, and at its end whether a mark waits that no journaled album brings, ride on the
            # context read: one statement per batch.
            context = _first_row(connection.execute(
                'select context.*, journal.pending_albums, journal.pending_albums<=%s and coalesce('
                ' (select true from library.copy_link_marks marks where marks.library_id=context.library_id'
                '  and (select true from library.local_relation_dirty_albums dirty'
                '    where dirty.library_id=marks.library_id and dirty.album_id=marks.album_id) is null limit 1),'
                ' false) as marks_left from (' + _CONTEXT + ') context cross join lateral ('
                ' select count(*) as pending_albums from library.local_relation_dirty_albums dirty'
                ' where dirty.library_id=context.library_id) journal', (REPLAY_BATCH_ALBUMS,)))
            if context is None or context.get('normalized_builder_version') != relations.RELATION_PROJECTION_BUILDER_VERSION:
                return {'initialized': False}
            pending = context['pending_albums']
            if not pending:
                if context['marks_left']:
                    _work_off_copy_link_marks(connection, context['library_id'])
                    connection.commit()
                    relations._raise_if_projection_cancelled(cancel_requested)
                    step_aside()
                    continue
                if result is None:
                    return {'initialized': True, 'updated': False}
                return _replayed(result, replayed, progress)
            result = publish_affected_relation_projection(
                connection, config=config, reason='pending_source_changes', cancel_requested=cancel_requested,
                keyed_only=keyed_only, replay_batch_albums=REPLAY_BATCH_ALBUMS, context=context)
            processed = len(result['processed_relation_album_ids'])
            if not processed:
                raise RuntimeError('A relation journal replay batch acknowledged no album; journal retained.')
            connection.commit()
            replayed['batches'] += 1
            replayed['albums'] += processed
            remaining = pending - processed
            logging.getLogger(__name__).info('Relation journal replay batch=%s albums=%s remaining=%s held_ms=%.0f',
                                             replayed['batches'], processed, remaining,
                                             (perf_counter() - held_from) * 1000)
            if remaining <= 0 and not context['marks_left'] and not result.get('copy_links_left'):
                # Albums journaled after this batch's count are the next drain's: their writers queue it.
                return _replayed(result, replayed, progress)
            if progress is not None:
                progress({'state': 'running', 'phase': 'Publishing changed albums', 'step': replayed['albums'],
                          'steps': replayed['albums'] + remaining})
            relations._raise_if_projection_cancelled(cancel_requested)
            step_aside()


def initialize_scoped_relation_projection(config, *, connect=None):
    """Explicit pre-serving upgrade; full inventory work is allowed only here."""
    from music_app.services.relation_projection_postgres import _ensure_relation_projection_ready
    result = _ensure_relation_projection_ready({**config, 'SHARED_LIBRARY_BROWSE_ONLY': False}, connect=connect,
                                               allow_initialized_rebuild=True)
    return {**result, **load_current_relation_state(config, connect=connect)}


def load_current_relation_state(config, *, connect=None):
    from music_app.services.relation_projection_postgres import _connect
    from music_app.services.cache import deserialize_relation_views
    with (connect or _connect)(config['ALBUM_HAVEN_APP_DATABASE_URL']) as connection:
        row = _first_row(connection.execute('select context.*, library.local_relation_views(context.library_id) as relation_views '
                                 'from (' + _CONTEXT + ') context'))
    if row is None or not isinstance(row.get('relation_views'), Mapping):
        raise RuntimeError('Current relation state could not resolve the local library.')
    return {'relation_views': deserialize_relation_views(row['relation_views']),
            'relations_last_built': float(row.get('relations_last_built') or 0),
            'relation_patch_revision': int(row.get('inventory_mutation_revision') or 0)}


def _patch_family_links(connection, views, affected_names, stamp, *, legacy=False):
    from music_app.services import artist_family_postgres as family
    from music_app.services.library_inventory_postgres import local_inventory_identity_key
    rows = family._projection_rows(views, relations_last_built=stamp,
        relationship_source=family._LEGACY_RELATIONSHIP_SOURCE if legacy else family._RELATIONSHIP_SOURCE)
    params = {'rows': _jsonb(rows), 'row_count': len(rows), 'relationship_source': family._LEGACY_RELATIONSHIP_SOURCE if legacy else family._RELATIONSHIP_SOURCE,
              'affected_keys': sorted({local_inventory_identity_key(name) for name in affected_names})}
    if rows:
        count = _first_row(connection.execute(family._count_artist_family_projection_replacement_rows_sql(), params))
        if int(count.get('replacement_row_count') or 0) != len(rows):
            raise RuntimeError('Affected artist-family projection did not resolve every identity.')
    connection.execute(family._replace_artist_family_projection_sql(legacy=legacy), params)


def _patch_search_rows(connection, views, affected_names, metadata, stamp, *, legacy=False):
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.library_inventory_postgres import local_inventory_identity_key
    keys = sorted({local_inventory_identity_key(name) for name in affected_names} - {''})
    rows = {row['normalized_artist_key']: row for row in relations._artist_search_projection_rows(views)}
    for start in range(0, len(keys), 256):
        batch = keys[start:start + 256]
        connection.execute(relations._patch_artist_search_projection_sql(legacy=legacy), {
            'affected_normalized_keys': batch, 'rows': _jsonb([rows[key] for key in batch if key in rows]),
            'builder_version': metadata['builder_version'], 'source_fingerprint': metadata['source_fingerprint'],
            'relations_last_built': stamp,
        })


def apply_relation_view_patch(current, patch):
    """Apply a committed delta to a process-local full-view compatibility cache."""
    if not isinstance(current, Mapping) or not isinstance(patch, Mapping):
        raise TypeError('Relation delta requires current views and a patch.')
    result = dict(current)
    removals, additions = patch.get('remove', {}), patch.get('upsert', {})
    for section, member in _LIST_KEYS.items():
        removed = set(removals.get(section, []))
        replacement = {str(value if member is None else value[member]): value for value in additions.get(section, [])}
        retained = [value for value in current.get(section, [])
                    if str(value if member is None else value[member]) not in removed | replacement.keys()]
        result[section] = sorted([*retained, *replacement.values()],
                                key=lambda value: (str(value.get('label') or value['family']).casefold(), value['family'])
                                if section == 'sidebar_families' else (str(value if member is None else value[member]).casefold(),))
    for section in _MAP_KEYS:
        removed = set(removals.get(section, []))
        result[section] = {key: value for key, value in current.get(section, {}).items() if key not in removed}
        result[section].update(additions.get(section, {}))
    return result


def apply_committed_relation_state(state, result, *, config=None):
    patch = result.get('relation_view_patch')
    if isinstance(patch, Mapping):
        revision = int(result.get('relation_patch_revision') or 0)
        if revision < int(state.get('relation_patch_revision') or 0):
            return
        previous_revision = state.get('relation_patch_revision')
        base_revision = result.get('relation_patch_base_revision')
        complete_transaction_delta = (
            previous_revision is not None and base_revision is not None
            and int(base_revision) == int(previous_revision)
            and 0 <= int(base_revision) <= revision
        )
        if previous_revision is None or (revision > int(previous_revision) + 1 and not complete_transaction_delta):
            if config is None:
                raise RuntimeError('A relation revision gap requires a current database view.')
            state.update(load_current_relation_state(config))
            return
        state['relation_views'] = apply_relation_view_patch(state.get('relation_views') or {}, patch)
        state['relation_patch_revision'] = revision
    elif isinstance(result.get('relation_views'), dict):
        state['relation_views'] = dict(result['relation_views'])
        if 'relation_patch_revision' in result:
            state['relation_patch_revision'] = int(result['relation_patch_revision'])
    else:
        raise RuntimeError('Postgres persistence returned no canonical relation projection state.')
    state['relations_last_built'] = float(result.get('relations_last_built') or 0)
