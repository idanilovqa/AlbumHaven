-- depends on: 0455_compare_richer_discogs_titles.sql
-- MusicBrainz Delivery 2: a Discogs match found under titles of another language ("translated_titles" among its
-- signals) proposes no title. When the mark comes or goes and the release stays, its album is compared again: 0455's
-- trigger fires only for another release or pairing. A trigger of its own, on 0404's function; no row is changed.
-- Rollback: drop the trigger.
drop trigger if exists discogs_correction_lookup_titles on library.local_album_discogs_lookups;
create trigger discogs_correction_lookup_titles
  after update of signals on library.local_album_discogs_lookups
  for each row when (('translated_titles' = any(old.signals)) is distinct from ('translated_titles' = any(new.signals)))
  execute function library.mark_discogs_correction_album();
