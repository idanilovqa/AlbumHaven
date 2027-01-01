-- depends on: 0561_propose_track_identity_tags.sql
-- depends on: 0543_propose_the_edition_of_corrected_albums.sql
-- MusicBrainz Delivery 5: a track's recording and work ids, composer and lyricist are found for every album with a
-- decided release and apply by themselves, with Undo, where the comparison proves the song. No album is asked for any
-- more (library.track_identity_tag_requests is no longer read or written).
-- Additive; rollback: the added column may stay.

-- The library owner named this track's recording: its tags need no other proof.
alter table library.local_album_musicbrainz_proposals add column if not exists chosen boolean not null default false;
comment on column library.local_album_musicbrainz_proposals.chosen is
  'Set only from a recording the library owner named for the track; never inferred.';

-- A write of these tags is recorded for its Undo like any other. The check keeps what it already allows.
do $$
declare
  added constant text[] := array['musicbrainz_recording_id', 'musicbrainz_work_id', 'composer', 'lyricist'];
  present text;
begin
  select pg_get_expr(conbin, conrelid) into present from pg_constraint
  where conrelid = 'library.musicbrainz_tag_write_fields'::regclass
    and conname = 'musicbrainz_tag_write_fields_field_check';
  if present is null then
    raise exception 'musicbrainz_tag_write_fields_field_check is missing';
  elsif position(quote_literal(added[1]) in present) = 0 then
    execute format('alter table library.musicbrainz_tag_write_fields'
                   ' drop constraint musicbrainz_tag_write_fields_field_check,'
                   ' add constraint musicbrainz_tag_write_fields_field_check check ((%s) or field = any(%L::text[]))',
                   present, added);
  end if;
end $$;

-- Albums worked out before their tags were compared by themselves are worked out once more, in the background after new
-- and changed ones, from what is stored; the one-time pass counts them, also for a library made after 0560, which has no
-- count yet. A library without any such album keeps its pass as it is.
with again as (
  update library.track_identity_albums queue
  set due_at = now(), in_backfill = true, failure_count = 0, request_number = queue.request_number + 1
  where queue.checked_at is not null and queue.due_at is null
    and exists (select 1 from library.local_tracks tracks
                join library.local_track_identities identity on identity.track_id = tracks.id
                where tracks.album_id = queue.album_id and identity.state = 'matched')
  returning queue.library_id
), counted as (
  select library_id, count(*)::integer as albums from again group by library_id
)
insert into library.track_identity_backfill as backfill (library_id, total)
select library_id, albums from counted
on conflict (library_id) do update
set total = excluded.total + case when backfill.completed_at is null then backfill.total - backfill.checked else 0 end,
    checked = 0, started_at = now(), completed_at = null;
