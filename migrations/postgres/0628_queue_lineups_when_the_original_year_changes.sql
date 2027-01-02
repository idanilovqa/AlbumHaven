-- depends on: 0625_create_album_member_presence.sql
-- MusicBrainz Delivery 7: where no lineup names a band's member, the years of the membership decide, against the
-- album's original year: its release group's first release (0625). A release group whose first year changes now
-- queues its albums for the lineup worker, by the group's index. Rollback: drop the trigger and the function.

create or replace function library.album_member_presence_original_year_changed()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  insert into library.album_member_presence_queue (library_id, album_key)
  select decided.library_id, decided.album_key from library.local_album_musicbrainz_releases decided
  where decided.release_group_mbid = new.mbid;
  return null;
end;
$$;
revoke all on function library.album_member_presence_original_year_changed() from public;

drop trigger if exists album_member_presence_original_year on integration.musicbrainz_release_groups;
create trigger album_member_presence_original_year
  after update of first_release_date on integration.musicbrainz_release_groups
  for each row when (left(old.first_release_date, 4) is distinct from left(new.first_release_date, 4))
  execute function library.album_member_presence_original_year_changed();
