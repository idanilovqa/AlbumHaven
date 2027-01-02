-- depends on: 0260_bound_musicbrainz_correction_reads.sql
-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- MusicBrainz Delivery 2: a finished Edits Queue row (applied, written or undone) leaves the queue 7 days after it
-- finished, as "Clear applied" does. Nothing is deleted when it leaves: its correction, decision, file steps and
-- Log History entries stay.
--
-- The stored groups and totals carry the hour their rows leave, so every read applies one rule ("leaves_at > now")
-- and no job has to move rows when their time comes. An album's rows of a group that leave at different hours are
-- groups of their own; the one leaving last names the album (album_count 1), so an album is listed and counted once.
-- 'infinity' never leaves: rows waiting for approval, and the 'needed' and 'write' sections.
--
-- No album is compared again and no stored row or group is changed here.

-- When an automatic change was first applied. Null for the rows stored before: that time was never recorded, and
-- they stay until they are cleared, undone or written.
alter table library.local_album_musicbrainz_correction_rows
  add column if not exists applied_at timestamptz;

alter table library.local_album_musicbrainz_correction_groups
  add column if not exists leaves_at timestamptz not null default 'infinity',
  add column if not exists album_count smallint not null default 1 check (album_count in (0, 1)),
  drop constraint if exists local_album_musicbrainz_correction_groups_pkey,
  add constraint local_album_musicbrainz_correction_groups_pkey
    primary key (library_id, album_key, section, grouping, leaves_at);

-- The groups that have left, for the background refresh, which removes them a batch at a time so that a page does
-- not walk past them for ever.
create index if not exists local_album_musicbrainz_correction_groups_leaves_idx
  on library.local_album_musicbrainz_correction_groups (leaves_at) where leaves_at < 'infinity';

alter table library.musicbrainz_correction_group_counts
  add column if not exists leaves_at timestamptz not null default 'infinity';
create index if not exists musicbrainz_correction_group_counts_leaves_idx
  on library.musicbrainz_correction_group_counts (library_id, section, grouping, leaves_at);
drop index if exists library.musicbrainz_correction_group_counts_section_idx;

create or replace function library.count_musicbrainz_correction_group()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_OP in ('UPDATE', 'DELETE') then
    insert into library.musicbrainz_correction_group_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    values (old.library_id, old.section, old.grouping, old.leaves_at, -old.album_count, -old.row_count);
  end if;
  if TG_OP in ('INSERT', 'UPDATE') then
    insert into library.musicbrainz_correction_group_counts
      (library_id, section, grouping, leaves_at, album_count, row_count)
    values (new.library_id, new.section, new.grouping, new.leaves_at, new.album_count, new.row_count);
  end if;
  return null;
end;
$$;
revoke all on function library.count_musicbrainz_correction_group() from public;

drop trigger if exists musicbrainz_correction_group_recount on library.local_album_musicbrainz_correction_groups;
create trigger musicbrainz_correction_group_recount
  after update of row_count, album_count on library.local_album_musicbrainz_correction_groups
  for each row when ((old.row_count, old.album_count) is distinct from (new.row_count, new.album_count))
  execute function library.count_musicbrainz_correction_group();
