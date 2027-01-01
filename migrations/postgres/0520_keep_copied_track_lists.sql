-- depends on: 0519_connect_an_album_to_a_given_page.sql
-- MusicBrainz Delivery 3: the track list Claude copied from the text of a page that our own reader could open and found no
-- list in. Each page is paid for once an album: the row says it was asked about, also without a usable answer. At most a few
-- rows an album, read and written by key; no text of the page. Additive only.
-- jsonb-bound: per album

create table if not exists library.album_page_copies (
  library_id bigint not null,
  album_key text not null,
  url text not null check (url ~ '^https://' and char_length(url) <= 2048),
  -- Of the text that was sent: a page that changed may be read again when a person asks for it.
  page_hash text not null check (page_hash ~ '^[0-9a-f]{64}$'),
  -- {read_from, title, artist, tracks, reason}, with at most 200 tracks; null without a usable answer
  answer jsonb check (jsonb_typeof(answer) = 'object'),
  model text not null check (char_length(model) between 1 and 128),
  asked_at timestamptz not null,
  primary key (library_id, album_key, url),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);

revoke all on table library.album_page_copies from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.album_page_copies to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.album_page_copies to album_haven_app;
  end if;
end $$;
