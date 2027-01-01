-- depends on: 0620_create_musicbrainz_artist_family.sql
-- MusicBrainz Delivery 7: an album that gets its artist asks for that artist's family (0620). The trigger looked up the
-- album, its artist's match and the MusicBrainz artist and wrote the family's row back as it was, even when the family
-- was already going to be read. That is the usual case, and it now ends after one look at that row by its key. The rest
-- of the function is 0620's. Rollback: create the function again as 0620 has it.

create or replace function library.want_musicbrainz_artist_family()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  if TG_TABLE_NAME = 'local_artist_musicbrainz_matches' then
    if TG_OP = 'UPDATE' and (old.state, old.artist_mbid) is not distinct from (new.state, new.artist_mbid) then
      return null;
    end if;
    insert into integration.musicbrainz_family_artists (
      mbid, name, native_name, disambiguation, artist_kind, due_at)
    select remote.mbid, remote.canonical_name, remote.preferred_native_name, remote.disambiguation,
           remote.artist_kind, now()
    from integration.musicbrainz_artists remote
    where (new.state = 'matched' and remote.mbid = new.artist_mbid)
       or (new.state = 'per_album' and remote.mbid in (
             select identities.artist_mbid from library.local_albums albums
             join library.local_album_artist_identities identities
               on identities.library_id = albums.library_id and identities.album_key = albums.album_key
             where albums.library_id = new.library_id and albums.artist_id = new.local_artist_id))
    order by remote.mbid
    on conflict (mbid) do update set due_at = excluded.due_at;
  elsif TG_OP = 'INSERT' or old.artist_mbid is distinct from new.artist_mbid then
    -- Already due, now or later: nothing to change. The share lock keeps the worker, which takes a row for update, from
    -- putting this artist aside before this album is stored; a worker that has it is waited for and the row read again.
    perform 1 from integration.musicbrainz_family_artists stored
    where stored.mbid = new.artist_mbid and stored.due_at is not null
    for share;
    if found then
      return null;
    end if;
    insert into integration.musicbrainz_family_artists (
      mbid, name, native_name, disambiguation, artist_kind, due_at)
    select remote.mbid, remote.canonical_name, remote.preferred_native_name, remote.disambiguation,
           remote.artist_kind, now()
    from library.local_albums albums
    join library.local_artist_musicbrainz_matches matches
      on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
     and matches.state = 'per_album'
    join integration.musicbrainz_artists remote on remote.mbid = new.artist_mbid
    where albums.library_id = new.library_id and albums.album_key = new.album_key
    on conflict (mbid) do update set due_at = coalesce(musicbrainz_family_artists.due_at, excluded.due_at);
  end if;
  return null;
end;
$$;
