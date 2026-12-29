"""What a person decided about an album goes along when all its songs move to another album row.

One list (``KINDS``) of what a person can decide about an album. For each kind: what tells that an album holds
one, the statement that carries it, and when the album the songs joined keeps its own instead. The statements an
automatic join of parts already uses (album_part_carry_over) are used here too.

* Only what a person decided goes along; it takes the place of an automatic result. (Automatic artist results are
  carried by the retirement itself, where the successor has none.)
* The successor's own choice stays. Kinds an album can hold several of are put together.
* What hangs on one song goes with that song, wherever it went.
* An approval in the Edits Queue is for one exact change, found by its field, place and both values. It goes along
  as it is, so it holds only while the same change is proposed. An approval of a song's change that does not name
  its song stays behind: at the new album another song may be in that place.
* A separate-release mark is about a title and is never put on another one. Cover Look Up's pasted pictures and
  the queue's own rows are no choices.

``carry_choices`` costs one statement for each kind an emptied album holds and one that finds what is dropped,
however many albums were emptied. The caller knows which kinds are held from the read it makes anyway.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from music_app.services.album_part_carry_over import (
    ARTWORK_ON_JOIN_SQL, COVER_ON_JOIN_SQL, joined_parts_sql)
from music_app.services.musicbrainz_album_filing import FILED


class Kind(NamedTuple):
    holds: str  # the column that says an emptied album holds one
    held: str  # the rows of the album (alias `album`) that are one: "<table> <alias> where ..."
    carry: tuple[str, ...]


_KEY = "{0}.library_id = album.library_id and {0}.album_key = album.album_key"
# An emptied album (`part`), and the one album its songs went to (`base`): each %(album_ids)s with its successor's
# key in %(base_keys)s, null where the songs went to several albums or to none.
_EMPTIED = """unnest(%(album_ids)s::bigint[], %(base_keys)s::text[]) as joined(album_id, base_key)
      join library.local_albums as part on part.id = joined.album_id"""


def _held_rows(table: str) -> str:
    """The emptied albums' rows of ``table`` (alias `held`), each with the album it goes to (`target.album_key`):
    the one its song is on now, or for a row of the whole album the single successor."""
    return f"""{_EMPTIED}
      join {table} as held on held.library_id = part.library_id and held.album_key = part.album_key
      cross join lateral (
        select album.album_key from library.local_albums as album
        where held.local_track_id is null and album.library_id = part.library_id and album.album_key = joined.base_key
        union all
        select album.album_key from library.local_tracks as song
        join library.local_albums as album on album.id = song.album_id
        where song.id = held.local_track_id
      ) as target"""


def _moved_rows(table: str) -> str:
    """The emptied albums' rows of ``table``, each with the key of the album it goes to instead of its own."""
    return f"""select (jsonb_populate_record(null::{table},
                                  to_jsonb(held) || jsonb_build_object('album_key', target.album_key))).*
      from {_held_rows(table)}"""


_RELEASES = "library.local_album_musicbrainz_releases"
_UNLINKS = "library.local_album_release_unlinks"
_DECISIONS = "library.local_album_musicbrainz_correction_decisions"
_EXCEPTIONS = "library.local_album_tag_exceptions"
_CLEARS = "library.local_album_musicbrainz_correction_clears"
_TARGETS = "library.local_album_musicbrainz_move_targets"
_CREDITS = "library.local_album_featured_artists"
# An approval of one song's change that does not say which song it was for.
_UNPLACED_APPROVAL = """(held.decision = 'approved' and held.local_track_id is null
                         and (held.disc_number <> 0 or held.track_number <> 0))"""

# The successor holds a release decision of its own: one a person picked, or an unlink.
_OWN_RELEASE = f"""(exists (select 1 from {_RELEASES} own where own.library_id = base.library_id
                           and own.album_key = base.album_key and own.decision_source = 'manual')
        or exists (select 1 from {_UNLINKS} own where own.library_id = base.library_id
                   and own.album_key = base.album_key))"""
# An unlink says the album is not one release. On an album matched to another release it says nothing.
_OTHER_RELEASE = f"""exists (select 1 from {_RELEASES} own where own.library_id = base.library_id
                   and own.album_key = base.album_key and own.release_group_mbid is not null
                   and own.release_group_mbid is distinct from chosen.unlinked_release_group_mbid)"""
_PICKED = joined_parts_sql(f"""join {_RELEASES} chosen on chosen.library_id = part.library_id
      and chosen.album_key = part.album_key and chosen.decision_source = 'manual'""")
_UNLINKED = joined_parts_sql(f"""join {_UNLINKS} chosen on chosen.library_id = part.library_id
      and chosen.album_key = part.album_key""")
_MANUAL_ARTIST = joined_parts_sql("""join library.local_album_artist_identities chosen
      on chosen.library_id = part.library_id and chosen.album_key = part.album_key
     and chosen.decision_source = 'manual'""")


def _take_place(table: str, chosen: str, unless: str) -> tuple[str, str]:
    """The choice in place of the successor's automatic release, unless the successor has one of its own."""
    picked = f"""(select distinct on (base.id) base.library_id, base.album_key, to_jsonb(chosen) as chosen
          from {chosen} and not ({unless}) order by base.id, part.id) as picked"""
    return (
        f"""delete from {_RELEASES} as automatic using {picked}
        where automatic.library_id = picked.library_id and automatic.album_key = picked.album_key""",
        f"""insert into {table}
        select (jsonb_populate_record(null::{table},
                                      picked.chosen || jsonb_build_object('album_key', picked.album_key))).*
        from {picked}
        on conflict do nothing""")


KINDS = (
    Kind("holds_manual_artist",
         f"library.local_album_artist_identities held where {_KEY.format('held')} and held.decision_source = 'manual'",
         (f"""insert into library.local_album_artist_identities
            select (jsonb_populate_record(null::library.local_album_artist_identities,
                                          picked.chosen || jsonb_build_object('album_key', picked.album_key))).*
            from (select distinct on (base.id) base.album_key, to_jsonb(chosen) as chosen
                  from {_MANUAL_ARTIST} order by base.id, part.id) as picked
            on conflict (library_id, album_key) do update
            set artist_mbid = excluded.artist_mbid, decision_source = excluded.decision_source,
                evidence = excluded.evidence, tag_differs = excluded.tag_differs,
                matcher_version = excluded.matcher_version, created_at = excluded.created_at,
                updated_at = excluded.updated_at, decided_by_account_id = excluded.decided_by_account_id,
                decided_at = excluded.decided_at
            where local_album_artist_identities.decision_source = 'automatic'""",)),
    Kind("holds_manual_release",
         f"{_RELEASES} held where {_KEY.format('held')} and held.decision_source = 'manual'",
         _take_place(_RELEASES, _PICKED, _OWN_RELEASE)),
    Kind("holds_release_unlink", f"{_UNLINKS} held where {_KEY.format('held')}",
         ("with automatic as ({}) {}".format(
             *_take_place(_UNLINKS, _UNLINKED, f"{_OWN_RELEASE} or {_OTHER_RELEASE}")),)),
    # The artist whose page lists the album, from the release a person saved: it goes with that release alone.
    Kind("holds_filing", f"{_CREDITS} held where held.album_id = album.id and held.metadata ? '{FILED}'",
         (f"""with filed as (
              select distinct on (base.id) base.id as album_id, credits.library_id, credits.artist_id, credits.metadata
              from {joined_parts_sql(f'''join {_CREDITS} credits on credits.album_id = part.id
                and credits.featured_kind = 'owner' and credits.metadata ? '{FILED}' ''')}
                and exists (select 1 from {_RELEASES} old
                            join {_RELEASES} own on own.library_id = old.library_id
                             and own.album_key = base.album_key and own.decision_source = 'manual'
                             and own.release_group_mbid = old.release_group_mbid
                            where old.library_id = part.library_id and old.album_key = part.album_key)
                and not exists (select 1 from {_CREDITS} own where own.album_id = base.id
                                and own.featured_kind = 'owner' and own.metadata ? '{FILED}')
              order by base.id, part.id
            ), owners as (
              select owner.album_id, jsonb_agg(jsonb_build_object('id', artists.id, 'artist_key', artists.artist_key,
                       'name', artists.name, 'sort_name', artists.sort_name) order by artists.id) as kept
              from filed
              join {_CREDITS} owner on owner.album_id = filed.album_id and owner.featured_kind = 'owner'
              join library.local_artists artists on artists.id = owner.artist_id
              group by owner.album_id
            ), left_owners as (
              delete from {_CREDITS} owner using filed
              where owner.album_id = filed.album_id and owner.featured_kind = 'owner'
                and owner.artist_id <> filed.artist_id
            )
            insert into {_CREDITS} (library_id, album_id, artist_id, featured_kind, metadata)
            select filed.library_id, filed.album_id, filed.artist_id, 'owner',
                   filed.metadata || jsonb_build_object('{FILED}', coalesce(owners.kept, '[]'::jsonb))
            from filed left join owners on owners.album_id = filed.album_id
            on conflict (library_id, album_id, artist_id, featured_kind) do update set metadata = excluded.metadata""",
          )),
    Kind("holds_tag_exception", f"{_EXCEPTIONS} held where {_KEY.format('held')}",
         (f"""insert into {_EXCEPTIONS} (library_id, album_key, field, local_track_id, user_value, musicbrainz_value,
                release_mbid, created_by_account_id, created_at, origin)
            select held.library_id, target.album_key, held.field, held.local_track_id, held.user_value,
                   held.musicbrainz_value, held.release_mbid, held.created_by_account_id, held.created_at, held.origin
            from {_held_rows(_EXCEPTIONS)}
            order by part.id
            on conflict do nothing""",)),
    Kind("holds_correction_decision", f"{_DECISIONS} held where {_KEY.format('held')}",
         (f"""insert into {_DECISIONS} {_moved_rows(_DECISIONS)}
            where not {_UNPLACED_APPROVAL}
            order by part.id
            on conflict do nothing""",)),
    Kind("holds_contribution_flag",
         f"library.musicbrainz_contribution_flags held where {_KEY.format('held')} and held.target_kind = 'album'"
         " and held.source = 'manual'",
         (f"""insert into library.musicbrainz_contribution_flags
              (library_id, target_kind, album_key, source, reason, created_at, updated_at)
            select flags.library_id, 'album', base.album_key, flags.source, flags.reason, flags.created_at,
                   flags.updated_at
            from {joined_parts_sql('''join library.musicbrainz_contribution_flags flags
              on flags.library_id = part.library_id and flags.target_kind = 'album'
             and flags.album_key = part.album_key and flags.source = 'manual' ''')}
            on conflict do nothing""",)),
    Kind("holds_keep_together", f"library.album_keep_together held where {_KEY.format('held')}",
         (f"""insert into library.album_keep_together (library_id, album_key, folder, decided_by, account_id, decided_at)
            select kept.library_id, family.album_key, kept.folder, kept.decided_by, kept.account_id, kept.decided_at
            from {joined_parts_sql('''join library.album_keep_together kept
              on kept.library_id = part.library_id and kept.album_key = part.album_key
              join library.local_albums family on family.library_id = base.library_id
               and family.album_key = split_part(base.album_key, '::part::', 1)''')}
            on conflict do nothing""",)),
    Kind("holds_version_mark", """(
           select 1 from library.manual_versions linked
           where linked.library_id = album.library_id and linked.child_key = album.album_key
           union all
           select 1 from library.manual_versions linked
           where linked.library_id = album.library_id and linked.parent_key = album.album_key
           union all
           select 1 from library.ignored_versions ignored
           where ignored.library_id = album.library_id and ignored.version_key = album.album_key) held where true""",
         (f"""with moved as (
              select part.id, base.library_id, part.album_key as left_key, base.album_key
              from {joined_parts_sql('')}
            ), versions_of_it as (
              update library.manual_versions as linked set parent_key = moved.album_key from moved
              where linked.library_id = moved.library_id and linked.parent_key = moved.left_key
                and linked.child_key <> moved.album_key
            ), version as (
              insert into library.manual_versions (library_id, child_key, parent_key, created_at, updated_at, metadata)
              select linked.library_id, moved.album_key, linked.parent_key, linked.created_at, linked.updated_at,
                     linked.metadata
              from moved join library.manual_versions linked
                on linked.library_id = moved.library_id and linked.child_key = moved.left_key
              where linked.parent_key <> moved.album_key
              order by moved.id
              on conflict do nothing
            )
            insert into library.ignored_versions (library_id, version_key, created_at, metadata)
            select ignored.library_id, moved.album_key, ignored.created_at, ignored.metadata
            from moved join library.ignored_versions ignored
              on ignored.library_id = moved.library_id and ignored.version_key = moved.left_key
            on conflict do nothing""",)),
    # The rows below name the album by its key alone: nothing would take them away with it.
    Kind("holds_ignored_problem", "library.ignored_repairs held where held.library_id = album.library_id"
         " and held.metadata ->> 'album_key' = album.album_key",
         (f"""with moved as (
              delete from library.ignored_repairs ignored
              using {_EMPTIED}
              where ignored.library_id = part.library_id and ignored.metadata ->> 'album_key' = part.album_key
                and starts_with(ignored.repair_key, part.album_key || '::')
                and not starts_with(ignored.repair_key, part.album_key || '::part::')
                and joined.base_key is not null
              returning ignored.*, part.album_key as left_key, joined.base_key
            )
            insert into library.ignored_repairs (library_id, repair_key, created_at, metadata)
            select library_id, base_key || substr(repair_key, length(left_key) + 1), created_at,
                   jsonb_set(metadata, '{{album_key}}', to_jsonb(base_key))
            from moved
            on conflict do nothing""",)),
    Kind("holds_cleared_row", f"{_CLEARS} held where {_KEY.format('held')}",
         (f"""with moved as (
              delete from {_CLEARS} held using {_EMPTIED}
              where held.library_id = part.library_id and held.album_key = part.album_key
              returning held.*, joined.base_key
            )
            insert into {_CLEARS} (library_id, album_key, field, disc_number, track_number, current_value,
              proposed_value, cleared_at, cleared_by_account_id)
            select library_id, base_key, field, disc_number, track_number, current_value, proposed_value, cleared_at,
                   cleared_by_account_id
            from moved where base_key is not null
            on conflict do nothing""",)),
    Kind("holds_named_folder", f"{_TARGETS} held where {_KEY.format('held')}",
         (f"""with left_rows as (
              delete from {_TARGETS} held using {_EMPTIED}
              where held.library_id = part.library_id and held.album_key = part.album_key
            )
            insert into {_TARGETS} {_moved_rows(_TARGETS)}
            on conflict do nothing""",)),
    Kind("holds_additional_artwork",
         "library.local_album_additional_artworks held where held.album_id = album.id", (ARTWORK_ON_JOIN_SQL,)),
    Kind("holds_chosen_cover",
         "(select album.metadata ->> 'cover_selection_origin' as origin) held where held.origin = 'user'",
         (COVER_ON_JOIN_SQL,)),
)

# For the read that finds the emptied albums (alias `album`): one column for each kind.
HOLDS_SQL = ", ".join(f"exists (select 1 from {kind.held}) as {kind.holds}" for kind in KINDS)


# What does not go along: each choice of an emptied album that no single album took, or that the album its songs
# joined has its own of. One row for each, named as Log History names it. What is the same on both is no loss.
_NO_SUCCESSOR = "base.id is null"
_DROPPED_SQL = f"""
    select part.library_id, part.id as album_id, part.title, artists.name as artist, lost.label,
           lost.label = 'approved change' as unplaced, base.id is null as several
    from {_EMPTIED}
    left join library.local_albums base on base.library_id = part.library_id and base.album_key = joined.base_key
    left join library.local_artists artists on artists.id = part.artist_id
    cross join lateral (
      select 1 as place, 'cover' as label
      where part.metadata ->> 'cover_selection_origin' = 'user'
        and ({_NO_SUCCESSOR} or base.metadata ->> 'cover_selection_origin' = 'user'
             and (base.cover_path, base.metadata ->> 'remote_cover_url', base.metadata -> 'selected_covers')
                 is distinct from
                 (part.cover_path, part.metadata ->> 'remote_cover_url', part.metadata -> 'selected_covers'))
      union all
      select 2, 'additional artwork' from library.local_album_additional_artworks held
      left join library.local_album_additional_artworks own on own.album_id = base.id and own.slot = held.slot
      where held.album_id = part.id
        and ({_NO_SUCCESSOR} or (own.cover_path, own.remote_url) is distinct from (held.cover_path, held.remote_url)
             and own.album_id is not null)
      union all
      select 3, 'MusicBrainz artist' from library.local_album_artist_identities held
      left join library.local_album_artist_identities own on own.library_id = base.library_id
       and own.album_key = base.album_key and own.decision_source = 'manual'
      where held.library_id = part.library_id and held.album_key = part.album_key and held.decision_source = 'manual'
        and ({_NO_SUCCESSOR} or own.artist_mbid <> held.artist_mbid)
      union all
      select 4, 'MusicBrainz release' from {_RELEASES} held
      left join {_RELEASES} own on own.library_id = base.library_id and own.album_key = base.album_key
       and own.decision_source = 'manual'
      where held.library_id = part.library_id and held.album_key = part.album_key and held.decision_source = 'manual'
        and ({_NO_SUCCESSOR}
             or own.album_key is not null and (own.state, own.release_group_mbid, own.release_mbid)
                is distinct from (held.state, held.release_group_mbid, held.release_mbid)
             or exists (select 1 from {_UNLINKS} unlinked where unlinked.library_id = base.library_id
                        and unlinked.album_key = base.album_key))
      union all
      select 5, 'MusicBrainz unlink' from {_UNLINKS} chosen
      where chosen.library_id = part.library_id and chosen.album_key = part.album_key
        and ({_NO_SUCCESSOR} or {_OTHER_RELEASE}
             or exists (select 1 from {_RELEASES} own where own.library_id = base.library_id
                        and own.album_key = base.album_key and own.decision_source = 'manual'))
      union all
      select 6, 'tag exception' where exists (
        select 1 from {_EXCEPTIONS} held
        left join {_EXCEPTIONS} own on own.library_id = base.library_id and own.album_key = base.album_key
         and own.field = held.field and own.local_track_id is null
        where held.library_id = part.library_id and held.album_key = part.album_key and held.local_track_id is null
          and ({_NO_SUCCESSOR} or (own.user_value, own.musicbrainz_value)
                                  is distinct from (held.user_value, held.musicbrainz_value) and own.id is not null))
      union all
      select 7, 'Edits Queue decision' where {_NO_SUCCESSOR} and exists (
        select 1 from {_DECISIONS} held where held.library_id = part.library_id and held.album_key = part.album_key
          and held.local_track_id is null and not {_UNPLACED_APPROVAL})
      union all
      select 8, '"missing from MusicBrainz" mark' where {_NO_SUCCESSOR} and exists (
        select 1 from library.musicbrainz_contribution_flags held where held.library_id = part.library_id
          and held.target_kind = 'album' and held.album_key = part.album_key and held.source = 'manual')
      union all
      select 9, 'version mark' where exists (
        select 1 from library.manual_versions held
        left join library.manual_versions own on own.library_id = base.library_id and own.child_key = base.album_key
        where held.library_id = part.library_id and held.child_key = part.album_key
          and ({_NO_SUCCESSOR} or own.parent_key <> held.parent_key))
        or {_NO_SUCCESSOR} and (
          exists (select 1 from library.manual_versions held where held.library_id = part.library_id
                  and held.parent_key = part.album_key)
          or exists (select 1 from library.ignored_versions held where held.library_id = part.library_id
                     and held.version_key = part.album_key))
      union all
      select 10, 'ignored problem' where {_NO_SUCCESSOR} and exists (
        select 1 from library.ignored_repairs held where held.library_id = part.library_id
          and held.metadata ->> 'album_key' = part.album_key)
      union all
      select 11, '"keep together" mark' where {_NO_SUCCESSOR} and exists (
        select 1 from library.album_keep_together held where held.library_id = part.library_id
          and held.album_key = part.album_key)
      union all
      select 12, 'approved change' where exists (
        select 1 from {_DECISIONS} held where held.library_id = part.library_id and held.album_key = part.album_key
          and {_UNPLACED_APPROVAL})
    ) as lost
    order by part.library_id, part.title, part.id, lost.place
"""


def carry_choices(connection: Any, emptied: Sequence[Mapping[str, object]],
                  successors: Iterable[tuple[int, str]]) -> None:
    """Carry what the emptied albums hold to their successors, and write what is dropped to Log History.

    ``emptied`` are the rows of the read with ``HOLDS_SQL`` and the album's `id`; ``successors`` each emptied
    album's id with the key of the one album its songs went to. An album whose songs went to several, or to none,
    is not in ``successors``: only what hangs on one song goes along then. (Naming each of several there would
    give every one of them a copy.) Runs before the emptied rows are deleted, in the caller's transaction."""
    held = [kind for kind in KINDS if any(row.get(kind.holds) for row in emptied)]
    if not held:
        return
    pairs = sorted({(int(album_id), str(key)) for album_id, key in successors})
    named = {album_id for album_id, _key in pairs}
    rows: list[tuple[int, str | None]] = [*pairs, *(
        (album_id, None) for album_id in sorted({int(row["id"]) for row in emptied} - named))]
    parameters = {"album_ids": [album_id for album_id, _key in rows], "base_keys": [key for _id, key in rows]}
    _log_dropped(connection, parameters)
    for kind in held:
        for statement in kind.carry:
            connection.execute(statement, parameters)


def _log_dropped(connection: Any, parameters: Mapping[str, object]) -> None:
    """One Log History entry for each album that lost a choice, naming every one; one more for approvals."""
    from music_app.services.log_history_postgres import append_many

    albums: dict[tuple[int, int], list[Mapping[str, object]]] = {}
    for row in connection.execute(_DROPPED_SQL, parameters).fetchall():
        albums.setdefault((int(row["library_id"]), int(row["album_id"])), []).append(row)
    entries: dict[int, list[dict[str, object]]] = {}
    for (library_id, _album_id), rows in albums.items():
        entry = {"action": "Choice dropped", "event_type": "album_choice_dropped", "source": "library",
                 "album": str(rows[0]["title"] or ""), "artist": str(rows[0]["artist"] or ""), "level": "info"}
        labels = ", ".join(dict.fromkeys(str(row["label"]) for row in rows if not row["unplaced"]))
        logged = entries.setdefault(library_id, [])
        if labels:
            stayed = ("no single album took its files" if rows[0]["several"]
                      else "the album its files joined has its own")
            logged.append({**entry, "message": f"{labels[0].upper()}{labels[1:]} dropped: {stayed}."})
        if any(row["unplaced"] for row in rows):
            logged.append({**entry, "message": "Approved change not written: the album's tags changed."
                                               " It waits for approval again."})
    for library_id, logged in entries.items():
        append_many(connection, library_id, logged)


# The album (alias `album`) has a choice stored under its key alone: a rename in place has something to move.
HOLDS_KEYED_CHOICE_SQL = "(" + " or ".join(
    f"exists (select 1 from {kind.held})" for kind in KINDS
    if kind.holds in {"holds_version_mark", "holds_ignored_problem", "holds_cleared_row", "holds_named_folder"}) + ")"
# An album renamed in place keeps its row and what hangs on it; the rows that name it by its key alone follow here.
# What a row at the new key already says stays.
_RENAMED_SQL = f"""
    with renamed as (
      select library_id, album_key, %(left_key)s::text as left_key from library.local_albums
      where id = %(album_id)s and album_key <> %(left_key)s::text
    ), versions as (
      update library.manual_versions as linked
      set child_key = case when linked.child_key = renamed.left_key then renamed.album_key else linked.child_key end,
          parent_key = case when linked.parent_key = renamed.left_key then renamed.album_key else linked.parent_key end
      from renamed
      where linked.library_id = renamed.library_id and renamed.left_key in (linked.child_key, linked.parent_key)
        and renamed.album_key not in (linked.child_key, linked.parent_key)
        and (linked.child_key <> renamed.left_key
             or not exists (select 1 from library.manual_versions own
                            where own.library_id = renamed.library_id and own.child_key = renamed.album_key))
    ), not_versions as (
      update library.ignored_versions as ignored set version_key = renamed.album_key
      from renamed where ignored.library_id = renamed.library_id and ignored.version_key = renamed.left_key
        and not exists (select 1 from library.ignored_versions own
                        where own.library_id = renamed.library_id and own.version_key = renamed.album_key)
    ), problems as (
      update library.ignored_repairs as ignored
      set repair_key = renamed.album_key || substr(ignored.repair_key, length(renamed.left_key) + 1),
          metadata = jsonb_set(ignored.metadata, '{{album_key}}', to_jsonb(renamed.album_key))
      from renamed where ignored.library_id = renamed.library_id and ignored.metadata ->> 'album_key' = renamed.left_key
        and starts_with(ignored.repair_key, renamed.left_key || '::')
        and not starts_with(ignored.repair_key, renamed.left_key || '::part::')
        and not exists (
          select 1 from library.ignored_repairs own where own.library_id = renamed.library_id
            and own.repair_key = renamed.album_key || substr(ignored.repair_key, length(renamed.left_key) + 1))
    ), cleared as (
      update {_CLEARS} as clears set album_key = renamed.album_key
      from renamed where clears.library_id = renamed.library_id and clears.album_key = renamed.left_key
        and not exists (select 1 from {_CLEARS} own where own.library_id = renamed.library_id
                          and own.album_key = renamed.album_key)
    )
    update {_TARGETS} as targets set album_key = renamed.album_key
    from renamed where targets.library_id = renamed.library_id and targets.album_key = renamed.left_key
      and not exists (select 1 from {_TARGETS} own where own.library_id = renamed.library_id
                        and own.album_key = renamed.album_key and own.local_track_id = targets.local_track_id)
"""


def follow_renamed_album(connection: Any, album_id: int, left_key: str) -> None:
    """The choices stored under an album's old key alone follow the album renamed in place; nothing when its key
    did not change. One statement, sent only for an album that holds one (HOLDS_KEYED_CHOICE_SQL)."""
    connection.execute(_RENAMED_SQL, {"album_id": int(album_id), "left_key": left_key})
