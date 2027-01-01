-- depends on: 0411_store_musicbrainz_release_group_tags.sql
-- MusicBrainz Delivery 2: where the songs only its edition has stand in an album, compared with its release group's
-- plain edition. The matcher decides it with the release and stores both together; a release chosen by hand gets it
-- from the group's stored releases (0408).
--
-- edition_placement: 'after' (they follow the main track list, or have discs of their own), 'inside' (one stands before
-- the end of the main list), 'none' (the album holds none). Null: not known, and nothing is guessed.
--
-- Only an album that shows an edition needs it, so only its release group is read: from the stored releases where the
-- choice of the plain edition cannot change the answer, else by one browse of the group. edition_read_due marks such an
-- album until the matching worker has read it; a release nothing was found for is not read again
-- (edition_unplaced_release_mbid). It is kept by the statement that writes the album's shown values, which runs after each change of its tag, its match or its corrections; the
-- albums whose tag names an edition now are marked here, and those 0760 gives one when their comparison stores it.
-- Rollback: drop the four columns.

-- jsonb-bound: per album, at most one [disc, track] pair per local track.
alter table library.local_album_musicbrainz_releases
  add column if not exists edition_placement text
    constraint local_album_musicbrainz_releases_edition_placement_check
    check (edition_placement in ('after', 'inside', 'none')),
  add column if not exists edition_own_tracks jsonb not null default '[]'::jsonb
    constraint local_album_musicbrainz_releases_edition_own_tracks_check
    check (jsonb_typeof(edition_own_tracks) = 'array'),
  add column if not exists edition_read_due boolean not null default false,
  add column if not exists edition_unplaced_release_mbid uuid;

comment on column library.local_album_musicbrainz_releases.edition_placement is
  'Where the edition''s own songs stand in the album: after the main list, inside it, none; null while not known.';
comment on column library.local_album_musicbrainz_releases.edition_own_tracks is
  'The album''s places that hold the edition''s own songs: [[disc, track]], in order.';

comment on column library.local_album_musicbrainz_releases.edition_read_due is
  'The album shows an edition whose placement is not known and waits to be read.';
comment on column library.local_album_musicbrainz_releases.edition_unplaced_release_mbid is
  'The release a read found no placement for.';

create index if not exists local_album_musicbrainz_releases_edition_read_idx
  on library.local_album_musicbrainz_releases (library_id, release_group_mbid) where edition_read_due;

update library.local_album_musicbrainz_releases decision
set edition_read_due = true
from library.local_albums albums
where albums.library_id = decision.library_id and albums.album_key = decision.album_key
  and decision.state = 'release' and decision.edition_placement is null and decision.match_quality <> 'ambiguous'
  and btrim(coalesce(albums.corrected_edition, albums.metadata ->> 'edition', '')) <> '';
