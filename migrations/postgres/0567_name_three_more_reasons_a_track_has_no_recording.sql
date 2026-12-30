-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- Three more reasons a track has no recording: the artist at its place is another ('credit_conflict'); MusicBrainz
-- does not know the album's release yet although the release was found there ('mirror_catching_up', asked again);
-- MusicBrainz did not answer in any attempt ('provider_exhausted', waits for the album's next change or a Sync).
-- Additive: every stored reason stays valid. Rollback: rows with the new reasons are stored again by a Sync.
alter table library.local_track_identities drop constraint if exists local_track_identities_reason_check;
alter table library.local_track_identities add constraint local_track_identities_reason_check check (
  reason is null or reason in (
    'album_undecided', 'edition_undecided', 'not_on_release', 'position_unclear', 'joined_track',
    'length_conflict', 'title_conflict', 'credit_conflict', 'recording_missing', 'release_missing',
    'provider_unavailable', 'mirror_catching_up', 'provider_exhausted'));
