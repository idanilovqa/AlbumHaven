-- depends on: 0260_bound_musicbrainz_correction_reads.sql
-- MusicBrainz Delivery 2 (matcher 12): an album decided as one disc of a release is offered that
-- disc's title only while no other local album holds another disc of the release (a double album
-- split into a CD1 and a CD2 album keeps the release title). A decision that gains, moves or loses a
-- disc therefore refreshes the corrections of the albums holding the release's other discs, old and
-- new, found through the decisions' release index. Marks only; the albums already split are marked once.
create or replace function library.mark_musicbrainz_correction_disc_siblings()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if coalesce(new.disc_position, old.disc_position) is null then
    return null;  -- a whole-release decision decides no sibling's disc title
  end if;
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from library.local_album_musicbrainz_releases sibling
  join library.local_albums albums
    on albums.library_id = sibling.library_id and albums.album_key = sibling.album_key
  where sibling.release_mbid in (old.release_mbid, new.release_mbid)
    and sibling.library_id = coalesce(new.library_id, old.library_id)
    and sibling.album_key <> coalesce(new.album_key, old.album_key)
    and sibling.state = 'release' and sibling.disc_position is not null;
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_correction_disc_siblings() from public;

drop trigger if exists musicbrainz_correction_disc_sibling_change on library.local_album_musicbrainz_releases;
create trigger musicbrainz_correction_disc_sibling_change
  after insert or delete on library.local_album_musicbrainz_releases
  for each row execute function library.mark_musicbrainz_correction_disc_siblings();
drop trigger if exists musicbrainz_correction_disc_sibling_update on library.local_album_musicbrainz_releases;
create trigger musicbrainz_correction_disc_sibling_update
  after update of state, release_mbid, disc_position on library.local_album_musicbrainz_releases
  for each row when ((old.state, old.release_mbid, old.disc_position)
    is distinct from (new.state, new.release_mbid, new.disc_position))
  execute function library.mark_musicbrainz_correction_disc_siblings();

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'release' and decision.disc_position is not null
  and exists (select 1 from library.local_album_musicbrainz_releases sibling
              where sibling.release_mbid = decision.release_mbid and sibling.library_id = decision.library_id
                and sibling.album_key <> decision.album_key and sibling.state = 'release'
                and sibling.disc_position <> decision.disc_position);
