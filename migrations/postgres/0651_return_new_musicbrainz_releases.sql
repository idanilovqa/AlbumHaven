-- depends on: 0650_create_musicbrainz_contribution_items.sql
-- MusicBrainz Delivery 8: the release MusicBrainz made from a prepared "Add release" comes back by itself.
--
-- MusicBrainz's release editor takes a return address (redirect_uri) and sends the browser there with the new
-- release's MBID. The address names one item and a key made for one opening of the form; the key is stored here and
-- taken away when it is used. returned_mbid is what came back: the release exists on MusicBrainz, and this library's
-- copy of MusicBrainz may not have it yet.

alter table library.musicbrainz_contribution_items
  add column if not exists return_key uuid,
  add column if not exists returned_mbid uuid;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant update (return_key, returned_mbid) on table library.musicbrainz_contribution_items to album_haven_app;
  end if;
end $$;
