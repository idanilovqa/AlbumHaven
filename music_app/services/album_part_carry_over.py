"""What an album's parts take from it when it separates.

At the split itself, and only then, each new part gets what the album held for the whole album: every
account's album rating, the artist identity with its source (a manual one stays manual: the tag's artist
was the same), the ignored versions and manual version links that name the album, and the album-wide
Problematic Files ignores. A disc rating goes only to the part that holds that disc's tracks. The album
keeping the key keeps all of it. The web cover and its recorded origin come with the part's album row,
which library.move_album_part_tracks copies from the album (0429); nothing here makes it the user's choice.

A part that exists already takes nothing, so a later pass never copies again over what the user changed
or removed on a part. ``carry_to_parts`` runs in the transaction of the move that created the parts, with
the (base key, part key) pairs of the parts that move created.

The one-time repair of albums separated before carry-over (``proven_only``) copies only what a part lacks
and what the album held unchanged since the part was created; ``unproven`` lists the rest.
"""
from __future__ import annotations

from collections.abc import Iterable

# The disc's identity within its album, as album_ratings_postgres.album_disc_key computes it from a track
# (alias `tracks`) and its file (alias `files`).
DISC_KEY_SQL = """(case
    when disc.raw ~ '^[0-9]+$' then coalesce(nullif(ltrim(disc.raw, '0'), ''), '0')
    when disc.raw <> '' then disc.raw
    when tracks.disc_number >= 1 then tracks.disc_number::text
    else '' end)"""
_DISC_RAW_SQL = """cross join lateral (select lower(regexp_replace(btrim(split_part(
    coalesce(files.metadata #>> '{scan_cache,file_entry,disc_number_raw}', ''), '/', 1)), '\\s+', ' ', 'g')) as raw)
    as disc"""

_SPLITS = """unnest(%(base_keys)s::text[], %(part_keys)s::text[]) as split(base_key, part_key)
  join library.local_albums as part on part.library_id = %(library_id)s and part.album_key = split.part_key"""


def _proven(alias: str, column: str = "updated_at") -> str:
    """The repair's condition: the album's row is as it was when the part was created."""
    return f"and (not %(proven_only)s or {alias}.{column} <= part.first_seen_at)"


_CARRY_STATEMENTS = (
    f"""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance, created_at, updated_at,
                                   metadata)
    select rated.account_id, rated.library_id, split.part_key, rated.rating, rated.provenance, rated.created_at,
           rated.updated_at, rated.metadata
    from {_SPLITS}
    join app.album_ratings as rated on rated.library_id = part.library_id and rated.album_key = split.base_key
    where true {_proven("rated")}
    on conflict do nothing""",
    f"""insert into app.album_disc_ratings (account_id, library_id, album_key, disc_key, rating, provenance, created_at,
                                        updated_at, metadata)
    select rated.account_id, rated.library_id, split.part_key, rated.disc_key, rated.rating, rated.provenance,
           rated.created_at, rated.updated_at, rated.metadata
    from {_SPLITS}
    join app.album_disc_ratings as rated on rated.library_id = part.library_id and rated.album_key = split.base_key
    where exists (select 1 from library.local_tracks as tracks
                  left join library.local_track_files as files on files.track_id = tracks.id
                  {_DISC_RAW_SQL}
                  where tracks.album_id = part.id and {DISC_KEY_SQL} = rated.disc_key)
      {_proven("rated")}
    on conflict do nothing""",
    f"""insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, decision_source,
        evidence, tag_differs, matcher_version, created_at, updated_at, decided_by_account_id, decided_at)
    select chosen.library_id, split.part_key, chosen.artist_mbid, chosen.decision_source, chosen.evidence,
           chosen.tag_differs, chosen.matcher_version, chosen.created_at, chosen.updated_at,
           chosen.decided_by_account_id, chosen.decided_at
    from {_SPLITS}
    join library.local_album_artist_identities as chosen
      on chosen.library_id = part.library_id and chosen.album_key = split.base_key
    where true {_proven("chosen")}
    on conflict do nothing""",
    f"""insert into library.ignored_versions (library_id, version_key, created_at, metadata)
    select ignored.library_id, split.part_key, ignored.created_at, ignored.metadata
    from {_SPLITS}
    join library.ignored_versions as ignored
      on ignored.library_id = part.library_id and ignored.version_key = split.base_key
    where true {_proven("ignored", "created_at")}
    on conflict do nothing""",
    f"""insert into library.manual_versions (library_id, child_key, parent_key, created_at, updated_at, metadata)
    select linked.library_id, split.part_key, linked.parent_key, linked.created_at, linked.updated_at, linked.metadata
    from {_SPLITS}
    join library.manual_versions as linked
      on linked.library_id = part.library_id and linked.child_key = split.base_key
    where true {_proven("linked")}
    on conflict do nothing""",
    # An album-wide ignore is keyed "<album key>::<problem>"; the part's names its own key.
    f"""insert into library.ignored_repairs (library_id, repair_key, created_at, metadata)
    select ignored.library_id, split.part_key || substr(ignored.repair_key, length(split.base_key) + 1),
           ignored.created_at, jsonb_set(ignored.metadata, '{{album_key}}', to_jsonb(split.part_key))
    from {_SPLITS}
    join library.ignored_repairs as ignored
      on ignored.library_id = part.library_id and ignored.metadata ->> 'album_key' = split.base_key
    where starts_with(ignored.repair_key, split.base_key || '::')
      and not starts_with(ignored.repair_key, split.base_key || '::part::')
      {_proven("ignored", "created_at")}
    on conflict do nothing""",
)


def carry_to_parts(connection, library_id: int, splits: Iterable[tuple[str, str]], *,
                   proven_only: bool = False) -> None:
    """Copy the album's choices to each (base key, part key) part: one statement per kind for the batch."""
    pairs = sorted(set(splits))
    if not pairs:
        return
    parameters = {"library_id": int(library_id), "base_keys": [base for base, _part in pairs],
                  "part_keys": [part for _base, part in pairs], "proven_only": bool(proven_only)}
    for statement in _CARRY_STATEMENTS:
        connection.execute(statement, parameters)


# The repair's report: what a part lacks that the album changed after the part was created, so that it cannot
# be shown to come from the split.
UNPROVEN_SQL = f"""
    select split.base_key, split.part_key, lacking.kind
    from {_SPLITS}
    cross join lateral (
      select 'album rating' as kind from app.album_ratings rated
      where rated.library_id = part.library_id and rated.album_key = split.base_key
        and rated.updated_at > part.first_seen_at
        and not exists (select 1 from app.album_ratings own where own.library_id = part.library_id
                        and own.album_key = part.album_key and own.account_id = rated.account_id)
      union all
      select 'disc rating' from app.album_disc_ratings rated
      where rated.library_id = part.library_id and rated.album_key = split.base_key
        and rated.updated_at > part.first_seen_at
        and not exists (select 1 from app.album_disc_ratings own where own.library_id = part.library_id
                        and own.album_key = part.album_key and own.account_id = rated.account_id
                        and own.disc_key = rated.disc_key)
      union all
      select 'artist identity' from library.local_album_artist_identities chosen
      where chosen.library_id = part.library_id and chosen.album_key = split.base_key
        and chosen.updated_at > part.first_seen_at
        and not exists (select 1 from library.local_album_artist_identities own
                        where own.library_id = part.library_id and own.album_key = part.album_key)
      union all
      select 'ignored version' from library.ignored_versions ignored
      where ignored.library_id = part.library_id and ignored.version_key = split.base_key
        and ignored.created_at > part.first_seen_at
      union all
      select 'manual version link' from library.manual_versions linked
      where linked.library_id = part.library_id and linked.child_key = split.base_key
        and linked.updated_at > part.first_seen_at
    ) as lacking
    order by split.base_key, split.part_key, lacking.kind
"""


# Every part album of the library: the one-time repair's list, read once (a one-time, explicit run).
_PARTS_SQL = """
    select library_id, split_part(album_key, '::part::', 1) as base_key, album_key as part_key
    from library.local_albums where position('::part::' in album_key) > 0
    order by library_id, album_key
"""


def repair_earlier_splits(connection, *, apply: bool, report) -> list[tuple[str, str, str]]:
    """The parts separated before carry-over: what each lacks that cannot be shown to come from the split is
    reported and returned; with ``apply``, what can is copied, in one transaction."""
    by_library: dict[int, list[tuple[str, str]]] = {}
    for row in connection.execute(_PARTS_SQL).fetchall():
        by_library.setdefault(int(row["library_id"]), []).append((str(row["base_key"]), str(row["part_key"])))
    unproven: list[tuple[str, str, str]] = []
    for library_id, pairs in by_library.items():
        parameters = {"library_id": library_id, "base_keys": [base for base, _part in pairs],
                      "part_keys": [part for _base, part in pairs]}
        unproven.extend((str(row["base_key"]), str(row["part_key"]), str(row["kind"]))
                        for row in connection.execute(UNPROVEN_SQL, parameters).fetchall())
        if apply:
            carry_to_parts(connection, library_id, pairs, proven_only=True)
    report(f"{sum(map(len, by_library.values()))} part albums; "
           + ("copied what the album held unchanged since each split." if apply else "nothing changed (dry run)."))
    for base_key, part_key, kind in unproven:
        report(f"not copied, the album changed it after the split: {kind} of {base_key} -> {part_key}")
    if apply:
        connection.commit()
    return unproven
