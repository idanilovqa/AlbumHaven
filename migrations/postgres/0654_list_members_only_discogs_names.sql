-- depends on: 0650_create_musicbrainz_contribution_items.sql
-- depends on: 0651_return_new_musicbrainz_releases.sql
-- depends on: 0653_list_what_the_discogs_edition_check_lacks.sql
-- depends on: 0620_create_musicbrainz_artist_family.sql
-- depends on: 0530_create_album_discogs_editions.sql
-- MusicBrainz Delivery 8: "Members" in the Contribute list also names the members of a group that Discogs lists
-- and MusicBrainz's own page of the group does not (Delivery 7 stores that page; Delivery 4 Discogs's members).
-- Before, only members named by a web page were listed.
--
-- The two lists are compared only where both were read whole and the Discogs artist is certain. A member counts as
-- known to MusicBrainz by the Discogs link of its artist there, or by its name. The refreshes stay keyed: each
-- writer of a member list or of an artist's page refreshes the groups its own rows name, in its own transaction.

-- The members Discogs lists for a library's artist that MusicBrainz's page of it lacks, in Discogs's order, at
-- most 30. Empty: MusicBrainz names them all. Null: the two lists cannot be compared (yet).
create or replace function library.discogs_members_musicbrainz_lacks(
  selected_library bigint, selected_artist bigint)
returns text[] language sql stable set search_path = pg_catalog as $$
  select case when family.mbid is not null then array(
    select listed.name from integration.discogs_artist_relationships listed
    where listed.discogs_artist_id = discogs.id and listed.kind = 'member'
      and not exists (
        select 1 from integration.musicbrainz_artist_relationships stored
        join integration.musicbrainz_family_artists person
          on person.mbid = case when stored.forward then stored.artist_mbid else stored.related_mbid end
        where stored.relationship_type = 'member of band'
          -- On the group's page, or on the member's.
          and ((stored.artist_mbid = matched.artist_mbid and not stored.forward)
               or (stored.related_mbid = matched.artist_mbid and stored.forward))
          and (person.discogs_artist_id = listed.related_discogs_artist_id
               or library.contribution_name_key(listed.name) in (
                    library.contribution_name_key(person.name), library.contribution_name_key(person.native_name))))
    order by listed.position limit 30) end
  from library.local_artist_musicbrainz_matches matched
  join library.local_artist_discogs_identities identity
    on identity.library_id = matched.library_id and identity.local_artist_id = matched.local_artist_id
   and identity.state = 'found' and identity.certainty_tier is null
  join integration.discogs_artists discogs
    on discogs.id = identity.discogs_artist_id and discogs.relationships_read_at is not null
  left join integration.musicbrainz_family_artists family
    on family.mbid = matched.artist_mbid and family.read_at is not null and family.complete
   and family.merged_into is null
  where matched.library_id = selected_library and matched.local_artist_id = selected_artist
    and matched.state = 'matched'
$$;
revoke all on function library.discogs_members_musicbrainz_lacks(bigint, bigint) from public;

do $$
declare role_name text;
begin
  foreach role_name in array array['album_haven_app', 'album_haven_migrator'] loop
    if exists (select 1 from pg_roles where rolname = role_name) then
      execute format('grant execute on function library.discogs_members_musicbrainz_lacks(bigint, bigint) to %I',
                     role_name);
    end if;
  end loop;
end $$;

-- 0650's function; a "Members" gap that went is applied also when MusicBrainz now names every member Discogs lists.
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
      -- A new gap also forgets the way back from MusicBrainz's form and what came back (0651).
      (state, state_at, state_by, chosen_fields, return_key, returned_mbid, lookup_due_at, lookup_count) = (
        select case when renewed.is_new then 'new' else stored.state end,
               case when not renewed.is_new then stored.state_at end,
               case when not renewed.is_new then stored.state_by end,
               case when not renewed.is_new then stored.chosen_fields end,
               case when not renewed.is_new then stored.return_key end,
               case when not renewed.is_new then stored.returned_mbid end,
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

-- 0650's function; "Members" is open also for members only Discogs lists.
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
             cardinality(library.discogs_members_musicbrainz_lacks(artists.library_id, artists.id)) > 0
               as lacks_members,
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
      ('memberships', mbid, mbid is not null
         and (has_members and 'musicbrainz_lacks_web_facts' = any(reasons) or lacks_members is true)),
      ('artist_facts', mbid, mbid is not null and has_facts and 'musicbrainz_lacks_web_facts' = any(reasons)),
      ('discogs_missing', null, 'missing_from_discogs' = any(reasons)),
      ('discogs_facts', null, 'discogs_lacks_web_facts' = any(reasons))
    ) gap(kind, target_mbid, is_open)
    where gap.is_open));
end $$;

-- The writer of Discogs's member lists: one statement replaces an artist's list.
create or replace function library.refresh_contributions_by_members()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed bigint[];
  -- The matches and identities are indexed by library first.
  libraries bigint[] := array(select id from library.libraries);
begin
  if tg_op = 'DELETE' then
    select array_agg(distinct identity.local_artist_id) into changed
    from old_rows join library.local_artist_discogs_identities identity
      on identity.library_id = any(libraries) and identity.discogs_artist_id = old_rows.discogs_artist_id
     and identity.state = 'found'
    where old_rows.kind = 'member';
  else
    select array_agg(distinct identity.local_artist_id) into changed
    from new_rows join library.local_artist_discogs_identities identity
      on identity.library_id = any(libraries) and identity.discogs_artist_id = new_rows.discogs_artist_id
     and identity.state = 'found'
    where new_rows.kind = 'member';
  end if;
  if changed is not null then
    perform library.refresh_artist_contributions(changed);
  end if;
  return null;
end $$;
revoke all on function library.refresh_contributions_by_members() from public;

-- MusicBrainz's page of an artist was read: the artist itself (a group read whole, or no longer), and the groups a
-- member's page makes the member known in, by name or Discogs page. A page is stored in several statements (the
-- artist, then its relationships deleted and inserted again), so this runs once at the end of the transaction:
-- in between, a group would seem to have no members, and a row MusicBrainz applied would open and be lost.
-- Two rare cases wait for the group's own next read: a member's page that stops naming the group, and a member
-- merged into an artist MusicBrainz's copy here had no row for.
create or replace function library.refresh_contributions_by_artist_page()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed bigint[];
begin
  select array_agg(distinct matched.local_artist_id) into changed
  from (
    select new.mbid as group_mbid
    union all
    select case when relationships.forward then relationships.related_mbid else relationships.artist_mbid end
    from integration.musicbrainz_artist_relationships relationships
    where relationships.relationship_type = 'member of band'
      and (relationships.artist_mbid = new.mbid and relationships.forward
           or relationships.related_mbid = new.mbid and not relationships.forward)
  ) known
  join library.local_artist_musicbrainz_matches matched
    on matched.library_id = any(array(select id from library.libraries))
   and matched.artist_mbid = known.group_mbid and matched.state = 'matched';
  if changed is not null then
    perform library.refresh_artist_contributions(changed);
  end if;
  return null;
end $$;
revoke all on function library.refresh_contributions_by_artist_page() from public;

drop trigger if exists contributions_page on integration.musicbrainz_family_artists;
create constraint trigger contributions_page
after update of read_at, complete, merged_into, discogs_artist_id, name, native_name
on integration.musicbrainz_family_artists deferrable initially deferred for each row
when ((old.read_at, old.complete, old.merged_into, old.discogs_artist_id, old.name, old.native_name)
      is distinct from (new.read_at, new.complete, new.merged_into, new.discogs_artist_id, new.name, new.native_name))
execute function library.refresh_contributions_by_artist_page();

do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on integration.discogs_artist_relationships', 'contributions_' || operation);
    execute format(
      'create trigger %I after %s on integration.discogs_artist_relationships referencing %s for each statement'
      ' execute function library.refresh_contributions_by_members()', 'contributions_' || operation, operation,
      case operation when 'insert' then 'new table as new_rows'
                     when 'delete' then 'old table as old_rows'
                     else 'old table as old_rows new table as new_rows' end);
  end loop;
end $$;

-- The artists listed before this migration are gone through once more, a batch at a time by the worker
-- (library.fill_contributions), and the Contribute page shows how far it is. Stored answers only. A fill still at
-- its albums (0653 starts it there) reaches the artists by itself.
update library.musicbrainz_contribution_fill fill
set step = 'artists', after_id = 0, after_recording = null, completed_at = null,
    done = (select count(*) from library.local_albums albums where albums.library_id = fill.library_id)
where fill.step <> 'albums';
