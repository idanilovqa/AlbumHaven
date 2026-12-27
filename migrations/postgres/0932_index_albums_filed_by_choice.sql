-- An album a saved release files under its band (0.12.224): every scan and repair that writes an album's owner credit
-- first asks whether a saved choice files the album, and read all of the album's credits to answer. Hardly any album
-- is filed by choice, so this index is almost empty, and the question reads no row for an album that is not.
--
-- The predicate is the lookup's own (musicbrainz_album_filing.not_filed_sql): the key 'filed_by_choice' in the
-- metadata of an owner credit.
--
-- Rollback: drop index library.local_album_featured_artists_filed_by_choice_idx;

create index if not exists local_album_featured_artists_filed_by_choice_idx
  on library.local_album_featured_artists (album_id)
  where featured_kind = 'owner' and metadata ? 'filed_by_choice';
