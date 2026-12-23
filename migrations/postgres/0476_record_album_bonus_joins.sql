-- The bonus-only join (album_bonus_joins.py): an album holding only bonus songs of another album's edition is
-- that album's, without moving a file. The MusicBrainz matcher records the decision per album; the separation
-- pass applies it. One row per library and bonus album.
--
-- No foreign key on the albums: once joined, the bonus album's row is empty and retired as empty albums are,
-- and the decision outlives it. A row names both albums by key and the bonus songs by track id, with the
-- signature of each side's songs as decided (songs_signature: track id, title, disc, number and length, no
-- path). A changed signature on either side ends the join only through a new decision; the main album renamed
-- or gone ends it as well.
create table if not exists library.album_bonus_joins (
  library_id bigint not null references library.libraries (id) on delete cascade,
  bonus_album_key text not null,
  state text not null check (state in ('joined', 'apart')),
  reason text check (reason in ('uncertain_match', 'songs_overlap', 'not_on_one_edition', 'several_mains')),
  source text not null default 'musicbrainz' check (source in ('musicbrainz', 'discogs')),
  main_album_key text,
  release_mbid uuid,
  bonus_track_ids bigint[] not null,
  bonus_signature text not null,
  main_signature text,
  decided_at timestamptz not null default now(),
  primary key (library_id, bonus_album_key),
  check ((state = 'joined') = (main_album_key is not null and release_mbid is not null and main_signature is not null
                               and reason is null))
);
create index if not exists album_bonus_joins_main_idx
  on library.album_bonus_joins (library_id, main_album_key) where state = 'joined';

comment on table library.album_bonus_joins is
  'Bonus-only join decisions: a small album of bonus songs that belongs to a larger album of one edition.';

revoke all on table library.album_bonus_joins from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.album_bonus_joins to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.album_bonus_joins to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.album_bonus_joins to album_haven_migrator;
  end if;
end
$privileges$;
