-- depends on: 0484_apply_album_bonus_joins.sql
-- MusicBrainz Delivery 2: an album without a certain match lists the releases its look-up compared, and a release
-- picked by hand can be undone.
--
-- local_album_musicbrainz_release_suggestions (0427) already holds five release groups per album; the matcher now
-- fills it for every album it leaves undecided, in the transaction of its verdict. New: whom the release is credited
-- to, its number of songs and its year, each null where the look-up did not say. tracks_agree is null where only the
-- release's title was compared.
--
-- musicbrainz_release_choices: one row for each release picked by hand, with the album's rows of before
-- (musicbrainz_release_choice.py), read by its id when its Log History entry is opened or undone. This migration
-- makes none: a choice made earlier keeps no Undo.
--
-- The undecided albums are looked up once more, one queued job per artist (or per album without one), never beside an
-- active job; the existing paced queue runs them. Data only: no decision, tag or choice is changed here.
-- The albums that list candidate artists are marked once: their items now hold each artist's Discogs page.
--
-- Rollback: delete the queued jobs of the reason and the suggestions without tracks_agree, drop the table and the
-- columns, restore 0484's check and run 0426's function again.
alter table library.local_album_musicbrainz_release_suggestions
  alter column tracks_agree drop not null,
  add column if not exists artist_name text check (char_length(artist_name) between 1 and 1024),
  add column if not exists release_track_count integer check (release_track_count > 0),
  add column if not exists release_year smallint check (release_year between 1000 and 9999);

create table if not exists library.musicbrainz_release_choices (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  release_group_mbid uuid not null,
  release_mbid uuid,
  chosen_by_account_id bigint,
  chosen_at timestamptz not null,
  -- jsonb-bound: per album. The rows the choice replaced, each table's under its name.
  before jsonb not null check (jsonb_typeof(before) = 'object'),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);
create index if not exists musicbrainz_release_choices_album_idx
  on library.musicbrainz_release_choices (library_id, album_key);
comment on table library.musicbrainz_release_choices is
  'A MusicBrainz release picked by hand for an album, and the album''s rows before it, for its Undo.';

revoke all on table library.musicbrainz_release_choices from public;
revoke all on sequence library.musicbrainz_release_choices_id_seq from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.musicbrainz_release_choices to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, delete on table library.musicbrainz_release_choices to album_haven_app;
    grant usage, select on sequence library.musicbrainz_release_choices_id_seq to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.musicbrainz_release_choices to album_haven_migrator;
    grant usage, select on sequence library.musicbrainz_release_choices_id_seq to album_haven_migrator;
  end if;
end $$;

alter table library.musicbrainz_undone_writes
  drop constraint if exists musicbrainz_undone_writes_undo_ref_check;
alter table library.musicbrainz_undone_writes add constraint musicbrainz_undone_writes_undo_ref_check check (
  undo_ref ~ '^(tags|steps|cue_sheet|cue_tags):[0-9]{1,19}(,[0-9]{1,19}){0,99}$'
  or undo_ref ~ '^(bonus_join|release_choice):[0-9]{1,19}$');

-- 0426's marks, now also when a candidate artist gains or loses its Discogs page.
create or replace function library.mark_suggested_artist_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed_sql text;
  selected record;
begin
  if tg_table_name = 'musicbrainz_artists' then
    changed_sql := 'select n.mbid from old_rows o join new_rows n using (mbid)
                    where (o.canonical_name, o.disambiguation, o.artist_kind, o.discogs_artist_id)
                          is distinct from (n.canonical_name, n.disambiguation, n.artist_kind, n.discogs_artist_id)';
  else  -- musicbrainz_artist_countries
    changed_sql := case tg_op
      when 'INSERT' then 'select artist_mbid as mbid from new_rows'
      when 'DELETE' then 'select artist_mbid as mbid from old_rows'
      else 'select artist_mbid as mbid from (
              (select artist_mbid, country_code from new_rows except select artist_mbid, country_code from old_rows)
              union all
              (select artist_mbid, country_code from old_rows except select artist_mbid, country_code from new_rows)
            ) moved' end;
  end if;
  for selected in execute 'select distinct albums.library_id, albums.id
      from (select distinct mbid from (' || changed_sql || ') found) changed
      join library.local_album_artist_suggestions suggestions on suggestions.artist_mbid = changed.mbid
      join library.local_albums albums
        on albums.library_id = suggestions.library_id and albums.album_key = suggestions.album_key'
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
  return null;
end $$;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select albums.library_id, albums.artist_id, 'artist', 'musicbrainz_album_releases', 'release_candidates', 'queued',
       now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'unresolved' and decision.decision_source = 'automatic' and albums.artist_id is not null
  and decision.diagnostic is distinct from 'duplicate'
group by albums.library_id, albums.artist_id
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select albums.library_id, albums.id, 'album', 'musicbrainz_album_releases', 'release_candidates', 'queued',
       now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'unresolved' and decision.decision_source = 'automatic' and albums.artist_id is null
  and decision.diagnostic is distinct from 'duplicate'
on conflict (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
do nothing;

do $$
declare selected record;
begin
  for selected in
    select distinct albums.library_id, albums.id
    from library.local_album_artist_suggestions suggestions
    join integration.musicbrainz_artists artists
      on artists.mbid = suggestions.artist_mbid and artists.discogs_artist_id is not null
    join library.local_albums albums
      on albums.library_id = suggestions.library_id and albums.album_key = suggestions.album_key
  loop
    perform library.mark_problematic_album_dirty(selected.library_id, selected.id);
  end loop;
end $$;
