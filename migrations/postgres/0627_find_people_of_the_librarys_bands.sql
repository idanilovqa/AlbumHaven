-- depends on: 0625_create_album_member_presence.sql
-- MusicBrainz Delivery 7: a person the library has no artist of, who is a member of a band it has, opens like an
-- artist: the page shows the albums of their bands they are on. Indexes only, for the page's keyed reads.

-- A person by name, lower-cased as the page that opens a person asks for it.
create index if not exists musicbrainz_family_artists_name_idx
  on integration.musicbrainz_family_artists (lower(name collate "und-x-icu"));
create index if not exists musicbrainz_family_artists_native_name_idx
  on integration.musicbrainz_family_artists (lower(native_name collate "und-x-icu"));

-- One member's albums: whether a person has a page, and which of several persons of one name is meant.
create index if not exists album_member_presence_member_idx
  on library.album_member_presence (library_id, artist_mbid, state);
