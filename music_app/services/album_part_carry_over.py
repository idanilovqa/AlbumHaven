"""What an album's parts take from it when it separates.

At the split itself, and only then, each new part gets what the album held for the whole album: every
account's album rating, the artist identity with its source (a manual one stays manual: the tag's artist
was the same), the ignored versions and manual version links that name the album, and the album-wide
Problematic Files ignores. A disc rating goes only to the part that holds that disc's tracks. The album
keeping the key keeps all of it. The cover's recorded origin and web cover come with the part's album row,
which library.move_album_part_tracks copies from the album (0429); its cover file (cover_path, which that copy
leaves out) is carried here, so a copied cover equals its original. Nothing here makes it the user's choice.

Nothing of album research goes to a part: the web pages, facts, paid answers, given page and tag source are about the
whole album and stay with it, and none is paid for twice. A part's files are those the album was asked about (0526), so
no question about the part is asked by itself either.

A part that exists already takes nothing, so a later pass never copies again over what the user changed
or removed on a part. ``carry_to_parts`` runs in the transaction of the move that created the parts, with
the (base key, part key) pairs of the parts that move created.

The one-time repair of albums separated before carry-over (``proven_only``) copies only what a part lacks
and what the album held unchanged since the part was created; LACKING_SQL lists, per part, everything it lacks
with its value and whether it can be shown to come from the split.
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
    # The cover file, which 0429's copy of the album row leaves out. It has no date to prove it by, so the
    # repair lists it instead (LACKING_SQL).
    """update library.local_albums as target set cover_path = base.cover_path
    from unnest(%(base_keys)s::text[], %(part_keys)s::text[]) as split(base_key, part_key)
    join library.local_albums as base on base.library_id = %(library_id)s and base.album_key = split.base_key
    where not %(proven_only)s and target.library_id = %(library_id)s and target.album_key = split.part_key
      and target.cover_path is null and base.cover_path is not null""",
    # The album's copy links (copy_folder_links), which 0429's copy of the album row brings along: they were
    # worked out from the album's tracks before the split, never from the part's, so the part holds none.
    """update library.local_albums as target
    set metadata = target.metadata - 'stray_duplicate_of' - 'incomplete_copy_of'
    where not %(proven_only)s and target.library_id = %(library_id)s
      and target.album_key = any(%(part_keys)s::text[])
      and (target.metadata ? 'stray_duplicate_of' or target.metadata ? 'incomplete_copy_of')""",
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


# The repair's report: per part, what the album holds and the part lacks, with its value and whether it is
# proven to come from the split (the album's row unchanged since the part was created). A cover file has no
# date: it is never proven.
LACKING_SQL = f"""
    select split.base_key, split.part_key, lacking.kind, lacking.value, lacking.proven
    from {_SPLITS}
    join library.local_albums as base on base.library_id = part.library_id and base.album_key = split.base_key
    cross join lateral (
      select 'album rating' as kind, coalesce(rated.rating::text, 'not rated') as value,
             rated.updated_at <= part.first_seen_at as proven
      from app.album_ratings rated
      where rated.library_id = part.library_id and rated.album_key = split.base_key
        and not exists (select 1 from app.album_ratings own where own.library_id = part.library_id
                        and own.album_key = part.album_key and own.account_id = rated.account_id)
      union all
      select 'disc rating', rated.disc_key || ': ' || coalesce(rated.rating::text, 'not rated'),
             rated.updated_at <= part.first_seen_at
      from app.album_disc_ratings rated
      where rated.library_id = part.library_id and rated.album_key = split.base_key
        and exists (select 1 from library.local_tracks as tracks
                    left join library.local_track_files as files on files.track_id = tracks.id
                    {_DISC_RAW_SQL}
                    where tracks.album_id = part.id and {DISC_KEY_SQL} = rated.disc_key)
        and not exists (select 1 from app.album_disc_ratings own where own.library_id = part.library_id
                        and own.album_key = part.album_key and own.account_id = rated.account_id
                        and own.disc_key = rated.disc_key)
      union all
      select 'artist identity', chosen.artist_mbid::text || ' (' || chosen.decision_source || ')',
             chosen.updated_at <= part.first_seen_at
      from library.local_album_artist_identities chosen
      where chosen.library_id = part.library_id and chosen.album_key = split.base_key
        and not exists (select 1 from library.local_album_artist_identities own
                        where own.library_id = part.library_id and own.album_key = part.album_key)
      union all
      select 'ignored version', ignored.version_key, ignored.created_at <= part.first_seen_at
      from library.ignored_versions ignored
      where ignored.library_id = part.library_id and ignored.version_key = split.base_key
        and not exists (select 1 from library.ignored_versions own
                        where own.library_id = part.library_id and own.version_key = part.album_key)
      union all
      select 'manual version link', linked.parent_key, linked.updated_at <= part.first_seen_at
      from library.manual_versions linked
      where linked.library_id = part.library_id and linked.child_key = split.base_key
        and not exists (select 1 from library.manual_versions own
                        where own.library_id = part.library_id and own.child_key = part.album_key)
      union all
      select 'Problematic Files ignore', substr(ignored.repair_key, length(split.base_key) + 3),
             ignored.created_at <= part.first_seen_at
      from library.ignored_repairs ignored
      where ignored.library_id = part.library_id and ignored.metadata ->> 'album_key' = split.base_key
        and starts_with(ignored.repair_key, split.base_key || '::')
        and not starts_with(ignored.repair_key, split.base_key || '::part::')
        and not exists (select 1 from library.ignored_repairs own where own.library_id = part.library_id
                        and own.repair_key = part.album_key || substr(ignored.repair_key, length(split.base_key) + 1))
      union all
      select 'cover file', base.cover_path, false
      where part.cover_path is null and base.cover_path is not null
    ) as lacking
    order by split.base_key, split.part_key, lacking.kind, lacking.value
"""


# Every part album of the library: the one-time repair's list, read once (a one-time, explicit run).
_PARTS_SQL = """
    select library_id, split_part(album_key, '::part::', 1) as base_key, album_key as part_key
    from library.local_albums where position('::part::' in album_key) > 0
    order by library_id, album_key
"""


def repair_earlier_splits(connection, *, apply: bool, report, commit: bool = True) -> list[dict[str, object]]:
    """The parts separated before carry-over: everything each lacks of its album's, reported with its value as
    "would copy" (proven) or "not copied" (not proven), and returned. With ``apply``, the proven ones are
    copied, in one transaction."""
    by_library: dict[int, list[tuple[str, str]]] = {}
    for row in connection.execute(_PARTS_SQL).fetchall():
        by_library.setdefault(int(row["library_id"]), []).append((str(row["base_key"]), str(row["part_key"])))
    lacking: list[dict[str, object]] = []
    for library_id, pairs in by_library.items():
        parameters = {"library_id": library_id, "base_keys": [base for base, _part in pairs],
                      "part_keys": [part for _base, part in pairs]}
        lacking.extend(dict(row) for row in connection.execute(LACKING_SQL, parameters).fetchall())
        if apply:
            carry_to_parts(connection, library_id, pairs, proven_only=True)
    report(f"{sum(map(len, by_library.values()))} part albums; "
           + ("copied what is proven." if apply else "nothing changed (dry run)."))
    for item in lacking:
        verdict = ("copied" if apply else "would copy") if item["proven"] else "not copied, not proven"
        report(f"{verdict}: {item['kind']} {item['value']} of {item['base_key']} -> {item['part_key']}")
    if apply and commit:
        connection.commit()
    return lacking


# --- An automatic join (the separation pass putting a family's parts back on one album) ---------------------

# `families.albums` holds the family's albums, read once by separation_tracks_sql.
_ONE = "unnest(families.albums) one"
_PAIR = f"from {_ONE} join unnest(families.albums) other on other.id <> one.id"


# Two albums of the family (a row of `families`) hold different choices a join would have to drop one of: an
# album rating or disc rating of one account, an artist identity one of them was given by hand, different
# additional artwork, or different covers the user chose, further covers of an artbox included. Equal choices, and a
# choice only one holds, are no difference: the join carries those (carry_on_join, retire_vacated_local_albums).
# An origin 'user' alone proves no choice (library.cover_is_chosen): it counts only while no album of the family has
# a cover that was really chosen.
CHOICES_DIFFER_SQL = f"""(
    exists (select 1 {_PAIR}
            join app.album_ratings rated on rated.library_id = one.library_id and rated.album_key = one.album_key
            join app.album_ratings others on others.library_id = other.library_id
             and others.album_key = other.album_key and others.account_id = rated.account_id
            where rated.rating is distinct from others.rating)
    or exists (select 1 {_PAIR}
               join app.album_disc_ratings rated
                 on rated.library_id = one.library_id and rated.album_key = one.album_key
               join app.album_disc_ratings others on others.library_id = other.library_id
                and others.album_key = other.album_key and others.account_id = rated.account_id
                and others.disc_key = rated.disc_key
               where rated.rating is distinct from others.rating)
    or exists (select 1 {_PAIR}
               join library.local_album_artist_identities chosen
                 on chosen.library_id = one.library_id and chosen.album_key = one.album_key
                and chosen.decision_source = 'manual'
               join library.local_album_artist_identities others
                 on others.library_id = other.library_id and others.album_key = other.album_key
               where chosen.artist_mbid <> others.artist_mbid)
    or (select count(distinct artworks.chosen) from {_ONE}
        cross join lateral (select jsonb_agg(jsonb_build_array(art.slot, art.position, art.source_kind, art.cover_path,
                                                               art.remote_url) order by art.slot, art.position)
                            from library.local_album_additional_artworks art where art.album_id = one.id) as artworks(chosen)
        where artworks.chosen is not null) > 1
    or (select count(distinct jsonb_build_array(one.cover_path, one.metadata ->> 'remote_cover_url',
                                                one.metadata ->> 'selected_local_cover_source_path',
                                                library.further_covers(one.metadata)))
        from {_ONE}
        where library.cover_is_chosen(one.metadata)
           or (one.metadata ->> 'cover_selection_origin' = 'user'
               and not exists (select 1 from unnest(families.albums) sure
                               where library.cover_is_chosen(sure.metadata)))) > 1)"""

# The family's release decisions made by hand.
MANUAL_DECISIONS_SQL = f"""(
    select jsonb_agg(jsonb_build_object('album_key', decisions.album_key, 'state', decisions.state,
                                        'release', decisions.release_mbid::text,
                                        'release_group', decisions.release_group_mbid::text))
    from {_ONE}
    -- Each album's decision by its key (offset 0), then the test for a hand-made one: joined on that test, the
    -- table was read through once per album of the family.
    cross join lateral (select keyed.* from library.local_album_musicbrainz_releases keyed
                        where keyed.library_id = one.library_id and keyed.album_key = one.album_key
                        offset 0) decisions
    where decisions.decision_source = 'manual')"""


def choices_conflict(row, covering: tuple[str, str] | None) -> bool:
    """True when joining the family (its row of separation_tracks_sql) would drop a choice of the user's: two
    albums hold different ones (CHOICES_DIFFER_SQL), release decisions made by hand differ, or one names
    another release than the one joining the family; without a joining release, only parts hold one. A decision by
    hand for the joining release is carried. A rating row left with no rating (not rated, by hand) differs
    from a rating."""
    if row.get("choices_differ"):
        return True
    import json

    decisions = row.get("manual_decisions") or []
    decisions = json.loads(decisions) if isinstance(decisions, str) else list(decisions)
    if len({(item.get("state"), item.get("release"), item.get("release_group")) for item in decisions}) > 1:
        return True
    if covering is None:
        # No release joins the family: a choice only a part holds was made for that part, not for the joined
        # album. The album's own choice, carried to a part unchanged, is no difference: it goes with its row.
        return bool(decisions) and all("::part::" in str(item.get("album_key") or "") for item in decisions)
    return any(item.get("state") != "release" or covering[0] != "musicbrainz" or item.get("release") != covering[1]
               for item in decisions)


def joined_parts_sql(also: str = "") -> str:
    """Each emptied part (alias `part`) with the album its tracks joined (alias `base`), and ``also`` joined."""
    return f"""unnest(%(album_ids)s::bigint[], %(base_keys)s::text[]) as joined(album_id, base_key)
      join library.local_albums as part on part.id = joined.album_id
      join library.local_albums as base on base.library_id = part.library_id and base.album_key = joined.base_key
      {also}
      where part.id <> base.id
        and not exists (select 1 from library.local_tracks tracks where tracks.album_id = part.id)"""


_MANUAL_DECISION = """join library.local_album_musicbrainz_releases chosen
      on chosen.library_id = part.library_id and chosen.album_key = part.album_key and chosen.decision_source = 'manual'"""
_COVER_KEYS = ("cover_selection_origin", "cover_selection_provenance", "selected_local_cover_source_path",
               "cover_revision", "remote_cover_url", "remote_cover_thumbnail_url", "remote_cover_source",
               "remote_cover_source_label", "remote_cover_album_url", "remote_cover_width", "remote_cover_height",
               "local_cover_width", "local_cover_height", "cover_selection_repair_previous", "absent_cover",
               "followed_cover", "selected_covers", "selected_covers_revision", "selected_covers_last_request",
               "selected_covers_by")
_COVER_ARRAY = "array[" + ", ".join(f"'{key}'" for key in _COVER_KEYS) + "]::text[]"
# The fields as they are stored: a saved order of covers keeps its empty values.
_COVER_OBJECT = f"""(select coalesce(jsonb_object_agg(field.key, field.value), '{{}}'::jsonb)
           from jsonb_each(part.metadata) as field where field.key = any({_COVER_ARRAY}))"""



def _songs_beside_sql(picture: str, album_id: str) -> str:
    """How near an album's songs lie to an image file: 2 where one lies in its folder or below, 1 where one does in the
    folder above (a picture in a folder of scans), else 0, as for a picture from the web."""
    folded = "lower(replace({}, E'\\\\', '/'))".format
    return f"""coalesce((select max(case when starts_with({folded("files.private_path")}, folders.own) then 2
                                         when starts_with({folded("files.private_path")}, folders.above) then 1 else 0 end)
        from library.local_tracks songs join library.local_track_files files on files.track_id = songs.id
        cross join lateral (select regexp_replace({folded(picture)}, '[^/]*$', '') as own,
                                   regexp_replace({folded(picture)}, '[^/]*/[^/]*$', '') as above) folders
        where songs.album_id = {album_id}), 0)"""


def _goes_to_base_sql(picture: str, taken: str) -> str:
    """Whether a picture of an emptied album (alias `part`) goes to `base`, one of the albums its songs went to. An image
    file is of the songs it lies with: where they are several, those whose songs lie nearest get it. So a cover picked for
    one of two albums that were one by mistake is not the choice of the other. A picture from the web, or a file no song
    lies with, says nothing of a part and goes to each. ``taken``: `other` shows another picture chosen for it. Such a
    one keeps no picture from the next nearest, so no choice is left without an album while one has room for it. It reads
    the same before the carry and after it, when what is dropped is named."""
    return f"""case when {picture} is null or {_songs_beside_sql(picture, "base.id")} = 2 then true
        else not exists (
          select 1 from unnest(%(album_ids)s::bigint[], %(base_keys)s::text[]) as went(album_id, base_key)
          join library.local_albums as other on other.library_id = part.library_id and other.album_key = went.base_key
          where went.album_id = part.id and other.id <> base.id and not ({taken})
            and {_songs_beside_sql(picture, "other.id")} > {_songs_beside_sql(picture, "base.id")}) end"""


def artwork_goes_to_base_sql(art: str) -> str:
    """Whether the further picture ``art``, a row of `part`, goes to `base`."""
    return _goes_to_base_sql(f"{art}.cover_path", f"""exists (
              select 1 from library.local_album_additional_artworks taken where taken.album_id = other.id
                and (taken.cover_path, taken.remote_url) is distinct from ({art}.cover_path, {art}.remote_url))""")


def _shown_sql(album: str) -> str:
    return f"({album}.cover_path, {album}.metadata ->> 'remote_cover_url', library.further_covers({album}.metadata))"


# Whether the front cover of `part` goes to `base`.
COVER_GOES_TO_BASE_SQL = _goes_to_base_sql(
    "part.cover_path",
    f"library.cover_is_chosen(other.metadata) and {_shown_sql('other')} is distinct from {_shown_sql('part')}")

ARTWORK_ON_JOIN_SQL = f"""insert into library.local_album_additional_artworks
    select (jsonb_populate_record(null::library.local_album_additional_artworks,
                                  to_jsonb(art) || jsonb_build_object('album_id', base.id))).*
    from {joined_parts_sql("join library.local_album_additional_artworks art on art.album_id = part.id")}
      -- Into each free place, but not a picture the album already shows in another one.
      and not exists (select 1 from library.local_album_additional_artworks own where own.album_id = base.id
                      and (own.cover_path, own.remote_url) is not distinct from (art.cover_path, art.remote_url))
      and {artwork_goes_to_base_sql("art")}
    order by part.id
    on conflict do nothing"""
# A cover that was really chosen (library.cover_is_chosen) takes the place of every other one, and of several the first
# part's. An origin 'user' that proves no choice only takes the place of a cover without it.
COVER_ON_JOIN_SQL = f"""update library.local_albums as target
    set cover_path = chosen.cover_path, metadata = (target.metadata - {_COVER_ARRAY}) || chosen.cover
    from (select distinct on (base.id) base.id, part.cover_path, {_COVER_OBJECT} as cover
          from {joined_parts_sql()} and not library.cover_is_chosen(base.metadata)
            and (library.cover_is_chosen(part.metadata)
                 or part.metadata ->> 'cover_selection_origin' = 'user'
                    and base.metadata ->> 'cover_selection_origin' is distinct from 'user')
            and {COVER_GOES_TO_BASE_SQL}
          order by base.id, library.cover_is_chosen(part.metadata) desc, part.id) as chosen
    where target.id = chosen.id"""
_JOIN_STATEMENTS = (
    f"""insert into library.musicbrainz_contribution_flags
        (library_id, target_kind, album_key, source, reason, created_at, updated_at)
    select flags.library_id, 'album', base.album_key, flags.source, flags.reason, flags.created_at, flags.updated_at
    from {joined_parts_sql("join library.musicbrainz_contribution_flags flags on flags.library_id = part.library_id"
                  " and flags.target_kind = 'album' and flags.album_key = part.album_key")}
    on conflict do nothing""",
    ARTWORK_ON_JOIN_SQL,
    COVER_ON_JOIN_SQL,
    f"""delete from library.local_album_musicbrainz_releases as automatic
    using (select distinct base.library_id, base.album_key from {joined_parts_sql(_MANUAL_DECISION)}) as decided
    where automatic.library_id = decided.library_id and automatic.album_key = decided.album_key
      and automatic.decision_source = 'automatic'""",
    f"""insert into library.local_album_musicbrainz_releases
    select (jsonb_populate_record(null::library.local_album_musicbrainz_releases,
                                  picked.chosen || jsonb_build_object('album_key', picked.album_key))).*
    from (select distinct on (base.id) base.album_key, to_jsonb(chosen) as chosen
          from {joined_parts_sql(_MANUAL_DECISION)}
          order by base.id, part.id) as picked
    on conflict do nothing""",
)


def carry_on_join(connection, moves: Iterable[tuple[int, str, int, int | None]]) -> None:
    """Before the parts a join emptied are retired: each album that took an emptied part's tracks (the key's
    album, or another part when three parts become two) takes what only that part holds and can be carried
    without inventing anything (the contribution flag, additional artwork, a cover the user chose,
    with its origin, a release decision by hand for the joining release). Ratings and identities are carried
    by retire_vacated_local_albums. One statement per kind for the batch."""
    pairs = sorted({(int(album_id), str(key)) for _track, key, album_id, _to in moves})
    if not pairs:
        return
    parameters = {"album_ids": [album_id for album_id, _key in pairs], "base_keys": [key for _id, key in pairs]}
    for statement in _JOIN_STATEMENTS:
        connection.execute(statement, parameters)


# --- The one-time pass (one_time_grouping_passes, 'carry') ----------------------------------------------------

# A new version runs the pass once more: raise it only when what a part takes from its album changes.
PASS_VERSION = 1
PASS = "carry"
PASS_BATCH_ALBUMS = 500
_PASS_ALBUM_COUNT_SQL = "select count(*) as total from library.local_albums where library_id = %(library_id)s"
# The next albums by id (the primary key), with the part albums among them.
_PASS_BATCH_SQL = """
    select id, album_key, position('::part::' in album_key) > 0 as is_part,
           split_part(album_key, '::part::', 1) as base_key
    from library.local_albums where library_id = %(library_id)s and id > %(after)s order by id limit %(limit)s
"""


def carry_pass(connection, config, *, report, batch_albums: int = PASS_BATCH_ALBUMS, publish=None,
               stopped=lambda: False) -> dict[str, object]:
    """The worker's run of the repair: the library's albums in keyed batches by id, each batch one transaction
    under the publication locks; its parts take what is proven (as ``repair_earlier_splits`` with ``apply``),
    the parts that took something are published, what is not proven is reported, and the pass's row moves its
    resume point in the same commit. A stopped run resumes after its last committed batch."""
    from music_app.services import one_time_grouping_passes as passes
    from music_app.services import relation_projection_postgres as relations
    from music_app.services.scoped_relation_projection import (
        _CONTEXT, _first_row, publish_affected_relation_projection)

    publish_relations = publish or publish_affected_relation_projection
    while True:
        connection.execute(relations.inventory_publication_advisory_lock_sql(caller="part_carry_over"))
        connection.execute(relations.relation_projection_advisory_lock_sql())
        context = _first_row(connection.execute(_CONTEXT))
        if context is None:
            raise RuntimeError("The library is not set up yet. Start the app once, then run the pass.")
        library_id = int(context["library_id"])
        state = passes.state(connection, library_id, PASS, PASS_VERSION, lambda: int(connection.execute(
            _PASS_ALBUM_COUNT_SQL, {"library_id": library_id}).fetchone()["total"]))
        result = {"done": int(state["done"]), "total": int(state["total"]), "changed": int(state["changed"])}
        if state["status"] == "ready":
            connection.commit()
            return {**result, "ready": True}
        if stopped():
            connection.rollback()
            return {**result, "ready": False}
        batch = connection.execute(_PASS_BATCH_SQL, {"library_id": library_id, "after": int(state["resume_after"]),
                                                     "limit": batch_albums}).fetchall()
        if not batch:
            passes.mark_ready(connection, library_id, PASS)
            connection.commit()
            report(f"Done: {result['changed']} part albums took what their album held; the pass is marked ready.")
            return {**result, "ready": True}
        parts = {str(row["album_key"]): (str(row["base_key"]), int(row["id"])) for row in batch if row["is_part"]}
        pairs = [(base, part) for part, (base, _id) in parts.items()]
        took: set[str] = set()
        if pairs:
            lacking = connection.execute(LACKING_SQL, {
                "library_id": library_id, "base_keys": [base for base, _part in pairs],
                "part_keys": [part for _base, part in pairs]}).fetchall()
            for item in lacking:
                if item["proven"]:
                    took.add(str(item["part_key"]))
                else:
                    report(f"not copied, not proven: {item['kind']} {item['value']} of {item['base_key']} "
                           f"-> {item['part_key']}")
            carry_to_parts(connection, library_id, pairs, proven_only=True)
            if took:
                publish_relations(connection, album_ids=sorted(parts[key][1] for key in took), album_keys=sorted(took),
                        reason="album_part_carry_pass", config=config, context=context)
        progress = passes.advance(connection, library_id, PASS, resume_after=int(batch[-1]["id"]),
                                  done=len(batch), changed=len(took))
        connection.commit()
        report(f"Carried over {int(progress['done'])} of {int(progress['total'])} albums "
               f"({len(took)} parts took something in this batch)")
