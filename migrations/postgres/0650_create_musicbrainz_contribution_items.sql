-- depends on: 0600_create_local_album_types.sql
-- MusicBrainz Delivery 8: everything the library could contribute to MusicBrainz (or Discogs lacks), one row each.
--
-- library.musicbrainz_contribution_items is what the Contribute list pages over. The lookups' own answers (flags,
-- decisions, Discogs answers, web facts, recordings and works) refresh only the rows they touch, by key, in the
-- writer's own transaction; no request or worker recomputes the library. The values a form is filled with are read
-- from those answers when a contribution is opened, never stored here.
--
-- The one-time fill derives rows from stored answers only: it records no user action. The worker runs it a batch at
-- a time (library.fill_contributions), and the Contribute page shows how far it is.

create table if not exists library.musicbrainz_contribution_items (
  id bigint generated always as identity primary key,
  library_id bigint not null references library.libraries(id) on delete cascade,
  kind text not null check (kind in (
    'add_release', 'add_edition', 'tracklist', 'track_lengths', 'credits', 'release_details', 'release_type',
    'release_facts', 'add_artist', 'artist_link', 'aliases', 'memberships', 'artist_facts', 'recording_work',
    'duplicate_recordings', 'discogs_missing', 'discogs_facts')),
  -- What it is about, exactly one of: an album, an artist, a recording (with the one it may duplicate).
  album_id bigint references library.local_albums(id) on delete cascade,
  local_artist_id bigint,
  recording_mbid uuid,
  other_mbid uuid,
  subject text not null generated always as (
    case when album_id is not null then 'album:' || album_id::text
         when local_artist_id is not null then 'artist:' || local_artist_id::text
         else 'recording:' || recording_mbid::text || coalesce(':' || other_mbid::text, '') end) stored,
  -- The MusicBrainz entity the information belongs on; null while MusicBrainz has none.
  target_mbid uuid,
  title text not null,
  artist text not null default '',
  sort_title text not null generated always as (lower(left(title, 200))) stored,
  -- Whether the gap is still there, and since when it is not.
  is_open boolean not null default true,
  closed_at timestamptz,
  -- Closed because MusicBrainz now has the information, not because the album became something else.
  is_applied boolean not null default false,
  -- What the user did with it.
  state text not null default 'new' check (state in ('new', 'prepared', 'opened', 'submitted', 'dismissed')),
  -- The fields the user left on in the last review; null before one.
  chosen_fields text[] check (chosen_fields is null or cardinality(chosen_fields) <= 2000),
  state_by bigint references app.accounts(id) on delete set null,
  state_at timestamptz,
  -- After "submitted": when MusicBrainz is asked again whether it has the information, and how often it was.
  lookup_due_at timestamptz,
  lookup_count smallint not null default 0,
  created_at timestamptz not null default now(),
  -- The list's tab.
  view text not null generated always as (
    case when not is_open then case when is_applied and state in ('opened', 'submitted') then 'applied' else 'hidden' end
         when state in ('submitted', 'dismissed') then state else 'open' end) stored,
  foreign key (library_id, local_artist_id) references library.local_artists(library_id, id) on delete cascade,
  check (num_nonnulls(album_id, local_artist_id, recording_mbid) = 1),
  check (other_mbid is null or recording_mbid < other_mbid),
  check (is_open = (closed_at is null)),
  check ((state = 'new') = (state_at is null)),
  check (lookup_due_at is null or (is_open and state = 'submitted'))
);

create unique index if not exists musicbrainz_contribution_items_subject_idx
  on library.musicbrainz_contribution_items (library_id, subject, kind);
create index if not exists musicbrainz_contribution_items_view_idx
  on library.musicbrainz_contribution_items (library_id, view, sort_title, id);
create index if not exists musicbrainz_contribution_items_kind_idx
  on library.musicbrainz_contribution_items (library_id, view, kind, sort_title, id);
create index if not exists musicbrainz_contribution_items_album_idx
  on library.musicbrainz_contribution_items (album_id) where album_id is not null;
create index if not exists musicbrainz_contribution_items_artist_idx
  on library.musicbrainz_contribution_items (library_id, local_artist_id) where local_artist_id is not null;
create index if not exists musicbrainz_contribution_items_recording_idx
  on library.musicbrainz_contribution_items (recording_mbid) where recording_mbid is not null;
create index if not exists musicbrainz_contribution_items_other_idx
  on library.musicbrainz_contribution_items (other_mbid) where other_mbid is not null;
create index if not exists musicbrainz_contribution_items_lookup_idx
  on library.musicbrainz_contribution_items (lookup_due_at) where lookup_due_at is not null;

-- Which albums a Discogs release is the edition of, as 0404 has for the lookups.
create index if not exists local_album_discogs_editions_release_idx
  on library.local_album_discogs_editions (discogs_release_id) where discogs_release_id is not null;

-- A name as MusicBrainz and Discogs would both write it: no accents, case, punctuation or Discogs's "(2)".
create or replace function library.contribution_name_key(name text)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select coalesce(nullif(regexp_replace(replace(folded.name, '&', 'and'), '[^[:alnum:]]+', '', 'g'), ''), folded.name)
  from (select library.duplicate_identity_text(regexp_replace(name, '\s*\(\d+\)\s*$|\*$', '')) as name) folded
$$;

-- A UPC or EAN whose check digit is right.
create or replace function library.is_valid_barcode(barcode text)
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select coalesce(barcode ~ '^(\d{8}|\d{12,14})$' and (
    select sum(substr(reverse(barcode), place, 1)::integer * case when place % 2 = 0 then 3 else 1 end) % 10 = 0
    from generate_series(1, length(barcode)) place), false)
$$;

-- Saves what the given albums, artists or recordings lack now: `wanted` holds every open gap of theirs.
create or replace function library.save_contribution_items(
  albums bigint[], artists bigint[], recordings uuid[], wanted jsonb)
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  with gaps as (
    select * from jsonb_to_recordset(coalesce(wanted, '[]'::jsonb)) as gap(
      library_id bigint, kind text, album_id bigint, local_artist_id bigint, recording_mbid uuid, other_mbid uuid,
      target_mbid uuid, title text, artist text)
  )
  insert into library.musicbrainz_contribution_items as stored (
    library_id, kind, album_id, local_artist_id, recording_mbid, other_mbid, target_mbid, title, artist)
  select library_id, kind, album_id, local_artist_id, recording_mbid, other_mbid, target_mbid, title,
         coalesce(artist, '')
  from gaps order by library_id, album_id, local_artist_id, recording_mbid, other_mbid, kind
  on conflict (library_id, subject, kind) do update
  set target_mbid = excluded.target_mbid, title = excluded.title, artist = excluded.artist, is_open = true,
      closed_at = null, is_applied = false,
      -- A gap on another entity, or one back after a day, is a new one; a re-check that only blinked is not.
      -- A dismissal stays.
      (state, state_at, state_by, chosen_fields, lookup_due_at, lookup_count) = (
        select case when renewed.is_new then 'new' else stored.state end,
               case when not renewed.is_new then stored.state_at end,
               case when not renewed.is_new then stored.state_by end,
               case when not renewed.is_new then stored.chosen_fields end,
               case when not renewed.is_new then
                 case when stored.is_open then stored.lookup_due_at
                      -- As take_due_lookups spaces them.
                      when stored.state = 'submitted' and stored.lookup_count < 14
                      then now() + case when stored.lookup_count < 7 then interval '1 day' else interval '3 days' end
                 end end,
               case when renewed.is_new then 0 else stored.lookup_count end
        from (select stored.state <> 'dismissed' and (
                stored.target_mbid is not null and stored.target_mbid is distinct from excluded.target_mbid
                or stored.closed_at < now() - interval '1 day') is true as is_new) renewed)
  where (stored.target_mbid, stored.title, stored.artist, stored.is_open)
        is distinct from (excluded.target_mbid, excluded.title, excluded.artist, true);

  -- Gaps no longer there: one the user never touched goes; the others are kept with what became of them.
  with gone as (
    select items.id, items.state,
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
             when 'artist_facts' then exists (
               select 1 from library.web_facts facts
               where facts.library_id = items.library_id and facts.local_artist_id = items.local_artist_id
                 and facts.field not in ('member', 'note') and facts.musicbrainz_has_at is not null)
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
           or items.recording_mbid = any(recordings) or items.other_mbid = any(recordings))
      and not exists (
        select 1 from jsonb_to_recordset(coalesce(wanted, '[]'::jsonb)) as gap(
          library_id bigint, kind text, album_id bigint, local_artist_id bigint, recording_mbid uuid, other_mbid uuid)
        where gap.library_id = items.library_id and gap.kind = items.kind
          and (gap.album_id, gap.local_artist_id, gap.recording_mbid, gap.other_mbid)
              is not distinct from (items.album_id, items.local_artist_id, items.recording_mbid, items.other_mbid))
  ), removed as (
    delete from library.musicbrainz_contribution_items items using gone
    where items.id = gone.id and gone.state = 'new'
  )
  update library.musicbrainz_contribution_items items
  set is_open = false, closed_at = now(), is_applied = gone.is_applied, lookup_due_at = null
  from gone where items.id = gone.id and gone.state <> 'new';
end $$;

create or replace function library.refresh_album_contributions(selected bigint[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.save_contribution_items(selected, '{}', '{}', (
    with facts as (
      -- The names shown: a correction from its place in the Edits Queue on, else the tag's.
      select albums.id, albums.library_id, coalesce(albums.corrected_title, albums.title) as title,
             coalesce(albums.corrected_album_artist, artists.name) as artist,
             decision.release_group_mbid,
             case when decision.state = 'release' then decision.release_mbid end as release_mbid,
             flagged.reasons, lookups.mb_needs_update is not null as edition_missing,
             groups.mbid is not null and groups.primary_type is null as untyped,
             exists (select 1 from library.web_facts facts
                     where facts.library_id = albums.library_id and facts.album_key = albums.album_key
                       and facts.musicbrainz_has_at is null and facts.field <> 'note') as has_facts,
             -- What the decided release leaves empty and its own Discogs release says.
             exists (
               select 1
               from integration.musicbrainz_releases releases
               join integration.discogs_releases discogs on discogs.id = coalesce(
                 fallback.discogs_release_id, case when lookups.state = 'found' then lookups.discogs_release_id end,
                 case when editions.state = 'matched' then editions.discogs_release_id end)
               left join integration.discogs_release_musicbrainz_releases link
                 on link.discogs_release_id = discogs.id and link.release_mbid = releases.mbid
               where decision.state = 'release' and releases.mbid = decision.release_mbid
                 and (link.how = 'tracks'
                      or (link.how = 'url_relation'
                          or editions.discogs_release_id = discogs.id and editions.fit = 'exact')
                        and (releases.barcode is null and cardinality(discogs.barcodes) = 1
                               and library.is_valid_barcode(discogs.barcodes[1])
                             or releases.release_date is null
                               and coalesce(discogs.released, discogs.release_year) is not null
                             or releases.country is null and discogs.country is not null))) as has_details
      from library.local_albums albums
      left join library.local_artists artists on artists.id = albums.artist_id
      left join library.local_album_musicbrainz_releases decision
        on decision.library_id = albums.library_id and decision.album_key = albums.album_key
      left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
      left join library.local_album_discogs_releases fallback
        on fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
      left join library.local_album_discogs_lookups lookups
        on lookups.library_id = albums.library_id and lookups.album_key = albums.album_key
      left join library.local_album_discogs_editions editions
        on editions.library_id = albums.library_id and editions.album_key = albums.album_key
      cross join lateral (
        select coalesce(array_agg(flags.reason), '{}') as reasons
        from library.musicbrainz_contribution_flags flags
        where flags.library_id = albums.library_id and flags.album_key = albums.album_key
          and flags.target_kind = 'album') flagged
      where albums.id = any(selected)
    )
    select jsonb_agg(jsonb_build_object(
      'library_id', facts.library_id, 'kind', gap.kind, 'album_id', facts.id, 'target_mbid', gap.target_mbid,
      'title', facts.title, 'artist', facts.artist))
    from facts cross join lateral (values
      ('add_release', null::uuid, 'missing_from_musicbrainz' = any(reasons)),
      ('add_edition', release_group_mbid, not 'missing_from_musicbrainz' = any(reasons)
         and (edition_missing or 'musicbrainz_no_matching_edition' = any(reasons))),
      -- A release whose tracks hold a heading is not taken for the album's, so none may be named.
      ('tracklist', release_mbid, 'musicbrainz_tracklist_malformed' = any(reasons)
         or release_mbid is not null and 'part_number_style' = any(reasons)),
      ('track_lengths', release_mbid, release_mbid is not null
         and 'musicbrainz_track_length_missing' = any(reasons)),
      ('credits', release_mbid, release_mbid is not null
         and 'credit_repeats_artist' = any(reasons)),
      ('release_details', release_mbid, has_details),
      ('release_type', release_group_mbid, untyped),
      ('release_facts', coalesce(release_mbid, release_group_mbid),
         release_group_mbid is not null and has_facts and 'musicbrainz_lacks_web_facts' = any(reasons)),
      ('discogs_missing', null, 'missing_from_discogs' = any(reasons)),
      ('discogs_facts', null, has_facts and 'discogs_lacks_web_facts' = any(reasons))
    ) gap(kind, target_mbid, is_open)
    where gap.is_open));
end $$;

create or replace function library.refresh_artist_contributions(selected bigint[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.save_contribution_items('{}', selected, '{}', (
    with facts as (
      select artists.id, artists.library_id, artists.name, known.mbid, flagged.reasons,
             known.mbid is not null and known.discogs_artist_id is null and discogs.id is not null
               and identity.source is distinct from 'musicbrainz_relationship' as unlinked,
             known.mbid is not null and discogs.id is not null and exists (
               select 1 from (values (artists.name), (discogs.name)) named(name)
               where library.contribution_name_key(named.name) in (
                       select library.contribution_name_key(given)
                       from unnest(discogs.name || discogs.name_variations) given)
                 and library.contribution_name_key(named.name) not in (
                       select library.contribution_name_key(given)
                       from (select unnest(array[known.canonical_name, known.preferred_native_name])
                             union all
                             select aliases.alias_name from integration.musicbrainz_artist_aliases aliases
                             where aliases.artist_mbid = known.mbid) names(given)
                       where given is not null)) as unnamed,
             exists (select 1 from library.web_facts facts
                     where facts.library_id = artists.library_id and facts.local_artist_id = artists.id
                       and facts.musicbrainz_has_at is null and facts.field = 'member') as has_members,
             exists (select 1 from library.web_facts facts
                     where facts.library_id = artists.library_id and facts.local_artist_id = artists.id
                       and facts.musicbrainz_has_at is null and facts.field not in ('member', 'note')) as has_facts
      from library.local_artists artists
      left join library.local_artist_musicbrainz_matches matched
        on matched.library_id = artists.library_id and matched.local_artist_id = artists.id
       and matched.state = 'matched'
      left join integration.musicbrainz_artists known on known.mbid = matched.artist_mbid
      left join library.local_artist_discogs_identities identity
        on identity.library_id = artists.library_id and identity.local_artist_id = artists.id
       and identity.state = 'found'
      left join integration.discogs_artists discogs on discogs.id = identity.discogs_artist_id
      cross join lateral (
        select coalesce(array_agg(flags.reason), '{}') as reasons
        from library.musicbrainz_contribution_flags flags
        where flags.library_id = artists.library_id and flags.local_artist_id = artists.id
          and flags.target_kind = 'artist') flagged
      where artists.id = any(selected)
    )
    select jsonb_agg(jsonb_build_object(
      'library_id', facts.library_id, 'kind', gap.kind, 'local_artist_id', facts.id, 'target_mbid', gap.target_mbid,
      'title', facts.name, 'artist', facts.name))
    from facts cross join lateral (values
      ('add_artist', null::uuid, mbid is null and 'missing_from_musicbrainz' = any(reasons)),
      ('artist_link', mbid, unlinked),
      ('aliases', mbid, unnamed),
      ('memberships', mbid, mbid is not null and has_members and 'musicbrainz_lacks_web_facts' = any(reasons)),
      ('artist_facts', mbid, mbid is not null and has_facts and 'musicbrainz_lacks_web_facts' = any(reasons)),
      ('discogs_missing', null, 'missing_from_discogs' = any(reasons)),
      ('discogs_facts', null, 'discogs_lacks_web_facts' = any(reasons))
    ) gap(kind, target_mbid, is_open)
    where gap.is_open));
end $$;

-- A recording without a work that Delivery 5 inferred one for; and a local recording with the same artist credit,
-- title, comment and length as another on no release of its own: MusicBrainz may hold one recording twice. One no
-- release holds any more was merged already.
create or replace function library.refresh_recording_contributions(selected uuid[])
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare touched uuid[];
begin
  -- A song's other recordings are judged with it. "Various Artists" and MusicBrainz's other stand-ins share titles
  -- that say nothing, so only a recording itself is taken for them.
  select array_agg(distinct mbid) into touched from (
    select asked.mbid from unnest(selected) asked(mbid) where asked.mbid is not null
    union all
    select others.mbid
    from integration.musicbrainz_recordings own
    join integration.musicbrainz_recordings others
      on others.artist_mbid = own.artist_mbid and others.title_key = own.title_key
    where own.mbid = any(selected)
      and own.artist_mbid not in ('89ad4ac3-39f7-470e-963a-56509c546377', '125ec42a-7229-4250-afc5-e057484327fe')
  ) named;
  if touched is null then
    return;
  end if;
  perform library.save_contribution_items('{}', '{}', touched, (
    with held as (
      select recordings.*, libraries.library_id
      from integration.musicbrainz_recordings recordings
      cross join lateral (select distinct identity.library_id from library.local_track_identities identity
                          where identity.recording_mbid = recordings.mbid) libraries
      where recordings.mbid = any(touched)
    ), gaps as (
      select held.library_id, 'recording_work' as kind, held.mbid as recording_mbid, null::uuid as other_mbid,
             held.mbid as target_mbid, held.title, held.artist_credit as artist
      from held join library.inferred_recording_works inferred
        on inferred.library_id = held.library_id and inferred.recording_mbid = held.mbid
      union
      select held.library_id, 'duplicate_recordings', least(held.mbid, twin.mbid), greatest(held.mbid, twin.mbid),
             least(held.mbid, twin.mbid), held.title, held.artist_credit
      from held cross join lateral (
        select others.mbid from integration.musicbrainz_recordings others
        where others.artist_mbid = held.artist_mbid and others.title_key = held.title_key and others.mbid <> held.mbid
          and lower(others.title) = lower(held.title) and others.artist_credit = held.artist_credit
          and coalesce(others.disambiguation, '') = coalesce(held.disambiguation, '')
          and abs(others.length_ms - held.length_ms) <= 1000
          and exists (select 1 from integration.musicbrainz_release_recordings theirs
                      where theirs.recording_mbid = others.mbid)
          and not exists (
            select 1 from integration.musicbrainz_release_recordings mine
            join integration.musicbrainz_release_recordings theirs using (release_mbid)
            where mine.recording_mbid = held.mbid and theirs.recording_mbid = others.mbid)
        order by others.mbid limit 1) twin
      where held.title !~ '^\s*\[' and held.length_ms >= 30000
        and held.artist_mbid not in ('89ad4ac3-39f7-470e-963a-56509c546377', '125ec42a-7229-4250-afc5-e057484327fe')
    )
    -- Both recordings of a pair may be local, each with its own spelling of the title.
    select jsonb_agg(to_jsonb(gap)) from (
      select distinct on (library_id, kind, recording_mbid, other_mbid) * from gaps
      order by library_id, kind, recording_mbid, other_mbid, title) gap));
end $$;

-- The writers. Each trigger names the albums, artists or recordings its own rows are about.
create or replace function library.refresh_contributions_by_subject()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed_albums bigint[]; changed_artists bigint[];
begin
  if tg_op = 'DELETE' then
    select array_agg(distinct albums.id) into changed_albums
    from old_rows join library.local_albums albums using (library_id, album_key);
    select array_agg(distinct local_artist_id) into changed_artists from old_rows where local_artist_id is not null;
  else
    select array_agg(distinct albums.id) into changed_albums
    from new_rows join library.local_albums albums using (library_id, album_key);
    select array_agg(distinct local_artist_id) into changed_artists from new_rows where local_artist_id is not null;
  end if;
  if changed_albums is not null then
    perform library.refresh_album_contributions(changed_albums);
  end if;
  if changed_artists is not null then
    perform library.refresh_artist_contributions(changed_artists);
  end if;
  return null;
end $$;

create or replace function library.refresh_contributions_by_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[];
begin
  if tg_op = 'DELETE' then
    select array_agg(distinct albums.id) into changed
    from old_rows join library.local_albums albums using (library_id, album_key);
  else
    select array_agg(distinct albums.id) into changed
    from new_rows join library.local_albums albums using (library_id, album_key);
  end if;
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

create or replace function library.refresh_contributions_by_artist()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[];
begin
  if tg_op = 'DELETE' then
    select array_agg(distinct local_artist_id) into changed from old_rows;
  else
    select array_agg(distinct local_artist_id) into changed from new_rows;
  end if;
  if changed is not null then
    perform library.refresh_artist_contributions(changed);
  end if;
  return null;
end $$;

create or replace function library.refresh_contributions_by_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[];
begin
  select array_agg(distinct albums.id) into changed
  from new_rows join old_rows using (mbid)
  join library.local_album_musicbrainz_releases decisions on decisions.release_mbid = new_rows.mbid
  join library.local_albums albums
    on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
  where (old_rows.barcode, old_rows.release_date, old_rows.country)
        is distinct from (new_rows.barcode, new_rows.release_date, new_rows.country);
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

create or replace function library.refresh_contributions_by_release_group()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[];
begin
  select array_agg(distinct albums.id) into changed
  from new_rows join old_rows using (mbid)
  join library.local_album_musicbrainz_releases decisions on decisions.release_group_mbid = new_rows.mbid
  join library.local_albums albums
    on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
  where (old_rows.primary_type is null) <> (new_rows.primary_type is null);
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

-- A Discogs release's own facts, or the MusicBrainz release it was found to be.
create or replace function library.refresh_contributions_by_discogs_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[]; releases bigint[];
begin
  if tg_table_name = 'discogs_release_musicbrainz_releases' then
    select array_agg(discogs_release_id) into releases from new_rows;
  else
    select array_agg(new_rows.id) into releases
    from new_rows join old_rows using (id)
    where (old_rows.barcodes, old_rows.released, old_rows.release_year, old_rows.country)
          is distinct from (new_rows.barcodes, new_rows.released, new_rows.release_year, new_rows.country);
  end if;
  if releases is null then
    return null;
  end if;
  select array_agg(distinct albums.id) into changed
  from (
    select library_id, album_key from library.local_album_discogs_releases where discogs_release_id = any(releases)
    union
    select library_id, album_key from library.local_album_discogs_lookups
    where discogs_release_id = any(releases) and state = 'found'
    union
    select library_id, album_key from library.local_album_discogs_editions where discogs_release_id = any(releases)
  ) held
  join library.local_albums albums on albums.library_id = held.library_id and albums.album_key = held.album_key;
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

-- The names and links MusicBrainz and Discogs have for an artist.
create or replace function library.refresh_contributions_by_artist_names()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed bigint[];
  -- The matches and identities are indexed by library first.
  libraries bigint[] := array(select id from library.libraries);
begin
  if tg_table_name = 'musicbrainz_artist_aliases' then
    if tg_op = 'DELETE' then
      select array_agg(distinct matched.local_artist_id) into changed
      from old_rows join library.local_artist_musicbrainz_matches matched
        on matched.library_id = any(libraries) and matched.artist_mbid = old_rows.artist_mbid
       and matched.state = 'matched';
    else
      select array_agg(distinct matched.local_artist_id) into changed
      from new_rows join library.local_artist_musicbrainz_matches matched
        on matched.library_id = any(libraries) and matched.artist_mbid = new_rows.artist_mbid
       and matched.state = 'matched';
    end if;
  elsif tg_table_name = 'musicbrainz_artists' then
    select array_agg(distinct matched.local_artist_id) into changed
    from new_rows join old_rows using (mbid)
    join library.local_artist_musicbrainz_matches matched
      on matched.library_id = any(libraries) and matched.artist_mbid = new_rows.mbid and matched.state = 'matched'
    where (old_rows.canonical_name, old_rows.preferred_native_name, old_rows.discogs_artist_id)
          is distinct from (new_rows.canonical_name, new_rows.preferred_native_name, new_rows.discogs_artist_id);
  else
    select array_agg(distinct identity.local_artist_id) into changed
    from new_rows join old_rows using (id)
    join library.local_artist_discogs_identities identity
      on identity.library_id = any(libraries) and identity.discogs_artist_id = new_rows.id
     and identity.state = 'found'
    where (old_rows.name, old_rows.name_variations) is distinct from (new_rows.name, new_rows.name_variations);
  end if;
  if changed is not null then
    perform library.refresh_artist_contributions(changed);
  end if;
  return null;
end $$;

create or replace function library.refresh_contributions_by_recording()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed uuid[];
begin
  if tg_op = 'DELETE' then
    select array_agg(distinct recording_mbid) into changed from old_rows where recording_mbid is not null;
  elsif tg_table_name = 'local_track_identities' and tg_op = 'UPDATE' then
    select array_agg(distinct moved.recording_mbid) into changed
    from new_rows join old_rows using (track_id)
    cross join lateral (values (old_rows.recording_mbid), (new_rows.recording_mbid)) moved(recording_mbid)
    where old_rows.recording_mbid is distinct from new_rows.recording_mbid and moved.recording_mbid is not null;
  else
    select array_agg(distinct recording_mbid) into changed from new_rows where recording_mbid is not null;
  end if;
  if changed is not null then
    perform library.refresh_recording_contributions(changed);
  end if;
  return null;
end $$;

-- What MusicBrainz says of a recording itself. A new one matters once a track is it, which the trigger above sees,
-- or beside a local one of the same song.
create or replace function library.refresh_contributions_by_recording_text()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed uuid[];
begin
  if tg_op = 'INSERT' then
    select array_agg(mbid) into changed from new_rows;
  else
    select array_agg(new_rows.mbid) into changed
    from new_rows join old_rows using (mbid)
    where (old_rows.title, old_rows.title_key, old_rows.length_ms, old_rows.disambiguation, old_rows.artist_credit,
           old_rows.artist_mbid)
          is distinct from (new_rows.title, new_rows.title_key, new_rows.length_ms, new_rows.disambiguation,
                            new_rows.artist_credit, new_rows.artist_mbid);
  end if;
  if changed is not null then
    perform library.refresh_recording_contributions(changed);
  end if;
  return null;
end $$;

do $$
declare
  watched record;
  operation text;
begin
  for watched in select * from (values
    ('library.musicbrainz_contribution_flags', 'refresh_contributions_by_subject', array['insert', 'update', 'delete']),
    ('library.web_facts', 'refresh_contributions_by_subject', array['insert', 'update', 'delete']),
    ('library.local_album_musicbrainz_releases', 'refresh_contributions_by_album', array['insert', 'update', 'delete']),
    ('library.local_album_discogs_releases', 'refresh_contributions_by_album', array['insert', 'update', 'delete']),
    ('library.local_album_discogs_lookups', 'refresh_contributions_by_album', array['insert', 'update', 'delete']),
    ('library.local_album_discogs_editions', 'refresh_contributions_by_album', array['insert', 'update', 'delete']),
    ('library.local_artist_musicbrainz_matches', 'refresh_contributions_by_artist', array['insert', 'update', 'delete']),
    ('library.local_artist_discogs_identities', 'refresh_contributions_by_artist', array['insert', 'update', 'delete']),
    ('integration.musicbrainz_releases', 'refresh_contributions_by_release', array['update']),
    ('integration.musicbrainz_release_groups', 'refresh_contributions_by_release_group', array['update']),
    ('integration.discogs_releases', 'refresh_contributions_by_discogs_release', array['update']),
    ('integration.discogs_release_musicbrainz_releases', 'refresh_contributions_by_discogs_release',
     array['insert', 'update']),
    ('integration.musicbrainz_artists', 'refresh_contributions_by_artist_names', array['update']),
    ('integration.musicbrainz_artist_aliases', 'refresh_contributions_by_artist_names', array['insert', 'delete']),
    ('integration.discogs_artists', 'refresh_contributions_by_artist_names', array['update']),
    ('library.local_track_identities', 'refresh_contributions_by_recording', array['insert', 'update', 'delete']),
    ('library.inferred_recording_works', 'refresh_contributions_by_recording', array['insert', 'update', 'delete']),
    ('integration.musicbrainz_release_recordings', 'refresh_contributions_by_recording', array['insert', 'delete']),
    ('integration.musicbrainz_recordings', 'refresh_contributions_by_recording_text', array['insert', 'update'])
  ) listed(target, refresher, operations) loop
    execute format('revoke all on function library.%I() from public', watched.refresher);
    foreach operation in array watched.operations loop
      execute format('drop trigger if exists %I on %s', 'contributions_' || operation, watched.target);
      execute format(
        'create trigger %I after %s on %s referencing %s for each statement execute function library.%I()',
        'contributions_' || operation, operation, watched.target,
        case operation when 'insert' then 'new table as new_rows'
                       when 'delete' then 'old table as old_rows'
                       else 'old table as old_rows new table as new_rows' end,
        watched.refresher);
    end loop;
  end loop;
end $$;

-- A renamed or corrected album or artist keeps its rows under its new name; an undone correction gives the tag's back.
create or replace function library.rename_contributions()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_table_name = 'local_albums' then
    update library.musicbrainz_contribution_items items
    set title = coalesce(new.corrected_title, new.title),
        artist = coalesce(new.corrected_album_artist,
                          (select artists.name from library.local_artists artists where artists.id = new.artist_id), '')
    where items.album_id = new.id;
  else
    perform library.refresh_artist_contributions(array[new.id]);
    update library.musicbrainz_contribution_items items set artist = coalesce(albums.corrected_album_artist, new.name)
    from library.local_albums albums where albums.artist_id = new.id and items.album_id = albums.id;
  end if;
  return null;
end $$;
drop trigger if exists contributions_rename on library.local_albums;
create trigger contributions_rename
  after update of title, artist_id, corrected_title, corrected_album_artist on library.local_albums
  for each row when ((old.title, old.artist_id, old.corrected_title, old.corrected_album_artist)
                     is distinct from (new.title, new.artist_id, new.corrected_title, new.corrected_album_artist))
  execute function library.rename_contributions();
drop trigger if exists contributions_rename on library.local_artists;
create trigger contributions_rename after update of name on library.local_artists
  for each row when (old.name is distinct from new.name)
  execute function library.rename_contributions();

revoke all on function library.save_contribution_items(bigint[], bigint[], uuid[], jsonb),
  library.refresh_album_contributions(bigint[]), library.refresh_artist_contributions(bigint[]),
  library.refresh_recording_contributions(uuid[]), library.rename_contributions() from public;
revoke all on table library.musicbrainz_contribution_items from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.musicbrainz_contribution_items to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    -- Rows come and go only through the refreshes above; the app records what the user did. The schema's default
    -- privileges (0001) gave the app inserts and updates on every column.
    revoke all on table library.musicbrainz_contribution_items from album_haven_app;
    grant select on table library.musicbrainz_contribution_items to album_haven_app;
    grant update (state, state_at, state_by, chosen_fields, lookup_due_at, lookup_count)
      on table library.musicbrainz_contribution_items to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.musicbrainz_contribution_items to album_haven_migrator;
  end if;
end $$;

-- Once per library: the gaps the stored answers already show, a batch at a time. One row per library.
create table if not exists library.musicbrainz_contribution_fill (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  step text not null default 'albums' check (step in ('albums', 'artists', 'recordings', 'done')),
  -- The last album or artist done in this step, and the last recording.
  after_id bigint not null default 0,
  after_recording uuid,
  total integer not null check (total >= 0),
  done integer not null default 0 check (done >= 0),
  completed_at timestamptz,
  check ((step = 'done') = (completed_at is not null))
);
insert into library.musicbrainz_contribution_fill (library_id, total)
select libraries.id,
       (select count(*) from library.local_albums albums where albums.library_id = libraries.id)
       + (select count(*) from library.local_artists artists where artists.library_id = libraries.id)
       + (select count(distinct identities.recording_mbid) from library.local_track_identities identities
          where identities.library_id = libraries.id)
from library.libraries libraries
on conflict (library_id) do nothing;

-- One batch of one library's fill; false only when none is left (a second caller waits for the first's batch).
-- A library added later has no row: its answers arrive through the triggers above.
create or replace function library.fill_contributions(batch integer)
returns boolean language plpgsql security definer set search_path = pg_catalog as $$
declare
  fill library.musicbrainz_contribution_fill;
  ids bigint[];
  mbids uuid[];
  size integer := least(greatest(batch, 1), 2000);
  taken integer;
begin
  select * into fill from library.musicbrainz_contribution_fill
  where completed_at is null order by library_id limit 1 for update;
  if not found then
    return false;
  end if;
  if fill.step = 'albums' then
    ids := array(select id from library.local_albums
                 where library_id = fill.library_id and id > fill.after_id order by id limit size);
    perform library.refresh_album_contributions(ids);
  elsif fill.step = 'artists' then
    ids := array(select id from library.local_artists
                 where library_id = fill.library_id and id > fill.after_id order by id limit size);
    perform library.refresh_artist_contributions(ids);
  else
    mbids := array(select distinct recording_mbid from library.local_track_identities
                   where library_id = fill.library_id and recording_mbid is not null
                     and (fill.after_recording is null or recording_mbid > fill.after_recording)
                   order by recording_mbid limit size);
    perform library.refresh_recording_contributions(mbids);
  end if;
  taken := coalesce(cardinality(ids), cardinality(mbids), 0);
  update library.musicbrainz_contribution_fill stored
  set done = stored.done + taken,
      after_id = case when taken < size then 0 else coalesce(ids[taken], 0) end,
      after_recording = case when taken = size then mbids[taken] end,
      step = case when taken = size then stored.step
                  else case stored.step when 'albums' then 'artists' when 'artists' then 'recordings' else 'done' end end,
      completed_at = case when taken < size and stored.step = 'recordings' then now() end
  where stored.library_id = fill.library_id;
  return true;
end $$;
revoke all on function library.fill_contributions(integer) from public;
revoke all on table library.musicbrainz_contribution_fill from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.musicbrainz_contribution_fill to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    revoke all on table library.musicbrainz_contribution_fill from album_haven_app;
    grant select on table library.musicbrainz_contribution_fill to album_haven_app;
    grant execute on function library.fill_contributions(integer) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.musicbrainz_contribution_fill to album_haven_migrator;
    grant execute on function library.fill_contributions(integer) to album_haven_migrator;
  end if;
end $$;
