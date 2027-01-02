-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- MusicBrainz Delivery 6: the one album type of each looked-up local album, kept by the database.
--
-- library.local_album_types is the only place a type is decided: the gallery's Album Type menu, artist sections and
-- Problematic Files read it by key. Its inputs (the album's MusicBrainz decision and release group, its Discogs
-- release, the user's own choice) refresh only the albums they touch, in the writer's own transaction, so no worker
-- or request recomputes the library. The raw types stay where they are stored (0190, 0405).
--
-- A row with type 'unknown' is an album whose lookup finished without a type; no row is an album still waiting for
-- one. The one-time fill at the end derives types from stored answers only: it records no user choice.

-- The user's own choice for an album no source gives a type. It outranks both sources.
create table if not exists library.local_album_type_choices (
  album_id bigint primary key references library.local_albums(id) on delete cascade,
  album_type text not null,
  chosen_by bigint references app.accounts(id) on delete set null,
  chosen_at timestamptz not null default now()
);

create table if not exists library.local_album_types (
  album_id bigint primary key references library.local_albums(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_type text not null,
  -- The fixed section an artist's page shows the album in: studio albums and EPs share one.
  parent_section text not null generated always as (
    case when album_type in ('studio', 'ep') then 'studio_ep' else album_type end) stored,
  source text check (source in ('user', 'musicbrainz', 'discogs')),
  -- What the album is, whichever copy or folder holds it: its release group, else its Discogs master or release,
  -- else the album itself.
  release_key text not null check (char_length(release_key) between 3 and 80),
  updated_at timestamptz not null default now(),
  check ((album_type = 'unknown') = (source is null))
);

do $$
declare
  types constant text := $types$('studio', 'ep', 'live', 'compilation', 'boxset', 'split', 'demo', 'single',
    'soundtrack', 'remix', 'dj_mix', 'mixtape_street', 'spokenword', 'interview', 'audiobook', 'broadcast', 'other'$types$;
begin
  if not exists (select 1 from pg_constraint where conname = 'local_album_type_choices_type_check') then
    execute 'alter table library.local_album_type_choices add constraint local_album_type_choices_type_check'
            ' check (album_type in ' || types || '))';
  end if;
  if not exists (select 1 from pg_constraint where conname = 'local_album_types_type_check') then
    execute 'alter table library.local_album_types add constraint local_album_types_type_check'
            ' check (album_type in ' || types || ', ''unknown''))';
  end if;
end $$;

create index if not exists local_album_types_release_key_idx
  on library.local_album_types (library_id, release_key);

-- MusicBrainz primary and secondary types (any case) as one type, or null when they name none. A box set is its own
-- type; otherwise the first secondary type below wins over the primary one. A secondary type the menu does not list
-- ("Audio drama") on a plain album is 'other'.
create or replace function library.album_type_of(primary_type text, secondary_types text[], box_set boolean)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select case when box_set then 'boxset' else coalesce(
    (select known.album_type
     from (values ('split', 'split', 1), ('demo', 'demo', 2), ('live', 'live', 3), ('compilation', 'compilation', 4),
                  ('soundtrack', 'soundtrack', 5), ('remix', 'remix', 6), ('dj-mix', 'dj_mix', 7),
                  ('mixtape/street', 'mixtape_street', 8), ('spokenword', 'spokenword', 9),
                  ('interview', 'interview', 10), ('audiobook', 'audiobook', 11)) known(raw, album_type, rank)
     where known.raw in (select lower(btrim(given)) from unnest(secondary_types) given)
     order by known.rank limit 1),
    case when lower(btrim(primary_type)) = 'album' or nullif(btrim(primary_type), '') is null then
           case when cardinality(coalesce(secondary_types, '{}')) > 0 then 'other' end end,
    case lower(btrim(primary_type)) when 'album' then 'studio' when 'ep' then 'ep' when 'single' then 'single'
      when 'broadcast' then 'broadcast' when 'other' then 'other' end) end
$$;

-- A Discogs release's formats ([{"name", "descriptions"}]) in the same terms.
create or replace function library.discogs_album_type(formats jsonb)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  with described as (
    select lower(btrim(described.value)) as word, format.place, described.place as word_place
    from jsonb_array_elements(case when jsonb_typeof(formats) = 'array' then formats else '[]' end)
      with ordinality format(value, place)
    cross join lateral jsonb_array_elements_text(
      case when jsonb_typeof(format.value -> 'descriptions') = 'array' then format.value -> 'descriptions'
           else '[]' end) with ordinality described(value, place)
  )
  select library.album_type_of(
    (select case word when 'ep' then 'ep' when 'mini-album' then 'ep' when 'single' then 'single'
              when 'maxi-single' then 'single' else 'album' end
     from described where word in ('album', 'lp', 'ep', 'mini-album', 'single', 'maxi-single')
     -- "LP" alone may only name the disc: a description of the work itself comes first.
     order by word = 'lp', place, word_place limit 1),
    (select coalesce(array_agg(case word when 'mixtape' then 'mixtape/street' when 'mixed' then 'dj-mix' else word end),
                     '{}')
     from described where word in ('compilation', 'live', 'soundtrack', 'remix', 'split', 'mixtape', 'mixed')),
    exists (select 1 from jsonb_array_elements(case when jsonb_typeof(formats) = 'array' then formats else '[]' end)
              format(value)
            where lower(btrim(format.value ->> 'name')) = 'box set'))
$$;

-- "Box set" said by a release's or release group's own title or comment.
create or replace function library.says_box_set(variadic texts text[])
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select coalesce(bool_or(given ~* '\mbox[ -]?set\M'), false) from unnest(texts) given
$$;

-- Recomputes the given albums by key, writes only what differs and marks those that become or stop being unknown
-- for the Problematic Files index.
create or replace function library.refresh_local_album_types(selected bigint[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare changed record;
begin
  -- Two writers of one album take turns, so the later one reads what the earlier one saved.
  perform 1 from library.local_album_types where album_id = any(selected) order by album_id for update;
  for changed in
    with facts as (
      select albums.id as album_id, albums.library_id, choices.album_type as chosen,
             library.album_type_of(
               groups.primary_type, groups.secondary_types,
               'box_set_discs' = any(decisions.signals)
                 or library.says_box_set(groups.title, groups.disambiguation, releases.title, releases.disambiguation)
             ) as musicbrainz_type,
             library.discogs_album_type(discogs.formats) as discogs_type,
             coalesce('mb:' || decisions.release_group_mbid, 'discogs-master:' || discogs.master_id,
                      'discogs-release:' || discogs.id, 'album:' || albums.id) as release_key,
             -- A lookup that ran out of its budget is not finished.
             (decisions.album_key is not null and decisions.diagnostic is distinct from 'budget_exhausted')
               or discogs.id is not null or choices.album_id is not null as looked_up
      from library.local_albums albums
      left join library.local_album_type_choices choices on choices.album_id = albums.id
      left join library.local_album_musicbrainz_releases decisions
        on decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
      left join integration.musicbrainz_release_groups groups on groups.mbid = decisions.release_group_mbid
      left join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      left join library.local_album_discogs_releases fallback
        on fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
      left join library.local_album_discogs_lookups lookups
        on lookups.library_id = albums.library_id and lookups.album_key = albums.album_key and lookups.state = 'found'
      left join integration.discogs_releases discogs
        on discogs.id = coalesce(fallback.discogs_release_id, lookups.discogs_release_id)
      where albums.id = any(selected)
    ), typed as (
      select album_id, library_id, release_key,
             coalesce(chosen, musicbrainz_type, discogs_type, 'unknown') as album_type,
             case when chosen is not null then 'user' when musicbrainz_type is not null then 'musicbrainz'
                  when discogs_type is not null then 'discogs' end as source
      from facts where looked_up
    ), before as (
      select album_id, library_id, album_type from library.local_album_types where album_id = any(selected)
    ), removed as (
      delete from library.local_album_types stored
      where stored.album_id = any(selected) and not exists (select 1 from typed where typed.album_id = stored.album_id)
    ), written as (
      insert into library.local_album_types as stored (album_id, library_id, album_type, source, release_key)
      select album_id, library_id, album_type, source, release_key from typed
      on conflict (album_id) do update
        set library_id = excluded.library_id, album_type = excluded.album_type, source = excluded.source,
            release_key = excluded.release_key, updated_at = now()
        where (stored.library_id, stored.album_type, stored.source, stored.release_key)
              is distinct from (excluded.library_id, excluded.album_type, excluded.source, excluded.release_key)
    )
    select album_id, coalesce(typed.library_id, before.library_id) as library_id
    from before full join typed using (album_id)
    where (before.album_type is not distinct from 'unknown') <> (typed.album_type is not distinct from 'unknown')
  loop
    perform library.mark_problematic_album_dirty(changed.library_id, changed.album_id);
  end loop;
end $$;
revoke all on function library.refresh_local_album_types(bigint[]) from public;

-- The per-album inputs: a decision, a Discogs answer, or a choice comes, goes or changes.
create or replace function library.refresh_album_types_by_key()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected bigint[];
begin
  -- Each branch names only the transition tables its own trigger has.
  if tg_op = 'DELETE' then
    select array_agg(albums.id) into selected
    from old_rows join library.local_albums albums using (library_id, album_key);
  else
    select array_agg(albums.id) into selected
    from new_rows join library.local_albums albums using (library_id, album_key);
  end if;
  if selected is not null then
    perform library.refresh_local_album_types(selected);
  end if;
  return null;
end $$;

create or replace function library.refresh_album_types_by_choice()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected bigint[];
begin
  if tg_op = 'DELETE' then
    select array_agg(album_id) into selected from old_rows;
  else
    select array_agg(album_id) into selected from new_rows;
  end if;
  if selected is not null then
    perform library.refresh_local_album_types(selected);
  end if;
  return null;
end $$;

-- The shared answers: what a release group, release or Discogs release says changes for each album decided on it.
create or replace function library.refresh_album_types_by_release_group()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected bigint[];
begin
  select array_agg(albums.id) into selected
  from new_rows join old_rows using (mbid)
  join library.local_album_musicbrainz_releases decisions on decisions.release_group_mbid = new_rows.mbid
  join library.local_albums albums
    on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
  where (old_rows.primary_type, old_rows.secondary_types, old_rows.title, old_rows.disambiguation)
        is distinct from (new_rows.primary_type, new_rows.secondary_types, new_rows.title, new_rows.disambiguation);
  if selected is not null then
    perform library.refresh_local_album_types(selected);
  end if;
  return null;
end $$;

create or replace function library.refresh_album_types_by_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected bigint[];
begin
  select array_agg(albums.id) into selected
  from new_rows join old_rows using (mbid)
  join library.local_album_musicbrainz_releases decisions on decisions.release_mbid = new_rows.mbid
  join library.local_albums albums
    on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
  where (old_rows.title, old_rows.disambiguation) is distinct from (new_rows.title, new_rows.disambiguation);
  if selected is not null then
    perform library.refresh_local_album_types(selected);
  end if;
  return null;
end $$;

create or replace function library.refresh_album_types_by_discogs_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected bigint[];
begin
  select array_agg(albums.id) into selected
  from new_rows join old_rows using (id)
  cross join lateral (
    select library_id, album_key from library.local_album_discogs_releases where discogs_release_id = new_rows.id
    union
    select library_id, album_key from library.local_album_discogs_lookups
    where discogs_release_id = new_rows.id and state = 'found') found
  join library.local_albums albums on albums.library_id = found.library_id and albums.album_key = found.album_key
  where (old_rows.formats, old_rows.master_id) is distinct from (new_rows.formats, new_rows.master_id);
  if selected is not null then
    perform library.refresh_local_album_types(selected);
  end if;
  return null;
end $$;

do $$
declare
  watched record;
  operation text;
begin
  for watched in select * from (values
    ('library.local_album_musicbrainz_releases', 'refresh_album_types_by_key', array['insert', 'update', 'delete']),
    ('library.local_album_discogs_releases', 'refresh_album_types_by_key', array['insert', 'update', 'delete']),
    ('library.local_album_discogs_lookups', 'refresh_album_types_by_key', array['insert', 'update', 'delete']),
    ('library.local_album_type_choices', 'refresh_album_types_by_choice', array['insert', 'update', 'delete']),
    ('integration.musicbrainz_release_groups', 'refresh_album_types_by_release_group', array['update']),
    ('integration.musicbrainz_releases', 'refresh_album_types_by_release', array['update']),
    ('integration.discogs_releases', 'refresh_album_types_by_discogs_release', array['update'])
  ) listed(target, refresher, operations) loop
    execute format('revoke all on function library.%I() from public', watched.refresher);
    foreach operation in array watched.operations loop
      execute format('drop trigger if exists %I on %s', 'album_types_' || operation, watched.target);
      execute format(
        'create trigger %I after %s on %s referencing %s for each statement execute function library.%I()',
        'album_types_' || operation, operation, watched.target,
        case operation when 'insert' then 'new table as new_rows'
                       when 'delete' then 'old table as old_rows'
                       else 'old table as old_rows new table as new_rows' end,
        watched.refresher);
    end loop;
  end loop;
end $$;

revoke all on table library.local_album_types, library.local_album_type_choices from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.local_album_types, library.local_album_type_choices to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.local_album_type_choices to album_haven_app;
    -- Only the refresh above writes types. The schema's default privileges (0001) gave the app inserts and updates.
    revoke all on table library.local_album_types from album_haven_app;
    grant select on table library.local_album_types to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.local_album_types, library.local_album_type_choices
      to album_haven_migrator;
  end if;
end $$;

-- Once: the types of the albums already looked up, and the Problematic Files marks of those left unknown.
select library.refresh_local_album_types(array(
  select albums.id from library.local_albums albums
  where exists (select 1 from library.local_album_musicbrainz_releases decisions
                where decisions.library_id = albums.library_id and decisions.album_key = albums.album_key)
     or exists (select 1 from library.local_album_discogs_releases fallback
                where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
     or exists (select 1 from library.local_album_discogs_lookups lookups
                where lookups.library_id = albums.library_id and lookups.album_key = albums.album_key)));
