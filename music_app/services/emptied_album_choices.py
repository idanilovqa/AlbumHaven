"""What a person decided about an album goes along when all its songs move to other album rows.

One list (``KINDS``) of what a person can decide about an album. For each kind: what tells that an album holds
one, the statement that carries it, and when the album the songs joined keeps its own instead. The statements an
automatic join of parts already uses (album_part_carry_over) are used here too.

* Only what a person decided goes along; it takes the place of an automatic result. (Automatic artist results are
  carried by the retirement itself, where the successor has none.)
* The successor's own choice stays. Kinds an album can hold several of are put together.
* When the songs went to several albums, each of them gets the choices about the whole album. Not those about its
  release: a release picked by hand fits no part of the album for certain, so each new album is matched again by the
  usual rules, queued here, and an unlink says no to that one release alone on each of them. "Missing from
  MusicBrainz" ends too, as that match decides it, and "keep together", as the tags took the album apart. Another
  album that is a version of it stays one of a single new album: the one with the most songs.
* What hangs on one song goes with that song, wherever it went.
* A tag exception or an unlink is about a release, and is not carried to an album matched to another one.
* An approval in the Edits Queue is for one exact change, found by its field, place and both values. It goes along
  as it is, so it holds only while the same change is proposed. An approval of a song's change that does not name
  its song stays behind: at the new album another song may be in that place.
* A separate-release mark is about a title and is never put on another one: it is dropped, and named. A mark an
  edit of the year made is no choice. Cover Look Up's pasted pictures and the queue's own rows are none either.
* A version mark between the album and the one its songs joined has nothing left to say, and is not named.

``carry_choices`` costs one statement for each kind an emptied album holds and one that finds what is dropped,
however many albums were emptied. The caller asks which kinds are held (``HOLDS_SQL``) only once a move emptied an
album: the read every move makes stays as short as it was.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, NamedTuple

from music_app.services.album_part_carry_over import (
    ARTWORK_ON_JOIN_SQL, COVER_ON_JOIN_SQL, joined_parts_sql)
from music_app.services.musicbrainz_album_filing import FILED
from music_app.services.musicbrainz_unlink_rules import refused_sql


class Kind(NamedTuple):
    holds: str  # the column that says an emptied album holds one
    held: str  # the rows of the album (alias `album`) that are one: "<table> <alias> where ..."
    carry: tuple[str, ...]
    # What is lost of it, by the name Log History gives it: true when, after the carry, `part` holds one that its
    # songs' album (`base`, all null when no single album took them) does not hold alike. Every kind says it, so
    # that nothing goes without a word.
    lost: tuple[tuple[str, str], ...]
    # Whether each of several albums that took the songs gets it. Else it ends when they are several, and `lost`
    # is then true of what Log History names.
    each: bool = True


def _ends(held: str, lost: str) -> str:
    """The condition of a kind only a single successor takes: every one held is named when there are several."""
    return f"case when {_SPLIT} then exists (select 1 from {held}) else {lost} end"


_KEY = "{0}.library_id = album.library_id and {0}.album_key = album.album_key"
# An emptied album (`part`), and an album its songs went to (`base`): each %(album_ids)s with its successor's key in
# %(base_keys)s, once for each successor, and once with null where its songs went to none.
_EMPTIED = """unnest(%(album_ids)s::bigint[], %(base_keys)s::text[]) as joined(album_id, base_key)
      join library.local_albums as part on part.id = joined.album_id"""

# The same pairs beside a delete, which returns a row once however many successors it goes to.
_WENT = "unnest(%(album_ids)s::bigint[], %(base_keys)s::text[]) as went(album_id, base_key)"
# The songs of `part` went to several albums.
_SPLIT = "part.id = any(%(split_ids)s::bigint[])"


def _held_rows(table: str) -> str:
    """The emptied albums' rows of ``table`` (alias `held`), each with the album it goes to (`target.album_key`):
    the one its song is on now, or for a row of the whole album each successor."""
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


# On each of several albums, and from then on, an unlink is about its one release (0973): what else the album is
# matched to stays.
_ONE_RELEASE = "(" + _SPLIT + " or chosen.only_this_release)"
_UNLINK_PICKED = f"""select distinct on (base.id) base.library_id, base.album_key, to_jsonb(chosen) as chosen,
             chosen.unlinked_release_mbid, chosen.unlinked_release_group_mbid, {_ONE_RELEASE} as one_release
          from {_UNLINKED} and not ({_OWN_RELEASE})
            and case when {_ONE_RELEASE} then true else not {_OTHER_RELEASE} end
          order by base.id, part.id"""
_UNLINK_CARRY = f"""with picked as materialized (
        {_UNLINK_PICKED}
      ), automatic as (
        delete from {_RELEASES} as automatic using picked
        where automatic.library_id = picked.library_id and automatic.album_key = picked.album_key
          and case when picked.one_release then {refused_sql("picked", "automatic")} else true end)
      insert into {_UNLINKS}
      select (jsonb_populate_record(null::{_UNLINKS}, picked.chosen || jsonb_build_object(
                'album_key', picked.album_key, 'only_this_release', picked.one_release))).*
      from picked
      on conflict do nothing"""


_PART_KEY = "held.library_id = part.library_id and held.album_key = part.album_key"
_APPROVAL_LABEL = "approved change"
_SEPARATE_LABEL = "separate release mark"


def _without_alike(table: str, *columns: str, held: str = "true", by_song: bool = False) -> str:
    """True when `part` holds a row of ``table`` and its songs' album none with the same ``columns``. ``by_song``:
    a row that names its song is looked for on the album of that song."""
    album = """case when held.local_track_id is null then base.album_key else (
                  select album.album_key from library.local_tracks song
                  join library.local_albums album on album.id = song.album_id where song.id = held.local_track_id) end"""
    alike = "".join(f" and own.{column} is not distinct from held.{column}" for column in columns)
    return f"""exists (
            select 1 from {table} held where {_PART_KEY} and {held} and not exists (
              select 1 from {table} own where own.library_id = held.library_id
                and own.album_key = {album if by_song else "base.album_key"}{alike}))"""


# The record a hand-picked release keeps for its Undo (musicbrainz_release_choice) goes with the pick, under its own
# id: the Log History entry names it by that. Only where the successor takes that very pick, in the statement that
# gives it the pick; any other record of the emptied album has nothing left to undo and goes with its row.
_UNDO_RECORDS = "library.musicbrainz_release_choices"
_RELEASE_TAKEN, _RELEASE_PLACED = _take_place(_RELEASES, _PICKED, _OWN_RELEASE)
_PLACED_WITH_UNDO = f"""with placed as (
        {_RELEASE_PLACED}
        returning library_id, album_key, decided_at, release_group_mbid, release_mbid
      ), moved as (
        delete from {_UNDO_RECORDS} as held using {_EMPTIED}
        join placed own on own.library_id = part.library_id and own.album_key = joined.base_key
        where {_PART_KEY} and own.decided_at = held.chosen_at
          and own.release_group_mbid = held.release_group_mbid
          and own.release_mbid is not distinct from held.release_mbid
        returning held.*, own.album_key as base_key)
      insert into {_UNDO_RECORDS} (id, library_id, album_key, release_group_mbid, release_mbid,
                                   chosen_by_account_id, chosen_at, before)
      overriding system value
      select moved.id, moved.library_id, moved.base_key, moved.release_group_mbid, moved.release_mbid,
             moved.chosen_by_account_id, moved.chosen_at, moved.before
      from moved"""

# The key a separate-release mark names an album by: its own without the year and the part (library._album_key).
_MARK_KEY = "split_part(split_part({0}.album_key, '::part::', 1), '::year::', 1)"
EDIT_SPLIT_SOURCE = "runtime_scan_cache"  # as scan_cache_persistence writes it
# Only a mark a person made: a year edit that splits an album writes its own with the edit's source, or none.
_NAMES = f"""held.library_id = {{0}}.library_id and held.release_key = {_MARK_KEY}
          and coalesce(held.metadata ->> 'source', '') not in ('', '{EDIT_SPLIT_SOURCE}')"""
_MARKED = f"library.separate_releases held where {_NAMES}"

# No album but the emptied ones is under the mark `held`.
_UNUSED_MARK = """not exists (
                    select 1 from library.local_albums other where other.library_id = held.library_id
                      and other.id <> all(%(emptied_ids)s::bigint[]) and (other.album_key = held.release_key
                        or starts_with(other.album_key, held.release_key || '::')))"""

# An ignored problem of the emptied album itself, not of a part of it.
_OWN_PROBLEM = """held.library_id = part.library_id and held.metadata ->> 'album_key' = part.album_key
              and starts_with(held.repair_key, part.album_key || '::')
              and not starts_with(held.repair_key, part.album_key || '::part::')"""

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
            where local_album_artist_identities.decision_source = 'automatic'""",),
         (("MusicBrainz artist", _without_alike(
             "library.local_album_artist_identities", "decision_source", "artist_mbid",
             held="held.decision_source = 'manual'")),)),
    Kind("holds_manual_release",
         f"{_RELEASES} held where {_KEY.format('held')} and held.decision_source = 'manual'",
         (_RELEASE_TAKEN, _PLACED_WITH_UNDO),
         # Not named when there are several: the new albums are matched again.
         (("MusicBrainz release", f"not {_SPLIT} and " + _without_alike(
             _RELEASES, "decision_source", "state", "release_group_mbid", "release_mbid",
             held="held.decision_source = 'manual'")),), each=False),
    Kind("holds_release_unlink", f"{_UNLINKS} held where {_KEY.format('held')}",
         (_UNLINK_CARRY,), (("MusicBrainz unlink", _without_alike(_UNLINKS)),)),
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
          ),
         # A release that was not carried is named itself; the page went with it.
         (("artist page", f"""exists (
            select 1 from {_CREDITS} held join {_CREDITS} own on own.album_id = base.id
             and own.featured_kind = 'owner' and own.metadata ? '{FILED}' and own.artist_id <> held.artist_id
            where held.album_id = part.id and held.featured_kind = 'owner' and held.metadata ? '{FILED}')"""),)),
    Kind("holds_tag_exception", f"{_EXCEPTIONS} held where {_KEY.format('held')}",
         (f"""insert into {_EXCEPTIONS} (library_id, album_key, field, local_track_id, user_value, musicbrainz_value,
                release_mbid, created_by_account_id, created_at, origin)
            select held.library_id, target.album_key, held.field, held.local_track_id, held.user_value,
                   held.musicbrainz_value, held.release_mbid, held.created_by_account_id, held.created_at, held.origin
            from {_held_rows(_EXCEPTIONS)}
            -- It was confirmed against a release: on an album matched to another one it says nothing.
            where not exists (
              select 1 from {_RELEASES} own where own.library_id = held.library_id and own.album_key = target.album_key
                and own.release_group_mbid is not null and own.release_group_mbid is distinct from (
                  select confirmed.release_group_mbid from integration.musicbrainz_releases confirmed
                  where confirmed.mbid = held.release_mbid))
            order by part.id
            on conflict do nothing""",),
         (("tag exception", _without_alike(
             _EXCEPTIONS, "field", "local_track_id", "user_value", "musicbrainz_value", by_song=True)),)),
    Kind("holds_correction_decision", f"{_DECISIONS} held where {_KEY.format('held')}",
         (f"""insert into {_DECISIONS} {_moved_rows(_DECISIONS)}
            where not {_UNPLACED_APPROVAL}
            order by part.id
            on conflict do nothing""",),
         (("Edits Queue decision", _without_alike(
             _DECISIONS, "field", "disc_number", "track_number", "current_value", "proposed_value", "decision",
             held=f"not {_UNPLACED_APPROVAL}", by_song=True)),
          (_APPROVAL_LABEL, f"""exists (
            select 1 from {_DECISIONS} held where {_PART_KEY} and {_UNPLACED_APPROVAL})"""))),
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
            on conflict do nothing""",),
         (('"missing from MusicBrainz" mark', _ends(
             f"""library.musicbrainz_contribution_flags held where {_PART_KEY} and held.target_kind = 'album'
              and held.source = 'manual'""",
             _without_alike("library.musicbrainz_contribution_flags", "target_kind", "source",
                            held="held.target_kind = 'album' and held.source = 'manual'"))),), each=False),
    Kind("holds_keep_together", f"library.album_keep_together held where {_KEY.format('held')}",
         (f"""insert into library.album_keep_together (library_id, album_key, folder, decided_by, account_id, decided_at)
            select kept.library_id, family.album_key, kept.folder, kept.decided_by, kept.account_id, kept.decided_at
            from {joined_parts_sql('''join library.album_keep_together kept
              on kept.library_id = part.library_id and kept.album_key = part.album_key
              join library.local_albums family on family.library_id = base.library_id
               and family.album_key = split_part(base.album_key, '::part::', 1)''')}
            on conflict do nothing""",),
         (('"keep together" mark', _ends(f"library.album_keep_together held where {_PART_KEY}", f"""exists (
            select 1 from library.album_keep_together held where {_PART_KEY} and not exists (
              select 1 from library.album_keep_together own where own.library_id = base.library_id
                and own.album_key = split_part(base.album_key, '::part::', 1)))""")),), each=False),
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
              select part.id, base.library_id, part.album_key as left_key, base.album_key, base.id as base_id
              from {joined_parts_sql('')}
            ), versions_of_it as (
              update library.manual_versions as linked set parent_key = chosen.album_key
              from (select distinct on (held.id) held.id, moved.album_key
                    from moved join library.manual_versions held
                      on held.library_id = moved.library_id and held.parent_key = moved.left_key
                    where held.child_key <> moved.album_key
                    order by held.id, (select count(*) from library.local_tracks song
                                       where song.album_id = moved.base_id) desc, moved.album_key) as chosen
              where linked.id = chosen.id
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
            on conflict do nothing""",),
         (("version mark", """(exists (
            select 1 from library.manual_versions held where held.library_id = part.library_id
              and held.child_key = part.album_key and held.parent_key is distinct from base.album_key
              and not exists (select 1 from library.manual_versions own where own.library_id = base.library_id
                              and own.child_key = base.album_key and own.parent_key = held.parent_key))
            or exists (
              select 1 from library.manual_versions held where held.library_id = part.library_id
                and held.parent_key = part.album_key and held.child_key is distinct from base.album_key)
            or exists (
              select 1 from library.ignored_versions held where held.library_id = part.library_id
                and held.version_key = part.album_key
                and not exists (select 1 from library.ignored_versions own where own.library_id = base.library_id
                                and own.version_key = base.album_key)))"""),)),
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
              returning ignored.*, part.album_key as left_key, part.id as left_id
            )
            insert into library.ignored_repairs (library_id, repair_key, created_at, metadata)
            select moved.library_id, went.base_key || substr(moved.repair_key, length(moved.left_key) + 1),
                   moved.created_at, jsonb_set(moved.metadata, '{{album_key}}', to_jsonb(went.base_key))
            from moved join {_WENT} on went.album_id = moved.left_id
            on conflict do nothing""",),
         (("ignored problem", f"exists (select 1 from library.ignored_repairs held where {_OWN_PROBLEM})"),)),
    Kind("holds_queue_row", f"""(
           select 1 from {_CLEARS} cleared where {_KEY.format('cleared')}
           union all
           select 1 from {_TARGETS} folder where {_KEY.format('folder')}) held where true""",
         (f"""with cleared as (
              delete from {_CLEARS} held using {_EMPTIED}
              where {_PART_KEY} and joined.base_key is not null
              returning held.*, part.id as left_id
            ), left_folders as (
              delete from {_TARGETS} held using {_EMPTIED}
              where {_PART_KEY} and exists (select 1 from library.local_tracks song
                                            where song.id = held.local_track_id and song.album_id is not null)
            ), folders as (
              insert into {_TARGETS} {_moved_rows(_TARGETS)}
              on conflict do nothing
            )
            insert into {_CLEARS} (library_id, album_key, field, disc_number, track_number, current_value,
              proposed_value, cleared_at, cleared_by_account_id)
            select cleared.library_id, went.base_key, cleared.field, cleared.disc_number, cleared.track_number,
                   cleared.current_value, cleared.proposed_value, cleared.cleared_at, cleared.cleared_by_account_id
            from cleared join {_WENT} on went.album_id = cleared.left_id
            on conflict do nothing""",),
         (("cleared Edits Queue row", f"exists (select 1 from {_CLEARS} held where {_PART_KEY})"),
          ("folder named for a move", f"exists (select 1 from {_TARGETS} held where {_PART_KEY})"))),
    Kind("holds_additional_artwork",
         "library.local_album_additional_artworks held where held.album_id = album.id", (ARTWORK_ON_JOIN_SQL,),
         (("additional artwork", """exists (
            select 1 from library.local_album_additional_artworks held where held.album_id = part.id and not exists (
              select 1 from library.local_album_additional_artworks own where own.album_id = base.id
                and (own.cover_path, own.remote_url) is not distinct from (held.cover_path, held.remote_url)))"""),)),
    Kind("holds_chosen_cover",
         "(select album.metadata ->> 'cover_selection_origin' as origin) held where held.origin = 'user'",
         (COVER_ON_JOIN_SQL,),
         (("cover", """part.metadata ->> 'cover_selection_origin' = 'user'
        and (base.metadata ->> 'cover_selection_origin' = 'user'
             and (base.cover_path, base.metadata ->> 'remote_cover_url', base.metadata -> 'selected_covers')
                 is not distinct from
                 (part.cover_path, part.metadata ->> 'remote_cover_url', part.metadata -> 'selected_covers'))
            is not true"""),)),
    # Never carried. Without a single successor it is lost when no album is left under it.
    Kind("holds_separate_release", _MARKED.format("album"), (),
         ((_SEPARATE_LABEL, f"""exists (
            select 1 from {_MARKED.format('part')}
              and case when base.id is null or {_SPLIT} then {_UNUSED_MARK}
                  else {_MARK_KEY.format('base')} <> held.release_key end)"""),)),
)

# One column for each kind, for the read of the emptied albums (alias `album`).
HOLDS_SQL = ", ".join(f"exists (select 1 from {kind.held}) as {kind.holds}" for kind in KINDS)


# What does not go along: each choice of an emptied album that no album took, or that an album its songs joined has
# its own of (Kind.lost). One row for each and that album, named as Log History names it. Read after the carry and
# before the emptied rows go, so it sees what each album ended up with. What names the album by its key alone and
# nothing took goes in the same statement, which still reads it: left there, it would be back with the next album
# of that name.
# Only the kinds the emptied albums hold are asked for: what is lost of a kind needs a stored row of that kind.
_LEFT_BEHIND = (
    ("holds_ignored_problem", "problems", "library.ignored_repairs", _OWN_PROBLEM),
    ("holds_queue_row", "cleared", _CLEARS, _PART_KEY),
    ("holds_queue_row", "folders", _TARGETS, _PART_KEY),
)
# The same for a separate-release mark, once per retirement that has one: it goes in the statement that deletes the
# emptied rows (alias `vacated`), as deleting a mark puts together the rows still under it.
UNUSED_MARKS_SQL = f"""marks as (
      delete from library.separate_releases held using vacated
      where {_NAMES.format('vacated')} and {_UNUSED_MARK})"""


def _dropped_sql(held: Sequence[Kind]) -> str:
    lost_sql = "\n      union all\n      ".join(
        f"select {place} as place, {'false' if each else _SPLIT} as ended, '{label}' as label where {lost}"
        for place, (each, label, lost) in enumerate((kind.each, *lost) for kind in held for lost in kind.lost))
    holds = {kind.holds for kind in held}
    left_behind = ", ".join(f"""{name} as (
      delete from {table} held using {_EMPTIED}
      where {rows})""" for kind, name, table, rows in _LEFT_BEHIND if kind in holds)
    return f"""
    {"with " + left_behind if left_behind else ""}
    select part.library_id, part.id as album_id, part.title, artists.name as artist, lost.label,
           base.id is null or lost.ended as nobody
    from {_EMPTIED}
    left join library.local_albums base on base.library_id = part.library_id and base.album_key = joined.base_key
    left join library.local_artists artists on artists.id = part.artist_id
    cross join lateral (
      {lost_sql}
    ) as lost
    order by part.library_id, part.title, part.id, lost.place
"""


SEPARATE_RELEASE_DROPPED = "Separate release mark dropped: the album's name changed."


def carry_choices(connection: Any, emptied: Sequence[Mapping[str, object]]) -> None:
    """Carry what the emptied albums hold to their successors, and write what is dropped to Log History.

    ``emptied`` are rows with ``HOLDS_SQL``, the album's `id`, and the `successor_key` and `successor_artist_id` of an
    album its songs went to: one row for each of several, one with a null key for none. What hangs on one song goes
    with it all the same. Runs before the emptied rows are deleted, in the caller's transaction."""
    held = [kind for kind in KINDS if any(row.get(kind.holds) for row in emptied)]
    if not held:
        return
    rows = sorted({(int(row["id"]), row["successor_key"]) for row in emptied}, key=lambda row: (row[0], row[1] or ""))
    pairs = _pairs(rows)
    alone = {**pairs, **_pairs([row for row in rows if row[0] not in set(pairs["split_ids"])])}
    for kind in held:
        for statement in kind.carry:
            connection.execute(statement, pairs if kind.each else alone)
    _log_dropped(connection, held, pairs)
    _match_again(connection, [row for row in emptied if int(row["id"]) in set(pairs["split_ids"])])


def _pairs(rows: Sequence[tuple[int, object]]) -> dict[str, object]:
    album_ids = [album_id for album_id, _key in rows]
    return {"album_ids": album_ids, "base_keys": [key for _id, key in rows], "emptied_ids": sorted(set(album_ids)),
            "split_ids": sorted({album_id for album_id in album_ids if album_ids.count(album_id) > 1})}


def _match_again(connection: Any, split: Iterable[Mapping[str, object]]) -> None:
    """Queue the albums that took the songs of an album whose release was picked by hand, unlinked, or marked missing
    from MusicBrainz, for matching: one job for each of their artists, as the matcher compares an artist's albums."""
    artists = sorted({int(row["successor_artist_id"]) for row in split if row.get("successor_artist_id")
                      and (row["holds_manual_release"] or row["holds_release_unlink"] or row["holds_contribution_flag"])})
    if not artists:
        return
    from music_app.services.musicbrainz_release_identity_postgres import enqueue_artists

    enqueue_artists(connection, artists, reason="album_split", observed_at=datetime.now(timezone.utc))


def _entry(row: Mapping[str, object]) -> dict[str, object]:
    return {"action": "Choice dropped", "event_type": "album_choice_dropped", "source": "library",
            "album": str(row["title"] or ""), "artist": str(row["artist"] or ""), "level": "info"}


def _log_dropped(connection: Any, held: Sequence[Kind], parameters: Mapping[str, object]) -> None:
    """One Log History entry for each album that lost choices, naming every one: one for those nobody took and one for
    those an album its songs joined has its own of; one more for a separate-release mark, and for approvals."""
    from music_app.services.log_history_postgres import append_many

    albums: dict[tuple[int, int], list[Mapping[str, object]]] = {}
    for row in connection.execute(_dropped_sql(held), parameters).fetchall():
        albums.setdefault((int(row["library_id"]), int(row["album_id"])), []).append(row)
    entries: dict[int, list[dict[str, object]]] = {}
    for (library_id, _album_id), rows in albums.items():
        entry = _entry(rows[0])
        lost = {str(row["label"]): bool(row["nobody"]) for row in rows}
        # With an album to go to, the mark was not kept out by another choice but by the name.
        renamed = lost.get(_SEPARATE_LABEL) is False
        logged = entries.setdefault(library_id, [])
        for nobody, stayed in ((True, "no single album took its files"),
                               (False, "the album its files joined has its own")):
            labels = ", ".join(label for label, gone in lost.items() if gone is nobody and label != _APPROVAL_LABEL
                               and not (renamed and label == _SEPARATE_LABEL))
            if labels:
                logged.append({**entry, "message": f"{labels[0].upper()}{labels[1:]} dropped: {stayed}."})
        if renamed:
            logged.append({**entry, "message": SEPARATE_RELEASE_DROPPED})
        if _APPROVAL_LABEL in lost:
            logged.append({**entry, "message": "Approved change not written: the album's tags changed."
                                               " It waits for approval again."})
    for library_id, logged in entries.items():
        append_many(connection, library_id, logged)


# One row when an album renamed in place left a choice under its old key: what is stored there by the key alone.
_LEFT_AT_OLD_KEY_SQL = """select 1 from (
      select library_id, %(left_key)s::text as album_key from library.local_albums
      where id = %(album_id)s and album_key <> %(left_key)s::text) as album
    where """ + " or ".join(f"exists (select 1 from {kind.held})" for kind in KINDS if kind.holds in {
        "holds_version_mark", "holds_ignored_problem", "holds_queue_row", "holds_separate_release"})
# An album renamed in place keeps its row and what hangs on it; the rows that name it by its key alone follow here.
# What a row at the new key already says stays.
_RENAMED_SQL = f"""
    with renamed as (
      select library_id, album_key, title, artist_id, %(left_key)s::text as left_key from library.local_albums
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
    ), folders as (
      update {_TARGETS} as targets set album_key = renamed.album_key
      from renamed where targets.library_id = renamed.library_id and targets.album_key = renamed.left_key
        and not exists (select 1 from {_TARGETS} own where own.library_id = renamed.library_id
                          and own.album_key = renamed.album_key and own.local_track_id = targets.local_track_id)
    ), marks as (
      -- A separate-release mark stays with the name the album had, and goes when no album has that name.
      delete from library.separate_releases held using renamed
      cross join lateral (select renamed.library_id, renamed.left_key as album_key) as former
      where {_NAMES.format('former')} and held.release_key <> {_MARK_KEY.format('renamed')}
        and {_UNUSED_MARK}
    )
    select renamed.library_id, renamed.title, artists.name as artist from renamed
    left join library.local_artists artists on artists.id = renamed.artist_id
    cross join lateral (select renamed.library_id, renamed.left_key as album_key) as former
    where exists (select 1 from {_MARKED.format('former')} and held.release_key <> {_MARK_KEY.format('renamed')})
"""


def follow_renamed_album(connection: Any, album_id: int, left_key: str) -> None:
    """The choices stored under an album's old key alone follow the album renamed in place; nothing when its key
    did not change. One short read, and one statement for an album that has any, with a Log History entry when
    the new name leaves a separate-release mark behind."""
    parameters = {"album_id": int(album_id), "emptied_ids": [int(album_id)], "left_key": left_key}
    if connection.execute(_LEFT_AT_OLD_KEY_SQL, parameters).fetchone() is None:
        return
    row = connection.execute(_RENAMED_SQL, parameters).fetchone()
    if row is not None:
        from music_app.services.log_history_postgres import append_many

        append_many(connection, int(row["library_id"]), [{**_entry(row), "message": SEPARATE_RELEASE_DROPPED}])
