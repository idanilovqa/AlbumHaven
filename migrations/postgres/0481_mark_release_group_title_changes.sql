-- depends on: 0260_bound_musicbrainz_correction_reads.sql
-- MusicBrainz Delivery 2. No stored row is changed here; albums are only marked for the corrections refresh.
--
-- An album's title is compared with its release group's title when the release's title only puts a series heading
-- before it (musicbrainz_correction_kinds.album_title_target), so the group's title is a comparison input. A group
-- stored or given another title marks the albums whose decision names a release of that group. Each trigger runs
-- once per statement over its transition tables: a matching run that rewrites thousands of groups with their titles
-- unchanged marks nothing, and the marks are found by key (the releases' group index, the decisions' release index).
--
-- Rollback: drop the two triggers and the function; the albums marked here are compared once more, which changes
-- nothing for an album whose comparison holds.

create or replace function library.mark_musicbrainz_release_group_albums()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_OP = 'INSERT' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id
    from (select stored.mbid from release_group_changed_rows stored) changed
    join integration.musicbrainz_releases releases on releases.release_group_mbid = changed.mbid
    join library.local_album_musicbrainz_releases decision on decision.release_mbid = releases.mbid
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key;
  else
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id
    from (select new_rows.mbid
          from release_group_changed_rows new_rows
          join release_group_old_rows old_rows on old_rows.mbid = new_rows.mbid
          where old_rows.title is distinct from new_rows.title) changed
    join integration.musicbrainz_releases releases on releases.release_group_mbid = changed.mbid
    join library.local_album_musicbrainz_releases decision on decision.release_mbid = releases.mbid
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key;
  end if;
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_release_group_albums() from public;

drop trigger if exists musicbrainz_correction_release_group_insert on integration.musicbrainz_release_groups;
create trigger musicbrainz_correction_release_group_insert
  after insert on integration.musicbrainz_release_groups
  referencing new table as release_group_changed_rows
  for each statement execute function library.mark_musicbrainz_release_group_albums();
drop trigger if exists musicbrainz_correction_release_group_update on integration.musicbrainz_release_groups;
create trigger musicbrainz_correction_release_group_update
  after update on integration.musicbrainz_release_groups
  referencing old table as release_group_old_rows new table as release_group_changed_rows
  for each statement execute function library.mark_musicbrainz_release_group_albums();

-- The albums stored before this migration whose release title is longer than and ends with its group's title: the
-- comparisons the rule can change, once each.
insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_album_musicbrainz_releases decision
join integration.musicbrainz_releases releases on releases.mbid = decision.release_mbid
join integration.musicbrainz_release_groups release_groups on release_groups.mbid = releases.release_group_mbid
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where length(releases.title) > length(release_groups.title)
  and right(lower(releases.title), length(release_groups.title)) = lower(release_groups.title);
