-- depends on: 0271_create_musicbrainz_tag_exceptions.sql, 0260_bound_musicbrainz_correction_reads.sql
-- MusicBrainz Delivery 2: Data Correction reads Tag exceptions. Additive, no backfill.
--
-- An exception is now an edit confirmed against MusicBrainz (confirmed_edit) or a correction
-- removed from the Edits Queue (removed_correction), which stays a suggestion. Nothing writes
-- exceptions before this migration, so origin is never inferred: a stored row makes "set not null"
-- fail rather than guess. A disc split or bonus disc is kept as the disc and track numbers of each
-- member album, so those fields join the field check, as does the original year (0282). A release
-- group match's year has no release, so the release is kept only when there is one.
alter table library.local_album_tag_exceptions
  add column if not exists origin text check (origin in ('confirmed_edit', 'removed_correction'));
alter table library.local_album_tag_exceptions
  alter column origin set not null,
  alter column release_mbid drop not null,
  drop constraint if exists local_album_tag_exceptions_field_check,
  add constraint local_album_tag_exceptions_field_check check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year')),
  drop constraint if exists local_album_tag_exceptions_check,
  -- Album fields have no track; track fields name one; disc numbers come either way.
  add constraint local_album_tag_exceptions_album_field_check
    check (field not in ('album', 'album_artist', 'year') or local_track_id is null),
  add constraint local_album_tag_exceptions_track_field_check
    check (field not in ('title', 'artist', 'track_number') or local_track_id is not null);

-- Data Correction compares an album again when one of its exceptions is added, changed or removed.
drop trigger if exists musicbrainz_correction_exception_change on library.local_album_tag_exceptions;
create trigger musicbrainz_correction_exception_change
  after insert or update or delete on library.local_album_tag_exceptions
  for each row execute function library.mark_musicbrainz_correction_album();
