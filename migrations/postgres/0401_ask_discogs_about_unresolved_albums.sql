-- depends on: 0400_store_discogs_credits_and_lookup_reasons.sql
-- MusicBrainz Delivery 2: Discogs is also asked about an album MusicBrainz left unresolved, of a
-- matched artist or one MusicBrainz is unsure of ('musicbrainz_unresolved'). Constraint only: no
-- row changes.
alter table library.local_album_discogs_lookups
  drop constraint if exists local_album_discogs_lookups_reason_check;
alter table library.local_album_discogs_lookups
  add constraint local_album_discogs_lookups_reason_check
  check (reason in ('no_title_match', 'credit_disagrees', 'artist_unsure', 'musicbrainz_unresolved'));
