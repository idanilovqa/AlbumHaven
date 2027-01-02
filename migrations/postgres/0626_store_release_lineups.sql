-- depends on: 0625_create_album_member_presence.sql
-- depends on: 0294_mark_loose_groups_for_problematic_index.sql
-- depends on: 0510_add_page_lists_and_later_steps.sql
-- depends on: 0537_label_albums_discogs_lacks.sql
-- MusicBrainz Delivery 7: who plays what on a release, for the lineup in Album Details, and what each source says of
-- an album's lineup, for the Problematic Files label "MBID: Lineup unknown": every source was asked and none has one.
--
-- Rollback: drop the triggers this file creates and album_lineup_sources; the columns may stay.

-- As MusicBrainz credits them. A row stored before this migration has no name.
alter table integration.musicbrainz_release_performers
  add column if not exists position integer not null default 0,
  add column if not exists name text not null default '',
  add column if not exists roles text[] not null default '{}'::text[] check (cardinality(roles) <= 20),
  add column if not exists guest boolean not null default false,
  -- On how many tracks; null for the whole release.
  add column if not exists track_count integer check (track_count > 0);

-- One row per album, kept by the lineup worker (0625's queue) from stored facts only. 'none': the source answered and
-- names no performer but guests; 'not_asked': it was not asked yet, waits or failed, which says nothing.
create table if not exists library.album_lineup_sources (
  library_id bigint not null,
  album_key text not null,
  musicbrainz text not null check (musicbrainz in ('given', 'none', 'not_asked')),
  discogs text not null check (discogs in ('given', 'none', 'not_asked')),
  web text not null check (web in ('given', 'none', 'not_asked')),
  unknown boolean not null generated always as (musicbrainz = 'none' and discogs = 'none' and web = 'none') stored,
  primary key (library_id, album_key),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);

-- The index is kept album by album: an album whose lineup becomes unknown, or stops being so, is marked.
create or replace function library.mark_lineup_unknown_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_problematic_album_dirty(albums.library_id, albums.id) from library.local_albums albums
  where albums.library_id = new.library_id and albums.album_key = new.album_key;
  return null;
end $$;
drop trigger if exists lineup_unknown_problematic_insert on library.album_lineup_sources;
create trigger lineup_unknown_problematic_insert after insert on library.album_lineup_sources
  for each row when (new.unknown) execute function library.mark_lineup_unknown_album();
drop trigger if exists lineup_unknown_problematic_update on library.album_lineup_sources;
create trigger lineup_unknown_problematic_update after update on library.album_lineup_sources
  for each row when (old.unknown is distinct from new.unknown) execute function library.mark_lineup_unknown_album();

-- What else says that a source was asked queues the album, beside 0625's inputs: how its search of MusicBrainz ended,
-- how its check of Discogs ended, its research question waiting or answered, and the people its web facts name.
create or replace function library.album_lineup_source_asked()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  if TG_OP = 'DELETE' then
    perform library.queue_album_member_presence(old.library_id, array[old.album_key]);
  else
    perform library.queue_album_member_presence(new.library_id, array[new.album_key]);
  end if;
  return null;
end $$;
drop trigger if exists album_lineup_musicbrainz_searched on library.local_album_musicbrainz_releases;
create trigger album_lineup_musicbrainz_searched
  after update of diagnostic on library.local_album_musicbrainz_releases
  for each row when (old.diagnostic is distinct from new.diagnostic) execute function library.album_lineup_source_asked();
drop trigger if exists album_lineup_discogs_checked on library.local_album_discogs_editions;
create trigger album_lineup_discogs_checked
  after update of discogs_lacks, search_outdated on library.local_album_discogs_editions
  for each row when ((old.discogs_lacks is null, old.search_outdated) is distinct from (new.discogs_lacks is null, new.search_outdated))
  execute function library.album_lineup_source_asked();
drop trigger if exists album_lineup_research_waits on library.research_queue;
create trigger album_lineup_research_waits after insert on library.research_queue
  for each row when (new.subject_kind = 'album' and new.priority > 0) execute function library.album_lineup_source_asked();
drop trigger if exists album_lineup_research_done on library.research_queue;
create trigger album_lineup_research_done after delete on library.research_queue
  for each row when (old.subject_kind = 'album' and old.priority > 0) execute function library.album_lineup_source_asked();
drop trigger if exists album_lineup_research_sorted on library.research_queue;
create trigger album_lineup_research_sorted after update of priority on library.research_queue
  for each row when (new.subject_kind = 'album' and (old.priority > 0) is distinct from (new.priority > 0))
  execute function library.album_lineup_source_asked();
drop trigger if exists album_lineup_research_answered on library.research_answers;
create trigger album_lineup_research_answered after insert on library.research_answers
  for each row when (new.subject_kind = 'album' and new.is_current) execute function library.album_lineup_source_asked();
drop trigger if exists album_lineup_research_forgotten on library.research_answers;
create trigger album_lineup_research_forgotten after delete on library.research_answers
  for each row when (old.subject_kind = 'album' and old.is_current) execute function library.album_lineup_source_asked();
drop trigger if exists album_lineup_research_changed on library.research_answers;
create trigger album_lineup_research_changed
  after update of is_current, second_opinion_due, round, verdict, later_looked_at on library.research_answers
  for each row when (new.subject_kind = 'album'
    and (old.is_current, old.second_opinion_due, old.round, old.verdict, old.later_looked_at is null)
      is distinct from (new.is_current, new.second_opinion_due, new.round, new.verdict, new.later_looked_at is null))
  execute function library.album_lineup_source_asked();

-- An album's facts are written anew together: each statement queues its albums once.
create or replace function library.album_lineup_people_changed()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  insert into library.album_member_presence_queue (library_id, album_key)
  select distinct changed.library_id, changed.album_key from changed_facts changed
  where changed.field = 'person' and changed.album_key is not null;
  return null;
end $$;
drop trigger if exists album_lineup_people_insert on library.web_facts;
create trigger album_lineup_people_insert after insert on library.web_facts referencing new table as changed_facts
  for each statement execute function library.album_lineup_people_changed();
drop trigger if exists album_lineup_people_update on library.web_facts;
create trigger album_lineup_people_update after update on library.web_facts referencing new table as changed_facts
  for each statement execute function library.album_lineup_people_changed();
drop trigger if exists album_lineup_people_delete on library.web_facts;
create trigger album_lineup_people_delete after delete on library.web_facts referencing old table as changed_facts
  for each statement execute function library.album_lineup_people_changed();
revoke all on function library.mark_lineup_unknown_album(), library.album_lineup_source_asked(),
  library.album_lineup_people_changed() from public;

-- A web page the library owner refuses, or takes back, no longer speaks for its album's lineup: 0625's trigger with
-- that column.
drop trigger if exists album_member_presence_web_page_changed on library.web_release_pages;
create trigger album_member_presence_web_page_changed
  after update of lineup, proves_album, rejected_at on library.web_release_pages
  for each row when ((old.lineup, old.proves_album, old.rejected_at is null) is distinct from (new.lineup, new.proves_album, new.rejected_at is null))
  execute function library.album_member_presence_source_changed();

-- 0625's one-time fill also writes what each source says. A library it has already gone over is gone over again, from
-- stored rows alone and counted on the Library status line; where both files run together every album still waits.
with queued as (
  insert into library.album_member_presence_queue (library_id, album_key)
  select albums.library_id, albums.album_key from library.local_albums albums
  where not exists (select 1 from library.album_member_presence_queue waiting
                    where waiting.library_id = albums.library_id and waiting.album_key = albums.album_key)
    and not exists (select 1 from library.album_lineup_sources known
                    where known.library_id = albums.library_id and known.album_key = albums.album_key)
  returning id, library_id
), counted as (
  select library_id, count(*)::integer as albums, max(id) as last_id from queued group by library_id
)
insert into library.album_member_presence_fill as fill (library_id, total, last_queue_id)
select library_id, albums, last_id from counted
on conflict (library_id) do update
set total = case when fill.completed_at is null then fill.total else 0 end + excluded.total,
    last_queue_id = excluded.last_queue_id, completed_at = null;

revoke all on table library.album_lineup_sources from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.album_lineup_sources to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.album_lineup_sources to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on table library.album_lineup_sources to album_haven_migrator;
  end if;
end $$;
