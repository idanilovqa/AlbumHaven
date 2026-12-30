-- depends on: 0661_list_titles_only_where_discogs_proves_one.sql
-- A save of songs that changes no title reads no album for the Contribute list.
--
-- 0661 found the retitled songs and their albums in one statement. A session keeps the plan of its first call, and one
-- made for a large update may go through every album, also for a later save of one song. The songs are now compared
-- first, from the statement's own rows alone, and only the albums of retitled ones are looked up, by key.
-- The same albums are refreshed as before. The trigger stays. Changes no rows. Rollback: 0661's function again.
create or replace function library.refresh_contributions_by_song_title()
returns trigger language plpgsql security definer set search_path = pg_catalog set enable_seqscan = off as $$
declare retitled bigint[]; changed bigint[];
begin
  -- 0660's full join; both sides of an update hold the same songs.
  select array_agg(distinct new_rows.album_id) into retitled
  from new_rows full join old_rows using (id)
  where (old_rows.title, old_rows.corrected_title) is distinct from (new_rows.title, new_rows.corrected_title);
  if retitled is null then
    return null;
  end if;
  select array_agg(albums.id) into changed
  from library.local_albums albums
  where albums.id = any(retitled) and exists (
    select 1 from library.musicbrainz_contribution_flags flags
    where flags.library_id = albums.library_id and flags.album_key = albums.album_key and flags.target_kind = 'album'
      and flags.reason in ('musicbrainz_tracklist_malformed', 'part_number_style'));
  if changed is not null then
    perform library.refresh_album_contributions(changed);
  end if;
  return null;
end $$;
revoke all on function library.refresh_contributions_by_song_title() from public;
