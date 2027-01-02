-- depends on: 0600_create_local_album_types.sql
-- depends on: 0655_give_each_user_their_own_contributions.sql
-- depends on: 0657_list_a_chosen_type_musicbrainz_has_otherwise.sql
-- The Contribute list's items of an album, found with fewer reads. What is listed stays as 0655 and 0657 have it.
--
-- 1. An answer that is stored again as it was refreshes nothing: its trigger compares the columns the gaps depend on.
-- 2. The trigger of an answer finds its album by key and hands it on, with the MusicBrainz decision where that is what
--    changed, so the refresh reads neither again.
-- 3. The artist's name is read for a gap that is there, not for every album.
-- 4. A release is compared with Discogs only when the album has a Discogs release.
-- 5. A chosen type is read from the choices, which hold no row for an album whose type the app found, and only where
--    MusicBrainz has a type to compare it with.
--
-- Rollback: create the two functions again as 0657 and 0650 have them and drop refresh_known_album_contributions.

-- "selected" are albums to look up; "known" are albums the caller has just read and whose key cannot change before it
-- commits: [{id, library_id, album_key, artist_id, title, artist, decision}], artist null where no correction names one,
-- decision being the album's stored MusicBrainz decision, or null where it has yet to be read.
create or replace function library.refresh_known_album_contributions(selected bigint[], known jsonb)
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.save_contribution_items(
    selected || array(select (album ->> 'id')::bigint from jsonb_array_elements(known) album), '{}', '{}', (
    with albums as (
      select found.id, found.library_id, found.album_key, found.artist_id,
             -- The names shown: a correction from its place in the Edits Queue on, else the tag's.
             coalesce(found.corrected_title, found.title) as title, found.corrected_album_artist as artist,
             null::jsonb as decision
      from library.local_albums found where found.id = any(selected)
      union all
      select album.id, album.library_id, album.album_key, album.artist_id, album.title, album.artist, album.decision
      from jsonb_to_recordset(known) album(
        id bigint, library_id bigint, album_key text, artist_id bigint, title text, artist text, decision jsonb)
    ), facts as (
      select albums.id, albums.library_id, albums.title, albums.artist, albums.artist_id,
             decision.release_group_mbid,
             case when decision.state = 'release' then decision.release_mbid end as release_mbid,
             flagged.reasons, lookups.mb_needs_update is not null as edition_missing,
             -- No type on MusicBrainz, or another one than was chosen here. A type the app derived is no word against it.
             groups.mbid is not null and (groups.primary_type is null or exists (
               select 1 from library.local_album_type_choices choices
               where choices.album_id = albums.id and library.album_type_differs_on_musicbrainz(
                 choices.album_type, groups.primary_type, groups.secondary_types))) as type_open,
             exists (select 1 from library.web_facts facts
                     where facts.library_id = albums.library_id and facts.album_key = albums.album_key
                       and facts.musicbrainz_has_at is null and facts.field <> 'note') as has_facts,
             -- A release Discogs has for the album: the source outside the files that a change of titles needs.
             coalesce(fallback.discogs_release_id, case when lookups.state = 'found' then lookups.discogs_release_id end,
                      case when editions.state = 'matched' then editions.discogs_release_id end) is not null as has_discogs,
             -- What the decided release leaves empty and its own Discogs release says. Most albums have none.
             case when fallback.discogs_release_id is null
                    and (lookups.state = 'found') is not true and (editions.state = 'matched') is not true then false
             else exists (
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
                        and library.release_detail_values(
                              releases.barcode, releases.release_date::text, releases.country, discogs.barcodes,
                              coalesce(discogs.released, discogs.release_year)::text, discogs.country) <> '{}')) end as has_details,
             -- 0537's labels: the check ended for the present tags, nothing else found a release, and the owner
             -- has not put it away (their word on the album leaves a missing edition listed).
             editions.discogs_lacks is not null and not editions.search_outdated
               and (editions.not_on_discogs is null
                    or editions.not_on_discogs = 'album' and editions.discogs_lacks = 'edition')
               and fallback.discogs_release_id is null
               and (lookups.state = 'found' and lookups.discogs_release_id is not null) is not true as discogs_lacks
      from albums
      left join lateral (
        select given.state, given.release_group_mbid, given.release_mbid
        from jsonb_to_record(albums.decision) given(state text, release_group_mbid uuid, release_mbid uuid)
        where albums.decision is not null
        union all
        select read.state, read.release_group_mbid, read.release_mbid
        from library.local_album_musicbrainz_releases read
        where albums.decision is null and read.library_id = albums.library_id and read.album_key = albums.album_key
      ) decision on true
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
    )
    select jsonb_agg(jsonb_build_object(
      'library_id', facts.library_id, 'kind', gap.kind, 'album_id', facts.id, 'target_mbid', gap.target_mbid,
      'title', facts.title,
      -- Read for a gap that is there alone.
      'artist', coalesce(facts.artist, (select artists.name from library.local_artists artists
                                        where artists.id = facts.artist_id))))
    from facts cross join lateral (values
      ('add_release', null::uuid, 'missing_from_musicbrainz' = any(reasons)),
      ('add_edition', release_group_mbid, not 'missing_from_musicbrainz' = any(reasons)
         and (edition_missing or 'musicbrainz_no_matching_edition' = any(reasons))),
      -- A release whose tracks hold a heading is not taken for the album's, so none may be named.
      ('tracklist', release_mbid, has_discogs and ('musicbrainz_tracklist_malformed' = any(reasons)
         or release_mbid is not null and 'part_number_style' = any(reasons))),
      ('track_lengths', release_mbid, release_mbid is not null
         and 'musicbrainz_track_length_missing' = any(reasons)),
      ('credits', release_mbid, release_mbid is not null
         and 'credit_repeats_artist' = any(reasons)),
      ('release_details', release_mbid, has_details),
      ('release_type', release_group_mbid, type_open),
      ('release_facts', coalesce(release_mbid, release_group_mbid),
         release_group_mbid is not null and has_facts and 'musicbrainz_lacks_web_facts' = any(reasons)),
      ('discogs_missing', null, 'missing_from_discogs' = any(reasons) or discogs_lacks),
      ('discogs_facts', null, has_facts and 'discogs_lacks_web_facts' = any(reasons))
    ) gap(kind, target_mbid, is_open)
    where gap.is_open));
end $$;

create or replace function library.refresh_album_contributions(selected bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  select library.refresh_known_album_contributions(selected, '[]')
$$;

-- An answer that comes or changes holds its album's key until its writer commits. One that goes holds nothing, so
-- its album is looked up by the refresh itself.
create or replace function library.refresh_contributions_by_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  ids bigint[];
  library_ids bigint[];
  album_keys text[];
  -- The MusicBrainz decision of each, where that is what changed.
  decisions jsonb[];
  known jsonb;
begin
  -- Each branch names only the transition tables its own trigger has, and the columns its own table has.
  if tg_op = 'DELETE' then
    select array_agg(distinct albums.id) into ids
    from old_rows join library.local_albums albums using (library_id, album_key);
    if ids is not null then
      perform library.refresh_album_contributions(ids);
    end if;
    return null;
  end if;
  -- The old rows are matched with the new ones by a full join: a session keeps the plan of its first call, and another
  -- join planned for one row compares each old row with each new one from then on. A row whose album got another key
  -- comes twice: the new key as an answer that came, the old one as nulls, which name no album below.
  if tg_op = 'INSERT' and tg_table_name = 'local_album_musicbrainz_releases' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key),
           array_agg(jsonb_build_object('state', new_rows.state, 'release_group_mbid', new_rows.release_group_mbid,
                                        'release_mbid', new_rows.release_mbid))
    into library_ids, album_keys, decisions from new_rows;
  elsif tg_op = 'INSERT' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key) into library_ids, album_keys from new_rows;
  elsif tg_table_name = 'local_album_musicbrainz_releases' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key),
           array_agg(jsonb_build_object('state', new_rows.state, 'release_group_mbid', new_rows.release_group_mbid,
                                        'release_mbid', new_rows.release_mbid))
    into library_ids, album_keys, decisions
    from new_rows full join old_rows using (library_id, album_key)
    where old_rows.album_key is null
       or (old_rows.state, old_rows.release_group_mbid, old_rows.release_mbid)
          is distinct from (new_rows.state, new_rows.release_group_mbid, new_rows.release_mbid);
  elsif tg_table_name = 'local_album_discogs_lookups' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key) into library_ids, album_keys
    from new_rows full join old_rows using (library_id, album_key)
    where old_rows.album_key is null
       or (old_rows.state, old_rows.discogs_release_id, old_rows.mb_needs_update is null)
          is distinct from (new_rows.state, new_rows.discogs_release_id, new_rows.mb_needs_update is null);
  elsif tg_table_name = 'local_album_discogs_editions' then
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key) into library_ids, album_keys
    from new_rows full join old_rows using (library_id, album_key)
    where old_rows.album_key is null
       or (old_rows.state, old_rows.discogs_release_id, old_rows.fit, old_rows.discogs_lacks, old_rows.search_outdated,
           old_rows.not_on_discogs)
          is distinct from
          (new_rows.state, new_rows.discogs_release_id, new_rows.fit, new_rows.discogs_lacks, new_rows.search_outdated,
           new_rows.not_on_discogs);
  else
    select array_agg(new_rows.library_id), array_agg(new_rows.album_key) into library_ids, album_keys
    from new_rows full join old_rows using (library_id, album_key)
    where old_rows.album_key is null or old_rows.discogs_release_id is distinct from new_rows.discogs_release_id;
  end if;
  if album_keys is null then
    return null;
  end if;
  select jsonb_agg(jsonb_build_object(
    'id', albums.id, 'library_id', albums.library_id, 'album_key', albums.album_key, 'artist_id', albums.artist_id,
    'title', coalesce(albums.corrected_title, albums.title), 'artist', albums.corrected_album_artist,
    'decision', changed.decision))
  into known
  from unnest(library_ids, album_keys, decisions) changed(library_id, album_key, decision)
  join library.local_albums albums using (library_id, album_key);
  if known is not null then
    perform library.refresh_known_album_contributions('{}', known);
  end if;
  return null;
end $$;

revoke all on function library.refresh_known_album_contributions(bigint[], jsonb) from public;
