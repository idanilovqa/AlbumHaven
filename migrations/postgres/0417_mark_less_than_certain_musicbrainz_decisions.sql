-- A MusicBrainz release decision made on less than certain evidence carries its marker on the decision row
-- (owner, 2026-12-16): certainty_tier names how sure it is, uncertain_evidence the evidence classes that
-- fell short. 'cautious': the release's tracks pair with the files in order, of another count (an
-- incomplete or partial copy, or bonus files beside the edition's own). 'owner_check': the release is
-- credited to another artist whose name holds the local one or is held by it. A certain decision leaves
-- both null. No row is written here: matcher version 8 re-checks every decision but an exact-order
-- release, and its writer sets the marker.
alter table library.local_album_musicbrainz_releases
  add column if not exists certainty_tier text,
  add column if not exists uncertain_evidence text[];

alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_certainty_check;
alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_certainty_check check (
    (certainty_tier is null and uncertain_evidence is null)
    or (certainty_tier in ('cautious', 'owner_check') and cardinality(uncertain_evidence) > 0));

-- The less than certain decisions of a library, read by tier.
create index if not exists local_album_musicbrainz_releases_uncertain_idx
  on library.local_album_musicbrainz_releases (library_id, certainty_tier, album_key)
  where certainty_tier is not null;
