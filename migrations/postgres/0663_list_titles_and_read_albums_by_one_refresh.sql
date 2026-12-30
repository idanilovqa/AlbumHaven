-- depends on: 0659_read_an_albums_contributions_once.sql
-- depends on: 0661_list_titles_only_where_discogs_proves_one.sql
-- depends on: 0662_ask_for_no_album_when_no_title_changed.sql
-- MusicBrainz Delivery 8: one refresh of an album's Contribute items, with 0659's few reads and 0661's rule for titles.
--
-- 0661 replaced refresh_album_contributions as 0657 had it, so an album was read as often as before 0659. The trigger of
-- an album's changed answers calls refresh_known_album_contributions, which kept the older rule: it listed "Track titles
-- differ" wherever Discogs had a release at all, also with nothing to propose. Every refresh of an album now goes
-- through refresh_known_album_contributions, and that has 0661's rule.
--
-- Rollback: 0659's refresh_known_album_contributions and 0661's refresh_album_contributions again.

-- 0659's function; only the rule of "tracklist" is another one, 0661's.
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
             -- The release Discogs has for the album: the source outside the files that a change of titles needs.
             coalesce(fallback.discogs_release_id, case when lookups.state = 'found' then lookups.discogs_release_id end,
                      case when editions.state = 'matched' then editions.discogs_release_id end) as discogs_release_id,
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
      ('tracklist', release_mbid, case when discogs_release_id is not null
         and ('musicbrainz_tracklist_malformed' = any(reasons)
              or release_mbid is not null and 'part_number_style' = any(reasons))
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

create or replace function library.refresh_album_contributions(selected bigint[])
returns void language sql security definer set search_path = pg_catalog as $$
  select library.refresh_known_album_contributions(selected, '[]')
$$;

-- The rows the older rule listed with nothing to propose, found once by the index of the open rows of a kind. A row any
-- user has done something with stays as it is.
delete from library.musicbrainz_contribution_items items
using library.libraries owned, library.local_albums albums
left join library.local_album_musicbrainz_releases decision
  on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
left join library.local_album_discogs_releases fallback
  on fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
left join library.local_album_discogs_lookups lookups
  on lookups.library_id = albums.library_id and lookups.album_key = albums.album_key and lookups.state = 'found'
left join library.local_album_discogs_editions editions
  on editions.library_id = albums.library_id and editions.album_key = albums.album_key and editions.state = 'matched'
where items.library_id = owned.id and items.kind = 'tracklist' and items.is_open and albums.id = items.album_id
  and not exists (select 1 from library.musicbrainz_contribution_work work where work.item_id = items.id)
  and not library.discogs_may_prove_titles(albums.id, decision.release_mbid, coalesce(
    fallback.discogs_release_id, lookups.discogs_release_id, editions.discogs_release_id));
