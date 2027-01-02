-- depends on: 0650_create_musicbrainz_contribution_items.sql
-- depends on: 0537_label_albums_discogs_lacks.sql
-- MusicBrainz Delivery 8: "Discogs: missing" in the Contribute list also names what the Discogs edition check found
-- missing (0537's discogs_lacks), by the rule of the labels "Discogs: Missing the album" and "Discogs: Missing the
-- edition": every release of the title was compared for the album's present tags, no Discogs release was found
-- another way, and the owner has not said "Not on Discogs". Before, only a research flag listed an album there.
--
-- 0650's triggers on local_album_discogs_editions, the lookups and the kept releases already refresh the album.
-- The albums listed before are refreshed by the one-time fill, from stored answers; no user action is recorded.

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
                             or releases.country is null and discogs.country is not null))) as has_details,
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
      ('discogs_missing', null, 'missing_from_discogs' = any(reasons) or discogs_lacks),
      ('discogs_facts', null, has_facts and 'discogs_lacks_web_facts' = any(reasons))
    ) gap(kind, target_mbid, is_open)
    where gap.is_open));
end $$;

-- The albums listed before this migration are gone through once more, a batch at a time by the worker
-- (library.fill_contributions), and the Contribute page shows how far it is. Stored answers only. A library made
-- after 0650 has no fill yet and gets one.
insert into library.musicbrainz_contribution_fill as fill (library_id, total)
select libraries.id,
       (select count(*) from library.local_albums albums where albums.library_id = libraries.id)
       + (select count(*) from library.local_artists artists where artists.library_id = libraries.id)
       + (select count(distinct identities.recording_mbid) from library.local_track_identities identities
          where identities.library_id = libraries.id)
from library.libraries libraries
on conflict (library_id) do update
set step = 'albums', after_id = 0, after_recording = null, done = 0, completed_at = null, total = excluded.total
where fill.step <> 'albums' or fill.after_id > 0;
