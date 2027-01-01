-- depends on: 0124_index_accent_insensitive_artist_search.sql
-- depends on: 0657_list_a_chosen_type_musicbrainz_has_otherwise.sql
-- depends on: 0660_match_changed_contribution_rows_once.sql
-- MusicBrainz Delivery 8: an album is listed under "Track titles differ" only where its review can propose a title.
-- A title is proposed where Discogs states the title of the files and MusicBrainz another one
-- (musicbrainz_contributions._tracklist_fields). The rows were listed wherever Discogs had a release at all, so some
-- opened with nothing to propose.
--
-- The rule is worked out for an album when something it rests on changes, and is stored as the row; no read of the list
-- works it out. Besides the changes the list followed before, these now count: the titles of the album's songs, the
-- tracks of its Discogs release and the tracks of its MusicBrainz release.
--
-- Rollback: 0657's refresh_album_contributions, 0660's refresh_contributions_by_discogs_release and 0650's
-- refresh_contributions_by_release again; drop the trigger and the three functions that are new here.

-- A title as it is compared: lower case, no accents, spaces or punctuation. What is left beyond a to z and 0 to 9 the
-- app spells in Latin letters before it compares; this does not, so such a title is never called different below.
create or replace function library.compared_title(value text)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select regexp_replace(library.fold_search_accents(normalize(value, NFKC)) collate "C",
                        U&'[\0001-/:-@[-`{-\007F\00A0\2010-\2015\2018-\201F\2026]+', '', 'g')
$$;

-- Whether the review of the album's tracks may find a title to propose. It says no only where that is certain; the
-- review pairs the tracks one by one and has the last word.
create or replace function library.discogs_may_prove_titles(selected_album bigint, selected_release uuid, selected_discogs bigint)
returns boolean language sql stable set search_path = pg_catalog as $$
  with files as materialized (
    select library.compared_title(coalesce(nullif(tracks.corrected_title, ''), tracks.title)) as title
    from library.local_tracks tracks where tracks.album_id = selected_album
  ), stated as materialized (
    select btrim(track.value ->> 'title') as title, library.compared_title(track.value ->> 'title') as compared,
           track.value ->> 'position' as numbered, coalesce(track.value ->> 'disc', '1') as disc,
           track.value ? 'suite' as in_suite,
           row_number() over (order by case when track.value ->> 'disc' ~ '^\d{1,4}$'
                                            then (track.value ->> 'disc')::integer else 1 end, track.place) as place
    from integration.discogs_releases discogs
    cross join lateral jsonb_array_elements(discogs.tracks) with ordinality track(value, place)
    where discogs.id = selected_discogs
  ), held as materialized (
    select track.value ->> 'title' as title, row_number() over (order by medium.place, track.place) as place
    from integration.musicbrainz_releases releases
    cross join lateral jsonb_array_elements(
      case when jsonb_typeof(releases.media) = 'array' then releases.media else '[]' end) with ordinality medium(value, place)
    cross join lateral jsonb_array_elements(
      case when jsonb_typeof(medium.value -> 'tracks') = 'array' then medium.value -> 'tracks' else '[]' end)
      with ordinality track(value, place)
    where releases.mbid = selected_release
  ), judged as materialized (
    -- Whether the files may have the title too. One with other letters may be any of them.
    select stated.*, stated.compared ~ '[^a-z0-9]' or exists (select 1 from files where title ~ '[^a-z0-9]')
                     or stated.compared in (select title from files) as may_agree
    from stated
  ), counted as (
    select (select count(*) from files) as files, (select count(*) from stated) as stated, (select count(*) from held) as held,
           -- A record's sides are its discs, and lettered or grouped parts may be one track.
           (select coalesce(bool_or(in_suite or numbered ~ '[A-Za-z]'), false) or count(distinct disc) > 1 from stated) as in_parts
  )
  select case
    when counted.stated = 0 then false
    -- No release is named: Discogs' titles are shown for a disc unless the files have another one on it.
    when selected_release is null then counted.in_parts or counted.stated <> counted.files
      or not exists (select 1 from judged where not may_agree)
    -- Fewer tracks than MusicBrainz has are never paired; more may be parts of one.
    when counted.stated <> counted.held then counted.stated > counted.held and counted.in_parts
    else exists (select 1 from judged join held using (place)
                 where judged.may_agree and judged.title <> '' and judged.title is distinct from held.title)
  end
  from counted
$$;

-- 0657's function; only the rule of "tracklist" is another one.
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
             -- No type on MusicBrainz, or another one than was chosen here. A type the app derived is no word against it.
             groups.mbid is not null and (groups.primary_type is null or types.source = 'user'
               and library.album_type_differs_on_musicbrainz(
                 types.album_type, groups.primary_type, groups.secondary_types)) as type_open,
             exists (select 1 from library.web_facts facts
                     where facts.library_id = albums.library_id and facts.album_key = albums.album_key
                       and facts.musicbrainz_has_at is null and facts.field <> 'note') as has_facts,
             -- The release Discogs has for the album: the source outside the files that a change of titles needs.
             coalesce(fallback.discogs_release_id, case when lookups.state = 'found' then lookups.discogs_release_id end,
                      case when editions.state = 'matched' then editions.discogs_release_id end) as discogs_release_id,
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
                        and library.release_detail_values(
                              releases.barcode, releases.release_date::text, releases.country, discogs.barcodes,
                              coalesce(discogs.released, discogs.release_year)::text, discogs.country) <> '{}')) as has_details,
             -- 0537's labels: the check ended for the present tags, nothing else found a release, and the owner
             -- has not put it away (their word on the album leaves a missing edition listed).
             editions.discogs_lacks is not null and not editions.search_outdated
               and (editions.not_on_discogs is null
                    or editions.not_on_discogs = 'album' and editions.discogs_lacks = 'edition')
               and fallback.discogs_release_id is null
               and (lookups.state = 'found' and lookups.discogs_release_id is not null) is not true as discogs_lacks
      from library.local_albums albums
      left join library.local_artists artists on artists.id = albums.artist_id
      left join library.local_album_musicbrainz_releases decision
        on decision.library_id = albums.library_id and decision.album_key = albums.album_key
      left join integration.musicbrainz_release_groups groups on groups.mbid = decision.release_group_mbid
      left join library.local_album_types types on types.album_id = albums.id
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
      ('tracklist', release_mbid, case when 'musicbrainz_tracklist_malformed' = any(reasons)
         or release_mbid is not null and 'part_number_style' = any(reasons)
         then library.discogs_may_prove_titles(facts.id, release_mbid, discogs_release_id) else false end),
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

-- 0660's function; the release's tracks count too.
create or replace function library.refresh_contributions_by_discogs_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[]; releases bigint[];
begin
  if tg_table_name = 'discogs_release_musicbrainz_releases' then
    select array_agg(discogs_release_id) into releases from new_rows;
  else
    select array_agg(new_rows.id) into releases
    from new_rows full join old_rows using (id)
    where (old_rows.barcodes, old_rows.released, old_rows.release_year, old_rows.country, old_rows.tracks)
          is distinct from (new_rows.barcodes, new_rows.released, new_rows.release_year, new_rows.country, new_rows.tracks);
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

-- 0650's function; the release's tracks count too.
create or replace function library.refresh_contributions_by_release()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare changed bigint[];
begin
  select array_agg(distinct albums.id) into changed
  from new_rows join old_rows using (mbid)
  join library.local_album_musicbrainz_releases decisions on decisions.release_mbid = new_rows.mbid
  join library.local_albums albums
    on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
  where (old_rows.barcode, old_rows.release_date, old_rows.country, old_rows.media)
        is distinct from (new_rows.barcode, new_rows.release_date, new_rows.country, new_rows.media);
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

-- A song's new title or corrected title: only the albums with a flag the titles matter to are looked at again. The full
-- join is 0660's; both sides of an update hold the same songs.
create or replace function library.refresh_contributions_by_song_title()
returns trigger language plpgsql security definer set search_path = pg_catalog set enable_seqscan = off as $$
declare changed bigint[];
begin
  select array_agg(albums.id) into changed
  from (
    select distinct new_rows.album_id
    from new_rows full join old_rows using (id)
    where (old_rows.title, old_rows.corrected_title) is distinct from (new_rows.title, new_rows.corrected_title)
  ) renamed
  join library.local_albums albums on albums.id = renamed.album_id
  where exists (
    select 1 from library.musicbrainz_contribution_flags flags
    where flags.library_id = albums.library_id and flags.album_key = albums.album_key and flags.target_kind = 'album'
      and flags.reason in ('musicbrainz_tracklist_malformed', 'part_number_style'));
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;

revoke all on function library.compared_title(text),
  library.discogs_may_prove_titles(bigint, uuid, bigint), library.refresh_contributions_by_song_title() from public;

drop trigger if exists contributions_retitle on library.local_tracks;
create trigger contributions_retitle after update on library.local_tracks
  referencing old table as old_rows new table as new_rows
  for each statement execute function library.refresh_contributions_by_song_title();

-- The rows listed before this migration: only their albums are gone through, once, from stored rows. The rule only got
-- narrower, so no other album gains a row.
do $$
declare listed bigint[];
begin
  select array_agg(distinct album_id) into listed
  from library.musicbrainz_contribution_items where kind = 'tracklist' and is_open and album_id is not null;
  if listed is not null then
    perform library.refresh_album_contributions(listed);
  end if;
end $$;
