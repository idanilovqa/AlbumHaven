-- depends on: 0190_create_musicbrainz_release_identity.sql
-- MusicBrainz Delivery 2 (matcher 12): the names an album's artist goes by on the release it is decided to,
-- when that release is accepted as the artist's though credited otherwise: [{name, kind, mbid}], kind one of
-- alias, member_of (the artist's band or member), contained (a name containing the artist's) or renamed.
-- Album Details shows them; nothing decides on them. Additive: existing rows get an empty list, and the
-- matcher's queue fills it.
-- jsonb-bound: per album decision (the release's credited names, at most 50)
alter table library.local_album_musicbrainz_releases
  add column if not exists artist_names jsonb not null default '[]'::jsonb
    check (jsonb_typeof(artist_names) = 'array' and jsonb_array_length(artist_names) <= 50);
