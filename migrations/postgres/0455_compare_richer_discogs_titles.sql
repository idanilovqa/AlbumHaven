-- depends on: 0404_compare_discogs_only_albums.sql
-- MusicBrainz Delivery 2 (G8): an album compared against its MusicBrainz release that a Discogs release also
-- matched reads that release's track titles, by the Discogs match's own pairing, for a title Discogs holds richer
-- than MusicBrainz. 0404's function already marks such an album when its Discogs match or release changes; its
-- update triggers on the two match tables now also fire when the match's track pairing changes. The function is
-- unchanged (no later migration redefines it). A change to the album artist's MusicBrainz artist marks its
-- albums too (below). The one-time marks of the albums compare rules version 11
-- reaches are 0456's, which counts them for the Edits Queue's progress.
drop trigger if exists discogs_correction_fallback_update on library.local_album_discogs_releases;
create trigger discogs_correction_fallback_update
  after update of discogs_release_id, track_pairing on library.local_album_discogs_releases
  for each row when ((old.discogs_release_id, old.track_pairing) is distinct from
                     (new.discogs_release_id, new.track_pairing))
  execute function library.mark_discogs_correction_album();

drop trigger if exists discogs_correction_lookup_update on library.local_album_discogs_lookups;
create trigger discogs_correction_lookup_update
  after update of state, discogs_release_id, track_pairing on library.local_album_discogs_lookups
  for each row when ((old.state, old.discogs_release_id, old.track_pairing) is distinct from
                     (new.state, new.discogs_release_id, new.track_pairing))
  execute function library.mark_discogs_correction_album();

-- An artist's other name on its release is no change only by the album artist's own MusicBrainz artist (G10): its
-- per-album identity, else the artist's accepted match. A change to either marks the albums it names, keyed (the
-- identity by its album key, a match by the albums' artist index); an unchanged write marks nothing.
create or replace function library.mark_musicbrainz_correction_artist_identity()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_table_name = 'local_album_artist_identities' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.library_id = coalesce(new.library_id, old.library_id)
      and albums.album_key in (new.album_key, old.album_key);
  else
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums
    where albums.artist_id in (new.local_artist_id, old.local_artist_id)
      and albums.library_id = coalesce(new.library_id, old.library_id);
  end if;
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_correction_artist_identity() from public;

drop trigger if exists musicbrainz_correction_album_identity_change on library.local_album_artist_identities;
create trigger musicbrainz_correction_album_identity_change
  after insert or delete on library.local_album_artist_identities
  for each row execute function library.mark_musicbrainz_correction_artist_identity();
drop trigger if exists musicbrainz_correction_album_identity_update on library.local_album_artist_identities;
create trigger musicbrainz_correction_album_identity_update
  after update of artist_mbid on library.local_album_artist_identities
  for each row when (old.artist_mbid is distinct from new.artist_mbid)
  execute function library.mark_musicbrainz_correction_artist_identity();

drop trigger if exists musicbrainz_correction_artist_match_change on library.local_artist_musicbrainz_matches;
create trigger musicbrainz_correction_artist_match_change
  after insert or delete on library.local_artist_musicbrainz_matches
  for each row execute function library.mark_musicbrainz_correction_artist_identity();
drop trigger if exists musicbrainz_correction_artist_match_update on library.local_artist_musicbrainz_matches;
create trigger musicbrainz_correction_artist_match_update
  after update of state, artist_mbid, local_artist_id on library.local_artist_musicbrainz_matches
  for each row when ((old.state, old.artist_mbid, old.local_artist_id)
    is distinct from (new.state, new.artist_mbid, new.local_artist_id))
  execute function library.mark_musicbrainz_correction_artist_identity();
