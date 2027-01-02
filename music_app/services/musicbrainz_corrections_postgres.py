"""PostgreSQL authority for MusicBrainz data corrections (Delivery 2, S4).

Each certainly matched album is compared with its edition (the release decision) in Python
(musicbrainz_correction_kinds) and every difference is stored as a row with its kind and mode:
trivial kinds apply automatically, the rest wait for the library owner. Whatever changes an album's
comparison marks that album (0260), so a refresh reads only those albums, and a tag signature
recompares only those that differ; refreshes run when a release decision is recorded and in the
background after Problematic Files is invalidated (tag edits, rescans, watcher). Each album's
Edits Queue groups and their totals are stored (0260): nothing here reads the whole library. The
owner's undo and approval decisions are kept by the exact change, so a refresh never
reapplies an undone change. Which waiting changes are shown is ``_SHOWN_SQL``'s one rule; approval
decides the write, and nothing here writes media tags.
"""
from __future__ import annotations

import json
import logging
import ntpath
import posixpath
import threading
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timezone
from time import monotonic, sleep
from typing import Any

from music_app.services import (
    edits_queue_both_sections, edits_queue_flat_order, edits_queue_states, foreground_requests, loose_track_capitals,
    musicbrainz_history, musicbrainz_rules_refresh,
)
from music_app.services.artist_credit_parts import collapsed_release
from music_app.services.discogs_album_matches_postgres import discogs_edition_sql
from music_app.services.log_history_postgres import append_many
from music_app.services.discogs_album_search import TRANSLATED_TITLES
from music_app.services.discogs_correction_source import SOURCE as DISCOGS, discogs_pairing, discogs_remote
from music_app.services.album_bonus_joins import joined_disc_titles_sql
from music_app.services.edits_queue_flat_order import FLAT_NAMES_SQL, FLAT_READY_SQL
from music_app.services.edits_queue_states import QueueFilter, leaving_hour_sql
from music_app.services.musicbrainz_album_filing import filed_sql
from music_app.services.musicbrainz_corrections_search import (
    FILL_REASON as SEARCH_FILL_REASON, SEARCH_EXAMINED_LIMIT, TITLE_FIELDS, contains_indexed, contains_patterns, fill_search_texts, joined_kinds,
    row_search_text, search_text_renamed, shared_values, unopened_fills)
from music_app.services.musicbrainz_correction_kinds import (
    ALBUM_FOLDER_FILES, ALBUM_FOLDER_KIND, ALBUM_OWN_FIELDS, DISC_MISSING_GROUP, PERFECT_MATCH_AUTO_KINDS, SOUND_KIND,
    WHOLE_ALBUM_GROUP, compare_album, credited_album_artist, disc_album_folder_name, disc_folder_place,
    mark_foreign_folders, mark_other_albums_folders, numbers_parts_bare)
from music_app.services.musicbrainz_one_file import (
    CUE_EXISTS, CUE_FIELD, CUE_KIND, CUE_REPLACE_FIELD, CUE_STEP, NOT_LEFT_BEHIND_SQL, SEVERAL_FILES_SIGNAL,
    SPLIT_FIELD, SPLIT_KIND, SPLIT_STEP, WHOLE_RELEASE_SIGNAL, file_parts, path_ends_with_sql, shown_file_name_sql)
from music_app.services.musicbrainz_evidence import name_keys
from music_app.services.musicbrainz_file_conversion import CONVERT_FIELD, CONVERT_KIND
from music_app.services.musicbrainz_release_folders import album_folder_name, told_apart, usual_parent
from music_app.services.musicbrainz_decision_places import (
    change_of, follow_disc_folders, followed, name_songs, renamed_folder, wait_after_undo)
from music_app.services.musicbrainz_enrichment_postgres import (
    _active_library_cte,
    _aware_utc,
    _connect,
    _positive_id,
    _row_mapping,
    _transaction,
)
from music_app.services.loose_album_scope import out_of_scope_decision_sql
from music_app.services.loose_track_states import CHANGES as LOOSE_CHANGES, many_changes_sql, write_many
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL, parse_track_pairing
from music_app.services.musicbrainz_tag_exceptions import KEPT_SQL, excepted_fields
from music_app.services.one_file_levels_jobs import PROGRESS_LATERAL_SQL as MEASURING_PROGRESS_SQL
from music_app.services.postgres_connections import pooled_connection
from music_app.services.sound_lookups_postgres import SOUND_RELEASE_JOIN_SQL
from music_app.services.runtime_shutdown import DaemonThreadPoolExecutor

# The stored group of every album needing a correction, for Problematic Files.
NEEDED_SECTION, NEEDED_GROUP = "needed", "album"
# The stored groups of each album's rows Write to files writes, whose totals are the button's count (0392): with
# "Write in tags" the rows applied automatically or approved; with Display only the approved rows alone.
WRITE_SECTION, WRITE_GROUP, WRITE_CHOSEN_GROUP = "write", "rows", "chosen"
# An album's own fields, as SQL literals.
_ALBUM_OWN_FIELDS_SQL = ", ".join(f"'{field}'" for field in sorted(ALBUM_OWN_FIELDS))
_TITLE_ROW_SQL = "field in (" + ", ".join(f"'{field}'" for field in TITLE_FIELDS) + ")"
# The library's Data Corrections setting, read in the statement that needs it: "Write in tags" (true) writes the
# automatic changes too; Display only (false, also when nothing is stored) writes the approved ones alone. A process
# that only browses a shared library never writes (%(may_write)s).
_WRITES_AUTOMATIC_SQL = """(%(may_write)s and coalesce((
      select settings.settings_payload ->> 'metadata_corrections' = 'write_tags'
      from library.library_root_settings settings
      where settings.library_id = (select library_id from active_library)), false))"""
_WRITE_GROUP_SQL = f"case when {_WRITES_AUTOMATIC_SQL} then '{WRITE_GROUP}' else '{WRITE_CHOSEN_GROUP}' end"
# Which loose tracks' ``changes`` Write to files writes: an approved one, and a certain one where the setting says so.
LOOSE_WRITTEN_NOW_SQL = f"""(changes.pending_write = 'approved'
         or (changes.pending_write = 'auto' and {_WRITES_AUTOMATIC_SQL}))"""
# Marks a refresh works through at a time. A batch holds the corrections lock, which an approval or Undo waits for,
# and a comparison of a real album takes about 20 ms.
REFRESH_BATCH_MARKS = 10
# A change is approved or undone. 0198 still allows "skipped", the old way to clear a
# waiting change; such a decision reads as undone.
DECISIONS = frozenset({"undone", "approved"})
# What ``decide`` records: a decision, or "redo", which takes an undone one back (_REDO_SQL).
_DECIDED_AS = DECISIONS | {"redo"}
# Part of every signature, so rows stored under older comparison rules are compared again when their
# album is refreshed. A change here compares nothing by itself: only marked albums are refreshed, so
# its migration marks the albums the new rules change (0260 for 2, credited album artists; 0278 for
# 3, the automatic kinds and waiting changes shown at once; 0286 for 4, no later year, no special purpose
# value and no Latin value for another script; 0390 for 5, untagged tracks beside a tagged disc are disc 0;
# 0391 for 6, the matcher's placeholders such as "[unknown]" and "Unknown Album" are filled automatically;
# 0394 for 7, no bilingual value in another script holding a Latin tag's own text; 8, "joined" only for
# a credit holding every artist of the other, no track artist under another credited form of its own,
# wrapper-only titles only on a release group's consensus, numerals and featured artists kept, and version
# words only where a track's length agrees: 0407); 9, a Discogs release pairs by position where each track
# keeps its title or its length in place (0428); 10, an album MusicBrainz decided only to a release group compares
# its found Discogs release, and a bonus track from another edition takes that edition's title (0437, 0438); also
# 10, of two different tracks at one place only the release song's pairs, the other follows the last track, and
# their rows name their tracks; a track paired by its file takes the pairing's place, and files of one merged
# release track are named as its parts (0440); 11, a title the files or a matched Discogs release hold richer than
# MusicBrainz is kept or proposed, a suite keeps its name and index, a track another artist recorded takes that
# artist, and an artist's other name on its release is no rename (0455; 0456 marks every compared album once); 12, an
# album's title, year and album artist are corrected together by the match's stored certainty, and a title keeps its
# own wording where the source's would end inside its bracket (0489 marks every compared album once); 13, a title
# keeps its version words and part number (release_versions.py) and takes only the capitals its language writes
# (title_capitals.py), no tag loses an accent, and a known release group's original year applies (0493 marks the
# albums with such a row). 14: an edition leaves the album title for the edition tag (0760 marks the albums). 15: an
# album titled as its release, or by a name of its disc's own, keeps that title, a disc's label ("bonus disc") is never
# an album title (disc_album_title.py), and edition words only the release adds go to the edition tag (0771 marks them).
# 18: each title and artist change names its song (0931). Nothing is marked for it: an album stored before is compared
# again when next marked, for whatever reason, also where that changed nothing the signature covers.
# 19: a track titled as its album keeps a spelling the release's album title shares, and a lone disc of a larger release
# takes no disc number, while a disc that takes one takes it whole; and an album matched to one disc of a Discogs
# release is compared with that disc.
# 20: an edition named for its new mix ("20th Anniversary Edition Remix") goes to the edition tag whole.
# 21: a small fix (SMALL_FIX_KINDS) applies on every match, and a mark of another script that only looks like the tag's
# is no change; a match that is not certain shows its waiting values too, but for a name of something else and a moved
# song (musicbrainz_waiting_values); musicbrainz_rules_refresh marks the albums with a waiting name, once per library.
# 22: an album artist another artist's name replaces waits for approval, and its songs' same change with it (0967 marks
# the albums where such a change applied by itself).
# 23: letters of another script in a Latin word are the ones they look like, and a symbol for a plain word waits
# (musicbrainz_rules_refresh marks the albums with such a change, once per library).
# 24: an album certain by its songs whose title is tagged in another script is proposed its release's Latin title,
# always waiting (musicbrainz_rules_refresh marks the albums tagged so, once per library).
# 25: a name that differs in capitals alone applies on every match, an ambiguous one too, and is no part of a track order
# (musicbrainz_rules_refresh marks the albums where such a change waits, once per library).
# 26: a title that names another song of the release written another way belongs to the album's one track order too
# (musicbrainz_rules_refresh marks the albums where two or more new titles wait, once per library).
COMPARE_RULES_VERSION = 26

# A row the library owner cleared from the Edits Queue (Clear applied), by its change: the clears' primary key. An Undo
# from Log History takes its change's clear back (cleared_at '-infinity'), so the change is listed again. Read as a
# value: as an EXISTS test the planner may read every clear instead.
_CLEARED_SQL = """coalesce((
      select cleared.cleared_at > '-infinity' from library.local_album_musicbrainz_correction_clears cleared
      where cleared.library_id = correction.library_id and cleared.album_key = correction.album_key
        and cleared.field = correction.field and cleared.disc_number = correction.disc_number
        and cleared.track_number = correction.track_number and cleared.current_value = correction.current_value
        and cleared.proposed_value = correction.proposed_value), false)"""
# Why a row's last write left the file as it was (0961), by its change; null where none failed.
def _failure_sql(row: str) -> str:
    return f"""(select failure.reason from library.local_album_musicbrainz_correction_failures failure
        where failure.library_id = {row}.library_id and failure.album_key = {row}.album_key
          and failure.field = {row}.field and failure.disc_number = {row}.disc_number
          and failure.track_number = {row}.track_number and failure.current_value = {row}.current_value
          and failure.proposed_value = {row}.proposed_value)"""


# The groups that left are removed this many at a time, by the background refresh.
LEFT_GROUPS_BATCH = 500


def _leaves_at_sql(state: str, decided_at: str) -> str:
    """When ``correction``, in ``state`` and decided at ``decided_at``, leaves the Edits Queue: 'infinity' while it
    waits, or where the time it was applied was never recorded (0768). A written sheet counts from its writing, a
    decided row from its decision, an automatic one from when it was first applied."""
    finished_at = f"""case
        when {state} = 'written' then (
          select max(written.written_at) from library.musicbrainz_written_cue_sheets written
          where written.library_id = correction.library_id and written.album_key = correction.album_key)
        else coalesce({decided_at}, correction.applied_at) end"""
    return f"""coalesce(case when {state} in ('applied', 'written', 'undone') then
        {leaving_hour_sql(finished_at)} end, 'infinity')"""


_DECISION_MATCH = """
    decision.library_id = correction.library_id and decision.album_key = correction.album_key
    and decision.field = correction.field and decision.disc_number = correction.disc_number
    and decision.track_number = correction.track_number
    and decision.current_value = correction.current_value and decision.proposed_value = correction.proposed_value
"""
# A row is applied when automatic and not undone, or approved; pending while it waits for approval.
# A kept row is a correction removed from the Edits Queue (a Tag exception): a suggestion until approved.
# A CUE sheet row whose sheet the app wrote (0459, by the album's key; the sheet of the row's own file, by the name
# the row shows): written, listed with its Undo, never written again and no correction needed. Another file of the
# album keeps its own row waiting for its own sheet.
_WRITTEN_SQL = f"""(correction.kind = '{CUE_KIND}' and exists (
      select 1 from library.musicbrainz_written_cue_sheets written
      where written.library_id = correction.library_id and written.album_key = correction.album_key
        and {path_ends_with_sql("written.audio_path", "correction.current_value")}))"""
_STATE_SQL = f"""
    case
      when {_WRITTEN_SQL} then 'written'
      when exists (select 1 from library.local_album_musicbrainz_correction_decisions decision
                   where {_DECISION_MATCH} and decision.decision = 'approved') then 'applied'
      when {KEPT_SQL} then 'kept'
      -- A held change waits whatever its mode: its write was taken back.
      else coalesce((select case when decision.decision = 'held' then 'pending' else 'undone' end
                     from library.local_album_musicbrainz_correction_decisions decision
                     where {_DECISION_MATCH} and decision.decision <> 'approved'),
                    case when correction.mode = 'auto' then 'applied' else 'pending' end)
    end
"""

# The changes only a write does: a song's folder, a bonus disc joined, a CUE sheet, a split, a conversion.
_FILE_CHANGE_FIELDS_SQL = f"'folder', 'bonus_disc', '{CUE_FIELD}', '{CUE_REPLACE_FIELD}', '{SPLIT_FIELD}', '{CONVERT_FIELD}'"

# The values that wait with their album's match, the album's own and its songs': shown before approval on a certain
# match alone.
_MATCH_VALUE_FIELDS_SQL = f"{_ALBUM_OWN_FIELDS_SQL}, 'title', 'artist', 'track_number', 'disc_number'"
# Whether a row's value is shown in place of the tag, the one rule of every reader: an applied row is; a waiting one
# of the album's own fields (the artist's new name on its songs too) or of a song only on a certain match (a release the
# matcher does not hold back on; an album with a release group, a Discogs release or no match has none) or where the
# comparison marked it (``pair_proven``: its own pair proves the song on a partial match, or the value is no name of
# something else, shows_waiting), any other at once; none where the user undid another value
# (``after_undo``), nor a title of an album's track order: it is another song's of the same album until approved.
# Approval is for writing to files alone. The decision is read by its key, for such a value alone.
def _shown_waiting_sql(row: str) -> str:
    return f"""(not {row}.after_undo and not ({row}.field = 'title' and {row}.kind = 'track_order')
        and ({row}.field not in ({_MATCH_VALUE_FIELDS_SQL}) or {row}.pair_proven
          -- As a value, by its key: as an EXISTS test the planner may read every decision once instead.
          or coalesce((select true from library.local_album_musicbrainz_releases certain
                       where certain.library_id = {row}.library_id and certain.album_key = {row}.album_key
                         and certain.state = 'release' and certain.certainty_tier is null), false)))"""


# A change whose write was taken back is shown as before it: "Undo write" is about the file alone.
_SHOWN_SQL = f"""
    case ({_STATE_SQL})
      when 'applied' then true
      when 'pending' then {_shown_waiting_sql("correction")}
        or coalesce((select decision.decision = 'held' from library.local_album_musicbrainz_correction_decisions decision
                     where {_DECISION_MATCH}), false)
      else false
    end
"""

# MBID Info's signal on a release whose tracklist is malformed (a heading as track 1, every position 1, no
# lengths): it proposes nothing, and a Discogs release matched for the album is compared instead.
MALFORMED_TRACKLIST_SIGNAL = "musicbrainz_tracklist_malformed"
# The albums compared: a certain release, or a release group the matcher proposes an original year
# for (the year depends on the group alone; every other field needs the release).
_COMPARED_DECISION = f"""((decision.state = 'release' and not '{MALFORMED_TRACKLIST_SIGNAL}' = any(decision.signals))
      or (decision.state = 'release_group'
          and exists (select 1 from library.local_album_musicbrainz_proposals year_proposal
                      where year_proposal.library_id = decision.library_id
                        and year_proposal.album_key = decision.album_key and year_proposal.field = 'year')))"""
# The proposals an album's comparison reads: all of a release's, a release group's year alone, and
# none for a Discogs release.
_COMPARED_PROPOSALS = """from library.local_album_musicbrainz_proposals proposal
              where proposal.library_id = albums.library_id and proposal.album_key = albums.album_key
                and (decision.state = 'release' or (decision.state = 'release_group' and proposal.field = 'year'))"""
# The compared MusicBrainz decision of ``albums``, if any: none for a machine decision of an album of
# loose tracks alone (loose_album_scope).
_MUSICBRAINZ_DECISION = f"""left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key and {_COMPARED_DECISION}
     and not {out_of_scope_decision_sql("decision", "albums")}"""
# Where MusicBrainz has no release for ``albums``, its Discogs release: the artist fallback's, else a
# per-album lookup's. MusicBrainz wins wherever it has a release, except one with a malformed tracklist;
# a release group alone has no tracks to compare, so its album takes the Discogs release and keeps the
# group's original year (matcher 12). 0404's triggers mark these inputs. The release is read by its key, one for each
# album ("offset 0"): joined as a table, the planner may read every stored release once instead. ``translated``: the
# match found the release under titles of another language, so it proposes no title (``_under_own_titles``); read with
# the id, in the order of ``discogs_release_id_sql``.
_DISCOGS_RELEASE = f"""left join lateral (
      select stored_release.id, stored_release.title, stored_release.tracks, stored_release.artists, matched_id.translated
      from (select matched.id, '{TRANSLATED_TITLES}' = any(matched.signals) as translated
            from (select 1 as rank, fallback.discogs_release_id as id, fallback.signals
                  from library.local_album_discogs_releases fallback
                  where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
                  union all
                  select 2, lookup.discogs_release_id, lookup.signals
                  from library.local_album_discogs_lookups lookup
                  where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                    and lookup.state = 'found') matched
            order by matched.rank limit 1) matched_id
      cross join lateral (select release.id, release.title, release.tracks, release.artists
                          from integration.discogs_releases release
                          where release.id = matched_id.id offset 0) stored_release
      -- The album's one decision by its key, as a value: as an EXISTS test the planner may instead read every
      -- decision of the table once and look the album up in that.
      where not coalesce((select true from library.local_album_musicbrainz_releases musicbrainz
                          where musicbrainz.library_id = albums.library_id
                            and musicbrainz.album_key = albums.album_key and musicbrainz.state = 'release'
                            and not '{MALFORMED_TRACKLIST_SIGNAL}' = any(musicbrainz.signals)), false)
    ) discogs on true"""
# The confirmed artist rename (0443) of an album its decision lists, by the album's key: it compares a listed
# undecided album too, and no album the decision leaves off.
_ARTIST_RENAME = """left join library.local_album_musicbrainz_artist_renames listed_rename
      on listed_rename.library_id = albums.library_id and listed_rename.album_key = albums.album_key
    left join library.local_artist_musicbrainz_renames artist_rename
      on artist_rename.library_id = listed_rename.library_id
     and artist_rename.local_artist_id = listed_rename.local_artist_id"""
# An album is compared only while it holds a song: a bonus album whose songs a bonus-only join put on its main
# album (album_bonus_joins) keeps its row and decision, and its corrections go until the songs are back.
_COMPARED = ("(decision.album_key is not null or discogs.id is not null"
             " or artist_rename.local_artist_id is not null or sound.album_key is not null)"
             " and exists (select 1 from library.local_tracks held where held.album_id = albums.id)")
# Where an album is compared against its MusicBrainz release and a Discogs release also matched it (the artist
# fallback's, else a per-album lookup's, as ``discogs_release_id_sql`` orders them): that release's tracks and how
# the files pair with them, for a title it holds richer than MusicBrainz (G8); never one under titles of another
# language. Two primary-key reads; 0404's triggers, 0455's on the pairing and 0548's on the titles mark these inputs.
_RICHER_DISCOGS = f"""left join lateral (
      select matched.discogs_release_id, matched_release.tracks, matched.track_pairing
      from (select 1 as rank, fallback.discogs_release_id, fallback.track_pairing, fallback.signals
            from library.local_album_discogs_releases fallback
            where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
            union all
            select 2, lookup.discogs_release_id, lookup.track_pairing, lookup.signals
            from library.local_album_discogs_lookups lookup
            where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
              and lookup.state = 'found') matched
      join integration.discogs_releases matched_release on matched_release.id = matched.discogs_release_id
      where discogs.id is null and decision.state = 'release' and not '{TRANSLATED_TITLES}' = any(matched.signals)
      order by matched.rank limit 1
    ) richer on true"""


# A bonus disc of another local album (album_bonus_discs, 0440): a later disc of an edition, decided so by the
# matcher. Its main album is the other album of the same artist decided to the same release group on no single
# disc, the lowest key when several (as Problematic Files names it); the release-group index finds both.
def _bonus_decision_sql(decision: str) -> str:
    return (f"({decision}.state = 'release' and {decision}.diagnostic = 'bonus_disc_of_local_album'"
            f" and {decision}.disc_position is not null)")


def _main_album_key_sql(decision: str, album: str) -> str:
    return f"""(select main.album_key from library.local_album_musicbrainz_releases main_decision
       join library.local_albums main
         on main.library_id = main_decision.library_id and main.album_key = main_decision.album_key
       where main_decision.release_group_mbid = {decision}.release_group_mbid
         and main_decision.library_id = {decision}.library_id and main_decision.state = 'release'
         and main_decision.disc_position is null and main_decision.album_key <> {decision}.album_key
         and main.artist_id is not distinct from {album}.artist_id
       order by main.album_key limit 1)"""


# The Edits Queue's Remove of a bonus-disc item keeps the bonus album apart: an exception on it (0440).
def _kept_apart_sql(album: str) -> str:
    return f"""exists (select 1 from library.local_album_tag_exceptions kept_apart
       where kept_apart.library_id = {album}.library_id and kept_apart.album_key = {album}.album_key
         and kept_apart.field = 'bonus_disc')"""


# The compared album's bonus discs, each another local album its item adds (null when none).
_BONUS_DISCS_SQL = f"""(select json_agg(json_build_object(
         'album_key', bonus.album_key, 'release_mbid', bonus_decision.release_mbid,
         'disc_position', bonus_decision.disc_position) order by bonus.album_key)
       from library.local_album_musicbrainz_releases bonus_decision
       join library.local_albums bonus
         on bonus.library_id = bonus_decision.library_id and bonus.album_key = bonus_decision.album_key
       where decision.state = 'release' and decision.disc_position is null
         and bonus_decision.release_group_mbid = decision.release_group_mbid
         and bonus_decision.library_id = albums.library_id and {_bonus_decision_sql("bonus_decision")}
         and {_main_album_key_sql("bonus_decision", "bonus")} = albums.album_key
         and not {_kept_apart_sql("bonus")})"""
# Whether the compared album is a bonus disc whose item waits on its main album.
_BONUS_DISC_WAITING_SQL = (f"({_bonus_decision_sql('decision')} and {_main_album_key_sql('decision', 'albums')}"
                           f" is not null and not {_kept_apart_sql('albums')})")
# Whether it is a bonus disc whose main album the library holds, kept apart or not: a disc beside another.
_BESIDE_MAIN_ALBUM_SQL = f"({_bonus_decision_sql('decision')} and {_main_album_key_sql('decision', 'albums')} is not null)"

# Each compared track's file's folder and that folder's stored audio count (0362), read by key.
_TRACK_FOLDER_JOINS = """
    left join lateral (
      select library.local_file_folder_key(file.private_path) as folder_key,
             regexp_replace(file.private_path, '[\\\\/][^\\\\/]*$', '') as folder, file.library_root_id,
             regexp_replace(file.private_path, '^.*[\\\\/]', '') as file_name,
             -- What its folder's and file's names give a song without tags; none for a CUE sheet's track.
             case when tracks.evidence_source is distinct from 'cue_program'
                  then file.metadata #> '{scan_cache,file_entry,album_from_names}' end as from_names
      from library.local_track_files file where file.track_id = tracks.id and file.scan_cache_stale is false
      order by file.id limit 1
    ) track_file on true
    left join library.local_folder_file_counts folder_counts
      on folder_counts.library_id = albums.library_id and folder_counts.folder_key = track_file.folder_key"""
# An album's folders, with each one's stored audio count, the album's own files in it, and the names its songs without
# tags have from their folder and files.
def _own_folders_sql(values: str) -> str:
    return f"""(
    select {values}
    from (select track_file.folder_key, max(folder_counts.audio_file_count) as audio, count(*) as files,
                 string_agg(tracks.id || track_file.from_names::text, E'\\x1e' order by tracks.id) as from_names
          from library.local_tracks tracks {_TRACK_FOLDER_JOINS}
          where tracks.album_id = albums.id and {COMPARED_TRACK_SQL}
          group by track_file.folder_key) own)"""


# The folders where other files outnumber the album's own (mark_foreign_folders' rule), with both counts and the other
# album with most files there (mark_other_albums_folders' input): of a folder small enough to be an album's, its files
# by 0088's index. Null when there is none.
_FOREIGN_FOLDERS = f"""json_agg(json_build_object('folder_key', own.folder_key, 'audio', own.audio, 'files', own.files, 'owner',
             case when own.audio <= {ALBUM_FOLDER_FILES} then (
               select json_build_object('files', held.files, 'title', holder.title, 'same_release',
                                        coalesce(owner.release_group_mbid = decision.release_group_mbid, false))
               from (select other.album_id, count(*) as files
                     from library.library_roots roots
                     join library.local_track_files files on files.library_root_id = roots.id
                      and files.scan_cache_stale is false
                      and library.local_file_folder_key(files.private_path) = own.folder_key
                     join library.local_tracks other on other.id = files.track_id
                     where roots.library_id = albums.library_id and other.album_id <> albums.id
                     group by other.album_id order by count(*) desc, other.album_id limit 1) held
               join library.local_albums holder on holder.id = held.album_id
               left join library.local_album_musicbrainz_releases owner
                 on owner.library_id = holder.library_id and owner.album_key = holder.album_key) end)
             order by own.folder_key) filter (where own.audio > 2 * own.files)"""
_FOREIGN_FOLDERS_SQL = _own_folders_sql(_FOREIGN_FOLDERS)
# Both of those that decide how an album is compared, read in one pass over its songs: the names from folder and files
# too, whose tags are compared as the missing ones they are.
_FOLDERS_SIGNATURE_SQL = _own_folders_sql(f"""nullif(concat_ws(E'\\x1d', ({_FOREIGN_FOLDERS})::text,
      'from-names:' || string_agg(own.from_names, E'\\x1e' order by own.folder_key)), '')""")

# The album's file folders and their roots, when it has files in more than one (album_folder_rows' input).
_ALBUM_FOLDERS_SQL = f"""(
    select string_agg(own.folder_key || ':' || coalesce(own.root, ''), E'\\x1e' order by own.folder_key)
    from (select track_file.folder_key, max(track_file.library_root_id)::text as root
          from library.local_tracks tracks {_TRACK_FOLDER_JOINS}
          where tracks.album_id = albums.id and {COMPARED_TRACK_SQL} and track_file.folder_key is not null
          group by track_file.folder_key) own
    having count(*) > 1)"""

def _cue_present_sql(file: str, *, part: str | None) -> str:
    """Whether a CUE sheet the app does not play is already there under the name of ``file`` (a local_track_files
    alias): the scan's index holds it (by root and path), the app's last try to write one found it (the album's steps
    index; of several files, that file's step), or Undo put it back over the app's (the decisions' key; of several
    files, that file's row, by its name: its place in the runs may change)."""
    own_step = "" if part is None else f" and steps.moves -> 0 ->> 'source' = {file}.private_path"
    own_row = "" if part is None else f" and {path_ends_with_sql(f'{file}.private_path', 'undone.current_value')}"
    return f"""(coalesce((select steps.state = 'failed' and steps.reason = '{CUE_EXISTS}'
                      from library.musicbrainz_file_steps steps
                      where steps.library_id = albums.library_id and steps.album_key = albums.album_key
                        and steps.kind = '{CUE_STEP}'{own_step}
                      order by steps.id desc limit 1), false)
            or exists (select 1 from library.local_album_musicbrainz_correction_decisions undone
                       where undone.library_id = albums.library_id
                         and undone.album_key = albums.album_key and undone.field = 'cue_replace'
                         and undone.decision = 'undone'{own_row})
            or exists (select 1 from library.cue_programs program
                       join library.library_roots root on root.id = program.library_root_id
                       where program.library_id = albums.library_id
                         and program.library_root_id = {file}.library_root_id
                         and program.source_kind = 'external' and program.source_status <> 'offline'
                         and program.source_identity = regexp_replace(
                               replace(substr({file}.private_path, length(rtrim(root.root_path, '\\/')) + 2),
                                       '\\', '/'),
                               '\\.[^./]*$', '') || '.cue'))"""


# An album that is one file holding its whole decided release (musicbrainz_one_file): the file's name, the
# release's track count, whether the release's lengths fit the file (every length known, the last track starting
# inside it), and whether a CUE sheet the app does not play is already there under the file's
# name: the scan's index holds it (by root and path), the app's last try to write one found it (the album's steps
# index), or Undo put it back over the app's (the decisions' key). Null otherwise, so other signatures hold. The
# album's tracks, the release and the sheet, by key.
_ONE_FILE_INPUT_SQL = f"""(
    select json_build_object('file_name', regexp_replace(file.private_path, '^.*[\\\\/]', ''),
             'track_count', (select count(*) from jsonb_array_elements(releases.media) media(medium)
                             cross join lateral jsonb_array_elements(coalesce(media.medium -> 'tracks', '[]'::jsonb))),
             'fits', (select coalesce(bool_and(lengths.length > 0), false)
                             and coalesce(sum(round(lengths.length * 75 / 1000.0)) filter (where lengths.n < lengths.total), 0)
                                 < coalesce(tracks.duration_seconds, 0) * 75
                      from (select coalesce((track.value ->> 'length')::bigint, 0) as length,
                                   row_number() over (order by medium.n, track.n) as n, count(*) over () as total
                            from jsonb_array_elements(releases.media) with ordinality medium(value, n)
                            cross join lateral jsonb_array_elements(coalesce(medium.value -> 'tracks', '[]'::jsonb))
                              with ordinality track(value, n)) lengths),
             'cue_present', {_cue_present_sql("file", part=None)})
    from library.local_tracks tracks
    join library.local_track_files file on file.track_id = tracks.id and file.scan_cache_stale is false
    where tracks.album_id = albums.id and decision.state = 'release'
      and '{WHOLE_RELEASE_SIGNAL}' = any(decision.signals)
      and (select count(*) from library.local_tracks every_track where every_track.album_id = albums.id
             and {NOT_LEFT_BEHIND_SQL}) = 1
    order by file.id limit 1)"""
# An album held as several files, each a run of its decided release's tracks (musicbrainz_one_file.file_parts): the
# decision's runs in file order (its MusicBrainz release's, else the Discogs release's it is compared against), each
# with its file's name, length and whether a sheet the app does not play is already there. Null otherwise, so other
# signatures hold. Each file by its track's key.
_FILE_RUNS_SQL = f"""case
      when decision.state = 'release' and '{SEVERAL_FILES_SIGNAL}' = any(decision.signals) then decision.file_runs
      when discogs.id is not null then (
        select found.file_runs from (
          select 1 as rank, fallback.file_runs, fallback.signals from library.local_album_discogs_releases fallback
          where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
          union all
          select 2, lookup.file_runs, lookup.signals from library.local_album_discogs_lookups lookup
          where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
            and lookup.state = 'found') found
        where '{SEVERAL_FILES_SIGNAL}' = any(found.signals) order by found.rank limit 1)
    end"""
# The CUE sheets the app wrote for the album (0459, 0478), by its key: each one's file's name, its track count (the
# release's when the sheet recorded no tracks, as its split reads them), and ``file_part``, the part of the file it
# plays now (0 for the album's one file; null when its file is no longer one of the album's files to write): a
# sheet stays tied to its own file when the runs change order or the album becomes several files.
_WRITTEN_CUE_INPUT_SQL = f"""(
    select json_agg(json_build_object('part', written.part,
                             'file_part', coalesce(
                               (select run.n::integer
                                from jsonb_array_elements(coalesce({_FILE_RUNS_SQL}, '[]'::jsonb))
                                  with ordinality run(value, n)
                                join library.local_tracks run_track
                                  on run_track.id = (run.value ->> 'local_track_id')::bigint
                                 and run_track.album_id = albums.id
                                join library.local_track_files run_file
                                  on run_file.track_id = run_track.id and run_file.scan_cache_stale is false
                                where run_file.private_path = written.audio_path
                                order by run.n limit 1),
                               (select 0 from library.local_tracks one_track
                                join library.local_track_files one_file
                                  on one_file.track_id = one_track.id and one_file.scan_cache_stale is false
                                where one_track.album_id = albums.id and written.part = 0
                                  and one_file.private_path = written.audio_path
                                  and decision.state = 'release' and '{WHOLE_RELEASE_SIGNAL}' = any(decision.signals)
                                limit 1)),
                             'file_name', regexp_replace(written.audio_path, '^.*[\\\\/]', ''),
                             'shown_name', {shown_file_name_sql("written.audio_path", "albums.id")},
                             'track_count', coalesce(nullif(jsonb_array_length(written.tracks), 0),
                                                     (select count(*) from jsonb_array_elements(releases.media) media(medium)
                                                      cross join lateral jsonb_array_elements(
                                                        coalesce(media.medium -> 'tracks', '[]'::jsonb)))),
                             'replaced', written.previous_content is not null) order by written.part)
    from library.musicbrainz_written_cue_sheets written
    where written.library_id = albums.library_id and written.album_key = albums.album_key)"""
_SEVERAL_FILES_INPUT_SQL = f"""(
    select json_agg(json_build_object(
             'local_track_id', run.value -> 'local_track_id', 'release_disc', run.value -> 'release_disc',
             'release_position', run.value -> 'release_position', 'count', run.value -> 'count',
             'file_name', regexp_replace(file.private_path, '^.*[\\\\/]', ''),
             'shown_name', {shown_file_name_sql("file.private_path", "albums.id")},
             'duration_seconds', tracks.duration_seconds,
             'cue_present', {_cue_present_sql("file", part="run.n")}) order by run.n)
    from jsonb_array_elements(coalesce({_FILE_RUNS_SQL}, '[]'::jsonb)) with ordinality run(value, n)
    left join library.local_tracks tracks
      on tracks.id = (run.value ->> 'local_track_id')::bigint and tracks.album_id = albums.id
    left join lateral (
      select private_path, library_root_id from library.local_track_files
      where track_id = tracks.id and scan_cache_stale is false order by id limit 1
    ) file on true)"""

# The release group's title, by the release's group (its key), for a release title that only puts a series heading
# before it (musicbrainz_correction_kinds.album_title_target).
_RELEASE_GROUP_TITLE_SQL = """(select release_groups.title from integration.musicbrainz_release_groups release_groups
     where release_groups.mbid = releases.release_group_mbid)"""
# Four comparison inputs, read by key in both the comparison and the signature (0436, 0437 and 0455 mark them).
# The album artist's own MusicBrainz artist: its per-album identity, else the artist's accepted match. An identity a
# certain album took from its release is that release's credit, no word on whom the tag names.
_ARTIST_MBID_SQL = """coalesce((select identity.artist_mbid from library.local_album_artist_identities identity
     where identity.library_id = albums.library_id and identity.album_key = albums.album_key
       and not identity.evidence ? 'certain_album' limit 1),
    (select matches.artist_mbid from library.local_artist_musicbrainz_matches matches
     where matches.library_id = artists.library_id and matches.local_artist_id = artists.id
       and matches.state = 'matched'))::text"""
# That artist's names (its own, its sort name and its aliases) where it was found by the albums alone, not by the tag's
# name (0177's tag_differs, 0174's credit_name) nor by a person; else null. The artist counts as the tag's only if one
# of them names the tag (_named_artist): the two marks were set when its aliases may not have been stored. A write of
# those names marks the albums they may change (musicbrainz_enrichment_postgres._MARK_RENAMED_ALBUMS_SQL).
_ARTIST_NAMES_SQL = f"""(select jsonb_build_array(named.canonical_name, named.sort_name) || coalesce((
        select jsonb_agg(alias.alias_name order by alias.alias_normalized)
        from integration.musicbrainz_artist_aliases alias where alias.artist_mbid = named.mbid), '[]'::jsonb)
     from integration.musicbrainz_artists named
     where named.mbid = {_ARTIST_MBID_SQL}::uuid
       and coalesce((select identity.tag_differs and identity.decision_source <> 'manual'
              from library.local_album_artist_identities identity
              where identity.library_id = albums.library_id and identity.album_key = albums.album_key
                and not identity.evidence ? 'certain_album' limit 1),
             (select matches.credit_name is not null and matches.decision_source <> 'manual'
              from library.local_artist_musicbrainz_matches matches
              where matches.library_id = artists.library_id and matches.local_artist_id = artists.id
                and matches.state = 'matched')))"""
# Another local album decided as another disc of the same release (a double album split in two), by the
# decisions' release index.
_OTHER_DISCS_LOCAL_SQL = """exists (select 1 from library.local_album_musicbrainz_releases sibling
                   where sibling.release_mbid = decision.release_mbid and sibling.library_id = decision.library_id
                     and sibling.album_key <> decision.album_key and sibling.state = 'release'
                     and sibling.disc_position <> decision.disc_position)"""
# The same of the Discogs release an album is compared with (0404's two release indexes). An album that is the whole
# release has no disc position. The library is compared after the release's albums are found: before the tables have
# statistics, their key by library looks as good and reads every match.
_DISCOGS_DISC_SQL = discogs_edition_sql("albums", "disc_position")
_OTHER_DISCOGS_DISCS_LOCAL_SQL = "(" + " or ".join(
    f"""exists (select 1 from (select held.library_id, held.album_key, held.disc_position
                                  from library.{table} held
                                  where held.discogs_release_id = discogs.id{found} offset 0) sibling
                   where sibling.library_id = albums.library_id and sibling.album_key <> albums.album_key
                     and sibling.disc_position is distinct from {_DISCOGS_DISC_SQL})"""
    for table, found in (("local_album_discogs_releases", ""),
                         ("local_album_discogs_lookups", " and held.state = 'found'"))) + ")"
# How the files of an album matched to one disc of that release pair with it, as its lookup stored it.
_DISCOGS_PAIRING_SQL = discogs_edition_sql("albums", "track_pairing")
_DISCOGS_QUALITY_SQL = discogs_edition_sql("albums", "match_quality")
# Bonus tracks found on another edition (0437): each one's file and that edition's title.
_EDITION_TITLES_SQL = """(select json_agg(json_build_object('track_id', placed -> 'track_id',
                                              'proposed', placed ->> 'title'))
            from library.local_album_musicbrainz_leftovers leftovers
            cross join lateral jsonb_array_elements(leftovers.edition_tracks) as edition(placed)
            where leftovers.library_id = albums.library_id and leftovers.album_key = albums.album_key
              and leftovers.outcome = 'other_edition')"""
# Each disc joined to the album (album_bonus_joins, applied) with its songs and what names it, by the joins' main album
# index. A disc whose own album is matched to the release the album is matched to brings that match's pairing: its
# songs are corrected as before the join. Null without a joined disc.
_JOINED_DISCS_SQL = f"""(select json_agg(json_build_object(
              'track_ids', joins.bonus_track_ids, 'disc', joins.bonus_disc, 'disc_title', medium.title,
              'bonus_title', bonus.title,
              'main_title', albums.title, 'joined_under', joins.main_title, 'pairing', own.track_pairing,
              'edition', coalesce(bonus.corrected_edition, nullif(btrim(bonus.metadata ->> 'edition'), '')))
              order by joins.id)
            from library.album_bonus_joins joins
            {joined_disc_titles_sql()}
            left join library.local_albums bonus
              on bonus.library_id = joins.library_id and bonus.album_key = joins.bonus_album_key
            left join library.local_album_musicbrainz_releases main_match
              on main_match.library_id = joins.library_id and main_match.album_key = joins.main_album_key
             and main_match.state = 'release'
            left join library.local_album_musicbrainz_releases own
              on own.library_id = joins.library_id and own.album_key = joins.bonus_album_key
             and own.state = 'release' and own.release_mbid = main_match.release_mbid
             and own.match_quality in ('order_exact', 'reordered')
            where joins.library_id = albums.library_id and joins.main_album_key = albums.album_key
              and joins.state = 'joined' and joins.applied_at is not null and joins.bonus_disc is not null)"""

# The given albums' signatures: everything a comparison reads. A new input needs a mark in 0260's
# (MusicBrainz) or 0404's (Discogs) triggers. Null parts are skipped, so a MusicBrainz album's holds.
_SIGNATURES_SQL = _active_library_cte() + f"""
    select albums.id as album_id, albums.library_id, albums.album_key, decision.release_mbid::text,
           discogs.id as discogs_release_id,
           md5(concat_ws(E'\\x1f', 'rules-{COMPARE_RULES_VERSION}', nullif(decision.state, 'release'),
             decision.release_mbid, 'discogs:' || discogs.id, discogs.title, discogs.tracks::text,
             discogs.artists::text,
             -- Null for any other match, so its signature holds.
             case when discogs.translated then '{TRANSLATED_TITLES}' end,
             releases.refreshed_at, decision.disc_position,
             decision.match_quality, decision.track_pairing::text, albums.title, artists.name,
             -- Null for a certain match, so its signature holds.
             'tier:' || decision.certainty_tier,
             -- Null unless the release is only the closest edition, so other signatures hold.
             case when 'closest_edition' = any(decision.uncertain_evidence) then 'closest-edition' end,
             -- Null without an edition tag, so other signatures hold.
             'edition:' || nullif(btrim(albums.metadata ->> 'edition'), ''),
             -- Null without a Discogs match paired to the files, so the signatures stored before it hold.
             case when jsonb_typeof(richer.track_pairing) = 'array' and jsonb_array_length(richer.track_pairing) > 0
                  then concat_ws(E'\\x1e', 'discogs-titles:' || richer.discogs_release_id, richer.tracks::text,
                                 richer.track_pairing::text) end,
             -- Null when empty, so the signatures stored before them hold.
             'artist:' || {_ARTIST_MBID_SQL}, 'artist-names:' || {_ARTIST_NAMES_SQL}::text,
             case when decision.disc_position is not null and {_OTHER_DISCS_LOCAL_SQL} then 'other-discs' end,
             case when discogs.id is not null and {_OTHER_DISCOGS_DISCS_LOCAL_SQL} then 'other-discogs-discs' end,
             case when discogs.id is not null and {_DISCOGS_DISC_SQL} is not null
                  then concat_ws(E'\\x1e', 'discogs-disc:' || {_DISCOGS_DISC_SQL}, {_DISCOGS_QUALITY_SQL},
                                 {_DISCOGS_PAIRING_SQL}::text) end,
             {_EDITION_TITLES_SQL}::text,
             -- Null without a joined disc, so other signatures hold.
             'joined-discs:' || {_JOINED_DISCS_SQL}::text,
             (select string_agg(concat_ws(E'\\x1e', tracks.disc_number, tracks.track_number, tracks.title,
                                          track_artists.name, tracks.metadata ->> 'disc_subtitle',
                                          -- A Discogs release pairs on lengths too; null, so MusicBrainz signatures hold.
                                          case when discogs.id is not null then tracks.duration_seconds end),
                                E'\\x1d'
                                order by tracks.disc_number, tracks.track_number, tracks.id)
              from library.local_tracks tracks
              left join library.local_artists track_artists on track_artists.id = tracks.artist_id
              where tracks.album_id = albums.id and {COMPARED_TRACK_SQL}),
             (select string_agg(concat_ws(E'\\x1e', exception.origin, exception.field, exception.local_track_id,
                                          exception.user_value, exception.musicbrainz_value), E'\\x1d'
                                order by exception.id)
              from library.local_album_tag_exceptions exception
              where exception.library_id = albums.library_id and exception.album_key = albums.album_key),
             -- Null without proposals, so the signatures of the albums the matcher proposes nothing for hold.
             (select string_agg(concat_ws(E'\\x1e', proposal.field, proposal.disc_number, proposal.track_number,
                                          proposal.current_value, proposal.proposed_value, proposal.kind,
                                          -- Null unless set, so the signatures stored before 0414 hold.
                                          case when proposal.extra then 'extra' end), E'\\x1d'
                                order by proposal.field, proposal.disc_number, proposal.track_number)
              {_COMPARED_PROPOSALS}),
             -- Both null unless the album is a bonus disc or has one, so other signatures hold.
             {_BONUS_DISCS_SQL}::text,
             case when {_BONUS_DISC_WAITING_SQL} then 'bonus-disc-waiting' end,
             case when {_BESIDE_MAIN_ALBUM_SQL} then 'beside-main-album' end,
             -- Null without a rename, so other signatures hold.
             'rename:' || artist_rename.local_name, artist_rename.credit_name,
             -- Null unless its songs' sound suggests a release group (0955).
             'sound:' || sound.release_group_mbid,
             -- Null unless a person's choice files the album (its decision, saved with it, marks the album).
             case when filing.chosen then 'artist-chosen' end,
             -- Null unless a file sits in another album's folder or has no tags, so other signatures hold.
             {_FOLDERS_SIGNATURE_SQL},
             -- Null unless the album's files are in more than one folder, so other signatures hold. The words are part of
             -- the rules: a folder of copies, of another disc, or whose songs' places are taken is proposed no move.
             'folders-that-stay:' || {_ALBUM_FOLDERS_SQL},
             -- Both null unless the album is in one file or has a CUE sheet the app wrote, so other signatures hold.
             {_ONE_FILE_INPUT_SQL}::text, {_WRITTEN_CUE_INPUT_SQL}::text,
             -- Null unless a file holds several songs of the release, so other signatures hold. The words are part of
             -- the rules: such a file's rows for one song (its title, artist or number) go at its next comparison.
             'several-songs:' || {_SEVERAL_FILES_INPUT_SQL}::text,
             case when decision.track_pairing @> '[{{"joined": "split"}}]'::jsonb then 'several-songs' end,
             -- Null unless the release's title ends with its group's (a heading before it), so other signatures hold.
             case when length(releases.title) > length({_RELEASE_GROUP_TITLE_SQL})
                   and right(lower(releases.title), length({_RELEASE_GROUP_TITLE_SQL}))
                       = lower({_RELEASE_GROUP_TITLE_SQL})
                  then 'group-title:' || {_RELEASE_GROUP_TITLE_SQL} end)) as signature,
           stored.signature as stored_signature, filing.chosen as artist_chosen
    from library.local_albums albums
    join active_library on active_library.library_id = albums.library_id
    -- Read once: for the signature here and for the comparison after it.
    cross join lateral (select {filed_sql("albums.id")} as chosen offset 0) filing
    {_MUSICBRAINZ_DECISION}
    {_DISCOGS_RELEASE}
    {_RICHER_DISCOGS}
    {_ARTIST_RENAME}
    {SOUND_RELEASE_JOIN_SQL}
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join library.local_artists artists on artists.id = albums.artist_id
    left join library.local_album_musicbrainz_corrections stored
      on stored.library_id = albums.library_id and stored.album_key = albums.album_key
    where albums.id = any(%(album_ids)s::bigint[]) and {_COMPARED};
"""

# The changes the library owner approved, read per album key (the decisions' primary key leads with it).
_DECISIONS_SQL = """
    select album_key, field, disc_number, track_number, current_value, proposed_value, decision, local_track_id
    from library.local_album_musicbrainz_correction_decisions
    where library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
"""
# The changes whose place, track or disc folder's name is another now (musicbrainz_decision_places), taken out whole and
# then put in at their new place: numbers can be exchanged, so none is put in before all are out. Two that meet at one
# place are one change; there an Undo holds against an approval. A decision's clearing from the queue goes with it.
_TAKE_MOVED_SQL = """
    delete from {table} stored
    using jsonb_to_recordset(%(moved)s::jsonb) as moved(
      album_key text, field text, disc_number integer, track_number integer, current_value text, proposed_value text,
      to_disc integer, to_track integer, track_id bigint, to_proposed text)
    where stored.library_id = %(library_id)s and stored.album_key = any(%(album_keys)s::text[])
      and stored.album_key = moved.album_key and stored.field = moved.field
      and stored.disc_number = moved.disc_number and stored.track_number = moved.track_number
      and stored.current_value = moved.current_value and stored.proposed_value = moved.proposed_value
    returning to_jsonb(stored) || jsonb_build_object(
      'disc_number', moved.to_disc, 'track_number', moved.to_track,
      'proposed_value', coalesce(moved.to_proposed, stored.proposed_value){track}) as stored
"""
_PUT_MOVED_SQL = """
    insert into {table} as kept
    select distinct on (library_id, album_key, field, disc_number, track_number, current_value, proposed_value) *
    from jsonb_populate_recordset(null::{table}, %(stored)s::jsonb)
    order by library_id, album_key, field, disc_number, track_number, current_value, proposed_value, {first}
    on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value) {met}
"""
_MOVED = tuple((_TAKE_MOVED_SQL.format(table=table, track=track), _PUT_MOVED_SQL.format(table=table, first=first, met=met))
               for table, track, first, met in (
    ("library.local_album_musicbrainz_correction_decisions", ", 'local_track_id', moved.track_id",
     "decision = 'approved', decided_at desc",
     """do update
    set decision = excluded.decision, decided_at = excluded.decided_at,
        decided_by_account_id = excluded.decided_by_account_id, local_track_id = excluded.local_track_id
    where kept.decision = 'approved' and excluded.decision <> 'approved'"""),
    ("library.local_album_musicbrainz_correction_clears", "", "cleared_at desc", "do nothing"),
    ("library.local_album_musicbrainz_correction_failures", "", "failed_at desc", "do nothing")))
# Everything one comparison needs, for the given albums.
_COMPARE_SQL = f"""
    select decision.state, albums.id as album_id, albums.library_id, albums.album_key, albums.title, artists.name as artist_name,
           albums.metadata ->> 'edition' as edition,
           coalesce(albums.corrected_release_year, albums.release_year) as shown_year,
           coalesce(albums.corrected_title, albums.title) as shown_title,
           {_ARTIST_MBID_SQL} as artist_mbid, {_ARTIST_NAMES_SQL} as artist_names,
           releases.title as release_title, {_RELEASE_GROUP_TITLE_SQL} as release_group_title,
           releases.artist_credit, releases.media, decision.disc_position,
           decision.release_mbid::text, decision.match_quality, decision.track_pairing, decision.track_order_differs,
           decision.certainty_tier, 'closest_edition' = any(decision.uncertain_evidence) as closest_edition,
           discogs.id as discogs_release_id, discogs.title as discogs_title, discogs.tracks as discogs_tracks,
           discogs.artists as discogs_artists, discogs.translated as discogs_translated,
           richer.tracks as richer_discogs_tracks, richer.track_pairing as richer_discogs_pairing,
           {_OTHER_DISCS_LOCAL_SQL} as other_discs_local,
           discogs.id is not null and {_OTHER_DISCOGS_DISCS_LOCAL_SQL} as other_discogs_discs_local,
           case when discogs.id is not null then {_DISCOGS_DISC_SQL} end as discogs_disc_position,
           case when discogs.id is not null then {_DISCOGS_QUALITY_SQL} end as discogs_match_quality,
           case when discogs.id is not null then {_DISCOGS_PAIRING_SQL} end as discogs_track_pairing,
           {_EDITION_TITLES_SQL} as edition_titles, {_JOINED_DISCS_SQL} as joined_discs,
           {_ONE_FILE_INPUT_SQL} as one_file, {_WRITTEN_CUE_INPUT_SQL} as written_cues,
           {_SEVERAL_FILES_INPUT_SQL} as file_runs, {_FOREIGN_FOLDERS_SQL} as foreign_folders,
           coalesce((select json_agg(json_build_object(
                       'track_id', tracks.id,
                       'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number,
                       'title', tracks.title, 'artist', track_artists.name,
                       'disc_subtitle', tracks.metadata ->> 'disc_subtitle',
                       'total_discs', tracks.metadata ->> 'total_discs',
                       'duration_seconds', tracks.duration_seconds,
                       'cue', tracks.evidence_source = 'cue_program',
                       -- Its file's folder and that folder's stored audio count, each read by key.
                       'folder_key', track_file.folder_key, 'folder_audio_files', folder_counts.audio_file_count,
                       -- Its folder and that folder's root kind, for an album in more than one folder.
                       'folder', track_file.folder, 'root_kind', track_root.root_kind,
                       -- Its file's name: a rare lossless format is suggested for conversion.
                       'file_name', track_file.file_name, 'from_names', track_file.from_names)
                       order by tracks.disc_number, tracks.track_number, tracks.id)
                     from library.local_tracks tracks
                     left join library.local_artists track_artists on track_artists.id = tracks.artist_id
                     {_TRACK_FOLDER_JOINS}
                     left join library.library_roots track_root on track_root.id = track_file.library_root_id
                     where tracks.album_id = albums.id and {COMPARED_TRACK_SQL}), '[]'::json) as tracks,
           coalesce((select json_agg(json_build_object(
                       'field', proposal.field, 'disc_number', proposal.disc_number,
                       'track_number', proposal.track_number, 'current_value', proposal.current_value,
                       'proposed_value', proposal.proposed_value, 'kind', proposal.kind, 'extra', proposal.extra))
              {_COMPARED_PROPOSALS}), '[]'::json) as proposals,
           {_BONUS_DISCS_SQL} as bonus_discs, coalesce({_BONUS_DISC_WAITING_SQL}, false) as bonus_disc_waiting,
           coalesce({_BESIDE_MAIN_ALBUM_SQL}, false) as beside_main_album,
           artist_rename.local_name as rename_from, artist_rename.credit_name as rename_to,
           sound.release_group_mbid::text as sound_release
    from library.local_albums albums
    {_MUSICBRAINZ_DECISION}
    {_DISCOGS_RELEASE}
    {_RICHER_DISCOGS}
    {_ARTIST_RENAME}
    {SOUND_RELEASE_JOIN_SQL}
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join library.local_artists artists on artists.id = albums.artist_id
    where albums.id = any(%(album_ids)s::bigint[]) and {_COMPARED};
"""

# One writer of stored corrections at a time: two refreshes of one album would both insert its rows.
_LOCK_SQL = """
    select pg_advisory_xact_lock(hashtextextended('album-haven:musicbrainz-corrections', 0));
"""
_MARKS_SQL = """
    select id, album_id, run_id from library.musicbrainz_correction_refresh_marks
    where id > %(after)s order by id limit %(limit)s;
"""
# The later marks of a batch's albums, by 0934's index: one comparison answers every mark an album has.
_ALBUMS_LATER_MARKS_SQL = """
    select id, album_id, run_id from library.musicbrainz_correction_refresh_marks
    where album_id = any(%(album_ids)s::bigint[]) and id > %(after)s;
"""
# A run's marks cleared by a batch are its albums checked; the run completes with its last (0456).
_CHECK_RUNS_SQL = """
    update library.musicbrainz_correction_refresh_runs run
    set checked_albums = least(run.total_albums, run.checked_albums + counted.marks),
        completed_at = case when run.checked_albums + counted.marks >= run.total_albums then now() end
    from (select run_id, count(*) as marks from unnest(%(run_ids)s::bigint[]) run_id group by run_id) counted
    where run.id = counted.run_id and run.completed_at is null;
"""
# Only the marks read: one added meanwhile waits for the next batch.
_CLEAR_MARKS_SQL = """
    delete from library.musicbrainz_correction_refresh_marks where id = any(%(mark_ids)s::bigint[]);
"""
# The albums a decision is for, held before any row that follows their key is written. A scan that changes album keys
# holds its albums first, by id, and then rewrites their decisions ("on update cascade"): in the same order neither
# waits for the other. "For key share" waits for nothing but such a change or the album's removal. Returns the keys
# changed while it waited: rows picked before are of the album under its new key.
_HOLD_ALBUMS_SQL = _active_library_cte() + """
    , picked as materialized (
      select id, album_key, library_id from library.local_albums
      where library_id = coalesce(%(library_id)s::bigint, (select library_id from active_library))
        and album_key = any(%(album_keys)s::text[])
    ), held as materialized (
      select picked.album_key as picked_key, albums.album_key, picked.library_id, albums.title, albums.artist_id
      from picked join library.local_albums albums on albums.id = picked.id
      order by albums.id
      for key share of albums
    )
    -- Each held album with its library, which the statements that follow take instead of resolving it again; with
    -- ``named`` also as Log History names it.
    select held.picked_key, held.album_key, held.library_id, held.title, artists.name as artist_name
    from held
    left join lateral (
      select name from library.local_artists where %(named)s::boolean and id = held.artist_id offset 0
    ) artists on true;
"""
_ALBUM_IDS_SQL = """
    select id from library.local_albums where library_id = %(library_id)s and album_key = any(%(album_keys)s::text[]);
"""
_ALBUM_KEYS_SQL = _active_library_cte() + """
    select albums.album_key
    from library.local_albums albums
    join active_library on active_library.library_id = albums.library_id
    where albums.id = any(%(album_ids)s::bigint[])
    -- A comparison rewrites rows that follow the key, too: held as a decision's albums are (_HOLD_ALBUMS_SQL).
    order by albums.id
    for key share of albums;
"""

# The "Remote info update needed" reasons the comparison finds in a release, each its own
# flag row (0415); other owners' reasons are rows of their own, never touched here.
_COMPARED_FLAG_REASONS = "('credit_repeats_artist', 'part_number_style')"
# Stored results whose album is no longer compared (within the refreshed albums), and its flag.
_PRUNE_SQL = _active_library_cte() + f"""
    , pruned as (
      delete from library.local_album_musicbrainz_corrections stored
      using active_library
      where stored.library_id = active_library.library_id
        and stored.album_key = any(%(album_keys)s::text[])
        and not exists (select 1 from library.local_albums albums
                        {_MUSICBRAINZ_DECISION}
                        {_DISCOGS_RELEASE}
                        {_ARTIST_RENAME}
                        {SOUND_RELEASE_JOIN_SQL}
                        where albums.library_id = stored.library_id and albums.album_key = stored.album_key
                          and {_COMPARED})
      returning stored.library_id, stored.album_key
    )
    delete from library.musicbrainz_contribution_flags flags
    using pruned
    where flags.library_id = pruned.library_id and flags.album_key = pruned.album_key
      and flags.target_kind = 'album' and flags.source = 'automatic' and flags.reason in {_COMPARED_FLAG_REASONS};
"""
# Tells open pages (0189) the albums whose release found by sound left the Edits Queue: of the rows ``gone``, those
# ``left``. It names no album, and costs no event, where none did.
_TELL_SOUND_RELEASES_SQL = f"""
    select library.note_change(gone.library_id, null, 'sound_releases', 'sound_release_album_keys', array_agg(gone.album_key))
    from {{gone}} gone where gone.kind = '{SOUND_KIND}' {{left}} group by gone.library_id;
"""
_PRUNE_ROWS_SQL = _active_library_cte() + """
    , pruned as (
      delete from library.local_album_musicbrainz_correction_rows correction
      using active_library
      where correction.library_id = active_library.library_id
        and correction.album_key = any(%(album_keys)s::text[])
        and not exists (select 1 from library.local_album_musicbrainz_corrections stored
                        where stored.library_id = correction.library_id and stored.album_key = correction.album_key)
      returning correction.library_id, correction.album_key, correction.kind
    )""" + _TELL_SOUND_RELEASES_SQL.format(gone="pruned", left="")

_STORE_SQL = f"""
    with incoming as (
      select * from jsonb_to_recordset(%(albums)s::jsonb) as rows(
        library_id bigint, album_key text, signature text, release_mbid uuid, source text,
        discogs_release_id bigint, correction_count integer, auto_count integer, review_count integer,
        review_whole boolean, remote_update_reasons text[])
    ), summaries as (
      insert into library.local_album_musicbrainz_corrections (
        library_id, album_key, signature, release_mbid, source, discogs_release_id, correction_count, auto_count,
        review_count, review_whole, computed_at)
      select library_id, album_key, signature, release_mbid, source, discogs_release_id, correction_count,
             auto_count, review_count, review_whole, %(now)s from incoming
      on conflict (library_id, album_key) do update
      set signature = excluded.signature, release_mbid = excluded.release_mbid, source = excluded.source,
          discogs_release_id = excluded.discogs_release_id,
          correction_count = excluded.correction_count, auto_count = excluded.auto_count,
          review_count = excluded.review_count, review_whole = excluded.review_whole,
          computed_at = excluded.computed_at
    ), flagged as (
      -- "MBID: Remote info update needed", one row per reason the comparison found in the release.
      insert into library.musicbrainz_contribution_flags (
        library_id, target_kind, album_key, source, reason, created_at, updated_at)
      select incoming.library_id, 'album', incoming.album_key, 'automatic', found.reason, %(now)s, %(now)s
      from incoming cross join lateral unnest(incoming.remote_update_reasons) as found(reason)
      on conflict (library_id, album_key, source, reason) where target_kind = 'album' do nothing
    ), unflagged as (
      -- The comparison's own reasons it no longer finds.
      delete from library.musicbrainz_contribution_flags flags
      using incoming
      where flags.library_id = any(%(library_ids)s::bigint[]) and flags.album_key = any(%(album_keys)s::text[])
        and flags.library_id = incoming.library_id and flags.album_key = incoming.album_key
        and flags.target_kind = 'album' and flags.source = 'automatic' and flags.reason in {_COMPARED_FLAG_REASONS}
        and not flags.reason = any(incoming.remote_update_reasons)
    )
    select 1;
"""
# The compared albums' rows, in place of their old ones. An automatic change keeps the time it was first applied
# (also where that was never recorded), so a new comparison does not restart its days in the Edits Queue.
_STORE_ROWS_SQL = """
    with replaced as (
      -- The key arrays reach the album index.
      delete from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id = any(%(library_ids)s::bigint[])
        and correction.album_key = any(%(album_keys)s::text[])
      returning correction.*
    ), saved as (
      -- A change the album no longer has did not fail either (0961).
      delete from library.local_album_musicbrainz_correction_failures failure
      where failure.library_id = any(%(library_ids)s::bigint[]) and failure.album_key = any(%(album_keys)s::text[])
        and not exists (
          select 1 from jsonb_to_recordset(%(rows)s::jsonb) as rows(
            library_id bigint, album_key text, field text, disc_number integer, track_number integer,
            current_value text, proposed_value text)
          where rows.library_id = failure.library_id and rows.album_key = failure.album_key and rows.field = failure.field
            and rows.disc_number = failure.disc_number and rows.track_number = failure.track_number
            and rows.current_value = failure.current_value and rows.proposed_value = failure.proposed_value)
    ), applied as (
      select library_id, album_key, field, disc_number, track_number, current_value, proposed_value,
             min(applied_at) as applied_at
      from replaced where mode = 'auto'
      group by library_id, album_key, field, disc_number, track_number, current_value, proposed_value
    ), stored as (
      insert into library.local_album_musicbrainz_correction_rows (
        library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode, extra,
        shown_only, pair_proven, after_undo, local_track_id, song_track_id, search_text, joined_kind,
        applied_at)
      select rows.library_id, rows.album_key, rows.field, rows.disc_number, rows.track_number, rows.current_value,
             rows.proposed_value, rows.kind, rows.mode, coalesce(rows.extra, false), coalesce(rows.shown_only, false),
             coalesce(rows.pair_proven, false), coalesce(rows.after_undo, false), rows.local_track_id, rows.song_track_id,
             rows.search_text, rows.joined_kind,
             case when rows.mode <> 'auto' then null
                  when applied.album_key is not null then applied.applied_at
                  else %(now)s end
      from jsonb_to_recordset(%(rows)s::jsonb) as rows(
        library_id bigint, album_key text, field text, disc_number integer, track_number integer,
        current_value text, proposed_value text, kind text, mode text, extra boolean, shown_only boolean,
        pair_proven boolean, after_undo boolean, local_track_id bigint, song_track_id bigint, search_text text, joined_kind text)
      left join applied using (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)
    )""" + _TELL_SOUND_RELEASES_SQL.format(gone="replaced", left="and not gone.album_key = any(%(sound_albums)s::text[])")

# The given albums, each once. A read of their rows looks each album up by its key in a lateral of its own (offset 0
# keeps the planner from joining it as one set), so it reads those albums whatever the library holds.
_KEYS_CTE = """keys as (
      select active_library.library_id, given.album_key
      from (select distinct unnest(%(album_keys)s::text[]) as album_key) given
      cross join active_library
    )"""
# The same, each with what a stored group keeps of its album, read once: the names, "sort_title" for its kind's order and
# the Flat order's (0950), and the counts of its stored corrections (null without any).
_NAMED_KEYS_CTE = f"""keys as (
      select active_library.library_id, given.album_key, left(lower(coalesce(named.title, '')), 256) as sort_title,
             {FLAT_NAMES_SQL.format(title="named.title", artist="named.artist")},
             summary.correction_count, summary.review_count, summary.review_whole
      from (select distinct unnest(%(album_keys)s::text[]) as album_key) given
      cross join active_library
      left join lateral (
        select albums.title, (select name from library.local_artists where id = albums.artist_id) as artist
        from library.local_albums albums
        where albums.library_id = active_library.library_id and albums.album_key = given.album_key offset 0
      ) named on true
      left join lateral (
        select correction_count, review_count, review_whole from library.local_album_musicbrainz_corrections
        where library_id = active_library.library_id and album_key = given.album_key offset 0
      ) summary on true
    )"""
# An album needs a correction in Problematic Files while a change waits for approval, or one the library owner
# undid still differs (so its tags can be fixed there); automatic changes alone stay in the Edits Queue.
# The undone check reads the stored album's own rows (aliased ``stored``).
_NEEDS_CORRECTION_SQL = f"""(stored.review_count > 0 or stored.review_whole or exists (
      select 1 from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id = stored.library_id and correction.album_key = stored.album_key
        and correction.kind <> '{SOUND_KIND}' and ({_STATE_SQL}) = 'undone'))"""
# Problematic Files reads only these, for the albums it lists or one page of them, and the stored
# total: no comparison runs when it opens, and the library is never counted or sorted.
_KEYED_SUMMARIES_SQL = f"""
    select stored.album_key, albums.title as album_title, artists.name as artist_name,
           albums.release_year as year, albums.cover_path, stored.release_mbid::text as release_mbid,
           albums.corrected_title, albums.corrected_album_artist,
           stored.correction_count, stored.auto_count, stored.review_count, stored.review_whole
    from keys
    cross join lateral (
      select * from library.local_album_musicbrainz_corrections
      where library_id = keys.library_id and album_key = keys.album_key offset 0
    ) stored
    cross join lateral (
      select * from library.local_albums
      where library_id = keys.library_id and album_key = keys.album_key offset 0
    ) albums
    left join lateral (
      select name from library.local_artists where id = albums.artist_id offset 0
    ) artists on true
    where {_NEEDS_CORRECTION_SQL}
"""
_SUMMARIES_SQL = _active_library_cte() + f"""
    , {_KEYS_CTE} {_KEYED_SUMMARIES_SQL};
"""
_SUMMARY_TOTAL_SQL = f"""
    select coalesce(sum(counts.album_count), 0)::integer as total
    from library.musicbrainz_correction_group_counts counts
    join active_library on active_library.library_id = counts.library_id
    where counts.section = '{NEEDED_SECTION}'
"""
_SUMMARY_COUNT_SQL = _active_library_cte() + _SUMMARY_TOTAL_SQL + ";"
# A search of the albums needing a correction, by the title and artist of their tags and those the app shows instead.
# First the library's albums that hold the text, by each name's trigram index (0024, 0254), at most %(limit)s in all: a
# name that finds so many ends the search. "+ 0" keeps the library's own indexes, which hold every album, from being read
# in the place of the names'.
def _holds_sql(name: str, spellings: int) -> str:
    """Whether a name holds the text in one of its ``spellings`` (%(holds0)s …), a condition each, as the index needs."""
    return "(" + " or ".join(f"lower(btrim(coalesce({name}, ''))) like %(holds{number})s" for number in range(spellings)) + ")"


def _holding_albums_sql(spellings: int) -> str:
    names = [f"""
    (select albums.album_key
     from library.local_albums albums
     where albums.library_id + 0 = (select library_id from active_library)
       and {shown}{_holds_sql(f"albums.{name}", spellings)})""" for name, shown in (
        ("title", ""), ("corrected_title", "albums.corrected_title is not null and "),
        ("corrected_album_artist", "albums.corrected_album_artist is not null and "))]
    names.append(f"""
    (select albums.album_key
     from library.local_artists artists
     cross join lateral (select album_key from library.local_albums
                         where artist_id = artists.id and library_id + 0 = artists.library_id offset 0) albums
     where artists.library_id + 0 = (select library_id from active_library) and {_holds_sql("artists.name", spellings)})""")
    return _active_library_cte() + " union all ".join(names) + " limit %(limit)s;"


HOLDING_ALBUMS_LIMIT = 1000
# Up to so many albums needing a correction, each is compared itself by its key: no index of names is asked.
COMPARED_ALBUMS_LIMIT = 500
# Then a page of those among them that need one.
_NEEDED_AMONG_SQL = "and groups.album_key = any(%(holding_keys)s::text[])"


# What the names' indexes do not answer (contains_indexed), a year, and a text that more albums hold than the limit are
# compared on the page index's own albums instead, in its order and only until the page is full.
def _needed_holds_sql(spellings: int) -> str:
    names = ("albums.title", "albums.corrected_title", "albums.corrected_album_artist", "artists.name", "albums.release_year::text")
    return f"""and exists (
          select 1
          from (select title, corrected_title, corrected_album_artist, release_year, artist_id from library.local_albums
                where library_id = groups.library_id and album_key = groups.album_key offset 0) albums
          left join lateral (select name from library.local_artists where id = albums.artist_id offset 0) artists on true
          where {" or ".join(_holds_sql(name, spellings) for name in names)})"""


# A page is read from the page index after the previous page's last album: no summary read, no sort. A client
# without that cursor names its place by the offset alone, which the index is walked to. The page's summaries
# and the total come in the same statement; an empty page still brings the total, on one row without an album.
def _summary_page_sql(held: str = "", *, counted: bool = True) -> str:
    """The page's statement; ``held``: the condition of a search. Not ``counted``: a page after the first, which
    nobody asks for the total, reads no totals."""
    return _active_library_cte() + f"""
    , keys as materialized (
      select groups.library_id, groups.album_key, groups.sort_title
      from library.local_album_musicbrainz_correction_groups groups
      where groups.library_id = (select library_id from active_library)
        and groups.section = '{NEEDED_SECTION}' and groups.grouping = '{NEEDED_GROUP}'
        and (groups.sort_title, groups.album_key) > (%(after_title)s, %(after_key)s)
        {held}
      order by groups.sort_title, groups.album_key
      offset %(offset)s limit %(limit)s
    ), summaries as materialized ({_KEYED_SUMMARIES_SQL}
    ), counted as ({_SUMMARY_TOTAL_SQL if counted else "select null::integer as total"}
    )
    select counted.total, keys.album_key as page_key, keys.sort_title as page_title, summaries.*
    from counted
    left join keys on true
    left join summaries on summaries.album_key = keys.album_key
    order by keys.sort_title, keys.album_key;
"""


# The matcher's notification: a refresh raises it when an album of its batch newly has a change waiting for
# approval (it is not yet in the needed section, which its groups store next). A raise clears a dismissal.
_RAISE_NOTICE_SQL = _active_library_cte() + f"""
    insert into ops.musicbrainz_correction_notices as notice (library_id, raised_at)
    select stored.library_id, %(now)s
    from library.local_album_musicbrainz_corrections stored
    join active_library on active_library.library_id = stored.library_id
    where stored.album_key = any(%(album_keys)s::text[]) and (stored.review_count > 0 or stored.review_whole)
      and not exists (select 1 from library.local_album_musicbrainz_correction_groups groups
                      where groups.library_id = stored.library_id and groups.album_key = stored.album_key
                        and groups.section = '{NEEDED_SECTION}')
    group by stored.library_id
    on conflict (library_id) do update set raised_at = excluded.raised_at, dismissed_at = null;
"""
# The notification while it is not dismissed and an album still needs a correction, with how many do.
_NOTICE_SQL = _active_library_cte() + f"""
    select notice.raised_at, counts.albums
    from active_library
    join ops.musicbrainz_correction_notices notice
      on notice.library_id = active_library.library_id and notice.dismissed_at is null
    cross join lateral (
      select coalesce(sum(counts.album_count), 0)::integer as albums
      from library.musicbrainz_correction_group_counts counts
      where counts.library_id = active_library.library_id and counts.section = '{NEEDED_SECTION}'
    ) counts
    where counts.albums > 0;
"""
_DISMISS_NOTICE_SQL = _active_library_cte() + """
    update ops.musicbrainz_correction_notices notice
    set dismissed_at = %(now)s
    from active_library
    where notice.library_id = active_library.library_id and notice.dismissed_at is null
    returning notice.library_id;
"""

# One album's rows with their state, in album then track order. An approved name is applied, as the app shows it; an
# approved change to the files (_FILE_CHANGE_FIELDS_SQL) stays approved until its write did it.
_ALBUM_ROWS_SQL = _active_library_cte() + f"""
    , album_tracks as (
      select tracks.track_number, tracks.title,
             case when coalesce(tracks.disc_number, 0) > 0 then tracks.disc_number
                  when bool_or(coalesce(tracks.disc_number, 0) > 0) over () then 0
                  else 1 end as disc_number
      from library.local_albums local
      join active_library on active_library.library_id = local.library_id
      join library.local_tracks tracks on tracks.album_id = local.id
      where local.album_key = %(album_key)s and {COMPARED_TRACK_SQL}
    )
    select correction.field, correction.disc_number, correction.track_number, correction.current_value,
           correction.proposed_value, correction.kind, correction.mode, correction.extra,
           case when own.state = 'applied' and correction.mode = 'review'
                     and correction.field in ({_FILE_CHANGE_FIELDS_SQL}) then 'approved' else own.state end as state,
           (select stored.source from library.local_album_musicbrainz_corrections stored
            where stored.library_id = correction.library_id and stored.album_key = correction.album_key) as source,
           (select min(album_tracks.title) from album_tracks
            where correction.track_number > 0 and album_tracks.disc_number = correction.disc_number
              and album_tracks.track_number = correction.track_number) as track_title,
           {_WRITES_AUTOMATIC_SQL} as writes_automatic
    from library.local_album_musicbrainz_correction_rows correction
    join active_library on active_library.library_id = correction.library_id
    cross join lateral (select {_STATE_SQL} as state offset 0) own
    where correction.album_key = %(album_key)s
    order by correction.disc_number, correction.track_number, correction.field;
"""

# A song's empty disc number filled in: listed as "Disc number missing", apart from a disc told otherwise.
_DISC_MISSING_SQL = "field = 'disc_number' and current_value in ('', '0')"

# The Edits Queue: "applied" (the automatic history) or "review" (waiting, and approved until it is
# written), by kind; albums sent to review whole form their own review group. These are the given albums'
# rows with section and group. A row has at most one decision (its primary key is _DECISION_MATCH),
# so one join gives _STATE_SQL's state, with "approved" told apart from "applied".
def _listed_sql(*, named: bool = False, states: bool = False, known: bool = False) -> str:
    """The statement's start; ``named``: each row carries its album's names (_NAMED_KEYS_CTE); ``states``: each its
    stored state (0961), ``stored_state``; ``known``: the library may be given (_active_library_cte)."""
    names = ", keys.sort_title, keys.flat_artist, keys.flat_title" if named else ""
    summary = "select keys.review_whole where keys.correction_count is not null" if named else """
        select review_whole from library.local_album_musicbrainz_corrections
        where library_id = keys.library_id and album_key = keys.album_key offset 0"""
    failed = f", {_failure_sql('correction')} is not null as failed" if states else ""
    stored = f"""), listed as (
      select queued.*, {edits_queue_states.STATE_SQL} as stored_state from queued
    )""" if states else ")"
    return _active_library_cte(known=known) + f"""
    , {_NAMED_KEYS_CTE if named else _KEYS_CTE}, rows as (
      select correction.*, stored.review_whole, coalesce(decision.decision = 'approved', false) as chosen,
             {_CLEARED_SQL} as cleared, decision.decided_at,
             case when {_WRITTEN_SQL} then 'written'
                  when decision.decision = 'approved' and correction.mode = 'review' then 'approved'
                  when decision.decision = 'approved' then 'applied'
                  when {KEPT_SQL} then 'kept'
                  when decision.decision in ('undone', 'skipped') then 'undone'
                  when correction.mode = 'auto' and decision.decision is distinct from 'held' then 'applied'
                  else 'pending'
             end as state, null::text as made, null::jsonb as old_files,
             coalesce(decision.decision = 'held', false) as held, null::text as undo_ref{names}{failed}
      from keys
      cross join lateral ({summary}
      ) stored
      cross join lateral (
        select * from library.local_album_musicbrainz_correction_rows
        where library_id = keys.library_id and album_key = keys.album_key offset 0
      ) correction
      left join library.local_album_musicbrainz_correction_decisions decision on {_DECISION_MATCH}
    ), paired as (
      -- An album's album artist and every one of its tracks' artists changing alike (0936, told by the comparison) are
      -- one change of the queue, listed, counted and searched under the album artist's kind while they all stand
      -- alike; as soon as one of them differs, each stands under its own kind again. So do an album's title and the
      -- edition changing with it, under the title's kind.
      select rows.*, case when joined_kind is null then false else (library_id, album_key, {_TITLE_ROW_SQL}) not in (
               select library_id, album_key, {_TITLE_ROW_SQL} from rows where joined_kind is not null
               group by library_id, album_key, {_TITLE_ROW_SQL} having count(distinct (state, cleared)) > 1) end as joined
      from rows
    ), {"queued" if states else "listed"} as (
      -- An undone change stays where it was: one that waited for approval, under the waiting ones.
      select case when state in ('pending', 'approved') or (state = 'undone' and mode = 'review') then 'review'
                  else 'applied' end as section,
             case when state in ('pending', 'approved') and review_whole then '{WHOLE_ALBUM_GROUP}'
                  when joined then joined_kind
                  when kind = 'disc_split' and {_DISC_MISSING_SQL} then '{DISC_MISSING_GROUP}' else kind end as grouping,
             {_leaves_at_sql("correction.state", "correction.decided_at")} as leaves_at,
             correction.*
      from paired correction
      where state in ('pending', 'approved', 'applied', 'written', 'undone')
      union all
      -- The finished splits and conversions: their rows left with the files they replaced, and nothing writes or
      -- undoes them again ('finished'). And the tags a write wrote (0960), under the kind they had: their Undo is that
      -- write's. In the row's own columns, so this list follows them.
      select 'applied', case when correction.joined_kind is not null then correction.joined_kind
                             when correction.kind = 'disc_split' and correction.{_DISC_MISSING_SQL.replace(" and ", " and correction.")}
                               then '{DISC_MISSING_GROUP}' else finished.kind end,
             finished.leaves_at, correction.*, false, true, finished.cleared_at is not null, null::timestamptz,
             case when finished.undo_ref is null then 'finished' else 'written' end, finished.made, finished.old_files,
             false, finished.undo_ref{names}{", false" if states else ""}, correction.joined_kind is not null
      from keys
      cross join lateral (
        select * from library.replaced_file_changes
        where library_id = keys.library_id and album_key = keys.album_key offset 0
      ) finished
      cross join lateral jsonb_populate_record(
        null::library.local_album_musicbrainz_correction_rows, to_jsonb(finished)) correction
    {stored}
"""


_LISTED_SQL = _listed_sql()
_WRITTEN_STATES_SQL = ", ".join(f"'{state}'" for state in edits_queue_states.WRITTEN_BY_A_RUN)
# The given albums' stored groups follow their rows and decisions. Only a changed group is
# written, so only a change adds to the totals; the groups a change touched are returned, for
# _COMPACT_COUNTS_SQL. They are named from the albums' stored groups, read once by their key (held), so no
# write hands its rows back.
_STORE_GROUPS_SQL = _listed_sql(named=True, states=True, known=True) + f"""
    , desired as (
      -- A row cleared, or finished 7 days ago, leaves the queue's sections; Write to files (below) still writes it
      -- while it is applied. An album's rows leaving at different hours are groups of their own (0768): the last to
      -- leave names the album.
      select listed.library_id, listed.album_key, listed.section, listed.grouping,
             listed.sort_title, listed.flat_artist, listed.flat_title, count(*)::integer as row_count,
             listed.leaves_at,
             (listed.leaves_at = max(listed.leaves_at) over (
               partition by listed.library_id, listed.album_key, listed.section, listed.grouping))::integer::smallint
               as album_count
      from listed
      where not listed.cleared and listed.leaves_at > %(now)s
      group by listed.library_id, listed.album_key, listed.section, listed.grouping, listed.leaves_at, listed.sort_title, listed.flat_artist, listed.flat_title
      union all
      -- One that stands in both sections, so that a heading counts it once (0986). A change undone while it waited
      -- stands under the waiting ones, so it counts there.
      select listed.library_id, listed.album_key, '{edits_queue_both_sections.BOTH}', listed.grouping,
             listed.sort_title, listed.flat_artist, listed.flat_title, 1,
             {edits_queue_both_sections.LEAVES_AT_SQL.format(row="listed")}, 1::smallint
      from listed
      where not listed.cleared and listed.leaves_at > %(now)s
      group by listed.library_id, listed.album_key, listed.grouping, listed.sort_title, listed.flat_artist, listed.flat_title
      having {edits_queue_both_sections.IN_BOTH_SQL.format(row="listed")}
      union all
      select listed.library_id, listed.album_key, '{WRITE_SECTION}', '{WRITE_GROUP}',
             listed.sort_title, listed.flat_artist, listed.flat_title, count(*)::integer, 'infinity', 1::smallint
      from listed
      where listed.state in ('applied', 'approved') and not listed.shown_only
      group by listed.library_id, listed.album_key, listed.sort_title, listed.flat_artist, listed.flat_title
      union all
      select listed.library_id, listed.album_key, '{WRITE_SECTION}', '{WRITE_CHOSEN_GROUP}',
             listed.sort_title, listed.flat_artist, listed.flat_title, count(*)::integer, 'infinity', 1::smallint
      from listed
      where listed.state in ('applied', 'approved') and listed.chosen and not listed.shown_only
      group by listed.library_id, listed.album_key, listed.sort_title, listed.flat_artist, listed.flat_title
      union all
      select stored.library_id, stored.album_key, '{NEEDED_SECTION}', '{NEEDED_GROUP}',
             stored.sort_title, stored.flat_artist, stored.flat_title, stored.correction_count, 'infinity', 1::smallint
      from keys stored
      where stored.correction_count is not null and {_NEEDS_CORRECTION_SQL}
      union all
      -- The same changes by state (0961); one that left the queue and is still to be written is stored apart, under
      -- its state's section for those (left_section), at '-infinity'.
      select placed.library_id, placed.album_key,
             case when placed.left_at = '-infinity' then {edits_queue_states.LEFT_SECTION_SQL.format(state="placed.stored_state")}
                  else placed.stored_state end, placed.grouping,
             placed.sort_title, placed.flat_artist, placed.flat_title, count(*)::integer, placed.left_at, 1::smallint
      from (select listed.*, case when not listed.cleared and listed.leaves_at > %(now)s then listed.leaves_at
                                  else '-infinity' end as left_at from listed) placed
      where placed.left_at > '-infinity' or placed.stored_state in ({_WRITTEN_STATES_SQL})
      group by placed.library_id, placed.album_key, placed.stored_state, placed.grouping, placed.left_at,
               placed.sort_title, placed.flat_artist, placed.flat_title
    ), held as materialized (
      -- Only this statement's writer, holding _LOCK_SQL's lock, changes this table: the rows read here are the
      -- rows the writes below meet, so a group leaves by its row address.
      select own.*
      from keys
      cross join lateral (
        select ctid as row_address, library_id, album_key, section, grouping, sort_title, flat_artist, flat_title, row_count,
               leaves_at, album_count
        from library.local_album_musicbrainz_correction_groups
        where library_id = keys.library_id and album_key = keys.album_key offset 0
      ) own
    ), leaving as materialized (
      select held.row_address, held.library_id, held.section, held.grouping, held.leaves_at
      from held
      where not exists (select 1 from desired
                        where desired.album_key = held.album_key and desired.section = held.section
                          and desired.grouping = held.grouping and desired.leaves_at = held.leaves_at)
    ), changing as materialized (
      select desired.*
      from desired
      where not exists (select 1 from held
                        where held.album_key = desired.album_key and held.section = desired.section
                          and held.grouping = desired.grouping and held.leaves_at = desired.leaves_at
                          and (held.sort_title, held.flat_artist, held.flat_title, held.row_count, held.album_count)
                              is not distinct from (desired.sort_title, desired.flat_artist, desired.flat_title,
                                                    desired.row_count, desired.album_count))
    ), renamed as (
      -- An album stored under other names has moved in Flat, also where its change now stands under another kind.
      select held.album_key from held join keys on keys.album_key = held.album_key
      where held.flat_artist is not null
        and (held.flat_artist, held.flat_title) is distinct from (keys.flat_artist, keys.flat_title)
    ), removed as (
      delete from library.local_album_musicbrainz_correction_groups groups
      where groups.ctid = any(array(select row_address from leaving))
    ), stored as (
      insert into library.local_album_musicbrainz_correction_groups as groups
        (library_id, album_key, section, grouping, sort_title, flat_artist, flat_title, row_count, leaves_at,
         album_count, flat_moved_at)
      select library_id, album_key, section, grouping, sort_title, flat_artist, flat_title, row_count, leaves_at,
             album_count,
             -- Under the lock, so a later move always has a later moment (Flat's cursor).
             case when album_key in (select album_key from renamed) then (select clock_timestamp()) end
      from changing
      on conflict (library_id, album_key, section, grouping, leaves_at) do update
      set sort_title = excluded.sort_title, flat_artist = excluded.flat_artist,
          flat_title = excluded.flat_title, row_count = excluded.row_count, album_count = excluded.album_count,
          flat_moved_at = coalesce(excluded.flat_moved_at, groups.flat_moved_at)
    )
    -- The leaving hour as text: 'infinity' has no Python value.
    select library_id, section, grouping, leaves_at::text as leaves_at from changing
    union
    select library_id, section, grouping, leaves_at::text from leaving;
"""
# Groups whose rows have all left the queue: every read already skips them (leaves_at), so removing them only keeps
# the page index short. A batch, by 0768's index of leaving times. The changes of a state (0961) that Write to files
# still writes stay counted, under their state's section for those and at '-infinity', as _STORE_GROUPS_SQL stores
# them; these leave no more.
_REMOVE_LEFT_GROUPS_SQL = f"""
    with removed as (
      delete from library.local_album_musicbrainz_correction_groups groups
      where groups.ctid = any(array(
        select ctid from library.local_album_musicbrainz_correction_groups
        where leaves_at > '-infinity' and leaves_at <= %(now)s and leaves_at < 'infinity'
        order by leaves_at limit %(limit)s))
      returning groups.*
    ), kept as (
      insert into library.local_album_musicbrainz_correction_groups as groups
        (library_id, album_key, section, grouping, sort_title, flat_artist, flat_title, row_count, leaves_at, album_count)
      select library_id, album_key, {edits_queue_states.LEFT_SECTION_SQL.format(state="section")}, grouping,
             max(sort_title), max(flat_artist), max(flat_title), sum(row_count), '-infinity', 1
      from removed where section in ({_WRITTEN_STATES_SQL})
      group by library_id, album_key, section, grouping
      on conflict (library_id, album_key, section, grouping, leaves_at) do update
      set row_count = groups.row_count + excluded.row_count
      returning groups.*
    )
    select 'removed' as origin, library_id, section, grouping, leaves_at::text as leaves_at from removed
    union all
    select 'kept', library_id, section, grouping, leaves_at::text from kept;
"""
# The totals' deltas of the groups a change touched fold into one row per section, group and leaving hour, read by
# their key (0768's index): other groups' rows are left as they are. The hours are cast outside of unnest: within it the
# planner cannot count the groups, and reads every total instead of these.
_COMPACT_COUNTS_SQL = """
    with touched as (
      select distinct library_id, section, grouping, leaves_at::timestamptz as leaves_at
      from unnest(%(libraries)s::bigint[], %(sections)s::text[], %(groupings)s::text[], %(leaves)s::text[])
        as touched(library_id, section, grouping, leaves_at)
    ), removed as (
      delete from library.musicbrainz_correction_group_counts counts
      using touched
      where counts.library_id = touched.library_id and counts.section = touched.section
        and counts.grouping = touched.grouping and counts.leaves_at = touched.leaves_at
      returning counts.*
    )
    insert into library.musicbrainz_correction_group_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, sum(album_count), sum(row_count)
    from removed
    group by library_id, section, grouping, leaves_at
    having sum(album_count) <> 0 or sum(row_count) <> 0;
"""
# The states' totals (0961) fold in the background: only the filter reads them, so no decision waits for it.
_FOLD_STATE_COUNTS_SQL = """
    with folded as (
      select library_id, section, grouping, leaves_at from library.musicbrainz_correction_state_counts
      group by library_id, section, grouping, leaves_at
      having count(*) > 1 or sum(row_count) = 0
    ), removed as (
      delete from library.musicbrainz_correction_state_counts counts
      using folded
      where counts.library_id = folded.library_id and counts.section = folded.section
        and counts.grouping = folded.grouping and counts.leaves_at = folded.leaves_at
      returning counts.*
    )
    insert into library.musicbrainz_correction_state_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    select library_id, section, grouping, leaves_at, sum(album_count), sum(row_count)
    from removed
    group by library_id, section, grouping, leaves_at
    having sum(album_count) <> 0 or sum(row_count) <> 0;
"""
# What a refresh has left to do once no album is marked: the one-time fills not complete yet, the groups that have left
# the queue, and totals to fold. One read by keys and small tables: with nothing due, a refresh takes no lock for it.
def _fill_due_sql(libraries: str, reason: str) -> str:
    return f"""exists (select 1 from {libraries} filling where not exists (
             select 1 from library.musicbrainz_correction_refresh_runs run
             where run.library_id = filling.library_id and run.reason = '{reason}' and run.completed_at is not null))"""


_ALL_LIBRARIES_SQL = "(select id as library_id from library.libraries)"
# The loose tracks' changes whose hour to leave the queue has come: marked (leaves_at '-infinity'), a batch at a time by
# 0961's index of them, so that their stored state says so and no filtered page reads them again.
_LEFT_LOOSE_SQL = f"""select library_id, track_id, field from {LOOSE_CHANGES} changes
                     where leaves_at > '-infinity' and leaves_at <= %(now)s and leaves_at < 'infinity'"""
_MARK_LEFT_LOOSE_SQL = many_changes_sql(
    f"with left_queue as materialized ({_LEFT_LOOSE_SQL} order by leaves_at limit %(limit)s)",
    sets="leaves_at = '-infinity'", source="left_queue",
    # One redone meanwhile is in the queue again.
    where="""changes.library_id = left_queue.library_id and changes.track_id = left_queue.track_id
      and changes.field = left_queue.field and changes.leaves_at > '-infinity' and changes.leaves_at <= %(now)s""")
# The written changes that left the queue go; the write's own record (0459) stays for Log History.
_REMOVE_LEFT_WRITTEN_SQL = """
    delete from library.replaced_file_changes
    where ctid = any(array(select ctid from library.replaced_file_changes
                           where undo_ref is not null and leaves_at <= %(now)s order by leaves_at limit %(limit)s));
"""
_UPKEEP_DUE_SQL = _active_library_cte() + f"""
    select exists (select 1 from library.local_album_musicbrainz_correction_groups
                   where leaves_at > '-infinity' and leaves_at <= %(now)s and leaves_at < 'infinity') as left_groups,
           exists (select 1 from library.replaced_file_changes
                   where undo_ref is not null and leaves_at <= %(now)s) as left_written,
           exists ({_LEFT_LOOSE_SQL} limit 1) as left_loose,
           {_fill_due_sql(_ALL_LIBRARIES_SQL, loose_track_capitals.REASON)} as loose_capitals,
           {_fill_due_sql(_ALL_LIBRARIES_SQL, SEARCH_FILL_REASON)} as search_texts,
           {_fill_due_sql(_ALL_LIBRARIES_SQL, edits_queue_flat_order.FILL_REASON)} as flat_order,
           {_fill_due_sql("active_library", edits_queue_states.FILL_REASON)} as states,
           exists (select 1 from library.musicbrainz_correction_state_counts
                   group by library_id, section, grouping, leaves_at
                   having count(*) > 1 or sum(row_count) = 0) as state_counts;
"""
# The sections' groups, and the rows Write to files writes (the 'write' group the setting names).
_KIND_COUNTS_SQL = _active_library_cte() + f"""
    select counts.section, counts.grouping as kind, sum(counts.album_count)::integer as albums,
           sum(counts.row_count)::integer as rows
    from library.musicbrainz_correction_group_counts counts
    join active_library on active_library.library_id = counts.library_id
    where (counts.section = any(%(sections)s::text[]) or (counts.section = '{WRITE_SECTION}' and counts.grouping = {_WRITE_GROUP_SQL}))
      and counts.leaves_at > %(now)s
    group by counts.section, counts.grouping
    having sum(counts.album_count) > 0
    order by counts.section, counts.grouping;
"""
# All that Write to files writes: the albums' stored count, and the loose tracks' changes by the writer's own index.
_ROWS_TO_WRITE_SQL = _active_library_cte() + f"""
    select coalesce((
             select sum(counts.row_count) from library.musicbrainz_correction_group_counts counts
             where counts.library_id = active_library.library_id and counts.section = '{WRITE_SECTION}'
               and counts.grouping = {_WRITE_GROUP_SQL} and counts.leaves_at > %(now)s), 0)::integer
           + (select count(*) from {LOOSE_CHANGES} changes
              where changes.library_id = active_library.library_id and changes.pending_write is not null
                and {LOOSE_WRITTEN_NOW_SQL})::integer as rows
    from active_library;
"""
# Write to files: the next albums holding rows to write, from the page index of the 'write' group the setting names.
WRITE_ALBUMS = f"""
    select groups.album_key, groups.sort_title, groups.row_count
    from library.local_album_musicbrainz_correction_groups groups
    where groups.library_id = (select library_id from active_library)
      and groups.section = '{WRITE_SECTION}' and groups.grouping = {_WRITE_GROUP_SQL}
      and (groups.sort_title, groups.album_key) > (%(after_title)s, %(after_key)s)
    order by groups.sort_title, groups.album_key
    limit %(limit)s
"""
_WRITE_ALBUMS_SQL = _active_library_cte() + WRITE_ALBUMS
# The given albums with a CUE sheet row, by their ids and then 0198's album index.
_SHEET_ROW_ALBUMS_SQL = f"""
    select distinct albums.album_key
    from library.local_albums albums
    join library.local_album_musicbrainz_correction_rows correction
      on correction.library_id = albums.library_id and correction.album_key = albums.album_key
     and correction.kind = '{CUE_KIND}'
    where albums.id = any(%(album_ids)s::bigint[]);
"""
# The active library's albums with a CUE sheet row, by key: an index range of 0198's kind index.
_SHEET_ALBUMS_SQL = _active_library_cte() + f"""
    select distinct correction.album_key
    from active_library
    join library.local_album_musicbrainz_correction_rows correction
      on correction.library_id = active_library.library_id and correction.mode in ('auto', 'review')
     and correction.kind = '{CUE_KIND}' and correction.album_key > %(after)s
    order by correction.album_key
    limit %(limit)s;
"""
_SHEET_CATCH_UP_SQL = _active_library_cte() + """
    select catch_up.after_album_key from active_library
    join ops.musicbrainz_one_file_sheet_catch_up catch_up on catch_up.library_id = active_library.library_id;
"""
_SAVE_SHEET_CATCH_UP_SQL = _active_library_cte() + """
    insert into ops.musicbrainz_one_file_sheet_catch_up (library_id, after_album_key, finished_at, updated_at)
    select library_id, %(after)s, case when %(after)s::text is null then %(observed_at)s end, %(observed_at)s
    from active_library
    on conflict (library_id) do update
    set after_album_key = excluded.after_album_key,
        finished_at = coalesce(excluded.finished_at, ops.musicbrainz_one_file_sheet_catch_up.finished_at),
        updated_at = excluded.updated_at;
"""
# A found track's album folder is named by the album ``local`` as the app shows it (album_folder_name's facts); one
# without an artist row says its artist in its own tags' words, or that it is a compilation.
_FOLDER_FACTS_SQL = """coalesce(local.corrected_release_year, local.release_year) as folder_year,
           coalesce(local.corrected_album_artist, artists.name, local.metadata ->> 'album_artist') as folder_artist,
           coalesce(local.corrected_title, local.title) as folder_album,
           coalesce(local.corrected_edition, local.metadata ->> 'edition') as folder_edition,
           coalesce(local.metadata ->> 'is_compilation' = 'true', false) as folder_compilation"""
# How many of an album artist's albums tell where its album folders stand.
_USUAL_FOLDER_ALBUMS = 200
# For each album with a found track's folder row and no folder named for it: its folder facts, those tracks, and the
# folders the artist's other albums stand in (a compilation's: other compilations'), one file of each read by key.
_UNNAMED_FOLDERS_SQL = _active_library_cte() + f"""
    , unnamed as (
      select correction.library_id, correction.album_key, array_agg(correction.local_track_id) as track_ids
      from library.local_album_musicbrainz_correction_rows correction
      join active_library on active_library.library_id = correction.library_id
      where correction.album_key = any(%(album_keys)s::text[]) and correction.kind = 'release_folder'
        and correction.local_track_id is not null
        and not exists (select 1 from library.local_album_musicbrainz_move_targets target
                        where target.library_id = correction.library_id and target.album_key = correction.album_key
                          and target.local_track_id = correction.local_track_id)
      group by correction.library_id, correction.album_key
    )
    select unnamed.library_id, unnamed.album_key, unnamed.track_ids, {_FOLDER_FACTS_SQL}, beside.folders
    from unnamed
    join library.local_albums local on local.library_id = unnamed.library_id and local.album_key = unnamed.album_key
    left join library.local_artists artists on artists.id = local.artist_id
    left join lateral (
      select json_agg(json_build_object('folder', held.folder, 'root_path', roots.root_path,
                                        'main', roots.root_kind = 'main_library')) as folders
      from (
        (select other.id from library.local_albums other
         where local.artist_id is not null and other.artist_id = local.artist_id
           and other.library_id = local.library_id and other.id <> local.id limit {_USUAL_FOLDER_ALBUMS})
        union all
        (select other.id from library.local_albums other
         where local.artist_id is null and local.metadata ->> 'is_compilation' = 'true' and other.artist_id is null
           and other.library_id = local.library_id and other.metadata ->> 'is_compilation' = 'true'
           and other.id <> local.id limit {_USUAL_FOLDER_ALBUMS})
      ) others
      cross join lateral (
        select regexp_replace(file.private_path, '[\\\\/][^\\\\/]*$', '') as folder, file.library_root_id
        from library.local_tracks tracks
        join library.local_track_files file on file.track_id = tracks.id and file.scan_cache_stale is false
        where tracks.album_id = others.id limit 1
      ) held
      join library.library_roots roots on roots.id = held.library_root_id
    ) beside on true;
"""
_PROPOSE_FOLDERS_SQL = """
    insert into library.local_album_musicbrainz_move_targets (
      library_id, album_key, local_track_id, parent_path, folder_name, folder_name_custom, saved_at)
    select given.library_id, given.album_key, track_id, given.parent_path, given.folder_name, false, %(now)s
    from jsonb_to_recordset(%(folders)s::jsonb) as given(
      library_id bigint, album_key text, track_ids bigint[], parent_path text, folder_name text)
    cross join lateral unnest(given.track_ids) as track_id
    on conflict (library_id, album_key, local_track_id) do nothing;
"""


def _propose_folders(connection: Any, album_keys: list[str], now: datetime) -> None:
    """Fill in, for the found tracks of the given albums that have no folder named, the folder the artist's other
    albums stand in. A proposal the user can change: nothing moves before the row is approved."""
    folders = []
    for album in map(_row_mapping, connection.execute(_UNNAMED_FOLDERS_SQL, {"album_keys": album_keys}).fetchall()):
        parent = usual_parent(_json(album["folders"]) or ())
        if parent:
            folders.append({"library_id": album["library_id"], "album_key": album["album_key"],
                            "track_ids": list(album["track_ids"]), "parent_path": parent,
                            "folder_name": album_folder_name(album)[:255]})
    if folders:
        connection.execute(_PROPOSE_FOLDERS_SQL, {"folders": json.dumps(folders), "now": now})


# Whether a folder named by its track (``target``) is the ``listed`` row's. For an album's files outside its folder it
# is the whole path (its folder name is "."); for a found track, the folder to hold the album folder of that name. A
# track's row may become the other kind, and a folder named for the one is never where the other's files go.
_TARGET_IS_ROWS_SQL = "(target.folder_name = '.') = (listed.kind = 'album_folder')"

# The tags of a file's library entry that a correction can be written over, as edited_songs.tags_changed compares them.
_WRITTEN_OVER = """('title', 'artist', 'album', 'album_artist', 'edition', 'year', 'release_date', 'track_number',
                                     'disc_number', 'total_discs', 'disc_subtitle')"""
# One album's rows to write (approved, and with "Write in tags" or %(picked)s rows those applied automatically; with
# %(picked)s also a CUE sheet row still waiting) with its library and album ids.
_ALBUM_WRITE_ROWS_SQL = _LISTED_SQL + f"""
    select listed.library_id, local.id as album_id, listed.field, listed.disc_number, listed.track_number,
           listed.current_value, listed.proposed_value, listed.kind, listed.mode, listed.local_track_id, listed.decided_at,
           {_failure_sql("listed")} is not null as failed,
           target.parent_path as move_parent, target.folder_name as move_folder,
           target.folder_name_custom as move_folder_custom, folder.*,
           -- The album as its Log History entries name it.
           local.title as album_title, local.metadata ->> 'edition' as album_edition, local.release_year as album_year,
           (select artists.name from library.local_artists artists where artists.id = local.artist_id) as artist_name,
           -- The album changed since it was compared: its rows may name another song by now.
           local.id in (select mark.album_id from library.musicbrainz_correction_refresh_marks mark) as marked,
           -- On the first row, the album's files as the library read them last: a file is written only while it is that
           -- one (musicbrainz_file_steps.replaced_file).
           case when row_number() over (order by listed.disc_number, listed.track_number, listed.field) = 1 then (
             select jsonb_agg(jsonb_build_object(
                      'path', files.private_path, 'volume_id', files.file_volume_id, 'object_id', files.file_object_id,
                      'size', coalesce((files.metadata #>> '{{scan_cache,file_entry,size}}')::bigint, files.file_size_bytes),
                      'mtime', (files.metadata #>> '{{scan_cache,file_entry,mtime}}')::float8,
                      -- The tags it held then: a write goes over these alone.
                      'tags', (select jsonb_object_agg(tag.key, tag.value)
                               from jsonb_each(files.metadata #> '{{scan_cache,file_entry}}') tag
                               where tag.key in {_WRITTEN_OVER})))
             from library.local_tracks tracks
             join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
             where tracks.album_id = local.id) end as known_files
    from listed
    join library.local_albums local on local.library_id = listed.library_id and local.album_key = listed.album_key
    -- A found track's folder row moves its file into the folder the user named.
    left join library.local_album_musicbrainz_move_targets target
      on listed.field = 'folder' and target.library_id = listed.library_id and target.album_key = listed.album_key
     and target.local_track_id = listed.local_track_id and {_TARGET_IS_ROWS_SQL}
    left join lateral (
      select {_FOLDER_FACTS_SQL} from (select 1) once
      left join library.local_artists artists on artists.id = local.artist_id
    ) folder on listed.field = 'folder'
    where (listed.state in ('applied', 'approved')
           -- A CUE sheet is written without a click once its songs can be placed (the writer picks its row).
           or (%(picked)s and listed.kind = '{CUE_KIND}' and listed.state = 'pending'))
      and (listed.chosen or %(picked)s or {_WRITES_AUTOMATIC_SQL})
      and not listed.shown_only
    order by listed.disc_number, listed.track_number, listed.field;
"""
# The album's compared tracks at the places its rows name them (an untagged disc as _ALBUM_ROWS_SQL places it),
# each with its live file; a CUE track has none.
_ALBUM_WRITE_FILES_SQL = _active_library_cte() + f"""
    -- The songs of the album's joined bonus discs (album_bonus_joins, applied), read once for the album.
    , disc_songs as materialized (
      select song.track_id, bonus.title as bonus_title, local.title as main_title, joins.main_title as joined_under,
             coalesce(bonus.corrected_edition, nullif(btrim(bonus.metadata ->> 'edition'), '')) as edition
      from active_library
      join library.local_albums local on local.library_id = active_library.library_id and local.album_key = %(album_key)s
      join library.album_bonus_joins joins
        on joins.library_id = local.library_id and joins.main_album_key = local.album_key
       and joins.state = 'joined' and joins.applied_at is not null and joins.bonus_disc is not null
      join library.local_albums bonus
        on bonus.library_id = joins.library_id and bonus.album_key = joins.bonus_album_key
      cross join lateral unnest(joins.bonus_track_ids) as song(track_id)
    )
    select tracks.id as track_id, tracks.track_number,
           case when coalesce(tracks.disc_number, 0) > 0 then tracks.disc_number
                when bool_or(coalesce(tracks.disc_number, 0) > 0) over () then 0
                else 1 end as disc_number,
           (select files.private_path from library.local_track_files files
            where files.track_id = tracks.id and files.scan_cache_stale is false order by files.id limit 1) as path,
           (select artists.name from library.local_artists artists where artists.id = tracks.artist_id) as artist,
           -- A track a CUE sheet plays: its corrections go into the sheet (by the segments' key).
           exists (select 1 from library.cue_track_segments segment where segment.track_id = tracks.id) as cue,
           -- A moved found track is named by its title as the app shows it.
           coalesce(tracks.corrected_title, tracks.title) as title,
           -- The folder rule's lengths: one song under another title in two folders.
           tracks.duration_seconds,
           -- What a joined bonus disc's heading names it by.
           case when disc_songs.track_id is not null then jsonb_build_object(
             'bonus_title', disc_songs.bonus_title, 'main_title', disc_songs.main_title,
             'joined_under', disc_songs.joined_under, 'edition', disc_songs.edition) end as joined_disc
    from library.local_albums local
    join active_library on active_library.library_id = local.library_id
    join library.local_tracks tracks on tracks.album_id = local.id
    left join disc_songs on disc_songs.track_id = tracks.id
    where local.album_key = %(album_key)s and {COMPARED_TRACK_SQL};
"""
# The compared tracks with a live file of the given albums, by the albums' keys, with what the folder rule reads.
_ALBUM_FOLDER_FILES_SQL = _active_library_cte() + f"""
    select local.album_key, tracks.id as track_id, tracks.track_number, tracks.duration_seconds,
           coalesce(tracks.corrected_title, tracks.title) as title, files.private_path as path,
           case when coalesce(tracks.disc_number, 0) > 0 then tracks.disc_number
                when bool_or(coalesce(tracks.disc_number, 0) > 0) over (partition by local.id) then 0
                else 1 end as disc_number
    from library.local_albums local
    join library.local_tracks tracks on tracks.album_id = local.id
    left join lateral (
      select private_path from library.local_track_files
      where track_id = tracks.id and scan_cache_stale is false order by id limit 1
    ) files on true
    where local.library_id = (select library_id from active_library)
      and local.album_key = any(%(album_keys)s::text[]) and {COMPARED_TRACK_SQL};
"""
# One album's compared tracks with their live files (a CUE track has none), for the bonus-disc item.
# Whether another album already is what a write makes of this one (its artist, title, edition and year), matched to
# another release: the write would join two editions into one album. Read by local_albums_semantic_identity_key.
_OTHER_EDITION_SQL = _active_library_cte() + """
    select exists (
      select 1
      from library.local_albums local
      join active_library on active_library.library_id = local.library_id
      join library.local_albums other
        on other.library_id = local.library_id and other.artist_id = local.artist_id and other.id <> local.id
       and nullif(btrim(other.title), '') is not null and lower(btrim(other.title)) = lower(btrim(%(title)s))
       and other.release_year is not distinct from %(year)s::integer
       and lower(btrim(coalesce(other.metadata ->> 'edition', ''))) = lower(btrim(%(edition)s))
      left join library.local_album_musicbrainz_releases own
        on own.library_id = local.library_id and own.album_key = local.album_key
      left join library.local_album_musicbrainz_releases theirs
        on theirs.library_id = other.library_id and theirs.album_key = other.album_key
      where local.album_key = %(album_key)s
        and (own.release_mbid is null or own.release_mbid is distinct from theirs.release_mbid)
    ) as taken;
"""


def _item_tracks_sql(album: str) -> str:
    return f"""coalesce((select json_agg(json_build_object(
                 'track_id', tracks.id, 'path', files.private_path, 'file_entry', files.file_entry)
                 order by tracks.disc_number, tracks.track_number, tracks.id)
               from library.local_tracks tracks
               left join lateral (
                 select files.private_path, files.metadata -> 'scan_cache' -> 'file_entry' as file_entry
                 from library.local_track_files files
                 where files.track_id = tracks.id and files.scan_cache_stale is false order by files.id limit 1
               ) files on true
               where tracks.album_id = {album}.id and {COMPARED_TRACK_SQL}), '[]'::json)"""


# A bonus-disc item as its writer applies it, read again by key: both albums with their files and the bonus
# album's edition. Nothing when the pair no longer holds (another disc, another main album, or kept apart).
_BONUS_DISC_ITEM_SQL = _active_library_cte() + f"""
    select main.library_id, main.id as main_album_id, bonus.id as bonus_album_id, main.title as main_title,
           main_artist.name as main_artist, main.release_year, bonus.title as bonus_title, releases.media,
           decision.disc_position, {_item_tracks_sql("main")} as main_tracks,
           {_item_tracks_sql("bonus")} as bonus_tracks
    from library.local_albums main
    join active_library on active_library.library_id = main.library_id
    join library.local_albums bonus on bonus.library_id = main.library_id and bonus.album_key = %(bonus_key)s
    join library.local_album_musicbrainz_releases decision
      on decision.library_id = bonus.library_id and decision.album_key = bonus.album_key
    join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join library.local_artists main_artist on main_artist.id = main.artist_id
    where main.album_key = %(album_key)s and {_bonus_decision_sql("decision")}
      and decision.release_mbid::text || ':' || decision.disc_position = %(value)s
      and {_main_album_key_sql("decision", "bonus")} = main.album_key and not {_kept_apart_sql("bonus")};
"""
# Auto submit: whether it is on, since when, and whether whoever switched it on still owns the library.
_AUTO_SUBMIT_SQL = _active_library_cte() + """
    select active_library.library_id, coalesce(settings.auto_submit_bulks, false) as auto_submit_bulks,
           settings.changed_at, settings.changed_by_account_id,
           settings.changed_by_account_id is not null
             and settings.changed_by_account_id = libraries.owner_account_id as changed_by_owner
    from active_library
    join library.libraries on libraries.id = active_library.library_id
    left join ops.musicbrainz_correction_settings settings on settings.library_id = active_library.library_id;
"""
# A page is two reads: each kind's albums from the page index, after the previous page's last, then only
# those albums' rows (by the album index). A page ends at about %(rows)s rows: an album is kept while the
# rows before it number fewer (so the first album always is), with its stored row count. Read through an
# album (%(through)s, by its key in the same index), each album also says whether that one sorts after it.
# An album is listed by its group leaving last (0768); an earlier one's rows add to its page, not to its count here.
_KIND_PAGE_ALBUMS_SQL = _active_library_cte() + """
    select page.kind, page.album_key, page.sort_title, page.running - page.row_count < %(rows)s as kept,
           exists (select 1 from library.local_album_musicbrainz_correction_groups target
                   where target.library_id = (select library_id from active_library)
                     and target.album_key = %(through)s and target.section = %(section)s
                     and target.grouping = page.kind and target.leaves_at > %(now)s
                     and (target.sort_title, target.album_key) > (page.sort_title, page.album_key)) as before_through
    from unnest(%(kinds)s::text[]) as kinds(kind)
    cross join lateral (
      select kinds.kind, groups.album_key, groups.sort_title, groups.row_count,
             sum(groups.row_count) over (order by groups.sort_title, groups.album_key) as running
      from (
        select groups.album_key, groups.sort_title, groups.row_count
        from library.local_album_musicbrainz_correction_groups groups
        where groups.library_id = (select library_id from active_library)
          and groups.section = %(section)s and groups.grouping = kinds.kind
          and groups.album_count = 1 and groups.leaves_at > %(now)s
          and (groups.sort_title, groups.album_key) > (%(after_title)s, %(after_key)s)
        order by groups.sort_title, groups.album_key
        limit %(limit)s
      ) groups
    ) page
    order by page.kind, page.sort_title, page.album_key;
"""
# The latest file step of a listed row, with why it failed: a removal, a move, or the one file's sheet, split or conversion.
_LATEST_STEP_SQL = f"""
      -- A sheet found already there is no failure: its row waits as the sheet's replacement.
      select nullif(steps.reason, '{CUE_EXISTS}') as reason, steps.updated_at from library.musicbrainz_file_steps steps
      where steps.library_id = listed.library_id and steps.album_key = listed.album_key
        and ((listed.kind = 'broken_file' and steps.kind = 'trash' and steps.moves @> jsonb_build_array(
                jsonb_build_object('disc_number', listed.disc_number, 'track_number', listed.track_number)))
             -- A folder's files that stayed: the last move of the track its row names.
             or (listed.field = 'folder' and steps.kind = 'relocate' and steps.moves @> jsonb_build_array(
                jsonb_build_object('track_id', listed.local_track_id)))
             or (listed.kind = '{CUE_KIND}' and listed.state <> 'written' and steps.kind = '{CUE_STEP}')
             or (listed.kind = '{SPLIT_KIND}' and steps.kind = '{SPLIT_STEP}')
             -- A conversion's files are each recorded as a split of that file into one new file.
             or (listed.kind = '{CONVERT_KIND}' and steps.kind = '{SPLIT_STEP}'))
      order by steps.id desc limit 1"""
# The same of a filtered queue: each kind's next albums under each of the wanted states, by the same index, then every
# album once with its changes in those states. A row is one album, whatever hour its changes leave at.
_FILTERED_PAGE_ALBUMS_SQL = _active_library_cte() + f"""
    , found as (
      select kinds.kind, groups.album_key, groups.sort_title, sum(groups.row_count) as row_count
      from unnest(%(kinds)s::text[]) as kinds(kind)
      cross join unnest(%(stored)s::text[]) as states(state)
      cross join lateral (
        select groups.album_key, groups.sort_title, sum(groups.row_count) as row_count
        from library.local_album_musicbrainz_correction_groups groups
        where groups.library_id = (select library_id from active_library)
          and groups.section = states.state and groups.grouping = kinds.kind
          and {edits_queue_states.in_queue_sql("groups")}
          and (groups.sort_title, groups.album_key) > (%(after_title)s, %(after_key)s)
        group by groups.sort_title, groups.album_key
        order by groups.sort_title, groups.album_key
        limit %(limit)s
      ) groups
      group by kinds.kind, groups.album_key, groups.sort_title
    ), page as (
      select found.*, sum(row_count) over (partition by kind order by sort_title, album_key) as running,
             row_number() over (partition by kind order by sort_title, album_key) as place
      from found
    )
    select page.kind, page.album_key, page.sort_title, page.running - page.row_count < %(rows)s as kept,
           false as before_through
    from page where page.place <= %(limit)s
    order by page.kind, page.sort_title, page.album_key;
"""
# How many changes stand in each stored state, by kind, and how many more that left the queue and are still to be
# written: 0961's totals, by their index.
_STATE_COUNTS_SQL = _active_library_cte() + f"""
    select base.state, counts.grouping as kind,
           coalesce(sum(counts.row_count) filter (where not base.gone and counts.leaves_at > %(now)s), 0)::integer as rows,
           coalesce(sum(counts.row_count) filter (where base.gone or counts.leaves_at <= %(now)s
                                                    and counts.section in ({_WRITTEN_STATES_SQL})), 0)::integer as left_rows
    from library.musicbrainz_correction_state_counts counts
    cross join lateral (
      select gone, case when gone then 'state_' || substr(counts.section, {len(edits_queue_states.LEFT_PREFIX) + 1})
                        else counts.section end as state
      from (select left(counts.section, {len(edits_queue_states.LEFT_PREFIX)}) = '{edits_queue_states.LEFT_PREFIX}' as gone) told
    ) base
    where counts.library_id = (select library_id from active_library) and counts.section = any(%(states)s::text[])
    group by base.state, counts.grouping
    having sum(counts.row_count) <> 0
    order by base.state, counts.grouping;
"""
_STATES_READY_SQL = _active_library_cte() + f"""
    select {edits_queue_states.READY_SQL} as ready, {_WRITES_AUTOMATIC_SQL} as automatic from active_library;
"""
# What a write left as it was (0961). The tried changes that still stand and are still to be written take its reason, and
# lose it once they are saved. Each by the album's keys.
_TRIED = """jsonb_to_recordset(%(rows)s::jsonb) as tried(field text, disc_number integer, track_number integer,
                                                      current_value text, proposed_value text)"""
_FORGET_FAILURES_SQL = f"""
    delete from library.local_album_musicbrainz_correction_failures correction
    where correction.library_id = %(library_id)s and correction.album_key = %(album_key)s
      and (field, disc_number, track_number, current_value, proposed_value) in (
        select field, disc_number, track_number, current_value, proposed_value from {_TRIED})
    returning correction.album_key;
"""
_KEEP_FAILURES_SQL = f"""
    insert into library.local_album_musicbrainz_correction_failures as kept (
      library_id, album_key, field, disc_number, track_number, current_value, proposed_value, reason, failed_at)
    select distinct on (correction.field, correction.disc_number, correction.track_number, correction.current_value,
                        correction.proposed_value)
           correction.library_id, correction.album_key, correction.field, correction.disc_number, correction.track_number,
           correction.current_value, correction.proposed_value, %(reason)s, %(now)s
    from library.local_album_musicbrainz_correction_rows correction
    join {_TRIED} using (field, disc_number, track_number, current_value, proposed_value)
    left join library.local_album_musicbrainz_correction_decisions decision on {_DECISION_MATCH}
    where correction.library_id = %(library_id)s and correction.album_key = %(album_key)s
      and coalesce(decision.decision = 'approved', correction.mode = 'auto')
    on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value) do update
    set reason = excluded.reason, failed_at = excluded.failed_at
    returning kept.album_key;
"""
# The file steps that failed outside an album's write, or before 0961 kept why: the reason the page shows of each row's
# latest step, by the albums' keys.
_KEEP_STEP_FAILURES_SQL = _LISTED_SQL + f"""
    insert into library.local_album_musicbrainz_correction_failures as kept (
      library_id, album_key, field, disc_number, track_number, current_value, proposed_value, reason, failed_at)
    select distinct on (listed.album_key, listed.field, listed.disc_number, listed.track_number, listed.current_value,
                        listed.proposed_value)
           listed.library_id, listed.album_key, listed.field, listed.disc_number, listed.track_number,
           listed.current_value, listed.proposed_value, left(removal.reason, 1024), removal.updated_at
    from listed
    cross join lateral ({_LATEST_STEP_SQL}
    ) removal
    where listed.state in ('approved', 'applied') and removal.reason <> ''
    on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value) do nothing
    returning kept.album_key;
"""
_STEP_ALBUMS_SQL = "select distinct album_key from library.musicbrainz_file_steps where id = any(%(step_ids)s::bigint[]);"
# A page's rows by album first (each naming its kind), then each listed album's own facts by its keys, once. The album,
# its artist and a track row's track are named as the app shows them now; an untagged track is disc 1, or disc 0 beside a
# tagged disc (as _SYNC_SQL places it): the album's titles come by place ("disc:track"), read from the album's track index, and _kind_albums
# gives each row its own and lists the album under each of its kinds. No two sets of the page are joined to each
# other: every step reads by a key, so the work is the page's rows and its albums' tracks whatever row counts the
# planner expects.
def _kind_page_sql(*, filtered: bool = False) -> str:
    """The statement; ``filtered``: only the changes of a filter's states (QueueFilter.params)."""
    in_queue = f"""(not listed.cleared and listed.leaves_at > %(now)s
           or listed.stored_state = any(%(states_left)s::text[])) and listed.stored_state = any(%(states)s::text[])""" \
        if filtered else "not listed.cleared and listed.leaves_at > %(now)s"
    return _listed_sql(states=filtered) + f"""
    , grouped as (
    select listed.library_id, listed.album_key,
           json_agg(json_build_object('section', listed.section, 'grouping', listed.grouping,
                                      'field', listed.field, 'disc_number', listed.disc_number,
                                      'track_number', listed.track_number, 'current_value', listed.current_value,
                                      'proposed_value', listed.proposed_value, 'kind', listed.kind,
                                      'mode', listed.mode, 'state', listed.state, 'made', listed.made,
                                      -- A finished change is a row of another table.
                                      'row_id', case when listed.old_files is null then listed.id end,
                                      'undo_ref', listed.undo_ref,
                                      -- Whether the app shows a change while it waits (of an approved one: once it
                                      -- waits again), and whether it waits because its write was taken back.
                                      'shown', listed.state in ('pending', 'approved')
                                               and (listed.held or {_shown_waiting_sql("listed")}),
                                      'held', listed.state = 'pending' and listed.held,
                                      -- What Write to files counts (_WRITE_GROUP_SQL), and what it never writes.
                                      'to_write', listed.state in ('approved', 'applied') and not listed.shown_only
                                                  and (listed.chosen or {_WRITES_AUTOMATIC_SQL}),
                                      'shown_only', listed.shown_only,
                                      -- An album title typed and kept against the match: the row says so while it waits.
                                      'by_hand', listed.field = 'album' and listed.state = 'pending' and exists (
                                        select 1 from library.local_album_tag_exceptions typed
                                        where typed.library_id = listed.library_id and typed.album_key = listed.album_key
                                          and typed.field = 'album' and typed.local_track_id is null
                                          and typed.origin = 'confirmed_edit'
                                          and typed.user_value = listed.current_value),
                                      'old_files', listed.old_files, 'extra', listed.extra,
                                      'reason', case when listed.state in ('approved', 'applied')
                                                then coalesce(removal.reason, {_failure_sql("listed")})
                                                else removal.reason end,
                                      'local_track_id', listed.local_track_id,
                                      'artists_joined', listed.joined and listed.field in ('album_artist', 'artist'),
                                      'move_parent', target.parent_path, 'move_folder', target.folder_name,
                                      'move_folder_custom', target.folder_name_custom,
                                      -- What a release found by sound is, and how many of the album's songs are on it.
                                      'sound', case when sound.id is not null then json_build_object(
                                        'title', sound.release_group_title, 'agreeing', sound.agreeing,
                                        'songs', sound.songs) end)
                    order by listed.grouping, listed.disc_number, listed.track_number, listed.field,
                             listed.current_value) as rows
    from listed
    -- Why a broken file stayed: its latest removal's reason (none once one was done or cancelled); likewise why an
    -- album's CUE sheet was not written, its file not split or its files not converted. The album's steps index
    -- answers it.
    left join lateral ({_LATEST_STEP_SQL}
    ) removal on listed.old_files is null
    -- The folder a user named for a found track, by its key.
    left join library.local_album_musicbrainz_move_targets target
      on listed.field = 'folder' and target.library_id = listed.library_id and target.album_key = listed.album_key
     and target.local_track_id = listed.local_track_id and {_TARGET_IS_ROWS_SQL}
    left join library.sound_lookups sound
      on listed.kind = '{SOUND_KIND}' and sound.library_id = listed.library_id and sound.album_key = listed.album_key
     and sound.release_group_mbid::text = listed.proposed_value
    where listed.section = any(%(sections)s::text[]) and {in_queue}
      -- A page is of its kinds; a search (0774) lists the changes it found, of every kind.
      and (%(kinds)s::text[] is null or listed.grouping = any(%(kinds)s::text[]))
      and (%(patterns)s::text[] is null or listed.search_text like all(%(patterns)s::text[]))
    group by listed.library_id, listed.album_key
    )
    select grouped.album_key, coalesce(local.corrected_title, local.title) as album_title,
           coalesce(local.corrected_album_artist, artists.name) as artist_name,
           local.title as tag_title, local.release_year as year,
           local.cover_path, stored.source, stored.release_mbid::text as release_mbid, stored.discogs_release_id,
           coalesce(placed.track_count, 0) as track_count,
           {_FOLDER_FACTS_SQL},
           placed.titles, grouped.rows
    from grouped
    cross join lateral (
      select id, artist_id, title, release_year, cover_path, corrected_title, corrected_album_artist,
             corrected_release_year, corrected_edition, metadata
      from library.local_albums where library_id = grouped.library_id and album_key = grouped.album_key offset 0
    ) local
    left join lateral (
      select name from library.local_artists where id = local.artist_id offset 0
    ) artists on true
    left join lateral (
      select source, release_mbid, discogs_release_id from library.local_album_musicbrainz_corrections
      where library_id = grouped.library_id and album_key = grouped.album_key offset 0
    ) stored on true
    left join lateral (
      select sum(places.tracks)::integer as track_count,
             json_object_agg(places.disc_number || ':' || coalesce(places.track_number::text, ''), places.title)
               as titles
      from (
        select placed.disc_number, placed.track_number, min(placed.title) as title, count(*) as tracks
        from (
          select tracks.track_number, coalesce(tracks.corrected_title, tracks.title) as title,
                 case when coalesce(tracks.disc_number, 0) > 0 then tracks.disc_number
                      when bool_or(coalesce(tracks.disc_number, 0) > 0) over () then 0
                      else 1 end as disc_number
          from library.local_tracks tracks
          where tracks.album_id = local.id and {COMPARED_TRACK_SQL}
        ) placed
        group by placed.disc_number, placed.track_number
      ) places
    ) placed on true;
"""


_KIND_PAGE_SQL = _kind_page_sql()
_FILTERED_PAGE_SQL = _kind_page_sql(filtered=True)


def _kind_albums(album: Mapping[str, object]) -> list[dict[str, object]]:
    """A page's album (_KIND_PAGE_SQL) once under each section and kind its rows have, each track row with its title
    from the album's titles by place."""
    facts = {key: value for key, value in album.items() if key not in ("titles", "rows")}
    titles = _json(album["titles"]) if album["titles"] else {}
    kinds: dict[tuple[str, str], list[dict[str, object]]] = {}
    for listed in _json(album["rows"]):
        row = dict(listed)
        placed = (row["track_number"] or 0) > 0
        row["track_title"] = titles.get(f"{row['disc_number']}:{row['track_number']}") if placed else None
        kinds.setdefault((row.pop("section"), row.pop("grouping")), []).append(row)
    return [{"section": section, "kind": kind, **facts, "rows": rows} for (section, kind), rows in kinds.items()]


# A search (0774): the albums of the changes whose stored text holds every typed word, by the text's trigram index, at
# most %(limit)s changes of each table. Their rows are then listed by key (_KIND_PAGE_SQL), whatever the queue holds.
def _search_albums_sql(words: int) -> str:
    """The statement for ``words`` typed words (%(word0)s …): one condition a word, which the index answers; it does
    not answer ``like all(array)``."""
    def holds(table: str) -> str:
        return " and ".join(f"{table}.search_text like %(word{number})s" for number in range(words))

    return _active_library_cte() + f"""
    (select 'rows' as origin, correction.album_key
     from library.local_album_musicbrainz_correction_rows correction
     where correction.library_id = (select library_id from active_library) and {holds("correction")}
     limit %(limit)s)
    union all
    (select 'files', finished.album_key
     from library.replaced_file_changes finished
     where finished.library_id = (select library_id from active_library) and {holds("finished")}
     limit %(limit)s);
"""


def _filtered_search_albums_sql(words: int) -> str:
    """The same under a filter: of the first %(examined)s matches of each table, their albums that hold a stored
    group of the filter's (QueueFilter.params), each once and found by the groups' key; and, with no album, whether
    more matched than were looked at (``cut``). The page's statement then lists exactly the filter's changes of those
    albums. A change's own state is not stored with its text, so an album found by another of its changes is among
    them and lists nothing."""
    def holds(table: str) -> str:
        return " and ".join(f"{table}.search_text like %(word{number})s" for number in range(words))

    def found(origin: str, table: str) -> str:
        return f"""
    , {origin}_matched as materialized (
      select matched.album_key from {table} matched
      where matched.library_id = (select library_id from active_library) and {holds("matched")}
      limit %(examined)s + 1
    ), {origin}_found as (
      (select '{origin}' as origin, matched.album_key, false as cut
       from (select distinct examined.album_key
             from (select album_key from {origin}_matched limit %(examined)s) examined) matched
       where exists (
         select 1 from library.local_album_musicbrainz_correction_groups groups
         where groups.library_id = (select library_id from active_library) and groups.album_key = matched.album_key
           and groups.section = any(%(stored)s::text[]) and {edits_queue_states.in_queue_sql("groups")}
           and (%(state_kinds)s::text[] is null or groups.grouping = any(%(state_kinds)s::text[])))
       limit %(limit)s)
      union all
      select '{origin}', null, true where (select count(*) from {origin}_matched) > %(examined)s
    )"""

    return (_active_library_cte() + found("rows", "library.local_album_musicbrainz_correction_rows")
            + found("files", "library.replaced_file_changes")
            + "\n    select * from rows_found union all select * from files_found;\n")

# An album in one file, as its CUE sheet and its split need it (musicbrainz_one_file_steps): its file (or the file its
# written sheet plays) with its length and root, its decided release, and the sheet the app wrote. Read by keys.
_ONE_FILE_PLAN_SQL = _active_library_cte() + f"""
    select albums.library_id, albums.album_key, albums.id as album_id,
           coalesce(written.audio_path, one.private_path) as path,
           -- Of several files (``part`` from 1), the file's run of the release's tracks; the release a Discogs one
           -- where MusicBrainz has none.
           case when %(part)s > 0 then ({_FILE_RUNS_SQL}) -> (%(part)s - 1) end as file_run,
           discogs.title as discogs_title, discogs.tracks as discogs_tracks, discogs.artists as discogs_artists,
           coalesce(one.duration_seconds, (select max(media.decoded_duration_frames) / 75.0
                                           from library.cue_media_sources media
                                           where media.private_path = written.audio_path)) as duration_seconds,
           roots.root_path, coalesce(nullif(roots.metadata ->> 'root_id', ''), roots.id::text) as root_id,
           releases.title as album_title, releases.artist_credit, releases.media,
           left(releases.release_date, 4) as year, decision.release_mbid::text as release_mbid,
           releases.release_group_mbid::text as release_group_mbid,
           written.cue_path as written_cue_path, written.content as written_content, written.tracks as written_tracks,
           -- The library's "Convert rare lossless formats to": the format a converted file's parts are made in.
           (select settings.settings_payload ->> 'rare_lossless_format' from library.library_root_settings settings
            where settings.library_id = albums.library_id) as setting_format,
           approval.split_format as approved_format, approval.approved_starts, approval.file_size_bytes,
           approval.file_mtime_ns
    from library.local_albums albums
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    {_DISCOGS_RELEASE}
    left join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
    left join lateral (
      select file.private_path, file.library_root_id, tracks.duration_seconds
      from library.local_tracks tracks
      join library.local_track_files file on file.track_id = tracks.id and file.scan_cache_stale is false
      where tracks.album_id = albums.id
        and (%(part)s = 0 or tracks.id = (({_FILE_RUNS_SQL}) -> (%(part)s - 1) ->> 'local_track_id')::bigint)
      order by file.id limit 1
    ) one on true
    -- The sheet the app wrote for this file: of the album's one file, its part 0 sheet; of several, the sheet whose
    -- audio is this run's file, whatever part it was written as.
    left join lateral (
      select sheet.* from library.musicbrainz_written_cue_sheets sheet
      where sheet.library_id = albums.library_id and sheet.album_key = albums.album_key
        and (case when %(part)s = 0 then sheet.part = 0 else sheet.audio_path = one.private_path end)
      order by sheet.id desc limit 1
    ) written on true
    left join library.library_roots roots on roots.id = one.library_root_id
    -- The plan its approval kept (0467): an album in one file has one approved split or CUE sheet row at a time.
    left join lateral (
      select decision.split_format, decision.approved_starts, decision.file_size_bytes, decision.file_mtime_ns
      from library.local_album_musicbrainz_correction_decisions decision
      where decision.library_id = albums.library_id and decision.album_key = albums.album_key
        and decision.field in ('{SPLIT_FIELD}', '{CUE_FIELD}', '{CUE_REPLACE_FIELD}') and decision.decision = 'approved'
        and decision.track_number = %(part)s
      order by decision.decided_at desc limit 1
    ) approval on true
    where albums.library_id = coalesce(%(library_id)s, (select library_id from active_library))
      and albums.album_key = %(album_key)s
"""

# What a file-by-file conversion of one album reads (musicbrainz_file_conversion), by the album's key: each song's own
# file, in album order, the library's format choice and the format its approval kept.
_CONVERSION_PLAN_SQL = _active_library_cte() + f"""
    select albums.library_id, albums.album_key, albums.id as album_id,
           (select settings.settings_payload ->> 'rare_lossless_format' from library.library_root_settings settings
            where settings.library_id = albums.library_id) as setting_format,
           (select decision.split_format from library.local_album_musicbrainz_correction_decisions decision
            where decision.library_id = albums.library_id and decision.album_key = albums.album_key
              and decision.field = '{CONVERT_FIELD}' and decision.decision = 'approved'
            order by decision.decided_at desc limit 1) as approved_format,
           coalesce((select json_agg(json_build_object(
                       'track_id', tracks.id, 'path', file.private_path,
                       'duration_seconds', tracks.duration_seconds)
                       order by tracks.disc_number, tracks.track_number, tracks.id)
                     from library.local_tracks tracks
                     join lateral (
                       select file.private_path from library.local_track_files file
                       where file.track_id = tracks.id and file.scan_cache_stale is false
                       order by file.id limit 1
                     ) file on true
                     where tracks.album_id = albums.id
                       and tracks.evidence_source is distinct from 'cue_program'), '[]'::json) as files
    from library.local_albums albums
    where albums.library_id = coalesce(%(library_id)s, (select library_id from active_library))
      and albums.album_key = %(album_key)s
"""
# How an album's audio is held, by its key: the one file of a whole release (as the album-in-one-file reads it), or
# the count of files that each play a run of the release's tracks; neither for any other album.
_HELD_AS_SQL = _active_library_cte() + f"""
    select coalesce(decision.state = 'release' and '{WHOLE_RELEASE_SIGNAL}' = any(decision.signals)
             and (select count(*) from library.local_tracks every_track where every_track.album_id = albums.id
                    and {NOT_LEFT_BEHIND_SQL}) = 1, false) as one_file,
           jsonb_array_length(coalesce(({_FILE_RUNS_SQL})::jsonb, '[]'::jsonb)) as parts
    from library.local_albums albums
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key
    {_DISCOGS_RELEASE}
    where albums.library_id = coalesce(%(library_id)s, (select library_id from active_library))
      and albums.album_key = %(album_key)s
"""
# The files of one album read as runs of a release: more than any release has discs' worth of long files.
_MOST_PARTS = 40

# How many rows were decided, and their albums.
_DECIDED_SQL = """
    select count(*)::integer as decided, coalesce(array_agg(distinct album_key), '{}'::text[]) as album_keys
    from decided;
"""
# Whether a row (``correction``) may be decided so: a found track's file moves only into a folder the user named
# (its move target, by key), so its row is not approved without one.
_MAY_BE_DECIDED_SQL = """case when %(decision)s::text = 'approved' and correction.kind = 'release_folder' then coalesce((
               select true from library.local_album_musicbrainz_move_targets target
               where target.library_id = correction.library_id and target.album_key = correction.album_key
                 and target.local_track_id = correction.local_track_id
                 and target.folder_name <> '.' limit 1), false) else true end"""
_CHOSEN_COLUMNS_SQL = """
      select correction.library_id, correction.album_key, correction.field, correction.disc_number,
             correction.track_number, correction.current_value, correction.proposed_value, correction.id, correction.mode,
             correction.song_track_id
"""
# What a queue Undo or Redo of picked rows answers besides: each change it decided, for Log History. One row, as long
# as the picked rows are many. The albums' names come with their hold (_HOLD_ALBUMS_SQL).
_DECIDED_CHANGES_SQL = """
    select count(*)::integer as decided, coalesce(array_agg(distinct decided.album_key), '{}'::text[]) as album_keys,
           coalesce(jsonb_agg(jsonb_build_object(
             'album_key', decided.album_key, 'field', decided.field, 'disc_number', decided.disc_number,
             'track_number', decided.track_number, 'current_value', decided.current_value,
             'proposed_value', decided.proposed_value)
             order by decided.album_key, decided.disc_number, decided.track_number, decided.field), '[]'::jsonb) as changes
    from DECIDED decided;
"""
_DECIDED_ROW_SQL = "library_id, album_key, field, disc_number, track_number, current_value, proposed_value"
_RECORD_DECISION_CTE_SQL = """
    ), decided as (
      insert into library.local_album_musicbrainz_correction_decisions (
        library_id, album_key, field, disc_number, track_number, current_value, proposed_value, decision,
        decided_by_account_id, decided_at, split_format, approved_starts, file_size_bytes, file_mtime_ns,
        local_track_id)
      select library_id, album_key, field, disc_number, track_number, current_value, proposed_value,
             %(decision)s, %(account_id)s, %(now)s,
             -- An album in one file, approved alone from its dialog, keeps the plan it showed (0467); null otherwise.
             %(split_format)s, %(approved_starts)s::integer[], %(file_size_bytes)s, %(file_mtime_ns)s,
             -- The song it is made for (0931); a change compared before that names none, and the next comparison does.
             song_track_id
      from chosen
      on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)
      do update set decision = excluded.decision, decided_by_account_id = excluded.decided_by_account_id,
                    decided_at = excluded.decided_at, split_format = excluded.split_format,
                    approved_starts = excluded.approved_starts, file_size_bytes = excluded.file_size_bytes,
                    file_mtime_ns = excluded.file_mtime_ns,
                    local_track_id = coalesce(excluded.local_track_id,
                                              local_album_musicbrainz_correction_decisions.local_track_id)
      returning """ + _DECIDED_ROW_SQL + """
    )
"""
_RECORD_DECISION_SQL = _RECORD_DECISION_CTE_SQL + _DECIDED_SQL
# An Undo of picked rows: the same, answered with its changes.
_RECORD_UNDO_SQL = _RECORD_DECISION_CTE_SQL + _DECIDED_CHANGES_SQL.replace("DECIDED", "decided")
# Redo: an undone automatic change is automatic again, as before its Undo, so a library that only shows changes writes
# no file by it; one that needed approval is approved. A split or a conversion waits again: it is approved from its own
# dialog alone. Each is listed in the Edits Queue again, its days counted from now, also after it had left.
_DIALOG_FIELDS_SQL = f"'{SPLIT_FIELD}', '{CONVERT_FIELD}'"
_CHOSEN_KEY_SQL = """{table}.library_id = chosen.library_id and {table}.album_key = chosen.album_key
        and {table}.field = chosen.field and {table}.disc_number = chosen.disc_number
        and {table}.track_number = chosen.track_number and {table}.current_value = chosen.current_value
        and {table}.proposed_value = chosen.proposed_value"""
_REDO_SQL = f"""
    ), listed_again as (
      update library.local_album_musicbrainz_correction_clears cleared
      set cleared_at = '-infinity', cleared_by_account_id = null
      from chosen
      where {_CHOSEN_KEY_SQL.format(table="cleared")}
    ), applied_again as (
      update library.local_album_musicbrainz_correction_rows correction set applied_at = %(now)s
      from chosen
      where chosen.mode = 'auto' and correction.id = chosen.id
    ), decided as (
      delete from library.local_album_musicbrainz_correction_decisions decision
      using chosen
      where (chosen.mode = 'auto' or chosen.field in ({_DIALOG_FIELDS_SQL}))
        and {_CHOSEN_KEY_SQL.format(table="decision")}
      returning {", ".join(f"decision.{column}" for column in _DECIDED_ROW_SQL.split(", "))}
    ), approved as (
      update library.local_album_musicbrainz_correction_decisions decision
      set decision = 'approved', decided_by_account_id = %(account_id)s, decided_at = %(now)s,
          split_format = %(split_format)s, approved_starts = %(approved_starts)s::integer[],
          file_size_bytes = %(file_size_bytes)s, file_mtime_ns = %(file_mtime_ns)s
      from chosen
      where chosen.mode <> 'auto' and not chosen.field in ({_DIALOG_FIELDS_SQL})
        and {_CHOSEN_KEY_SQL.format(table="decision")}
      returning {", ".join(f"decision.{column}" for column in _DECIDED_ROW_SQL.split(", "))}
    ), redone as (
      select * from decided union all select * from approved
    )
""" + _DECIDED_CHANGES_SQL.replace("DECIDED", "redone")
# A redone bonus disc is no longer kept apart (_KEEP_BONUS_DISCS_APART_SQL): only the exception its Undo recorded goes.
_JOIN_BONUS_DISCS_AGAIN_SQL = _active_library_cte() + """
    delete from library.local_album_tag_exceptions kept
    using active_library,
          jsonb_to_recordset(%(rows)s::jsonb) as picked(album_key text, field text, current_value text, proposed_value text)
    where picked.field = 'bonus_disc' and kept.library_id = active_library.library_id
      and kept.album_key = picked.current_value and kept.field = 'bonus_disc'
      and kept.user_value = picked.album_key and kept.musicbrainz_value = picked.proposed_value
      and kept.origin = 'removed_correction';
"""
# An approved album title that the user had typed and kept against the match (musicbrainz_correction_kinds.
# renamed_by_hand): the approval takes the place of that choice, so its exception goes. By the exception's key.
_DROP_TYPED_TITLES_SQL = _active_library_cte() + """
    delete from library.local_album_tag_exceptions kept
    using active_library,
          jsonb_to_recordset(%(rows)s::jsonb) as picked(album_key text, field text, current_value text, proposed_value text)
    where picked.field = 'album' and kept.library_id = active_library.library_id
      and kept.album_key = picked.album_key and kept.field = 'album' and kept.local_track_id is null
      and kept.user_value = picked.current_value and kept.origin = 'confirmed_edit'
      and exists (select 1 from library.local_album_musicbrainz_correction_decisions approved
                  where approved.library_id = kept.library_id and approved.album_key = kept.album_key
                    and approved.field = 'album' and approved.current_value = picked.current_value
                    and approved.proposed_value = picked.proposed_value and approved.decision = 'approved');
"""
# The key now of the album a write's songs are in, by the key it had then: a written title gives it another one.
_WRITTEN_ALBUM_KEYS_SQL = """
    select distinct kept.album_key as written_key, album.album_key
    from library.musicbrainz_write_rows kept
    join library.local_tracks track on track.id = kept.track_ids[1]
    join library.local_albums album on album.id = track.album_id
    where kept.library_id = %(library_id)s and kept.undo_ref = %(undo_ref)s and album.album_key <> kept.album_key
    order by kept.album_key, album.album_key;
"""
# Undo from Log History: the rows a write wrote, recorded undone by their change, whether or not the album's comparison
# lists them again yet (the put-back file is indexed after the save).
_UNDO_WRITTEN_SQL = """
    with written as (
      select * from jsonb_to_recordset(%(rows)s::jsonb) as written(
        album_key text, field text, disc_number integer, track_number integer, current_value text, proposed_value text)
    ), listed_again as (
      update library.local_album_musicbrainz_correction_clears cleared
      set cleared_at = '-infinity', cleared_by_account_id = null
      from written
      where cleared.library_id = %(library_id)s and cleared.album_key = written.album_key
        and cleared.field = written.field and cleared.disc_number = written.disc_number
        and cleared.track_number = written.track_number and cleared.current_value = written.current_value
        and cleared.proposed_value = written.proposed_value
    ), taken_back as (
      -- The write's own record, whose album may have had another key then: the write names it.
      update library.musicbrainz_write_rows kept set undone_at = %(now)s
      from written
      where kept.library_id = %(library_id)s and kept.undo_ref = %(undo_ref)s and kept.field = written.field
        and kept.disc_number = written.disc_number and kept.track_number = written.track_number
        and kept.current_value = written.current_value and kept.proposed_value = written.proposed_value
    ), unlisted as (
      delete from library.replaced_file_changes finished
      using written
      where finished.library_id = %(library_id)s and finished.album_key = written.album_key
        and finished.undo_ref = %(undo_ref)s and finished.field = written.field
        and finished.disc_number = written.disc_number and finished.track_number = written.track_number
        and finished.current_value = written.current_value and finished.proposed_value = written.proposed_value
    ), decided as (
      insert into library.local_album_musicbrainz_correction_decisions (
        library_id, album_key, field, disc_number, track_number, current_value, proposed_value, decision,
        decided_by_account_id, decided_at, local_track_id)
      select %(library_id)s, written.album_key, written.field, written.disc_number, written.track_number,
             written.current_value, written.proposed_value, %(decision)s, %(account_id)s, %(now)s,
             -- The one song it was written into (0931): the next comparison finds it at the number it has by then.
             (select kept.track_ids[1] from library.musicbrainz_write_rows kept
              where kept.library_id = %(library_id)s and kept.undo_ref = %(undo_ref)s and kept.field = written.field
                and kept.disc_number = written.disc_number and kept.track_number = written.track_number
                and kept.current_value = written.current_value and kept.proposed_value = written.proposed_value
                and written.track_number > 0 and cardinality(kept.track_ids) = 1 limit 1)
      from written
      on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)
      do update set decision = excluded.decision, decided_by_account_id = excluded.decided_by_account_id,
                    decided_at = excluded.decided_at,
                    local_track_id = coalesce(excluded.local_track_id,
                                              local_album_musicbrainz_correction_decisions.local_track_id)
      returning album_key
    )
""" + _DECIDED_SQL
# Clear applied: the chosen rows leave the Edits Queue, each recorded once with who cleared it and when.
_RECORD_CLEAR_SQL = """
    ), decided as (
      insert into library.local_album_musicbrainz_correction_clears (
        library_id, album_key, field, disc_number, track_number, current_value, proposed_value, cleared_at,
        cleared_by_account_id)
      select library_id, album_key, field, disc_number, track_number, current_value, proposed_value, %(now)s,
             %(account_id)s
      from chosen
      on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)
      do update set cleared_at = excluded.cleared_at, cleared_by_account_id = excluded.cleared_by_account_id
      returning album_key
    )
""" + _DECIDED_SQL
# Likewise the finished splits and conversions, of the same albums, the ones whose old file still waits included.
_CLEAR_FINISHED_SQL = _active_library_cte() + """
    , queued as (
      select distinct groups.library_id, groups.album_key
      from library.local_album_musicbrainz_correction_groups groups
      join active_library on active_library.library_id = groups.library_id
      where groups.section = 'applied'
    ), decided as (
      update library.replaced_file_changes finished set cleared_at = %(now)s
      from queued
      where finished.library_id = queued.library_id and finished.album_key = queued.album_key
        and finished.cleared_at is null and finished.leaves_at > %(now)s
      returning finished.album_key
    )
""" + _DECIDED_SQL
# Approval is cleared by removing the decision: the row waits again.
# What an approval of one album in one file keeps (0467).
_APPROVED_PLAN_KEYS = ("split_format", "approved_starts", "file_size_bytes", "file_mtime_ns")
_CLEAR_DECISION_SQL = """
    ), decided as (
      delete from library.local_album_musicbrainz_correction_decisions decision
      using chosen
      where decision.library_id = chosen.library_id and decision.album_key = chosen.album_key
        and decision.field = chosen.field and decision.disc_number = chosen.disc_number
        and decision.track_number = chosen.track_number and decision.current_value = chosen.current_value
        and decision.proposed_value = chosen.proposed_value and decision.decision = 'approved'
      returning decision.album_key
    )
""" + _DECIDED_SQL
# A row's state in the Edits Queue: _STATE_SQL's, with a waiting row the library owner approved told apart.
_QUEUE_STATE_SQL = f"""case when correction.mode = 'review' and exists (
      select 1 from library.local_album_musicbrainz_correction_decisions decision
      where {_DECISION_MATCH} and decision.decision = 'approved') then 'approved' else ({_STATE_SQL}) end"""
# The same state where the row's one decision is joined as ``own_decision`` (its primary key is _DECISION_MATCH): one
# read of the decision in place of the three above.
_JOINED_QUEUE_STATE_SQL = f"""case
        when correction.mode = 'review' and own_decision.decision = 'approved' then 'approved'
        when {_WRITTEN_SQL} then 'written'
        when own_decision.decision = 'approved' then 'applied'
        when {KEPT_SQL} then 'kept'
        -- A held change waits whatever its mode: its write was taken back.
        when own_decision.decision = 'held' then 'pending'
        when own_decision.decision in ('undone', 'skipped') then 'undone'
        when correction.mode = 'auto' then 'applied'
        else 'pending' end"""
_DECIDED_AT_SQL = f"""(select decision.decided_at from library.local_album_musicbrainz_correction_decisions decision
        where {_DECISION_MATCH})"""
# The rows the library owner picked, each named by its change, in one of the given states, and no other field of the
# album: only a track order goes whole, and a title with its edition, each one change of the queue.
# Remove on a bonus-disc item keeps its bonus album apart: an exception on the bonus album itself, one per pair, so a
# second bonus album of the same main album keeps its own (0440 marks both albums). Only this call's decisions.
_KEEP_BONUS_DISCS_APART_SQL = """
    insert into library.local_album_tag_exceptions (
      library_id, album_key, field, local_track_id, user_value, musicbrainz_value, release_mbid, origin,
      created_by_account_id, created_at)
    select decision.library_id, decision.current_value, 'bonus_disc', null, decision.album_key,
           decision.proposed_value, split_part(decision.proposed_value, ':', 1)::uuid, 'removed_correction',
           decision.decided_by_account_id, decision.decided_at
    from library.local_album_musicbrainz_correction_decisions decision
    join library.local_albums bonus
      on bonus.library_id = decision.library_id and bonus.album_key = decision.current_value
    where decision.album_key = any(%(album_keys)s::text[]) and decision.field = 'bonus_disc'
      and decision.decision = 'undone' and decision.decided_at = %(now)s
    on conflict (library_id, album_key, field, coalesce(local_track_id, 0)) do update
    set user_value = excluded.user_value, musicbrainz_value = excluded.musicbrainz_value,
        release_mbid = excluded.release_mbid, origin = excluded.origin,
        created_by_account_id = excluded.created_by_account_id, created_at = excluded.created_at;
"""
_CHOSEN_ROWS_SQL = _active_library_cte(known=True) + f"""
    , picked as (
      select * from jsonb_to_recordset(%(rows)s::jsonb) as picked(
        album_key text, field text, disc_number integer, track_number integer, current_value text,
        proposed_value text)
    ), named as (
      select named.id, named.library_id, named.album_key, named.kind, named.field
      from picked
      join library.local_album_musicbrainz_correction_rows named
        on named.album_key = picked.album_key and named.field = picked.field
       and named.disc_number = picked.disc_number and named.track_number = picked.track_number
       and named.current_value = picked.current_value and named.proposed_value = picked.proposed_value
      join active_library on active_library.library_id = named.library_id
      where named.album_key = any(%(album_keys)s::text[])
    ), chosen as ({_CHOSEN_COLUMNS_SQL}
      from library.local_album_musicbrainz_correction_rows correction
      left join lateral (
        select decision.decision from library.local_album_musicbrainz_correction_decisions decision
        where {_DECISION_MATCH} offset 0
      ) own_decision on true
      -- A row of an album's track order decides the whole order: one proposal for the album.
      -- The picked albums' keys keep the read to their rows.
      where correction.album_key = any(%(album_keys)s::text[])
        and (correction.id in (select id from named)
             or (correction.kind = 'track_order' and (correction.library_id, correction.album_key) in (
                   select library_id, album_key from named where kind = 'track_order'))
             -- A title never loses its edition alone: the two are approved and undone together.
             or (correction.field in ('album', 'edition') and (correction.library_id, correction.album_key) in (
                   select library_id, album_key from named where field in ('album', 'edition'))))
        and ({_JOINED_QUEUE_STATE_SQL}) = any(%(from_states)s::text[]) and {_MAY_BE_DECIDED_SQL}
        -- An album in one file is approved alone, from its Split dialog: never with other rows.
        and not (%(approving)s and correction.kind in ('{CUE_KIND}', '{SPLIT_KIND}', '{CONVERT_KIND}')
                 and jsonb_array_length(%(rows)s::jsonb) > 1)
"""
# Every row of one Edits Queue section in one of the given states: the albums come from the page index, with those whose
# undone changes had waited (only the filter lists them).
_CHOSEN_SECTION_SQL = _active_library_cte() + f"""
    , queued as (
      -- Held in a scan's order before a row that follows their key is written (_HOLD_ALBUMS_SQL): Postgres reads a
      -- part that takes locks once, whole, before the parts that need it. An album whose key
      -- changed while this waited keeps its rows in the queue: the next click takes them.
      -- The array has them found by their keys, never by reading the library's albums.
      select albums.library_id, albums.album_key from library.local_albums albums
      where albums.library_id = (select library_id from active_library) and albums.album_key = any(array(
        select groups.album_key from library.local_album_musicbrainz_correction_groups groups
        where groups.library_id = (select library_id from active_library) and groups.section in (%(section)s, '{edits_queue_states.UNDONE_WAITED}')))
      order by albums.id
      for key share of albums
    ), chosen as ({_CHOSEN_COLUMNS_SQL}
      from queued
      cross join lateral (
        select * from library.local_album_musicbrainz_correction_rows
        where library_id = queued.library_id and album_key = queued.album_key offset 0
      ) correction
      cross join lateral (select {_QUEUE_STATE_SQL} as state offset 0) queue
      where queue.state = any(%(from_states)s::text[]) and not {_CLEARED_SQL}
        and {_leaves_at_sql("queue.state", _DECIDED_AT_SQL)} > %(now)s
"""

# In _SYNC_SQL: which match of an album that shows an edition is to be read for its placement, MusicBrainz' (0765) where
# it has a release there, else Discogs' (0777). Each album's match is looked up by its key; only those whose mark
# changes, hardly any, are joined to the table: joined as whole lists, every album was compared with every other.
# ``editions`` has read the MusicBrainz match already.
_EDITION_READS_SQL = "".join(f"""
    , {table}_due as materialized (
      select editions.library_id, editions.album_key, found.due
      from editions
      {found}
      where found.edition_read_due <> found.due
    ), {table}_to_read as (
      update library.{table} matched
      set edition_read_due = changed.due
      from {table}_due changed
      where matched.library_id = (select library_id from active_library)
        and matched.album_key = any(array(select album_key from {table}_due))
        and matched.library_id = changed.library_id and matched.album_key = changed.album_key
        and matched.edition_read_due <> changed.due
    )""" for table, found in (
        ("local_album_musicbrainz_releases",
         "cross join lateral (select editions.edition_read_due, editions.shown and editions.on_musicbrainz"
         " and editions.unplaced as due) found"),
        *((table, f"""cross join lateral (
        select matched.edition_read_due, editions.shown and not editions.on_musicbrainz and {condition} as due
        from library.{table} matched
        where matched.library_id = editions.library_id and matched.album_key = editions.album_key offset 0
      ) found""") for table, condition in (
            ("local_album_discogs_lookups", "matched.state = 'found' and not matched.edition_checked"),
            ("local_album_discogs_releases", "not matched.edition_checked")))))
# Write the shown values (_SHOWN_SQL) beside the tag-derived ones
# (local_albums.corrected_title and corrected_album_artist, local_tracks.corrected_title, corrected_artist and
# corrected_track_number) for the given albums; null where nothing is shown. A row naming its track
# (local_track_id) shows on that track alone, wherever it stands (it may have no number), over one naming none, which
# shows on every track at its place. An artist rename shows
# on each track whose artist is still the old name, in any case, as approving it writes them. An album that shows an
# edition whose placement is not known is marked to be read (0765). Returns the albums whose values changed, each with
# whether a row of its moves a joined disc's folder (``disc_folders``; disc_folder_place): that name follows the title.
# Those rows are kept beside the shown ones from the one read of the album's rows; their field is no shown value's.
_SYNC_SQL = _active_library_cte(known=True) + f"""
    , {_KEYS_CTE}, scope as materialized (
      -- With the values stored now: only the albums and tracks (below) whose values change are met again.
      select albums.*, keys.library_id, keys.album_key
      from keys
      cross join lateral (
        select id, metadata ->> 'edition' as tagged_edition, corrected_title, corrected_album_artist,
               corrected_release_year, corrected_edition
        from library.local_albums
        where library_id = keys.library_id and album_key = keys.album_key offset 0
      ) albums
    ), applied as materialized (
      select correction.album_key, correction.field, correction.disc_number, correction.track_number,
             correction.current_value, correction.proposed_value, correction.kind, correction.local_track_id
      from scope
      cross join lateral (
        select * from library.local_album_musicbrainz_correction_rows
        where library_id = scope.library_id and album_key = scope.album_key offset 0
      ) correction
      where ({_SHOWN_SQL})
         or (correction.kind = '{ALBUM_FOLDER_KIND}' and strpos(correction.proposed_value, '/CD') > 0)
    ), album_values as (
      select scope.id,
             max(applied.proposed_value) filter (where applied.field = 'album') as title,
             max(applied.proposed_value) filter (where applied.field = 'edition') as edition,
             max(applied.proposed_value) filter (where applied.field = 'album_artist') as album_artist,
             max(applied.proposed_value::integer)
               filter (where applied.field = 'year' and applied.proposed_value ~ '^[0-9]{{4}}$') as release_year
      from scope
      left join applied
        on applied.album_key = scope.album_key and applied.field in ('album', 'edition', 'album_artist', 'year')
      group by scope.id
    ), albums_changing as materialized (
      select album_values.*
      from album_values
      join scope on scope.id = album_values.id
      where scope.corrected_title is distinct from album_values.title
         or scope.corrected_album_artist is distinct from album_values.album_artist
         or scope.corrected_release_year is distinct from album_values.release_year
         or scope.corrected_edition is distinct from album_values.edition
    ), albums_changed as (
      update library.local_albums albums
      set corrected_title = album_values.title, corrected_album_artist = album_values.album_artist,
          corrected_release_year = album_values.release_year, corrected_edition = album_values.edition
      from albums_changing album_values
      -- The array has the rows found by their ids, never by reading the table (likewise the tracks below).
      where albums.id = any(array(select id from albums_changing)) and albums.id = album_values.id
      returning albums.album_key
    ), editions as materialized (
      select scope.library_id, scope.album_key, coalesce(decision.state = 'release', false) as on_musicbrainz,
             btrim(coalesce(album_values.edition, scope.tagged_edition, '')) <> '' as shown,
             decision.edition_read_due,
             decision.edition_placement is null and coalesce(decision.match_quality, 'ambiguous') <> 'ambiguous'
             and decision.edition_unplaced_release_mbid is distinct from decision.release_mbid as unplaced
      from scope
      join album_values on album_values.id = scope.id
      left join lateral (
        select * from library.local_album_musicbrainz_releases
        where library_id = scope.library_id and album_key = scope.album_key offset 0
      ) decision on true
    ){_EDITION_READS_SQL}
    , scope_tracks as materialized (
      -- An untagged track is disc 1, or disc 0 beside a tagged disc (tracklist_sections.untagged_disc).
      select tracks.id, tracks.track_number, scope.album_key, track_artist.name as artist_name,
             tracks.corrected_title, tracks.corrected_artist, tracks.corrected_track_number,
             case when coalesce(tracks.disc_number, 0) > 0 then tracks.disc_number
                  when bool_or(coalesce(tracks.disc_number, 0) > 0) over (partition by scope.id) then 0
                  else 1 end as disc_number
      from scope
      cross join lateral (
        select id, disc_number, track_number, artist_id, corrected_title, corrected_artist, corrected_track_number
        from library.local_tracks where album_id = scope.id offset 0
      ) tracks
      left join lateral (
        select name from library.local_artists where id = tracks.artist_id offset 0
      ) track_artist on true
    ), song_values as materialized (
      select tracks.id, applied.field, applied.proposed_value, true as named
      from applied
      join scope_tracks tracks on tracks.id = applied.local_track_id and tracks.album_key = applied.album_key
      where applied.field in ('title', 'artist', 'track_number')
      union all
      select tracks.id, applied.field, applied.proposed_value, false
      from applied
      join scope_tracks tracks on tracks.album_key = applied.album_key and tracks.disc_number = applied.disc_number
       and tracks.track_number = applied.track_number
      where applied.local_track_id is null and applied.field in ('title', 'artist', 'track_number')
    ), placed_values as (
      select id,
             coalesce(max(proposed_value) filter (where field = 'title' and named),
                      max(proposed_value) filter (where field = 'title')) as title,
             coalesce(max(proposed_value) filter (where field = 'artist' and named),
                      max(proposed_value) filter (where field = 'artist')) as artist,
             coalesce(max(number) filter (where named), max(number)) as track_number
      from song_values
      cross join lateral (select case when field = 'track_number' and proposed_value ~ '^0*[1-9][0-9]{{0,3}}$'
                                      then proposed_value::integer end as number) numbered
      group by id
    ), track_values as (
      select tracks.id, tracks.album_key, placed.title, coalesce(placed.artist, max(renamed.proposed_value)) as artist,
             placed.track_number
      from scope_tracks tracks
      left join placed_values placed on placed.id = tracks.id
      left join applied renamed
        on renamed.album_key = tracks.album_key and renamed.kind = 'artist_rename' and renamed.field = 'album_artist'
       and lower(tracks.artist_name) = lower(renamed.current_value)
      group by tracks.id, tracks.album_key, placed.title, placed.artist, placed.track_number
    ), tracks_changing as materialized (
      select track_values.*
      from track_values
      join scope_tracks on scope_tracks.id = track_values.id
      where scope_tracks.corrected_title is distinct from track_values.title
         or scope_tracks.corrected_artist is distinct from track_values.artist
         or scope_tracks.corrected_track_number is distinct from track_values.track_number
    ), tracks_changed as (
      update library.local_tracks tracks
      set corrected_title = track_values.title, corrected_artist = track_values.artist,
          corrected_track_number = track_values.track_number
      from tracks_changing track_values
      where tracks.id = any(array(select id from tracks_changing)) and tracks.id = track_values.id
      returning track_values.album_key
    )
    select changed.album_key, exists (select from applied folder where folder.album_key = changed.album_key
                                      and folder.kind = '{ALBUM_FOLDER_KIND}') as disc_folders
    from (select album_key from albums_changed union select album_key from tracks_changed) changed;
"""

# Whether the library holds another edition of the given albums and of those they may be an edition of (0766), found
# by key through the database's own rule. Returns the albums whose flag changed.
_OTHER_EDITIONS_SQL = """
    with scope as (
      select unnest(%(album_ids)s::bigint[]) as id
      union
      select partner.id
      from library.local_albums albums
      left join library.local_album_musicbrainz_releases decision
        on decision.library_id = albums.library_id and decision.album_key = albums.album_key
       and decision.state = 'release'
      cross join lateral library.local_album_edition_partners(
        albums.library_id, albums.id, albums.artist_id, albums.title, decision.release_group_mbid) partner(id)
      where albums.id = any(%(album_ids)s::bigint[])
    ), judged as materialized (
      select id, library.local_album_has_other_edition(id) as held from scope
    )
    update library.local_albums albums
    set other_local_edition = judged.held
    from judged
    where albums.id = any(array(select id from scope)) and albums.id = judged.id
      and albums.other_local_edition is distinct from judged.held
    returning albums.album_key;
"""

# With the settings, the library's open refresh of every compared album (0456), by key on its partial index, and how
# far the measuring of one-file albums is (0466).
_SETTINGS_SQL = _active_library_cte() + """
    select coalesce(settings.auto_submit_bulks, false) as auto_submit_bulks, settings.changed_at,
           refresh.checked_albums as refresh_checked, refresh.total_albums as refresh_total,
           """ + FLAT_READY_SQL + """ as flat_ready, """ + edits_queue_states.READY_SQL + """ as states_ready,
           """ + _WRITES_AUTOMATIC_SQL + """ as writes_automatic,
           measuring.checked as measuring_checked, measuring.total as measuring_total,
           deciding.action as deciding_action, deciding.checked_changes as deciding_checked,
           deciding.total_changes as deciding_total,
           -- The newest change stored, by the primary key's end.
           (select newest.id from library.local_album_musicbrainz_correction_rows newest
            order by newest.id desc limit 1) as newest_row_id,
           -- The library's "Convert rare lossless formats to", as a conversion's row names it.
           (select chosen.settings_payload ->> 'rare_lossless_format' from library.library_root_settings chosen
            where chosen.library_id = active_library.library_id) as rare_lossless_format
    from active_library
    left join ops.musicbrainz_correction_settings settings on settings.library_id = active_library.library_id
    left join lateral (
      select run.checked_albums, run.total_albums from library.musicbrainz_correction_refresh_runs run
      where run.library_id = active_library.library_id and run.completed_at is null order by run.id limit 1
    ) refresh on true
    -- Approve all or Undo all while it runs (0930), by its index of open runs.
    left join library.musicbrainz_correction_decision_runs deciding
      on deciding.library_id = active_library.library_id and deciding.completed_at is null""" + MEASURING_PROGRESS_SQL + ";\n"
# A repeated save of the same value keeps the hour it counts from.
_SAVE_SETTINGS_SQL = _active_library_cte() + """
    , saved as (
      insert into ops.musicbrainz_correction_settings (library_id, auto_submit_bulks, changed_at,
                                                       changed_by_account_id)
      select library_id, %(auto_submit_bulks)s, %(observed_at)s, %(account_id)s from active_library
      on conflict (library_id) do update
      set auto_submit_bulks = excluded.auto_submit_bulks, changed_at = excluded.changed_at,
          changed_by_account_id = excluded.changed_by_account_id
      where ops.musicbrainz_correction_settings.auto_submit_bulks <> excluded.auto_submit_bulks
      returning auto_submit_bulks, changed_at
    )
    select auto_submit_bulks, changed_at from saved;
"""


# The folder a user named for a found track, kept only while the track has its folder row (field 'folder'). One
# keyed statement: the row's check, then the upsert or the delete.
_SAVE_MOVE_TARGET_SQL = _active_library_cte() + """
    , owned as (
      select correction.library_id, correction.album_key, correction.local_track_id,
             case when correction.kind = 'album_folder' then '.' else %(folder_name)s::text end as folder_name
      from library.local_album_musicbrainz_correction_rows correction
      join active_library on active_library.library_id = correction.library_id
      where correction.album_key = %(album_key)s and correction.field = 'folder'
        and correction.local_track_id = %(local_track_id)s
      limit 1
    ), saved as (
      insert into library.local_album_musicbrainz_move_targets as target (
        library_id, album_key, local_track_id, parent_path, folder_name, folder_name_custom, saved_by_account_id,
        saved_at)
      select library_id, album_key, local_track_id, %(parent_path)s, folder_name, %(folder_name_custom)s,
             %(account_id)s, %(observed_at)s
      from owned where %(parent_path)s <> ''
      on conflict (library_id, album_key, local_track_id) do update
      set parent_path = excluded.parent_path, folder_name = excluded.folder_name,
          folder_name_custom = excluded.folder_name_custom, saved_by_account_id = excluded.saved_by_account_id,
          saved_at = excluded.saved_at
      returning 1
    ), cleared as (
      delete from library.local_album_musicbrainz_move_targets target
      using owned
      where %(parent_path)s = '' and target.library_id = owned.library_id and target.album_key = owned.album_key
        and target.local_track_id = owned.local_track_id
      returning 1
    )
    select exists (select 1 from owned) as found;
"""


def _json(value: object) -> object:
    return json.loads(value) if isinstance(value, str) else value


def discogs_titles(tracks: list[Mapping[str, object]], pairing: list[Mapping[str, object]]) -> dict[tuple, str]:
    """An album's Discogs titles by local place, for an album compared against MusicBrainz that a Discogs release
    also matched (G8): each paired local track's Discogs track, by its disc and place on that disc."""
    placed: dict[tuple[int, int], str] = {}
    places: dict[int, int] = {}
    for track in tracks:
        disc = int(track.get("disc") or 1)
        places[disc] = places.get(disc, 0) + 1
        placed[(disc, places[disc])] = str(track.get("title") or "")
    return {(int(entry.get("disc_number") or 1), int(entry["track_number"])): title
            for entry in pairing if entry.get("track_number") is not None and entry.get("release_position") is not None
            and (title := placed.get((int(entry.get("release_disc") or 1), int(entry["release_position"]))))}


def _under_own_titles(remote: Mapping[str, object], tracks: list[Mapping[str, object]],
                      pairing: list[Mapping[str, object]]) -> dict[str, object]:
    """A Discogs release whose titles are of another language, each track under the title of the file its match pairs
    with it: it names no title, and the titles say nothing against its other values."""
    titles = {(int(track.get("disc_number") or 1), int(track.get("track_number") or 0)): track.get("title")
              for track in tracks}
    own = {(int(entry.get("release_disc") or 1), int(entry["release_position"])): titles.get(
        (int(entry.get("disc_number") or 1), int(entry.get("track_number") or 0)))
        for entry in pairing if entry.get("release_position") is not None}
    return {**remote, "release_title": None, "media": [{**medium, "tracks": [
        {**track, "title": own.get((medium["position"], track["position"])) or ""} for track in medium["tracks"]]}
        for medium in remote["media"]]}


def _named_artist(row: Mapping[str, object]) -> object:
    """The album artist's MusicBrainz artist, if it is the one the tag names: one found by its albums alone
    (``artist_names``) is only where one of its names is the tag's."""
    names, tag = _json(row.get("artist_names")), name_keys(row.get("artist_name"))
    return row.get("artist_mbid") if names is None or any(name_keys(name) & tag for name in names) else None


def compare_stored_album(row: Mapping[str, object], exceptions: Mapping[tuple, str] | None = None,
                         approved: frozenset[tuple] | set[tuple] = frozenset()) -> dict[str, object]:
    """Compare one album as the compare query returns it, with its Tag exceptions and approved
    changes: a release group match by its year alone, a Discogs release as a MusicBrainz one. Either
    release's credits are read collapsed. ``remote_update_reasons`` name what the source should fix: a credit
    repeating an artist, and (MusicBrainz only) a suite's parts numbered bare. An album with no release is compared for
    its artist's rename and the release its songs' sound suggests alone."""
    rename = {"from": row["rename_from"], "to": row["rename_to"]} if row.get("rename_to") else None
    sound = row.get("sound_release")
    if row.get("discogs_release_id") is None and (row.get("state") == "release_group"
                                                  or ((rename or sound) and row.get("state") is None)):
        # Against no release, only the rename reads the tracks: each one still under the old name.
        return {**compare_album({"proposals": [proposal for proposal in _json(row.get("proposals")) or []
                                               if proposal.get("field") == "year"], "exceptions": exceptions,
                                 "approved": approved, "artist_name": row.get("artist_name"),
                                 "group_known": row.get("state") == "release_group", "sound_release": sound,
                                 "artist_rename": rename and {**rename, "tracks": _json(row.get("tracks")) or []}}),
                "remote_update_reasons": []}
    if row.get("discogs_release_id") is not None:
        remote = discogs_remote({"title": row.get("discogs_title"), "tracks": _json(row.get("discogs_tracks")),
                                 "artists": _json(row.get("discogs_artists"))})
        disc, paired = row.get("discogs_disc_position"), _json(row.get("discogs_track_pairing")) or []
        if row.get("discogs_translated"):
            remote = _under_own_titles(remote, _json(row.get("tracks")) or [], paired)
        # A release group's original year still holds (the matcher's own year proposal).
        local = {"pairing": discogs_pairing(_json(row.get("tracks")) or [], remote["media"]),
                 "group_known": row.get("state") == "release_group",
                 "other_discs_local": bool(row.get("other_discogs_discs_local")),
                 "proposals": [proposal for proposal in _json(row.get("proposals")) or []
                               if proposal.get("field") == "year"]}
        if disc and paired:
            # One disc of a larger release, a box set say: compared with that disc by the pairing its lookup stored. The
            # box set's title and artist are not certainly the disc's, so the album's own fields wait for approval.
            local |= {"disc_position": disc, "pairing_entries": paired, "certain_match": False,
                      "pairing": parse_track_pairing({"match_quality": row.get("discogs_match_quality"),
                                                      "track_pairing": paired})}
    else:
        remote = {"release_title": row.get("release_title"), "release_credit_parts": _json(row.get("artist_credit")),
                  "release_group_title": row.get("release_group_title"), "media": _json(row.get("media"))}
        discs = _json(row.get("joined_discs")) or []
        local = {"artist_chosen": bool(row.get("artist_chosen")),
                 "disc_position": row.get("disc_position"), "other_discs_local": bool(row.get("other_discs_local")),
                 "edition_titles": _json(row.get("edition_titles")) or [],
                 "joined_discs": discs,
                 "pairing": parse_track_pairing(row),
                 # The matcher's own certainty decides the album's fields: a release it holds back on has a tier.
                 "certain_match": row.get("state") == "release" and row.get("certainty_tier") is None,
                 # Held back for another artist ("owner_check"), it proves no song.
                 "partial_match": ("closest" if row.get("closest_edition") else "partial")
                 if row.get("state") == "release" and row.get("certainty_tier") == "cautious" else None,
                 "pairing_entries": [*(_json(row.get("track_pairing")) or []),
                                     *(entry for disc in discs for entry in disc.get("pairing") or [])],
                 "discogs_titles": discogs_titles(_json(row.get("richer_discogs_tracks")) or [],
                                                  _json(row.get("richer_discogs_pairing")) or []),
                 "proposals": _json(row.get("proposals")) or [], "bonus_discs": _json(row.get("bonus_discs")) or [],
                 "bonus_disc_waiting": bool(row.get("bonus_disc_waiting")),
                 "beside_main_album": bool(row.get("beside_main_album"))}
    release = collapsed_release(remote["release_credit_parts"], remote["media"])
    tracks = _json(row.get("tracks")) or []
    mark_foreign_folders(tracks)
    mark_other_albums_folders(tracks, _json(row.get("foreign_folders")) or [], (
        remote.get("release_title"), remote.get("release_group_title")), title=row.get("title"))
    compared = compare_album({
        **remote, **release, **local, "title": row.get("title"), "edition": row.get("edition"), "artist_name": row.get("artist_name"),
        "year": row.get("shown_year"), "shown_title": row.get("shown_title"),
        "artist_mbid": _named_artist(row),
        "release_credit": credited_album_artist(release["release_credit_parts"]) or None,
        "tracks": tracks, "exceptions": exceptions, "approved": approved,
        "artist_rename": rename, "sound_release": sound, "one_file": _json(row.get("one_file")),
        "several_files": file_parts(_json(row.get("file_runs")), remote["media"]),
        "written_cues": _json(row.get("written_cues")) or []})
    if row.get("discogs_translated"):
        # Nor a title of the files' own words, tidied or read from a file's name: the source knows none of them. Titles
        # that agree by ``_under_own_titles`` alone prove no perfect match: another artist waits for approval.
        compared["rows"] = [{**change, "mode": "review"} if change["kind"] in PERFECT_MATCH_AUTO_KINDS else change
                            for change in compared["rows"] if change["field"] not in ("album", "title")]
    reasons = ["credit_repeats_artist"] if release["credit_repeats_artist"] else []
    if row.get("discogs_release_id") is None and numbers_parts_bare(remote["media"]):
        reasons.append("part_number_style")
    return {**compared, "remote_update_reasons": reasons}


# The rows that move a joined disc's folder, with the title and year their albums show.
_DISC_FOLDERS_SQL = _active_library_cte() + f"""
    select correction.id, correction.library_id, correction.album_key, correction.field, correction.disc_number,
           correction.track_number, correction.current_value, correction.proposed_value, correction.search_text,
           correction.kind, coalesce(albums.corrected_title, albums.title) as shown_title,
           coalesce(albums.corrected_release_year, albums.release_year) as shown_year
    from active_library
    join library.local_albums albums
      on albums.library_id = active_library.library_id and albums.album_key = any(%(album_keys)s::text[])
    join library.local_album_musicbrainz_correction_rows correction
      on correction.library_id = albums.library_id and correction.album_key = albums.album_key
    where correction.kind = '{ALBUM_FOLDER_KIND}'
"""
_RENAME_DISC_FOLDERS_SQL = """
    update library.local_album_musicbrainz_correction_rows correction
    set proposed_value = named.proposed_value, search_text = named.search_text
    from jsonb_to_recordset(%(rows)s::jsonb) as named(id bigint, proposed_value text, search_text text)
    where correction.id = named.id
"""


def _move_decisions(connection: Any, library_id: int, moved: list[dict[str, object]]) -> None:
    """Put the stored answers of the ``moved`` changes at their new place or name."""
    for take, put in _MOVED if moved else ():
        stored = [_json(_row_mapping(row)["stored"]) for row in connection.execute(take, {
            "moved": json.dumps(moved), "library_id": library_id,
            "album_keys": sorted({change["album_key"] for change in moved})}).fetchall()]
        if stored:
            connection.execute(put, {"stored": json.dumps(stored)})


def _name_disc_folders(connection: Any, album_keys: list[str]) -> None:
    """The given albums' joined discs are proposed a folder under the title and year the album shows now. What the user
    answered for a disc's folder, and the folder they named for it (kept by its track), stay."""
    rows, moved, library_id = [], [], None
    for row in map(_row_mapping, connection.execute(_DISC_FOLDERS_SQL, {"album_keys": album_keys}).fetchall()):
        place = disc_folder_place(row)
        name = place and f"{disc_album_folder_name(row['shown_year'], row['shown_title'])}/CD{place[1]}"
        if not name or name == row["proposed_value"]:
            continue
        library_id = row["library_id"]
        rows.append({"id": row["id"], "proposed_value": name, "search_text": row["search_text"] and search_text_renamed(
            row["search_text"], row["proposed_value"], name)})
        moved.append(renamed_folder(row, name))
    if rows:
        connection.execute(_RENAME_DISC_FOLDERS_SQL, {"rows": json.dumps(rows)})
        _move_decisions(connection, library_id, moved)


def _as_named_now(connection: Any, album_key: str, rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """The ``rows`` a write tried, a joined disc's folder by the name its row has now: the album's title may have been
    decided meanwhile."""
    from music_app.services.musicbrainz_corrections_write import row_identity

    if not any(disc_folder_place({**row, "kind": ALBUM_FOLDER_KIND}) for row in rows if row["field"] == "folder"):
        return rows
    now = {row_identity(row): row["proposed_value"] for row in map(_row_mapping, connection.execute(
        _DISC_FOLDERS_SQL, {"album_keys": [album_key]}).fetchall()) if disc_folder_place(row)}
    return [{**row, "proposed_value": now.get(row_identity(row), row["proposed_value"])} for row in rows]


# The shown rows of one album by its row id, for album details, and its album artist's row shown or not: one that is
# not keeps the release's credit, the same name, from being shown in its place.
_DISPLAYED_SQL = f"(correction.field = 'album_artist' or {_SHOWN_SQL})"
_DISPLAY_ROWS_SQL = f"""
    select correction.field, correction.disc_number, correction.track_number, correction.proposed_value,
           {_SHOWN_SQL} as shown,
           (select named.track_key from library.local_tracks named where named.id = correction.local_track_id)
             as track_key
    from library.local_albums album
    join library.local_album_musicbrainz_correction_rows correction
      on correction.library_id = album.library_id and correction.album_key = album.album_key
    where album.id = %(album_id)s and {_DISPLAYED_SQL};
"""


def shown_rows_column_sql(album: str = "album") -> str:
    """The display rows (_DISPLAY_ROWS_SQL's) of the album row ``album`` as one JSON array (null when none): a column of
    album details' own MusicBrainz statement, which adds no statement for them."""
    return f"""(
      select jsonb_agg(jsonb_build_object('field', correction.field, 'disc_number', correction.disc_number,
                                          'track_number', correction.track_number,
                                          'proposed_value', correction.proposed_value, 'shown', {_SHOWN_SQL},
                                          'track_key', (select named.track_key from library.local_tracks named
                                                        where named.id = correction.local_track_id)))
      from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id = {album}.library_id and correction.album_key = {album}.album_key
        and {_DISPLAYED_SQL})"""


def artist_not_shown_sql(album: str) -> str:
    """Whether the album row ``album`` has a changed album artist it does not show (waiting, undone or kept): its
    release's credit, the same name, is not shown then either. Read as a value, by the album's key: as an EXISTS test
    the planner may read every change of a small library once instead."""
    return f"""({album}.corrected_album_artist is null and coalesce((
      select true from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id = {album}.library_id and correction.album_key = {album}.album_key
        and correction.field = 'album_artist' limit 1), false))"""


def album_display_rows(connection: Any, *, album_id: object) -> list[dict[str, object]]:
    """The album's rows for display: each shown one, and its album artist's, ``shown`` or not."""
    return [_row_mapping(row) for row in connection.execute(_DISPLAY_ROWS_SQL, {"album_id": album_id}).fetchall()]


def _hand_over_sheets(connection: Any, album_ids: list[int]) -> None:
    """After a refresh's commit: its albums with a CUE sheet row go to the writer, which writes the sheet once their
    songs can be placed (one_file_sheet_requests). A new decision (a rematch, a release the user picked) reaches the
    rows here, its levels already measured. Never fails the refresh."""
    from music_app.services.one_file_sheet_requests import request_sheets

    try:
        with _transaction(connection):  # A failed read leaves the connection usable for the next batch.
            keys = [str(_row_mapping(row)["album_key"])
                    for row in connection.execute(_SHEET_ROW_ALBUMS_SQL, {"album_ids": album_ids}).fetchall()]
    except Exception as error:
        _logger.warning("Albums in one file were not handed to the writer: %s.", type(error).__name__)
        return
    request_sheets(keys)


def _page_album(album: dict[str, object], sort_title: str | None) -> dict[str, object]:
    """A _KIND_PAGE_SQL row as the queue lists the album; ``sort_title`` None is the groups' own (0768): the
    album's title by its tags, lower case, at most 256 characters."""
    rows = _json(album["rows"])
    # A found track's album folder: the name the app gives it, unless the user named it.
    named = album_folder_name(album)
    for fact in ("folder_year", "folder_artist", "folder_album", "folder_edition", "folder_compilation"):
        album.pop(fact, None)
    tagged = str(album.pop("tag_title") or "").lower()[:256]
    title = tagged if sort_title is None else sort_title
    return {**album, "rows": rows, "sort_title": title,
            **({"folder_name": named} if any(row["field"] == "folder" for row in rows) else {})}


def _page_statement(queue_filter: QueueFilter | None, *, may_write: bool) -> tuple[str, dict[str, object]]:
    """The statement of a page's rows, and the values it takes beside the page's own; a filtered one adds the filter's."""
    given = {"may_write": may_write}
    return (_KIND_PAGE_SQL, given) if queue_filter is None else (_FILTERED_PAGE_SQL, {**given, **queue_filter.params})


def _connect_for_page(database_url: str) -> Any:
    """A connection for what a page shows. Decisions, comparisons and writes stay in the background pool (_connect),
    where they share four connections with matching: a page read there failed with all four in use."""
    return pooled_connection(database_url)


def _search_of(connection: Any, holding: str) -> tuple[str, dict[str, object]]:
    """How a page of the albums needing a correction is limited to those holding a text: its condition and values. A few
    albums are compared themselves; of many, those the names' indexes find."""
    if not holding:
        return "", {}
    patterns = contains_patterns(holding)
    holds = {f"holds{number}": pattern for number, pattern in enumerate(patterns)}
    if contains_indexed(holding) and int(_row_mapping(
            connection.execute(_SUMMARY_COUNT_SQL).fetchone()).get("total") or 0) > COMPARED_ALBUMS_LIMIT:
        with _transaction(connection):
            # Where it expects many names to hold the text, the planner reads the albums one by one until it has the limit.
            connection.execute("set local enable_seqscan = off")
            found = connection.execute(_holding_albums_sql(len(patterns)),
                                       {**holds, "limit": HOLDING_ALBUMS_LIMIT + 1}).fetchall()
        if len(found) <= HOLDING_ALBUMS_LIMIT:
            return _NEEDED_AMONG_SQL, {"holding_keys": sorted({str(_row_mapping(row)["album_key"]) for row in found})}
    return _needed_holds_sql(len(patterns)), holds


class MusicBrainzCorrectionsPostgresRepository:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None,
                 on_change: Callable[[tuple[str, ...]], None] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for MusicBrainz corrections.")
        self._connect = connect or _connect
        self._connect_for_page = connect or _connect_for_page
        self._on_change = on_change
        self._may_write = config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True

    def _store_derived(self, connection: Any, album_keys: list[str], library_id: int | None = None) -> tuple[str, ...]:
        """Store the given albums' groups, totals and corrected values. Returns the albums whose
        corrected values changed. ``library_id``: the library, where the transaction has resolved it already."""
        recount_albums(connection, album_keys, library_id)
        changed = self._store_shown(connection, album_keys, library_id)
        # Almost no album has a joined disc's folder: nothing is read for the others.
        if discs := [album_key for album_key, disc_folders in changed if disc_folders]:
            _name_disc_folders(connection, discs)
        return tuple(album_key for album_key, _disc_folders in changed)

    @staticmethod
    def _store_shown(connection: Any, album_keys: list[str], library_id: int | None = None) -> tuple[tuple[str, bool], ...]:
        """Store the given albums' shown values. Returns the albums whose values changed, each with whether it has a
        joined disc's folder to name."""
        return tuple(sorted((str(row["album_key"]), bool(row["disc_folders"])) for row in map(_row_mapping, connection.execute(
            _SYNC_SQL, {"album_keys": album_keys, "library_id": library_id}).fetchall())))

    def _keep_up(self, connection: Any) -> None:
        """What is due beside the marked albums (_UPKEEP_DUE_SQL)."""
        with _transaction(connection):
            due = _row_mapping(connection.execute(_UPKEEP_DUE_SQL, {"now": _utc_now()}).fetchone())
        if due["left_groups"]:
            self._remove_left_groups(connection)
        if due["left_written"]:
            self._remove_left_written(connection)
        if due["left_loose"]:
            self._mark_left_loose(connection)
        if due["loose_capitals"]:
            self._apply_loose_capitals(connection)
        if due["search_texts"]:
            self._fill_search_texts(connection)
        if due["flat_order"]:
            self._fill_flat_order(connection)
        if due["states"]:
            self._fill_states(connection)
        if any(due.values()):  # The work above moves totals, too.
            self._fold_state_counts(connection)

    def _remove_left_groups(self, connection: Any) -> None:
        """Remove the stored groups that have left the Edits Queue, a batch per transaction. No read waits for it."""
        while True:
            foreground_requests.step_aside()
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                touched = [_row_mapping(row) for row in connection.execute(
                    _REMOVE_LEFT_GROUPS_SQL, {"now": _utc_now(), "limit": LEFT_GROUPS_BATCH}).fetchall()]
                _compact_counts(connection, touched)
            if sum(row["origin"] == "removed" for row in touched) < LEFT_GROUPS_BATCH:
                return

    @staticmethod
    def _remove_left_written(connection: Any) -> None:
        """Remove the written changes that have left the Edits Queue, a batch per transaction."""
        while True:
            foreground_requests.step_aside()
            with _transaction(connection):
                removed = connection.execute(
                    _REMOVE_LEFT_WRITTEN_SQL, {"now": _utc_now(), "limit": LEFT_GROUPS_BATCH}).rowcount
            if removed < LEFT_GROUPS_BATCH:
                return

    @staticmethod
    def _mark_left_loose(connection: Any) -> None:
        """Mark the loose tracks' changes that have left the Edits Queue, a batch per transaction."""
        while True:
            foreground_requests.step_aside()
            with _transaction(connection):
                marked = write_many(connection, _MARK_LEFT_LOOSE_SQL, {"now": _utc_now(), "limit": LEFT_GROUPS_BATCH})
            if marked["written"] < LEFT_GROUPS_BATCH:
                return

    @staticmethod
    def _apply_loose_capitals(connection: Any) -> None:
        """Apply, once per library, the loose tracks' waiting changes of capitals alone, a batch per transaction."""
        with _transaction(connection):
            loose_track_capitals.open_runs(connection)
        applied: Mapping[str, object] | None = {}
        while applied is not None:
            foreground_requests.step_aside()
            with _transaction(connection):
                applied = loose_track_capitals.apply_batch(connection, now=_utc_now())

    def _fill_search_texts(self, connection: Any) -> None:
        """The one-time fill of the search texts (0774), a batch per transaction. No read waits for it."""
        while True:
            foreground_requests.step_aside()
            with _transaction(connection):
                # Counted before the lock: a user's change never waits for it.
                unopened = unopened_fills(connection)
                connection.execute(_LOCK_SQL)
                # An album whose artists' changes join (_LISTED_SQL) is grouped anew as its rows take their texts.
                if not fill_search_texts(connection, unopened=unopened, regroup=lambda keys: recount_albums(connection, keys)):
                    return

    def _fill_states(self, connection: Any) -> None:
        """The one-time fill of the queue's states (0961), a batch per transaction. No read waits for it."""
        active_library = _active_library_cte()
        while True:
            foreground_requests.step_aside()
            with _transaction(connection):
                # Counted before the lock: a user's change never waits for it.
                unopened = edits_queue_states.unopened_fill(connection, active_library=active_library)
                connection.execute(_LOCK_SQL)
                batch = edits_queue_states.next_fill_batch(connection, unopened=unopened, active_library=active_library)
                if batch is None:
                    return
                run_id, album_keys = batch
                if album_keys:
                    connection.execute(_KEEP_STEP_FAILURES_SQL, {"album_keys": album_keys})
                    edits_queue_states.join_titles(connection, album_keys)
                    recount_albums(connection, album_keys)
                edits_queue_states.move_fill_on(connection, run_id, album_keys)

    @staticmethod
    def _fold_state_counts(connection: Any) -> None:
        """One row for each of the states' totals again. No read waits for it."""
        foreground_requests.step_aside()
        with _transaction(connection):
            connection.execute(_LOCK_SQL)
            connection.execute(_FOLD_STATE_COUNTS_SQL)

    def _fill_flat_order(self, connection: Any) -> None:
        """The one-time fill of the Flat order (0950), a batch per transaction. No read waits for it."""
        while True:
            foreground_requests.step_aside()
            with _transaction(connection):
                # Counted before the lock: a user's change never waits for it.
                unopened = edits_queue_flat_order.unopened_fills(connection)
                connection.execute(_LOCK_SQL)
                if not edits_queue_flat_order.fill_flat_order(connection, unopened=unopened):
                    return

    @staticmethod
    def _mark_for_new_rules(connection: Any) -> bool:
        """Mark, once per library, the albums the newest compare rules may change. Whether any album was marked."""
        with _transaction(connection):
            if not musicbrainz_rules_refresh.libraries_due(connection):
                return False
            connection.execute(_LOCK_SQL)
            return musicbrainz_rules_refresh.mark_albums(connection) > 0

    def _changed(self, album_keys: tuple[str, ...]) -> None:
        """Search, gallery and Problematic Files caches follow the changed corrected values."""
        notify_searchable_values_changed(self._database_url, album_keys, on_change=self._on_change)

    def _decided(self, album_keys: tuple[str, ...]) -> None:
        """After a decision: the caches follow, and the background folds the states' totals the decision moved
        (_keep_up), so the filter reads one row for each total and not one for each decision since the last refresh."""
        self._changed(album_keys)
        schedule_correction_refresh(self._database_url, after_seconds=AFTER_SAVE_SECONDS, between_requests=True)

    def list_summaries(self, *, album_keys: Iterable[str] | None = None, offset: int = 0,
                       limit: int | None = None, after: tuple[str, str] | None = None,
                       holding: str = "") -> dict[str, object]:
        """The stored albums needing a correction (those of ``album_keys``, or a page in title
        order, after ``after``, the previous page's ``last``, else at ``offset``), with their counts, and how many
        albums need one in all. ``holding``: only the albums whose title or artist holds this text, and whether
        ``more`` of them follow the page."""
        with self._connect_for_page(self._database_url) as connection:
            if album_keys is None:
                after_title, after_key = after or ("", "")
                size = None if limit is None else max(1, int(limit))
                held, search = _search_of(connection, holding)
                # A search counts nothing, and a page after the first reads no totals: one album past the page says
                # whether more follow.
                one_more = bool(holding or after)
                rows = [_row_mapping(row) for row in connection.execute(_summary_page_sql(held, counted=not after), {
                    "offset": 0 if after else max(0, int(offset)), "after_title": after_title, "after_key": after_key,
                    "limit": size + 1 if size and one_more else size, **search}).fetchall()]
                follows = {"more": size is not None and len(rows) > size} if one_more else {}
                rows = rows[:size]
                places = [(row.pop("total"), row.pop("page_title"), row.pop("page_key")) for row in rows]
                total, last_title, last_key = places[-1]
                return {"items": [row for row in rows if row["album_key"] is not None],
                        **({} if total is None else {"total": int(total)}), **follows,
                        **({"last": (str(last_title), str(last_key))} if last_key is not None else {})}
            keys = sorted({str(key) for key in album_keys})
            found = {row["album_key"]: row for row in map(_row_mapping, connection.execute(
                _SUMMARIES_SQL, {"album_keys": keys}).fetchall())} if keys else {}
            total = int(_row_mapping(connection.execute(_SUMMARY_COUNT_SQL).fetchone()).get("total") or 0)
        return {"items": [found[key] for key in keys if key in found], "total": total}

    def matcher_notice(self) -> dict[str, object] | None:
        """The notification for changes waiting for approval: when it was raised and how many albums need a
        correction, or None once dismissed or when none does."""
        with self._connect_for_page(self._database_url) as connection:
            return _row_mapping(connection.execute(_NOTICE_SQL).fetchone()) or None

    def dismiss_matcher_notice(self, *, observed_at: datetime) -> bool:
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                return connection.execute(_DISMISS_NOTICE_SQL, {"now": _aware_utc(observed_at)}).fetchone() is not None

    def album_rows(self, *, album_key: str) -> list[dict[str, object]]:
        with self._connect_for_page(self._database_url) as connection:
            return [_row_mapping(row) for row in connection.execute(
                _ALBUM_ROWS_SQL, {"album_key": str(album_key), "may_write": self._may_write}).fetchall()]

    def save_move_target(self, *, album_key: str, local_track_id: int, parent_path: str, folder_name: str,
                         folder_name_custom: bool, actor_account_id: int | None, observed_at: datetime) -> bool:
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                return bool(_row_mapping(connection.execute(_SAVE_MOVE_TARGET_SQL, {
                    "album_key": str(album_key), "local_track_id": int(local_track_id),
                    "parent_path": str(parent_path), "folder_name": str(folder_name),
                    "folder_name_custom": bool(folder_name_custom), "account_id": actor_account_id,
                    "observed_at": _aware_utc(observed_at)}).fetchone()).get("found"))

    def kinds(self, *, sections: tuple[str, ...]) -> tuple[dict[str, list[dict[str, object]]], int]:
        """Each section's groups with their album and row counts, and how many rows Write to files writes: the
        approved ones, and with "Write in tags" those applied automatically. Of two sections the applied one's groups
        say how many of their albums also wait for approval (``in_both``), once every album is stored so (0986)."""
        both = edits_queue_both_sections.BOTH
        asked = [*sections, both] if len(sections) > 1 else [*sections]
        with self._connect_for_page(self._database_url) as connection:
            counted = [_row_mapping(row) for row in connection.execute(
                _KIND_COUNTS_SQL, {"sections": asked, "may_write": self._may_write, "now": _utc_now()}).fetchall()]
        in_both = {row["kind"]: {"in_both": row["albums"]} for row in counted if row["section"] == both}
        return ({section: [{**{field: row[field] for field in ("kind", "albums", "rows")},
                            **(in_both.get(row["kind"], {}) if section == "applied" else {})} for row in counted
                           if row["section"] == section] for section in sections},
                sum(int(row["rows"]) for row in counted if row["section"] == WRITE_SECTION))

    def rows_to_write(self) -> int:
        """How many changes Write to files writes now, of the albums and of the loose tracks: one read."""
        with self._connect_for_page(self._database_url) as connection:
            row = connection.execute(_ROWS_TO_WRITE_SQL, {"may_write": self._may_write, "now": _utc_now()}).fetchone()
        return int(_row_mapping(row)["rows"]) if row is not None else 0

    def states_ready(self) -> tuple[bool, bool]:
        """Whether the queue may be read by state (0961's fill is complete), and whether Write to files also writes the
        changes applied by themselves."""
        with self._connect_for_page(self._database_url) as connection:
            row = connection.execute(_STATES_READY_SQL, {"may_write": self._may_write}).fetchone()
        return (bool(_row_mapping(row)["ready"]), bool(_row_mapping(row)["automatic"])) if row is not None else (False, False)

    def state_counts(self) -> list[dict[str, object]]:
        """How many changes stand in each stored state, by kind (``rows``), and how many that left the queue Write to
        files still writes (``left_rows``)."""
        with self._connect_for_page(self._database_url) as connection:
            return [_row_mapping(row) for row in connection.execute(_STATE_COUNTS_SQL, {
                "states": [*edits_queue_states.STORED_STATES, *edits_queue_states.LEFT_SECTIONS],
                "now": _utc_now()}).fetchall()]

    def kind_pages(self, *, section: str, kinds: list[str], after: tuple[str, str] | None, limit: int,
                   rows: int, through: str | None = None,
                   queue_filter: QueueFilter | None = None) -> dict[str, dict[str, object]]:
        """Each group's next page in title order, after ``after`` (sort_title, album_key): at most ``limit``
        albums, ending at about ``rows`` rows; ``more`` when albums follow; ``reached`` unless the group's album
        ``through`` sorts after the page. Read together, in two statements. With ``queue_filter``, only its changes."""
        after_title, after_key = after or ("", "")
        limit = max(1, int(limit))
        params = {"section": section, "kinds": list(kinds), "after_title": after_title, "after_key": after_key,
                  "limit": limit + 1, "rows": max(1, int(rows)), "through": through, "now": _utc_now()}
        statement = _KIND_PAGE_ALBUMS_SQL
        if queue_filter is not None:
            statement = _FILTERED_PAGE_ALBUMS_SQL
            params |= {**queue_filter.params, "stored": queue_filter.stored(section)}
        with self._connect_for_page(self._database_url) as connection:
            listed = [_row_mapping(row) for row in connection.execute(statement, params).fetchall()]
            return self._pages_of(connection, listed, section=section, kinds=kinds, limit=limit, now=params["now"],
                                  queue_filter=queue_filter)

    def search(self, *, sections: Iterable[str], patterns: list[str], limit: int,
               queue_filter: QueueFilter | None = None) -> tuple[list[dict[str, object]], bool]:
        """The changes of the active library that hold every pattern (search_patterns), as albums by
        ``section`` and ``kind`` with only those rows (each with the ``sort_title`` its page sorts by); and whether
        more than ``limit`` changes match, so that this is only a part. Two statements, each by index. With
        ``queue_filter``, only its own: found among the first SEARCH_EXAMINED_LIMIT matches, and a part where more
        matched than that."""
        with self._connect_for_page(self._database_url) as connection:
            words = {f"word{number}": pattern for number, pattern in enumerate(patterns)}
            statement, wanted = _page_statement(queue_filter, may_write=self._may_write)
            found = [_row_mapping(row) for row in connection.execute(*((
                _search_albums_sql(len(patterns)), {**words, "limit": int(limit) + 1}) if queue_filter is None else (
                _filtered_search_albums_sql(len(patterns)), {
                    **words, **wanted, "limit": int(limit) + 1, "examined": SEARCH_EXAMINED_LIMIT,
                    "now": _utc_now()}))).fetchall()]
            cut = any(row.get("cut") for row in found)
            found = [row for row in found if row["album_key"] is not None]
            keys = sorted({str(row["album_key"]) for row in found})
            albums = [_page_album(album, None) for row in (connection.execute(
                statement, {
                    "sections": list(sections), "kinds": wanted.get("state_kinds"), "now": _utc_now(),
                    "patterns": list(patterns), "album_keys": keys, **wanted}).fetchall() if keys else ())
                      for album in _kind_albums(_row_mapping(row))]
            self._add_move_homes(connection, albums)
        partial = cut or any(
            sum(1 for row in found if row["origin"] == origin) > int(limit) for origin in ("rows", "files"))
        return albums, partial

    def _add_move_homes(self, connection: Any, albums: Iterable[Mapping[str, object]]) -> None:
        """Each listed row of files outside their album folder names that folder's path (``move_home``) and, by a name
        that tells the two apart, the folder they leave (``move_from``), found from the files as Write to files finds
        them: one read of those albums' files by key, none for other rows."""
        from music_app.services.disc_folder_moves import disc_folder_plans
        from music_app.services.musicbrainz_correction_kinds import folder_base_name
        from music_app.services.musicbrainz_corrections_write import (
            album_folder_members, folder_row_ends, with_folders)

        rows = [(str(album["album_key"]), row) for album in albums for row in album["rows"]
                if row["kind"] == ALBUM_FOLDER_KIND]
        if not rows:
            return
        files: dict[str, list[dict[str, object]]] = {}
        for track in connection.execute(_ALBUM_FOLDER_FILES_SQL, {"album_keys": sorted({key for key, _row in rows})}).fetchall():
            track = _row_mapping(track)
            files.setdefault(str(track["album_key"]), []).append(track)
        members = {key: album_folder_members(with_folders(tracks)) for key, tracks in files.items()}
        # A joined disc's folder: the folder that is to hold its album folder, and the folder it leaves.
        discs = {id(plan["row"]): plan for key in files for plan in disc_folder_plans(
            {"rows": [row for row_key, row in rows if row_key == key], "tracks": files[key]})}
        for key, row in rows:
            if disc_folder_place(row):
                if plan := discs.get(id(row)):
                    row["move_home"] = plan["home"] or None
                    row["move_from"] = folder_base_name(plan["source"])
                continue
            outside, home = folder_row_ends(row, members.get(key, {}))
            row["move_home"] = home
            if outside is not None and home is not None:
                row["move_from"] = told_apart(outside, home)[0]

    def _pages_of(self, connection: Any, listed: list[Mapping[str, object]], *, section: str, kinds: list[str],
                  limit: int, now: datetime, queue_filter: QueueFilter | None = None) -> dict[str, dict[str, object]]:
        """``listed`` albums as pages by kind: the kept ones' rows in one read by their keys."""
        kept = [entry for entry in listed if entry["kept"]]
        statement, wanted = _page_statement(queue_filter, may_write=self._may_write)
        albums = {(album["kind"], album["album_key"]): album for row in (connection.execute(
            statement, {"sections": [section], "kinds": list(kinds), "now": now, "patterns": None, **wanted,
                        "album_keys": sorted({entry["album_key"] for entry in kept})}).fetchall() if kept else ())
                  for album in _kind_albums(_row_mapping(row))}
        self._add_move_homes(connection, albums.values())
        pages = {kind: {"albums": [], "more": False, "reached": True} for kind in kinds}
        for entry in listed:
            page = pages[entry["kind"]]
            if not entry["kept"] or len(page["albums"]) == limit:
                page["more"] = True
                continue
            page["reached"] = not entry["before_through"]
            album = albums.get((entry["kind"], entry["album_key"]))
            if album is not None:
                album.pop("section")
                page["albums"].append(_page_album(album, entry["sort_title"]))
        for page in pages.values():
            page["reached"] = page["reached"] or not page["more"]
        return pages

    def write_albums(self, *, after: tuple[str, str] | None, limit: int) -> list[dict[str, object]]:
        """The next albums with rows Write to files writes (see ``kinds``), in title order, after ``after``
        (sort_title, key)."""
        after_title, after_key = after or ("", "")
        with self._connect(self._database_url) as connection:
            return [_row_mapping(row) for row in connection.execute(_WRITE_ALBUMS_SQL, {
                "after_title": after_title, "after_key": after_key, "limit": max(1, int(limit)),
                "may_write": self._may_write}).fetchall()]

    def one_file_sheet_albums(self, *, after: str, limit: int) -> list[str]:
        """The next albums of the active library with a CUE sheet row, by key after ``after``: a page of 0198's kind
        index, for the writer's catch-up."""
        with self._connect(self._database_url) as connection:
            return [str(_row_mapping(row)["album_key"]) for row in connection.execute(_SHEET_ALBUMS_SQL, {
                "after": str(after), "limit": max(1, int(limit))}).fetchall()]

    def sheet_catch_up(self) -> str | None:
        """Where the catch-up of the active library stopped (an album key), None when no pass is under way."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_SHEET_CATCH_UP_SQL).fetchone()
        return str(_row_mapping(row)["after_album_key"]) if row is not None and _row_mapping(row)["after_album_key"] \
            else None

    def save_sheet_catch_up(self, *, after: str | None, observed_at: datetime) -> None:
        """Keep how far the catch-up got (None: it reached the end)."""
        with self._connect(self._database_url) as connection:
            connection.execute(_SAVE_SHEET_CATCH_UP_SQL, {"after": after, "observed_at": observed_at})

    def album_write(self, *, album_key: str, picked: bool = False) -> dict[str, object]:
        """One album's rows to write (see ``kinds``; with ``picked`` every row the user may pick, and a CUE sheet row
        still waiting) and its compared tracks with their files, read together. A track of a joined disc with a name of
        its own, by which Album Details heads it, is marked ``named_disc``."""
        from music_app.services.album_bonus_joins import joined_disc_name

        with self._connect(self._database_url) as connection:
            rows = [_row_mapping(row) for row in connection.execute(
                _ALBUM_WRITE_ROWS_SQL, {"album_keys": [str(album_key)], "picked": bool(picked),
                                        "may_write": self._may_write}).fetchall()]
            files = [_row_mapping(row) for row in connection.execute(
                _ALBUM_WRITE_FILES_SQL, {"album_key": str(album_key)}).fetchall()] if rows else []
        for track in files:
            disc = _json(track.pop("joined_disc", None))
            track["named_disc"] = bool(disc and joined_disc_name(disc))
        first = rows[0] if rows else {}
        return {"library_id": first.get("library_id"), "album_id": first.get("album_id"),
                "album_title": first.get("album_title"), "artist_name": first.get("artist_name"), "rows": rows,
                "edition": first.get("album_edition"), "year": first.get("album_year"), "tracks": files}

    def other_edition_holds(self, *, album_key: str, title: str, edition: str, year: int | None) -> bool:
        """Whether another album, matched to another release, already has this title, edition and year (see
        ``_OTHER_EDITION_SQL``)."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_OTHER_EDITION_SQL, {
                "album_key": str(album_key), "title": title, "edition": edition, "year": year}).fetchone()
        return bool(_row_mapping(row)["taken"])

    def one_file_plan(self, *, library_id: int | None, album_key: str, part: int = 0) -> dict[str, object] | None:
        """What the album's CUE sheet and split need (musicbrainz_one_file_steps), or None without its file. With no
        ``library_id``, the album of the active library. ``part`` names one file of an album held as several (its
        rows' track number): its plan holds that file and its run of the release's tracks."""
        from music_app.services.musicbrainz_correction_kinds import credited_album_artist
        from music_app.services.musicbrainz_one_file import release_tracks, run_tracks

        with self._connect(self._database_url) as connection:
            row = connection.execute(_ONE_FILE_PLAN_SQL, {"library_id": library_id, "album_key": str(album_key),
                                                          "part": int(part)}).fetchone()
        found = _row_mapping(row) if row is not None else None
        if not found or not found.get("path"):
            return None
        if found.get("discogs_tracks") is not None and found.get("media") is None:
            remote = discogs_remote({"title": found.get("discogs_title"), "tracks": _json(found["discogs_tracks"]),
                                     "artists": _json(found.get("discogs_artists"))})
            found = {**found, "album_title": remote["release_title"], "media": remote["media"],
                     "artist_credit": remote["release_credit_parts"]}
        tracks = release_tracks(_json(found.get("media")))
        if part:
            run = _json(found.get("file_run"))
            tracks = run_tracks(tracks, run) if isinstance(run, Mapping) else []
            if not tracks:
                return None
        written = {"cue_path": found["written_cue_path"], "content": bytes(found["written_content"]),
                   "tracks": _json(found["written_tracks"])} if found.get("written_cue_path") else None
        return {**{key: found[key] for key in ("library_id", "album_key", "album_id", "path", "duration_seconds",
                                               "root_path",
                                               "root_id", "album_title", "year", "release_mbid",
                                               "release_group_mbid")},
                # The format a converted file's parts are made in: its approval's, else the library's choice.
                "format": found.get("approved_format") or found.get("setting_format"),
                "approved": {key: found.get(key) for key in ("approved_starts", "file_size_bytes", "file_mtime_ns")}
                if found.get("file_size_bytes") is not None else None,
                "album_artist": credited_album_artist(list(_json(found.get("artist_credit")) or [])),
                "part": int(part), "tracks": tracks, "written": written}

    def conversion_plan(self, *, library_id: int | None, album_key: str) -> dict[str, object] | None:
        """What a file-by-file conversion of the album reads, or None without the album: its songs' own files in
        album order ({track_id, path, duration_seconds}; with no ``library_id``, the active library's album) and
        ``format``, its approval's or else the library's choice."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_CONVERSION_PLAN_SQL, {"library_id": library_id,
                                                            "album_key": str(album_key)}).fetchone()
        found = _row_mapping(row) if row is not None else None
        if not found:
            return None
        return {"library_id": int(found["library_id"]), "album_key": str(found["album_key"]),
                "album_id": int(found["album_id"]),
                "format": found.get("approved_format") or found.get("setting_format"),
                "files": list(_json(found.get("files")) or [])}

    def album_songs(self, *, library_id: int | None, album_key: str) -> list[dict[str, object]]:
        """The songs of an album held in one file or in a few long files, in the release's order, as
        ``musicbrainz_one_file.plan_songs`` gives them, each with its file's ``part`` (0 for the album's one file).
        Empty for any other album. Keyed: one statement for how the album is held, then one plan per file."""
        from music_app.services.musicbrainz_one_file import plan_songs

        with self._connect(self._database_url) as connection:
            held = _row_mapping(connection.execute(
                _HELD_AS_SQL, {"library_id": library_id, "album_key": str(album_key)}).fetchone())
        if not held:
            return []
        parts = [0] if held.get("one_file") else list(range(1, min(int(held.get("parts") or 0), _MOST_PARTS) + 1))
        songs: list[dict[str, object]] = []
        for part in parts:
            plan = self.one_file_plan(library_id=library_id, album_key=album_key, part=part)
            if plan is None:
                return []  # A file of the album is gone: its songs are not known whole.
            songs.extend({**song, "part": part} for song in plan_songs(plan))
        return songs

    def bonus_disc_item(self, *, album_key: str, bonus_key: str, value: str) -> dict[str, object] | None:
        """The bonus-disc item of ``album_key`` for ``bonus_key`` (its row's proposed ``value``), as
        musicbrainz_bonus_disc_apply takes it: both albums with their tracks' files, the main album's tags its
        bonus disc takes, and the edition's media. None when the pair no longer holds."""
        with self._connect(self._database_url) as connection:
            row = _row_mapping(connection.execute(_BONUS_DISC_ITEM_SQL, {
                "album_key": str(album_key), "bonus_key": str(bonus_key), "value": str(value)}).fetchone())
        if not row:
            return None
        main_tracks, bonus_tracks = _json(row["main_tracks"]) or [], _json(row["bonus_tracks"]) or []
        entry = next((track["file_entry"] for track in main_tracks if track.get("file_entry")), None) or {}
        genre = str(entry.get("genre") or "").strip()

        def album(title, tracks, **tags):
            path = next((str(track["path"]) for track in tracks if track.get("path")), "")
            return {"title": str(title), "folder": (ntpath if "\\" in path else posixpath).dirname(path),
                    "tracks": [{"track_id": int(track["track_id"]), "path": track.get("path"),
                                "tags": track.get("file_entry")} for track in tracks],
                    **tags}

        return {"library_id": int(row["library_id"]), "main_album_id": int(row["main_album_id"]),
                "bonus_album_id": int(row["bonus_album_id"]), "disc_position": int(row["disc_position"]),
                "media": [{"position": int(medium.get("position") or index), "title": medium.get("title")}
                          for index, medium in enumerate(_json(row["media"]) or [], 1)],
                "main": album(row["main_title"], main_tracks,
                              album_artist=str(entry.get("album_artist") or row["main_artist"] or ""),
                              year=row["release_year"] or entry.get("year"), genres=[genre] if genre else []),
                "bonus": album(row["bonus_title"], bonus_tracks)}

    def auto_submit(self) -> dict[str, object]:
        with self._connect(self._database_url) as connection:
            return _row_mapping(connection.execute(_AUTO_SUBMIT_SQL).fetchone()) or {}

    def decide(self, *, decision: str | None, from_states: tuple[str, ...], actor_account_id: int | None,
               observed_at: datetime, rows: list[Mapping[str, object]],
               plan: Mapping[str, object] | None = None) -> int:
        """Record ``decision`` ("approved" or "undone"), with "redo" take an undone one back, or with None clear an
        approval, for the picked ``rows`` (each named by its change) in one of ``from_states``. An approval of one
        album in one file keeps ``plan`` (0467: split_format, approved_starts, file_size_bytes, file_mtime_ns).
        Returns how many rows were decided."""
        if decision is not None and decision not in _DECIDED_AS:
            raise ValueError("Unknown decision.")
        tail = {None: _CLEAR_DECISION_SQL, "redo": _REDO_SQL, "undone": _RECORD_UNDO_SQL}.get(
            decision, _RECORD_DECISION_SQL)
        params = {"decision": decision, "from_states": list(from_states), "account_id": actor_account_id,
                  "now": _aware_utc(observed_at), "approving": decision == "approved",
                  **{key: (plan or {}).get(key) for key in _APPROVED_PLAN_KEYS}}
        statement = _CHOSEN_ROWS_SQL + tail
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                # The hold resolves the library once: the statements that follow take it.
                held = _held_albums(connection, (str(row["album_key"]) for row in rows),
                                    named=decision in ("undone", "redo"))
                renamed = {str(album["picked_key"]): str(album["album_key"]) for album in held}
                rows = [{**row, "album_key": renamed.get(str(row["album_key"]), row["album_key"])} for row in rows]
                library_id = next((int(album["library_id"]) for album in held if album.get("library_id")), None)
                params |= {"rows": json.dumps(rows), "album_keys": sorted({str(row["album_key"]) for row in rows}),
                           "library_id": library_id}
                result = _row_mapping(connection.execute(statement, params).fetchone())
                decided = int(result.get("decided") or 0)
                decided_keys = sorted(str(key) for key in result["album_keys"])
                if decided and decision == "undone":
                    connection.execute(_KEEP_BONUS_DISCS_APART_SQL, {"album_keys": decided_keys, "now": params["now"]})
                if decided and decision == "redo" and any(row["field"] == "bonus_disc" for row in rows):
                    connection.execute(_JOIN_BONUS_DISCS_AGAIN_SQL, {"rows": params["rows"]})
                if decided and decision == "approved" and any(row["field"] == "album" for row in rows):
                    connection.execute(_DROP_TYPED_TITLES_SQL, {"rows": params["rows"]})
                # A queue Undo or Redo is told in Log History, an entry an album, with the decision it records.
                changes = (_json(result.get("changes")) or []) if decision in ("undone", "redo") else []
                if changes and library_id is not None:
                    append_many(connection, library_id, musicbrainz_history.decided_entries(
                        "musicbrainz_change_redone" if decision == "redo" else "musicbrainz_change_undone", changes,
                        {str(album["album_key"]): album for album in held}))
                changed = self._store_derived(connection, decided_keys, library_id) if decided else ()
        self._decided(changed)
        return decided

    def undo_written(self, *, library_id: int, rows: list[Mapping[str, object]], actor_account_id: int | None,
                     observed_at: datetime, undo_ref: str | None = None, held: bool = False) -> int:
        """Record undone the rows the write ``undo_ref`` wrote (each named by its change), as the Edits Queue's Undo
        ends: the next comparison and Write to files leave the values put back. ``held``: only the write was undone;
        the app shows the changes as before, and they wait for approval. Their albums are compared before this returns: the
        written rows are listed no longer, and the page reads the queue once the undo answers. Returns how many were
        recorded."""
        if not rows:
            return 0
        params = {"library_id": int(library_id), "account_id": actor_account_id, "now": _aware_utc(observed_at),
                  "undo_ref": undo_ref, "decision": "held" if held else "undone"}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                now_at = {str(row["written_key"]): str(row["album_key"]) for row in map(_row_mapping, connection.execute(
                    _WRITTEN_ALBUM_KEYS_SQL, params).fetchall())} if undo_ref else {}
                rows = [{**row, "album_key": now_at.get(str(row["album_key"]), row["album_key"])} for row in rows]
                params["rows"] = json.dumps(_of_held_albums(connection, rows, library_id=library_id))
                result = _row_mapping(connection.execute(_UNDO_WRITTEN_SQL, params).fetchone())
                decided = int(result.get("decided") or 0)
                decided_keys = sorted(str(key) for key in result["album_keys"])
                if decided:
                    connection.execute(_KEEP_BONUS_DISCS_APART_SQL, {"album_keys": decided_keys, "now": params["now"]})
                changed = self._store_derived(connection, decided_keys) if decided else ()
            if decided:
                changed = {*changed, *self._compare_undone(connection, library_id, decided_keys, params["now"])}
        self._decided(tuple(sorted(changed)))
        return decided

    def record_write_outcome(self, *, library_id: int, album_key: str, rows: list[Mapping[str, object]],
                             reason: str | None, observed_at: datetime) -> None:
        """After a write of the album's ``rows``: with ``reason``, those that still stand and are to be written
        "couldn't be written"; without, none of them is any more. Their counts follow in the same transaction."""
        params = {"library_id": int(library_id), "reason": (reason or "")[:1024],
                  "now": _aware_utc(observed_at), "rows": json.dumps([{key: row[key] for key in (
                      "field", "disc_number", "track_number", "current_value", "proposed_value")} for row in rows])}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                album_key = hold_albums(connection, [album_key], library_id=library_id).get(album_key, album_key)
                params["album_key"] = album_key
                params["rows"] = json.dumps(_as_named_now(connection, album_key, json.loads(params["rows"])))
                if connection.execute(_KEEP_FAILURES_SQL if reason else _FORGET_FAILURES_SQL, params).fetchall():
                    recount_albums(connection, [album_key])

    def keep_step_failures(self, step_ids: Iterable[int]) -> None:
        """The file steps that recovery ended as failed mark their albums' rows "couldn't be written"."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                keys = [str(_row_mapping(row)["album_key"]) for row in connection.execute(
                    _STEP_ALBUMS_SQL, {"step_ids": list(step_ids)}).fetchall()]
                hold_albums(connection, keys)
                if keys and connection.execute(_KEEP_STEP_FAILURES_SQL, {"album_keys": keys}).fetchall():
                    recount_albums(connection, keys)

    def _compare_undone(self, connection: Any, library_id: int, album_keys: list[str], now: datetime) -> tuple[str, ...]:
        """The undone albums compared with the tags put back, in a transaction of their own: a failure leaves the
        decisions, and the background refresh the save asked for compares them again."""
        try:
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                ids = [int(_row_mapping(row)["id"]) for row in connection.execute(
                    _ALBUM_IDS_SQL, {"library_id": int(library_id), "album_keys": album_keys}).fetchall()]
                return self._refresh_albums(connection, ids, now)[1] if ids else ()
        except Exception as error:
            _logger.warning("The undone albums were not compared at once: %s.", type(error).__name__)
            return ()

    def clear_applied(self, *, actor_account_id: int | None, observed_at: datetime) -> int:
        """Clear applied: every applied, written or undone row of the active library leaves the Edits Queue (the
        applied section's page index names the albums); rows waiting for approval stay. Returns how many left."""
        params = {"section": "applied", "from_states": ["applied", "written", "undone"],
                  "account_id": actor_account_id, "now": _aware_utc(observed_at)}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                result = _row_mapping(connection.execute(_CHOSEN_SECTION_SQL + _RECORD_CLEAR_SQL, params).fetchone())
                finished = _row_mapping(connection.execute(_CLEAR_FINISHED_SQL, {"now": params["now"]}).fetchone())
                cleared = int(result.get("decided") or 0) + int(finished.get("decided") or 0)
                if cleared:
                    # What the app shows stays: a row that left the queue is as applied as before.
                    recount_albums(connection, sorted(
                        {str(key) for key in (*result["album_keys"], *finished["album_keys"])}))
        if cleared:
            self._decided(())
        return cleared

    def refresh(self, *, album_ids: Iterable[int] | None = None, observed_at: datetime | None = None) -> int:
        """Recompare ``album_ids``, or else every album marked as changed (a batch per
        transaction), where the signature moved. Returns how many albums were recompared."""
        now = _aware_utc(observed_at or datetime.now(timezone.utc))
        if album_ids is not None:
            ids = sorted({_positive_id(value) for value in album_ids})
            if not ids:
                return 0
            with self._connect(self._database_url) as connection:
                self._apply_song_answers(connection, now)
                with _transaction(connection):
                    connection.execute(_LOCK_SQL)
                    compared, synced = self._refresh_albums(connection, ids, now)
                _hand_over_sheets(connection, ids)
            self._changed(synced)
            return compared
        total = after = 0
        synced: list[str] = []
        handed: set[int] = set()
        try:
            with self._connect(self._database_url) as connection:
                self._apply_song_answers(connection, now)
                while True:
                    # Between batches, the corrections lock released: a request in flight goes first.
                    foreground_requests.step_aside()
                    # Read in a transaction of its own, so each batch below commits by itself.
                    with _transaction(connection):
                        marks = [_row_mapping(row) for row in connection.execute(
                            _MARKS_SQL, {"after": after, "limit": REFRESH_BATCH_MARKS}).fetchall()]
                        later = [_row_mapping(row) for row in connection.execute(_ALBUMS_LATER_MARKS_SQL, {
                            "album_ids": sorted({int(mark["album_id"]) for mark in marks}),
                            # Fewer than a batch are all there are: none follows them.
                            "after": marks[-1]["id"]}).fetchall()] if len(marks) == REFRESH_BATCH_MARKS else []
                    if marks:
                        compared, changed = self._refresh_marked(connection, marks + later, now)
                        total += compared
                        synced.extend(changed)
                        # Once, also when the new rules' own marks bring the album round again.
                        if arrived := {int(mark["album_id"]) for mark in marks} - handed:
                            _hand_over_sheets(connection, sorted(arrived))
                            handed |= arrived
                        # Past this batch even where an album failed: it never holds back the albums after it.
                        after = marks[-1]["id"]
                    if len(marks) < REFRESH_BATCH_MARKS:
                        if self._mark_for_new_rules(connection):
                            continue  # Its marks come after those read so far.
                        self._keep_up(connection)
                        return total
        finally:
            # Batches committed before a failure changed values too.
            self._changed(tuple(synced))

    @staticmethod
    def _apply_song_answers(connection: Any, now: datetime) -> None:
        """What finished saves said of their songs' artists, before the albums are compared. One that fails waits for
        the next refresh and holds back no other."""
        # Here: an unlink reaches the look up queue, which reads this module.
        from music_app.services.musicbrainz_tag_edit_choice import apply_song_answers, waiting_song_answers

        with _transaction(connection):
            waiting = waiting_song_answers(connection, REFRESH_BATCH_MARKS)
        for intent_id in waiting:
            try:
                with _transaction(connection):
                    connection.execute(_LOCK_SQL)
                    apply_song_answers(connection, intent_id, now)
            except Exception as exc:
                if not _album_data_error(exc):
                    raise
                _logger.warning("The answers of tag edit %s could not be applied: %s.", intent_id, _cause(exc))

    def _refresh_marked(self, connection: Any, marks: list[dict[str, object]],
                        now: datetime) -> tuple[int, tuple[str, ...]]:
        """Refresh and clear one batch. When an album's data fails it, the batch runs album by
        album; the failing album keeps its marks for the next refresh."""
        album_ids = sorted({int(mark["album_id"]) for mark in marks})
        try:
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                compared, synced = self._refresh_albums(connection, album_ids, now)
                connection.execute(_CLEAR_MARKS_SQL, {"mark_ids": [mark["id"] for mark in marks]})
                run_ids = [int(mark["run_id"]) for mark in marks if mark.get("run_id") is not None]
                if run_ids:
                    connection.execute(_CHECK_RUNS_SQL, {"run_ids": run_ids})
            return compared, synced
        except Exception as exc:
            if not _album_data_error(exc):
                raise
            if len(album_ids) == 1:
                _logger.warning("MusicBrainz data corrections of album %s could not be refreshed: %s.",
                                album_ids[0], _cause(exc))
                return 0, ()
        compared, synced = 0, ()
        for album_id in album_ids:
            own_compared, own_synced = self._refresh_marked(
                connection, [mark for mark in marks if int(mark["album_id"]) == album_id], now)
            compared += own_compared
            synced += own_synced
        return compared, synced

    def _refresh_albums(self, connection: Any, album_ids: list[int], now: datetime) -> tuple[int, tuple[str, ...]]:
        scope = {"album_ids": album_ids}
        keys = sorted(str(_row_mapping(row)["album_key"])
                      for row in connection.execute(_ALBUM_KEYS_SQL, scope).fetchall())
        if not keys:
            return 0, ()  # marked, then deleted: its stored results went with it
        if len(keys) == 1:
            # A save's one album: these statements take longer to plan than to run, so until the transaction ends the
            # connection keeps the plan it makes of each. A batch's are planned for its own albums.
            connection.execute("set local plan_cache_mode = force_generic_plan")
        connection.execute(_PRUNE_SQL, {"album_keys": keys})
        connection.execute(_PRUNE_ROWS_SQL, {"album_keys": keys})
        changed = {row["album_id"]: row for row in map(_row_mapping, connection.execute(
            _SIGNATURES_SQL, scope).fetchall()) if row["signature"] != row.get("stored_signature")}
        compared_albums = connection.execute(
            _COMPARE_SQL, {"album_ids": sorted(changed)}).fetchall() if changed else ()
        # One read each for the batch; every album here is in the active library.
        exceptions: dict[str, dict[tuple, str]] = {}
        decisions: dict[str, list[Mapping[str, object]]] = {}
        moved: list[dict[str, object]] = []
        if changed:
            library_id = next(iter(changed.values()))["library_id"]
            # The changed albums' keys; ``keys`` stays every given album, which _store_derived syncs below.
            changed_keys = sorted(row["album_key"] for row in changed.values())
            exceptions = excepted_fields(connection, library_id, changed_keys)
            for decision in map(_row_mapping, connection.execute(
                    _DECISIONS_SQL, {"library_id": library_id, "album_keys": changed_keys}).fetchall()):
                decisions.setdefault(decision["album_key"], []).append(decision)
        albums, rows = [], []
        for compared in map(_row_mapping, compared_albums):
            signed = changed[compared["album_id"]]
            compared["artist_chosen"] = signed.get("artist_chosen")
            decided, anew = followed(decisions.get(signed["album_key"], ()), _json(compared.get("tracks")) or ())
            moved.extend(anew)
            result = compare_stored_album(compared, exceptions.get(signed["album_key"]), {
                change_of(decision) for decision in decided if decision["decision"] == "approved"})
            decided, renamed = follow_disc_folders(decided, result["rows"])
            moved.extend(renamed)
            wait_after_undo(result["rows"], decided)
            name_songs(result["rows"], _json(compared.get("tracks")) or ())
            auto = sum(1 for row in result["rows"] if row["mode"] == "auto")
            # A release suggested by sound is decided in the Edits Queue alone: no tag of the album needs correcting.
            corrections = sum(1 for row in result["rows"] if row["kind"] != SOUND_KIND)
            albums.append({"library_id": signed["library_id"], "album_key": signed["album_key"],
                           "signature": signed["signature"], "release_mbid": signed["release_mbid"],
                           "source": "musicbrainz" if signed.get("discogs_release_id") is None else DISCOGS,
                           "discogs_release_id": signed.get("discogs_release_id"),
                           "correction_count": corrections, "auto_count": auto,
                           "review_count": corrections - auto, "review_whole": result["review_whole"],
                           "remote_update_reasons": result["remote_update_reasons"]})
            joined = joined_kinds(result["rows"], len(compared.get("tracks") or ()))
            shared = shared_values(result["rows"])
            rows.extend({**row, "library_id": signed["library_id"], "album_key": signed["album_key"],
                         "search_text": row_search_text(compared, row, shared),
                         "joined_kind": joined.get(row["field"])} for row in result["rows"])
        if moved:
            _move_decisions(connection, library_id, moved)
        if albums:
            connection.execute(_STORE_SQL, {
                "albums": json.dumps(albums), "now": now,
                "library_ids": sorted({album["library_id"] for album in albums}),
                "album_keys": [album["album_key"] for album in albums]})
            connection.execute(_STORE_ROWS_SQL, {
                "rows": json.dumps(rows), "now": now, "library_ids": sorted({album["library_id"] for album in albums}),
                "album_keys": [album["album_key"] for album in albums],
                "sound_albums": sorted({row["album_key"] for row in rows if row["kind"] == SOUND_KIND})})
            if found := sorted({row["album_key"] for row in rows if row["kind"] == "release_folder"}):
                _propose_folders(connection, found, now)
            # Before the groups are stored: they tell which albums already waited.
            connection.execute(_RAISE_NOTICE_SQL, {"now": now, "album_keys": [album["album_key"] for album in albums]})
        # Every given album, also one whose signature held: it may have lost its match or been renamed.
        editions = {str(_row_mapping(row)["album_key"])
                    for row in connection.execute(_OTHER_EDITIONS_SQL, scope).fetchall()}
        return len(changed), tuple(sorted(editions.union(self._store_derived(connection, keys))))

    def settings(self) -> dict[str, object]:
        with self._connect_for_page(self._database_url) as connection:
            return _row_mapping(connection.execute(_SETTINGS_SQL, {"may_write": self._may_write}).fetchone()) or {
                "auto_submit_bulks": False, "changed_at": None}

    def save_queue_settings(self, *, auto_submit_bulks: bool, actor_account_id: int | None,
                      observed_at: datetime) -> dict[str, object]:
        params = {"auto_submit_bulks": bool(auto_submit_bulks), "account_id": actor_account_id,
                  "observed_at": _aware_utc(observed_at), "may_write": self._may_write}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_SAVE_SETTINGS_SQL, params)
                return _row_mapping(connection.execute(_SETTINGS_SQL, params).fetchone())


def lock_corrections(connection: Any) -> None:
    """The corrections' lock, until the transaction ends: taken before any row a recount or Clear applied writes."""
    connection.execute(_LOCK_SQL)


def hold_albums(connection: Any, album_keys: Iterable[str], *, library_id: int | None = None) -> dict[str, str]:
    """Hold the albums of ``album_keys`` until the transaction ends, in a scan's own order, before their decisions are
    written. Returns the new key of each whose key changed while this waited."""
    return {str(album["picked_key"]): str(album["album_key"])
            for album in _held_albums(connection, album_keys, library_id=library_id)
            if album["album_key"] != album["picked_key"]}


def _held_albums(connection: Any, album_keys: Iterable[str], *, library_id: int | None = None,
                 named: bool = False) -> list[dict[str, object]]:
    """The albums of ``album_keys``, held (hold_albums): each with the key it was picked by, the key it has now and
    its library; with ``named`` also its title and its artist's name."""
    return [dict(_row_mapping(row)) for row in connection.execute(_HOLD_ALBUMS_SQL, {
        "library_id": library_id, "album_keys": sorted(set(album_keys)), "named": named}).fetchall()]


def _of_held_albums(connection: Any, rows: list[Mapping[str, object]], *,
                    library_id: int | None = None) -> list[dict[str, object]]:
    """The picked ``rows``, their albums held, each naming its album by the key it has now."""
    renamed = hold_albums(connection, (str(row["album_key"]) for row in rows), library_id=library_id)
    return [{**row, "album_key": renamed.get(str(row["album_key"]), row["album_key"])} for row in rows]


def recount_albums(connection: Any, album_keys: list[str], library_id: int | None = None) -> None:
    """Store the given albums' Edits Queue groups and totals again, under the corrections' lock. ``library_id``: the
    library, where the transaction has resolved it already."""
    _compact_counts(connection, connection.execute(
        _STORE_GROUPS_SQL, {"album_keys": album_keys, "now": _utc_now(), "library_id": library_id}).fetchall())


def _compact_counts(connection: Any, touched: list[object]) -> None:
    """Fold the sections' totals of the groups a statement ``touched``."""
    rows = [row for row in map(_row_mapping, touched) if row["section"] not in edits_queue_states.SECTION_OF]
    if rows:
        connection.execute(_COMPACT_COUNTS_SQL, {
            "libraries": [int(row["library_id"]) for row in rows],
            "sections": [str(row["section"]) for row in rows],
            "groupings": [str(row["grouping"]) for row in rows],
            "leaves": [str(row["leaves_at"]) for row in rows]})


def _utc_now() -> datetime:
    """The Edits Queue's clock: what has left it is decided when it is read."""
    return datetime.now(timezone.utc)


_logger = logging.getLogger(__name__)
_REFRESH_LOCK = threading.Lock()
# One waiting thread runs every refresh: a save hands its request over, and never pays for starting a thread.
# Its thread is a daemon and holds nothing a shutdown must wait for, so it is not among the drained executors.
_REFRESH_EXECUTOR = DaemonThreadPoolExecutor(max_workers=1, thread_name_prefix="albumhaven-musicbrainz-corrections")
# A refresh a save asks for waits this long first: started at once, it competes for the interpreter and the
# database with the save's last steps. The requests made meanwhile share its run.
AFTER_SAVE_SECONDS = 1.0
# A save publishes its folders one after another and each asks again: the wait starts over from the last request,
# so the run never starts beside a later folder's publication. Never longer than this past the first wait.
LONGEST_EXTRA_WAIT_SECONDS = 10.0
# What a background worker's process sends web once it has marked albums.
COMPARE_ANNOUNCEMENT = "musicbrainz_corrections_due"
# Databases whose corrections refresh in the background, and whether a refresh is due again.
_REFRESH_ENABLED: set[str] = set()
_REFRESH_RUNNING: dict[str, bool] = {}
# How many times each database's refresh was asked for, and when last (monotonic seconds). The count says whether
# a request came during a wait: two readings of the clock can be the same.
_REFRESH_ASKED: dict[str, tuple[int, float]] = {}
# What invalidates search, gallery and Problematic Files caches when corrected values change.
_ON_CHANGE: dict[str, Callable[[tuple[str, ...]], None]] = {}


def _album_data_error(exc: BaseException) -> bool:
    """One album's data, not the database: a cardinality, value or constraint error (SQLSTATE
    classes 21, 22, 23), or a comparison that could not read its values."""
    state = str(getattr(exc, "sqlstate", None) or "")
    return state[:2] in {"21", "22", "23"} or isinstance(exc, (ValueError, TypeError))


def _cause(exc: BaseException) -> str:
    """The error's type and SQLSTATE; never its message, which can quote tags."""
    state = getattr(exc, "sqlstate", None)
    return f"{type(exc).__name__} ({state})" if state else type(exc).__name__


def notify_searchable_values_changed(database_url: object, album_keys: Iterable[str], *,
                                     on_change: Callable[[tuple[str, ...]], None] | None = None) -> None:
    """Drop the search, gallery and Problematic Files caches of albums whose searchable values
    changed (corrected values, S4; Latin titles, S7, 0255), with the invalidation the
    application registered for this database at startup."""
    album_keys = tuple(sorted({str(key) for key in album_keys}))
    on_change = on_change or _ON_CHANGE.get(str(database_url or "").strip())
    if album_keys and on_change is not None:
        try:
            on_change(album_keys)
        except Exception:
            _logger.warning("Caches could not be invalidated after searchable values changed.")


def enable_background_correction_refresh(database_url: object,
                                         on_change: Callable[[tuple[str, ...]], None] | None = None, *,
                                         after_seconds: float = 0) -> None:
    """Let Problematic Files invalidations refresh this database's stored corrections (the
    application does this at startup, with MusicBrainz enrichment on or off), and refresh once:
    ``after_seconds`` from now and between requests, so a start's first pages never compete with it.
    ``on_change`` receives the album keys whose corrected values changed."""
    url = str(database_url or "").strip()
    if url:
        with _REFRESH_LOCK:
            _REFRESH_ENABLED.add(url)
            if on_change is not None:
                _ON_CHANGE[url] = on_change
        schedule_correction_refresh(url, after_seconds=after_seconds, between_requests=True)


def schedule_correction_refresh(database_url: object, *, after_seconds: float = 0,
                                between_requests: bool = False) -> None:
    """Refresh stored corrections once, in the background, ``after_seconds`` from now; requests
    during a refresh fold into one more run. Never raises."""
    url = str(database_url or "").strip()
    with _REFRESH_LOCK:
        if url not in _REFRESH_ENABLED:
            return
        _REFRESH_ASKED[url] = (_REFRESH_ASKED.get(url, (0, 0.0))[0] + 1, monotonic())
        if url in _REFRESH_RUNNING:
            _REFRESH_RUNNING[url] = True
            return
        _REFRESH_RUNNING[url] = False
    _REFRESH_EXECUTOR.submit(_refresh_until_settled, url, after_seconds, between_requests)


def request_correction_refresh(config: Mapping[str, object]) -> None:
    """After background work that marked albums: compare them, here or, from a background worker's process, by asking
    web, the one process that compares. Never raises: web compares every marked album when it starts."""
    from music_app.worker import announce_to_web, connection_factory, web_runs_background

    url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not url or url in _REFRESH_ENABLED or web_runs_background(config):
        schedule_correction_refresh(url, after_seconds=AFTER_SAVE_SECONDS)
        return
    try:
        with connection_factory(config)() as connection:
            announce_to_web(connection, COMPARE_ANNOUNCEMENT)
    except Exception as exc:
        _logger.warning("The Edits Queue's comparison could not be asked for: %s.", _cause(exc))


def web_announcements(config: Mapping[str, object]) -> dict[str, Callable[[Mapping[str, object]], None]]:
    """Worker mode: web compares the albums a worker marked (``request_correction_refresh``)."""
    url = config.get("ALBUM_HAVEN_APP_DATABASE_URL")
    return {COMPARE_ANNOUNCEMENT: lambda _payload: schedule_correction_refresh(url, after_seconds=AFTER_SAVE_SECONDS)}


def _wait_for_the_last_request(url: str, after_seconds: float) -> None:
    """Wait ``after_seconds``, then, while a request came during the wait, until AFTER_SAVE_SECONDS after the last
    one; at most LONGEST_EXTRA_WAIT_SECONDS more in all, so saves that never stop cannot hold the refresh back."""
    with _REFRESH_LOCK:
        heard = _REFRESH_ASKED.get(url, (0, 0.0))[0]
    wait, latest = after_seconds, monotonic() + after_seconds + LONGEST_EXTRA_WAIT_SECONDS
    while wait > 0:
        sleep(wait)
        with _REFRESH_LOCK:
            asks, asked = _REFRESH_ASKED.get(url, (0, 0.0))
        if asks == heard:
            return
        heard, wait = asks, min(asked + AFTER_SAVE_SECONDS, latest) - monotonic()


def _refresh_until_settled(url: str, after_seconds: float = 0, between_requests: bool = False) -> None:
    while True:
        if after_seconds:
            _wait_for_the_last_request(url, after_seconds)
        if between_requests:
            foreground_requests.wait_between_requests()
        if after_seconds or between_requests:
            with _REFRESH_LOCK:
                _REFRESH_RUNNING[url] = False  # this run takes every request made until now
        if between_requests:
            # Only the start's own run waits for requests; a run folded into it was asked for by a save.
            after_seconds, between_requests = AFTER_SAVE_SECONDS, False
        try:
            MusicBrainzCorrectionsPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": url}).refresh()
        except Exception as exc:
            _logger.warning("MusicBrainz data corrections could not be refreshed: %s.", _cause(exc))
        with _REFRESH_LOCK:
            if not _REFRESH_RUNNING.get(url):
                _REFRESH_RUNNING.pop(url, None)
                return
            _REFRESH_RUNNING[url] = False
