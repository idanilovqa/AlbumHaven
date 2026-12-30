-- depends on: 0654_list_members_only_discogs_names.sql
-- MusicBrainz Delivery 8: each user has their own contributions, and albums missing from a MusicBrainz series are listed.
--
-- 1. library.musicbrainz_contribution_work: what one user did with one gap. Every user may contribute, each under
--    their own MusicBrainz account, so a draft, its chosen fields and its history belong to the user who made them;
--    library.musicbrainz_contribution_items keeps only what is true for the library: the gap itself. What was recorded
--    so far goes to the account it was recorded for (state_by); a row without one names nobody and is left out.
-- 2. library.musicbrainz_series_missing_albums: the albums a series' own list has (a book's edition, say) and MusicBrainz's
--    series lacks. Whatever knows such a list writes it; one gap per series ("series_albums") follows by trigger, and
--    an album MusicBrainz lists by now is marked, never offered.
-- Rollback: add the dropped columns of 0650 and 0651 again and fill them from one account's work; recreate 0654's
-- save_contribution_items; drop both tables, the two triggers and refresh_series_contributions.

create table if not exists library.musicbrainz_contribution_work (
  account_id bigint not null references app.accounts(id) on delete cascade,
  item_id bigint not null references library.musicbrainz_contribution_items(id) on delete cascade,
  state text not null check (state in ('prepared', 'opened', 'submitted', 'dismissed')),
  -- The fields left on in the last review; null before one.
  chosen_fields text[] check (chosen_fields is null or cardinality(chosen_fields) <= 2000),
  state_at timestamptz not null,
  -- The way back from MusicBrainz's release editor, and the release it made (0651).
  return_key uuid,
  returned_mbid uuid,
  primary key (account_id, item_id)
);
create index if not exists musicbrainz_contribution_work_item_idx on library.musicbrainz_contribution_work (item_id);
comment on table library.musicbrainz_contribution_work is
  'What each user did with a MusicBrainz contribution. A user''s own: no one else''s request reads or changes it.';

create table if not exists library.musicbrainz_series_missing_albums (
  library_id bigint not null references library.libraries(id) on delete cascade,
  series_mbid uuid not null,
  series_name text not null check (char_length(series_name) between 1 and 1024),
  release_group_mbid uuid not null,
  title text not null check (char_length(title) between 1 and 1024),
  artist text not null default '',
  -- The album's number in the list, as MusicBrainz's "number" attribute takes it; null when the list has none.
  list_number text check (list_number is null or char_length(list_number) between 1 and 64),
  -- jsonb-bound: per series album; the pages that say so, [{name, url}], five at most.
  sources jsonb not null check (jsonb_typeof(sources) = 'array' and jsonb_array_length(sources) between 1 and 5),
  stated_at timestamptz not null default now(),
  -- Since when MusicBrainz lists it in the series.
  musicbrainz_has_at timestamptz,
  primary key (library_id, series_mbid, release_group_mbid)
);
create index if not exists musicbrainz_series_missing_albums_group_idx
  on library.musicbrainz_series_missing_albums (release_group_mbid, series_mbid);
comment on table library.musicbrainz_series_missing_albums is
  'Albums a series'' own list has and MusicBrainz''s series lacks, with the pages that say so.';

alter table library.musicbrainz_contribution_items
  add column if not exists series_mbid uuid,
  -- A user who may start lookups submitted it: MusicBrainz is asked again (lookup_due_at).
  add column if not exists lookup_wanted boolean not null default false;

do $$
declare rule record;
begin
  if exists (select 1 from information_schema.columns where table_schema = 'library'
             and table_name = 'musicbrainz_contribution_items' and column_name = 'state') then
    insert into library.musicbrainz_contribution_work (
      account_id, item_id, state, chosen_fields, state_at, return_key, returned_mbid)
    select state_by, id, state, chosen_fields, state_at, return_key, returned_mbid
    from library.musicbrainz_contribution_items
    where state <> 'new' and state_by is not null
    on conflict do nothing;
    update library.musicbrainz_contribution_items set lookup_wanted = true
    where state = 'submitted' and state_by is not null;
    update library.musicbrainz_contribution_items set lookup_due_at = null
    where lookup_due_at is not null and state_by is null;
  end if;
  -- 0650 left its rules unnamed. The one on the state goes with that column below.
  for rule in
    select conname from pg_constraint
    where conrelid = 'library.musicbrainz_contribution_items'::regclass and contype = 'c'
      and (pg_get_constraintdef(oid) like '%discogs_facts%' or pg_get_constraintdef(oid) like '%num_nonnulls%')
  loop
    execute format('alter table library.musicbrainz_contribution_items drop constraint %I', rule.conname);
  end loop;
end $$;

-- The indexes on the view go with it.
alter table library.musicbrainz_contribution_items
  drop column if exists view,
  drop column if exists state,
  drop column if exists chosen_fields,
  drop column if exists state_by,
  drop column if exists state_at,
  drop column if exists return_key,
  drop column if exists returned_mbid;
alter table library.musicbrainz_contribution_items
  drop constraint if exists musicbrainz_contribution_items_lookup_rule,
  add constraint musicbrainz_contribution_items_kind_rule check (kind in (
    'add_release', 'add_edition', 'tracklist', 'track_lengths', 'credits', 'release_details', 'release_type',
    'release_facts', 'add_artist', 'artist_link', 'aliases', 'memberships', 'artist_facts', 'recording_work',
    'duplicate_recordings', 'series_albums', 'discogs_missing', 'discogs_facts')),
  add constraint musicbrainz_contribution_items_subject_rule
    check (num_nonnulls(album_id, local_artist_id, recording_mbid, series_mbid) = 1),
  add constraint musicbrainz_contribution_items_lookup_rule
    check (lookup_due_at is null or (is_open and lookup_wanted)),
  alter column subject set expression as (
    case when album_id is not null then 'album:' || album_id::text
         when local_artist_id is not null then 'artist:' || local_artist_id::text
         when series_mbid is not null then 'series:' || series_mbid::text
         else 'recording:' || recording_mbid::text || coalesce(':' || other_mbid::text, '') end);
create index if not exists musicbrainz_contribution_items_open_idx
  on library.musicbrainz_contribution_items (library_id, sort_title, id) where is_open;
create index if not exists musicbrainz_contribution_items_open_kind_idx
  on library.musicbrainz_contribution_items (library_id, kind, sort_title, id) where is_open;
create index if not exists musicbrainz_contribution_items_series_idx
  on library.musicbrainz_contribution_items (series_mbid) where series_mbid is not null;
-- 0650's index of the artists' rows holds those alone, which the check of a deleted artist cannot use.
create index if not exists musicbrainz_contribution_items_local_artist_idx
  on library.musicbrainz_contribution_items (library_id, local_artist_id);
drop index if exists library.musicbrainz_contribution_items_artist_idx;

-- 0654's function, for every user's own work and for series. The older refreshes call it without a series.
drop function if exists library.save_contribution_items(bigint[], bigint[], uuid[], jsonb);
create or replace function library.save_contribution_items(
  albums bigint[], artists bigint[], recordings uuid[], wanted jsonb, series uuid[] default '{}')
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  with gaps as (
    select * from jsonb_to_recordset(coalesce(wanted, '[]'::jsonb)) as gap(
      library_id bigint, kind text, album_id bigint, local_artist_id bigint, recording_mbid uuid, other_mbid uuid,
      series_mbid uuid, target_mbid uuid, title text, artist text)
  ), renewed as (
    -- A gap on another entity, or one back after a day, is a new one, and what was done with the old one is over; a
    -- re-check that only blinked is not. A dismissal stays.
    delete from library.musicbrainz_contribution_work work
    using gaps join library.musicbrainz_contribution_items items
      on items.library_id = gaps.library_id and items.kind = gaps.kind
     and (items.album_id, items.local_artist_id, items.recording_mbid, items.other_mbid, items.series_mbid)
         is not distinct from (gaps.album_id, gaps.local_artist_id, gaps.recording_mbid, gaps.other_mbid, gaps.series_mbid)
    where work.item_id = items.id and work.state <> 'dismissed'
      and (items.target_mbid is not null and items.target_mbid is distinct from gaps.target_mbid
           or items.closed_at < now() - interval '1 day')
  )
  insert into library.musicbrainz_contribution_items as stored (
    library_id, kind, album_id, local_artist_id, recording_mbid, other_mbid, series_mbid, target_mbid, title,
    artist)
  select library_id, kind, album_id, local_artist_id, recording_mbid, other_mbid, series_mbid, target_mbid, title,
         coalesce(artist, '')
  from gaps order by library_id, album_id, local_artist_id, recording_mbid, other_mbid, series_mbid, kind
  on conflict (library_id, subject, kind) do update
  set target_mbid = excluded.target_mbid, title = excluded.title, artist = excluded.artist, is_open = true,
      closed_at = null, is_applied = false,
      (lookup_wanted, lookup_due_at, lookup_count) = (
        select not renewed.is_new and stored.lookup_wanted,
               case when renewed.is_new then null
                    when stored.is_open then stored.lookup_due_at
                    -- As take_due_lookups spaces them.
                    when stored.lookup_wanted and stored.lookup_count < 14
                    then now() + case when stored.lookup_count < 7 then interval '1 day' else interval '3 days' end end,
               case when renewed.is_new then 0 else stored.lookup_count end
        from (select (stored.target_mbid is not null and stored.target_mbid is distinct from excluded.target_mbid
                      or stored.closed_at < now() - interval '1 day') is true as is_new) renewed)
  where (stored.target_mbid, stored.title, stored.artist, stored.is_open)
        is distinct from (excluded.target_mbid, excluded.title, excluded.artist, true);

  -- Gaps no longer there: one no user touched goes; the others are kept with what became of them.
  with gone as (
    select items.id, exists (select 1 from library.musicbrainz_contribution_work work
                             where work.item_id = items.id) as is_touched,
           case items.kind
             when 'add_release' then decision.release_group_mbid is not null
             when 'add_edition' then decision.state is not distinct from 'release'
             when 'add_artist' then matched.artist_mbid is not null
             when 'recording_work' then exists (
               select 1 from integration.musicbrainz_recording_works links
               where links.recording_mbid = items.recording_mbid)
             -- Merged: no release holds one of them any more.
             when 'duplicate_recordings' then exists (
               select 1 from (values (items.recording_mbid), (items.other_mbid)) pair(mbid)
               where not exists (select 1 from integration.musicbrainz_release_recordings held
                                 where held.recording_mbid = pair.mbid))
             when 'release_facts' then exists (
               select 1 from library.web_facts facts
               where facts.library_id = album.library_id and facts.album_key = album.album_key
                 and facts.musicbrainz_has_at is not null)
             when 'memberships' then exists (
               select 1 from library.web_facts facts
               where facts.library_id = items.library_id and facts.local_artist_id = items.local_artist_id
                 and facts.field = 'member' and facts.musicbrainz_has_at is not null)
               -- Discogs lists members, and MusicBrainz now names every one.
               -- (Discogs dropping the member it alone listed reads the same: the lists cannot tell.)
               or library.discogs_members_musicbrainz_lacks(items.library_id, items.local_artist_id) = '{}'
                  and not exists (
                    select 1 from library.web_facts facts
                    where facts.library_id = items.library_id and facts.local_artist_id = items.local_artist_id
                      and facts.field = 'member' and facts.musicbrainz_has_at is null)
                  and exists (
                    select 1 from library.local_artist_discogs_identities identity
                    join integration.discogs_artist_relationships listed
                      on listed.discogs_artist_id = identity.discogs_artist_id and listed.kind = 'member'
                    where identity.library_id = items.library_id and identity.local_artist_id = items.local_artist_id
                      and identity.state = 'found')
             when 'artist_facts' then exists (
               select 1 from library.web_facts facts
               where facts.library_id = items.library_id and facts.local_artist_id = items.local_artist_id
                 and facts.field not in ('member', 'note') and facts.musicbrainz_has_at is not null)
             when 'series_albums' then exists (
               select 1 from library.musicbrainz_series_missing_albums listed
               where listed.library_id = items.library_id and listed.series_mbid = items.series_mbid
                 and listed.musicbrainz_has_at is not null)
             else items.target_mbid is null
               or items.target_mbid in (decision.release_mbid, decision.release_group_mbid, matched.artist_mbid)
           end is true as is_applied
    from library.musicbrainz_contribution_items items
    left join library.local_albums album on album.id = items.album_id
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = album.library_id and decision.album_key = album.album_key
    left join library.local_artist_musicbrainz_matches matched
      on matched.library_id = items.library_id and matched.local_artist_id = items.local_artist_id
     and matched.state = 'matched'
    where items.is_open
      and (items.album_id = any(albums) or items.local_artist_id = any(artists)
           or items.recording_mbid = any(recordings) or items.other_mbid = any(recordings)
           or items.series_mbid = any(series))
      and not exists (
        select 1 from jsonb_to_recordset(coalesce(wanted, '[]'::jsonb)) as gap(
          library_id bigint, kind text, album_id bigint, local_artist_id bigint, recording_mbid uuid, other_mbid uuid,
          series_mbid uuid)
        where gap.library_id = items.library_id and gap.kind = items.kind
          and (gap.album_id, gap.local_artist_id, gap.recording_mbid, gap.other_mbid, gap.series_mbid)
              is not distinct from (items.album_id, items.local_artist_id, items.recording_mbid, items.other_mbid,
                                    items.series_mbid))
  ), removed as (
    delete from library.musicbrainz_contribution_items items using gone
    where items.id = gone.id and not gone.is_touched
  )
  update library.musicbrainz_contribution_items items
  set is_open = false, closed_at = now(), is_applied = gone.is_applied, lookup_due_at = null
  from gone where items.id = gone.id and gone.is_touched;
end $$;

create or replace function library.refresh_series_contributions(selected uuid[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.save_contribution_items('{}', '{}', '{}', (
    select jsonb_agg(jsonb_build_object(
      'library_id', gap.library_id, 'kind', 'series_albums', 'series_mbid', gap.series_mbid,
      'target_mbid', gap.series_mbid, 'title', gap.title, 'artist', ''))
    from (
      select listed.library_id, listed.series_mbid, coalesce(min(known.name), min(listed.series_name)) as title
      from library.musicbrainz_series_missing_albums listed
      left join integration.musicbrainz_series known on known.mbid = listed.series_mbid
      where listed.series_mbid = any(selected) and listed.musicbrainz_has_at is null
      group by listed.library_id, listed.series_mbid) gap), selected);

  -- MusicBrainz's page takes some albums at a time. Once it has every album a user submitted, the rest is to do again.
  delete from library.musicbrainz_contribution_work work using library.musicbrainz_contribution_items items
  where items.series_mbid = any(selected) and items.is_open and work.item_id = items.id and work.state = 'submitted'
    and cardinality(work.chosen_fields) > 0 and not exists (
      select 1 from library.musicbrainz_series_missing_albums listed
      where listed.library_id = items.library_id and listed.series_mbid = items.series_mbid
        and listed.musicbrainz_has_at is null
        and 'album:' || listed.release_group_mbid::text = any(work.chosen_fields));
  update library.musicbrainz_contribution_items items
  set lookup_wanted = false, lookup_due_at = null, lookup_count = 0
  where items.series_mbid = any(selected) and items.lookup_wanted and not exists (
    select 1 from library.musicbrainz_contribution_work work where work.item_id = items.id and work.state = 'submitted');
end $$;

create or replace function library.refresh_contributions_by_series()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed uuid[];
begin
  if tg_op = 'DELETE' then
    select array_agg(distinct series_mbid) into changed from old_rows;
  else
    select array_agg(distinct series_mbid) into changed from new_rows;
  end if;
  if changed is not null then
    perform library.refresh_series_contributions(changed);
  end if;
  return null;
end $$;

-- MusicBrainz's own answer that an album is in the series, and a listed album it already has.
create or replace function library.mark_series_albums_musicbrainz_has()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_table_schema = 'integration' then
    update library.musicbrainz_series_missing_albums listed set musicbrainz_has_at = now()
    from new_rows
    where listed.release_group_mbid = new_rows.release_group_mbid and listed.series_mbid = new_rows.series_mbid
      and listed.musicbrainz_has_at is null;
    return null;
  end if;
  if new.musicbrainz_has_at is null and exists (
       select 1 from integration.musicbrainz_release_group_series links
       where links.release_group_mbid = new.release_group_mbid and links.series_mbid = new.series_mbid) then
    new.musicbrainz_has_at := now();
  end if;
  return new;
end $$;

drop trigger if exists contributions_known on library.musicbrainz_series_missing_albums;
create trigger contributions_known before insert or update on library.musicbrainz_series_missing_albums
  for each row execute function library.mark_series_albums_musicbrainz_has();
drop trigger if exists contributions_series_listed on integration.musicbrainz_release_group_series;
create trigger contributions_series_listed after insert on integration.musicbrainz_release_group_series
  referencing new table as new_rows for each statement
  execute function library.mark_series_albums_musicbrainz_has();
do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on library.musicbrainz_series_missing_albums', 'contributions_' || operation);
    execute format(
      'create trigger %I after %s on library.musicbrainz_series_missing_albums referencing %s for each statement'
      ' execute function library.refresh_contributions_by_series()', 'contributions_' || operation, operation,
      case operation when 'delete' then 'old table as old_rows' else 'new table as new_rows' end);
  end loop;
end $$;

revoke all on function library.save_contribution_items(bigint[], bigint[], uuid[], jsonb, uuid[]),
  library.refresh_series_contributions(uuid[]), library.refresh_contributions_by_series(),
  library.mark_series_albums_musicbrainz_has() from public;
revoke all on table library.musicbrainz_contribution_work, library.musicbrainz_series_missing_albums from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.musicbrainz_contribution_work, library.musicbrainz_series_missing_albums
      to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant update (lookup_wanted) on table library.musicbrainz_contribution_items to album_haven_app;
    grant select, insert, update, delete on table library.musicbrainz_contribution_work,
      library.musicbrainz_series_missing_albums to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.musicbrainz_contribution_work,
      library.musicbrainz_series_missing_albums to album_haven_migrator;
  end if;
end $$;
