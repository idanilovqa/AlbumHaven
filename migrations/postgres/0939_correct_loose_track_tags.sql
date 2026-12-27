-- depends on: 0761_match_loose_tracks_with_musicbrainz.sql
-- MusicBrainz Delivery 2: a loose track's album, year and artist are corrected as its title is, each a change of its
-- own with its own decision, and its stored match is asked again after a time.
--
-- local_track_musicbrainz_corrections: one row a track and field. It takes the title's change, its decision and its
-- Edits Queue columns over from local_track_musicbrainz_matches, which keeps what was asked and found. current_value
-- is the tag the change was found for and what an Undo puts back; queue_section and pending_write are worked out from
-- the row, as they were, so the queue's page and the writer's list each read one index.
-- An album the app writes into a loose track is remembered with the file's stored scan entry (kept_loose_album), so
-- the separate table for it goes.
-- A match is asked again after 30 days, one whose artist had no match after 7, a batch at a time while the queue is
-- empty (musicbrainz_loose_tracks_postgres.queue_due); two indexes give each batch, the longest ago first.
-- Rollback: put the title columns back on the matches table from the 'title' rows, then drop the new table.

create table if not exists library.local_track_musicbrainz_corrections (
  library_id bigint not null,
  track_id bigint not null,
  field text not null check (field in ('title', 'album', 'year', 'artist')),
  state text not null check (state in ('certain', 'review')),
  current_value text not null check (char_length(current_value) <= 1024),
  proposed_value text not null check (char_length(proposed_value) between 1 and 1024),
  sort_title text not null,
  decision text check (decision in ('approved', 'undone')),
  decided_at timestamptz,
  decided_by_account_id bigint,
  written_at timestamptz,
  put_back_at timestamptz,
  leaves_at timestamptz not null default 'infinity',
  queue_section text generated always as (
    case when decision = 'undone' or written_at is not null or state = 'certain' then 'applied' else 'review' end) stored,
  pending_write text generated always as (
    case when decision = 'undone' then case when written_at is not null and put_back_at is null then 'put_back' end
         when written_at is not null then null
         when decision = 'approved' then 'approved'
         when state = 'certain' then 'auto' end) stored,
  primary key (library_id, track_id, field),
  foreign key (library_id, track_id)
    references library.local_track_musicbrainz_matches (library_id, track_id) on delete cascade
);

insert into library.local_track_musicbrainz_corrections (
  library_id, track_id, field, state, current_value, proposed_value, sort_title, decision, decided_at,
  decided_by_account_id, written_at, put_back_at, leaves_at)
select library_id, track_id, 'title', state, left(compared_title, 1024), proposed_title, sort_title, decision,
       decided_at, decided_by_account_id, written_at, put_back_at, leaves_at
from library.local_track_musicbrainz_matches
where proposed_title is not null and state <> 'none'
on conflict do nothing;

create index if not exists local_track_musicbrainz_corrections_queue_idx
  on library.local_track_musicbrainz_corrections (library_id, queue_section, sort_title, track_id, field);
create index if not exists local_track_musicbrainz_corrections_pending_write_idx
  on library.local_track_musicbrainz_corrections (library_id, track_id)
  where pending_write is not null;

alter table library.local_track_musicbrainz_matches
  drop column if exists queue_section,
  drop column if exists pending_write;
alter table library.local_track_musicbrainz_matches
  drop column if exists sort_title,
  drop column if exists proposed_title,
  drop column if exists proposed_album,
  drop column if exists decision,
  drop column if exists decided_at,
  drop column if exists decided_by_account_id,
  drop column if exists written_at,
  drop column if exists put_back_at,
  drop column if exists leaves_at,
  add column if not exists compared_year text not null default '';

create index if not exists local_track_musicbrainz_matches_asked_idx
  on library.local_track_musicbrainz_matches (library_id, observed_at, track_id);
create index if not exists local_track_musicbrainz_matches_unmatched_idx
  on library.local_track_musicbrainz_matches (library_id, observed_at, track_id)
  where reason = 'artist_not_matched';

drop table if exists library.local_track_file_kept_loose_albums;

comment on table library.local_track_musicbrainz_corrections is
  'The tag corrections of one loose track, one row a field, each with its decision and whether it was written.';

revoke all on table library.local_track_musicbrainz_corrections from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_track_musicbrainz_corrections to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_track_musicbrainz_corrections to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_track_musicbrainz_corrections to album_haven_migrator;
  end if;
end $$;
