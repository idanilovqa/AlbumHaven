-- depends on: 0404_compare_discogs_only_albums.sql
-- MusicBrainz Delivery 2 (G8): an album compared against its MusicBrainz release that a Discogs release also
-- matched reads that release's track titles, by the Discogs match's own pairing, for a title Discogs holds richer
-- than MusicBrainz. 0404's function already marks such an album when its Discogs match or release changes; its
-- update triggers on the two match tables now also fire when the match's track pairing changes. The function is
-- unchanged (no later migration redefines it). Compare rules version 11 also keeps a richer local title and
-- reads suite names, recording credits and an artist's other names (G8, G10), which reach any compared album:
-- one mark for each album with a MusicBrainz decision or a Discogs match, insert-only, as 0407 did; the
-- background refresh drains them in batches.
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

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
where exists (select 1 from library.local_album_musicbrainz_releases decision
              where decision.library_id = albums.library_id and decision.album_key = albums.album_key)
   or exists (select 1 from library.local_album_discogs_releases fallback
              where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
   or exists (select 1 from library.local_album_discogs_lookups lookup
              where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                and lookup.state = 'found');
