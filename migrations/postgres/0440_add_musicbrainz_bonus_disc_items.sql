-- depends on: 0433_add_musicbrainz_broken_files_and_file_steps.sql
-- depends on: 0439_mark_bonus_disc_albums_for_problematic_index.sql
-- MusicBrainz Delivery 2. No stored row is changed here; one set of refresh marks is added.
--
-- A local album the release matcher decides as a later disc of another local album's edition (its disc position,
-- diagnostic 'bonus_disc_of_local_album') is added to that main album by one Edits Queue item on the main album:
-- kind 'bonus_disc_of_album', field 'bonus_disc', always waiting for approval. Its row names the pair: the bonus
-- album's key (current value) and '<release>:<disc position>' (proposed value). The main album is the other album
-- of the same artist decided to the same release group on no single disc (the lowest key when several).
--
-- The Edits Queue's Remove keeps the bonus album apart: an exception on the bonus album itself (field
-- 'bonus_disc'), one per bonus album, so each pair is remembered on its own. Applying the item moves both albums'
-- files into disc folders under the main album's folder: file step kind 'move'.
--
-- Comparison rules version 10: of two different tracks at one place (an album's own song numbered again, as a
-- release song's number), the one whose title is the release song's pairs, and the other follows the last track.
-- Rows at such a place name their track (local_track_id), so each writes its own. Albums decided to a release
-- with two different titles at one place are marked once for the background refresh, in one pass over their
-- tracks. A track paired by its file (the pairing's local track id, as an untagged file's place read from its
-- name) takes the place the pairing gives it, and a track-order proposal at a place no single tagged track holds
-- names that file. Files the release holds as one track (the pairing's merged join) are named as its parts,
-- "<release track> I: <title>", kind 'suite_part', applied automatically.

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number', 'disc_track_number', 'broken_file', 'bonus_disc_of_album',
    'suite_part')),
  drop constraint if exists local_album_musicbrainz_correction_rows_field_check,
  add constraint local_album_musicbrainz_correction_rows_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'disc_subtitle',
    'file', 'bonus_disc'));

alter table library.local_album_tag_exceptions
  drop constraint if exists local_album_tag_exceptions_field_check,
  add constraint local_album_tag_exceptions_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year', 'file',
    'bonus_disc'));

alter table library.musicbrainz_file_steps
  drop constraint if exists musicbrainz_file_steps_kind_check,
  add constraint musicbrainz_file_steps_kind_check check (kind in ('rename', 'trash', 'move'));

-- The albums decided to one release group in a library (0408's group index): a bonus album and its main album
-- read each other, so a change of either marks the group's albums for the corrections refresh (0260). Only a
-- group that holds a bonus decision, or held one (``was_bonus``), is marked.
create or replace function library.mark_musicbrainz_bonus_disc_group(
  p_library_id bigint, p_release_group uuid, was_bonus boolean)
returns void language sql security definer set search_path = pg_catalog as $$
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from library.local_album_musicbrainz_releases decision
  join library.local_albums albums
    on albums.library_id = decision.library_id and albums.album_key = decision.album_key
  where decision.release_group_mbid = p_release_group and decision.library_id = p_library_id
    and decision.state = 'release'
    and (was_bonus or exists (
      select 1 from library.local_album_musicbrainz_releases bonus
      where bonus.release_group_mbid = p_release_group and bonus.library_id = p_library_id
        and bonus.state = 'release' and bonus.diagnostic = 'bonus_disc_of_local_album'));
$$;
revoke all on function library.mark_musicbrainz_bonus_disc_group(bigint, uuid, boolean) from public;

-- A decision that is, was, or sits beside a bonus album's marks its group's albums, the old group and the new.
create or replace function library.mark_musicbrainz_bonus_disc_decision()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op in ('UPDATE', 'DELETE') and old.release_group_mbid is not null then
    perform library.mark_musicbrainz_bonus_disc_group(
      old.library_id, old.release_group_mbid,
      old.state = 'release' and old.diagnostic is not distinct from 'bonus_disc_of_local_album');
  end if;
  if tg_op in ('INSERT', 'UPDATE') and new.release_group_mbid is not null then
    perform library.mark_musicbrainz_bonus_disc_group(new.library_id, new.release_group_mbid, false);
  end if;
  return null;
end $$;
revoke all on function library.mark_musicbrainz_bonus_disc_decision() from public;

drop trigger if exists musicbrainz_correction_bonus_disc_change on library.local_album_musicbrainz_releases;
create trigger musicbrainz_correction_bonus_disc_change
  after insert or delete on library.local_album_musicbrainz_releases
  for each row execute function library.mark_musicbrainz_bonus_disc_decision();
drop trigger if exists musicbrainz_correction_bonus_disc_update on library.local_album_musicbrainz_releases;
create trigger musicbrainz_correction_bonus_disc_update
  after update of state, album_key, release_group_mbid, disc_position, diagnostic
  on library.local_album_musicbrainz_releases
  for each row when ((old.state, old.album_key, old.release_group_mbid, old.disc_position, old.diagnostic)
    is distinct from (new.state, new.album_key, new.release_group_mbid, new.disc_position, new.diagnostic))
  execute function library.mark_musicbrainz_bonus_disc_decision();

-- A bonus album kept apart, or given back: its main album drops or shows the item again. The bonus album itself
-- is marked by 0271's exception trigger.
create or replace function library.mark_musicbrainz_bonus_disc_exception()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare excepted record;
begin
  excepted := case when tg_op = 'DELETE' then old else new end;
  perform library.mark_musicbrainz_bonus_disc_group(decision.library_id, decision.release_group_mbid, false)
  from library.local_album_musicbrainz_releases decision
  where decision.library_id = excepted.library_id and decision.album_key = excepted.album_key
    and decision.release_group_mbid is not null;
  return null;
end $$;
revoke all on function library.mark_musicbrainz_bonus_disc_exception() from public;

drop trigger if exists musicbrainz_correction_bonus_disc_exception_change on library.local_album_tag_exceptions;
create trigger musicbrainz_correction_bonus_disc_exception_change
  after insert or update on library.local_album_tag_exceptions
  for each row when (new.field = 'bonus_disc')
  execute function library.mark_musicbrainz_bonus_disc_exception();
drop trigger if exists musicbrainz_correction_bonus_disc_exception_delete on library.local_album_tag_exceptions;
create trigger musicbrainz_correction_bonus_disc_exception_delete
  after delete on library.local_album_tag_exceptions
  for each row when (old.field = 'bonus_disc')
  execute function library.mark_musicbrainz_bonus_disc_exception();

alter table library.local_album_musicbrainz_correction_rows
  add column if not exists local_track_id bigint references library.local_tracks(id) on delete cascade;

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'release'
  and exists (select 1 from library.local_tracks tracks
              where tracks.album_id = albums.id
              group by coalesce(tracks.disc_number, 0), tracks.track_number
              having count(distinct lower(tracks.title)) > 1);
