-- MusicBrainz Delivery 2, a release Discogs found, looked up on MusicBrainz: the MusicBrainz release a
-- Discogs release is, named by its URL relation (``url_relation``) or by an artist and title search whose
-- tracks agree in count and length (``tracks``), or none (``not_found``). One row per Discogs release, written
-- by the album matcher when an album it left unresolved, or decided only to a release group, has that Discogs
-- release; the found release is one more candidate the matcher decides by its own rules. An answer older than
-- 30 days is asked again when the album is next compared. Nothing is backfilled: each row is asked for.
create table if not exists integration.discogs_release_musicbrainz_releases (
  discogs_release_id bigint primary key references integration.discogs_releases(id) on delete cascade,
  state text not null check (state in ('found', 'not_found')),
  release_mbid uuid,
  how text check (how in ('url_relation', 'tracks')),
  checked_at timestamptz not null,
  check ((state = 'found') = (release_mbid is not null and how is not null))
);
-- Which Discogs releases name a MusicBrainz release, read by that release (whether an edition is in the library).
create index if not exists discogs_release_musicbrainz_releases_release_mbid_idx
  on integration.discogs_release_musicbrainz_releases (release_mbid);
