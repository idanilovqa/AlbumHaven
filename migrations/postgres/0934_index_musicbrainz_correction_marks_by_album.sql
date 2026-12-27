-- MusicBrainz Delivery 2: an album changed many times is compared once.
--
-- The comparison refresh works through its marks (0260) in batches. An album with more marks than a batch holds was
-- compared again with every batch; a batch now takes all of its albums' marks, found by this index.

create index if not exists musicbrainz_correction_refresh_marks_album_idx
  on library.musicbrainz_correction_refresh_marks (album_id, id);
