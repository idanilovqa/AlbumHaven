-- depends on: 0195_add_tracklist_sections.sql
-- MusicBrainz Delivery 2: the release matcher (17) reads which discs of an edition are the main album from the
-- release group's editions, and stores how it knew: every disc of an edition that spreads the album's songs over
-- its discs ('extended_edition'), or the discs before one that holds none of the standard edition's songs once
-- they are all held ('standard_edition_songs'). The check on main_disc_source accepts both.
--
-- Schema only: one constraint is replaced; no row is written or rewritten. Every stored value is one of the four
-- the old check allowed, so the new check holds for every row. Rollback: code that does not know the two values
-- never writes them; dropping back to the old check needs no row of either value.
alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_main_disc_source_check,
  add constraint local_album_musicbrainz_releases_main_disc_source_check check (
    main_disc_source is null
    or main_disc_source in ('single_disc', 'fewest_discs', 'original_release', 'medium_titles',
                            'extended_edition', 'standard_edition_songs'));
