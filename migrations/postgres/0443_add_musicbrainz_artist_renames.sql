-- depends on: 0440_add_musicbrainz_bonus_disc_items.sql
-- MusicBrainz Delivery 2. No stored row is changed here.
--
-- An artist rename the release matcher confirmed: an album decided on a release whose credit is another form of
-- the local artist's name (its initials, "JBK" for "Jansen Barbieri Karn") confirms that artist, and the rename
-- extends to the artist's other local albums, decided or not. The matcher writes one row per local artist, and
-- none when MusicBrainz has an artist of exactly the local name. The Edits Queue proposes the rename on each of
-- the artist's albums, read by the artist's key.
--
-- Each change of a rename marks every album of its local artist for the corrections refresh, through the albums'
-- artist index: one artist's albums per row.
--
-- The Edits Queue row of a rename: field 'album_artist', kind 'artist_rename', one per album still under the old
-- name, always waiting for approval. Approving it also renames the track artists under the old name.

create table if not exists library.local_artist_musicbrainz_renames (
  library_id bigint not null references library.libraries(id) on delete cascade,
  local_artist_id bigint not null references library.local_artists(id) on delete cascade,
  -- The local name renamed, and the credit's name and artist it takes.
  local_name text not null,
  credit_name text not null check (char_length(credit_name) between 1 and 2048),
  artist_mbid uuid not null,
  -- The album whose decision confirmed the artist.
  confirmed_by_album_key text not null,
  matcher_version integer not null,
  observed_at timestamptz not null,
  primary key (library_id, local_artist_id)
);

create or replace function library.mark_musicbrainz_artist_rename()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if TG_OP <> 'INSERT' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums where albums.artist_id = old.local_artist_id;
  end if;
  if TG_OP = 'INSERT' or (TG_OP = 'UPDATE' and new.local_artist_id is distinct from old.local_artist_id) then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id from library.local_albums albums where albums.artist_id = new.local_artist_id;
  end if;
  return null;
end;
$$;

drop trigger if exists musicbrainz_artist_rename_change on library.local_artist_musicbrainz_renames;
create trigger musicbrainz_artist_rename_change
  after insert or delete on library.local_artist_musicbrainz_renames
  for each row execute function library.mark_musicbrainz_artist_rename();

drop trigger if exists musicbrainz_artist_rename_update on library.local_artist_musicbrainz_renames;
create trigger musicbrainz_artist_rename_update
  after update on library.local_artist_musicbrainz_renames
  for each row when (old is distinct from new)
  execute function library.mark_musicbrainz_artist_rename();

alter table library.local_album_musicbrainz_correction_rows
  drop constraint if exists local_album_musicbrainz_correction_rows_kind_check,
  add constraint local_album_musicbrainz_correction_rows_kind_check check (kind in (
    'case', 'spacing', 'case_spacing', 'punctuation', 'accents', 'small_edit', 'edition_suffix',
    'track_title', 'album_title', 'track_artist_renamed', 'track_artist_joined', 'album_artist_renamed',
    'album_artist_joined', 'leading_the', 'placeholder', 'sequence_title', 'disc_split', 'bonus_disc',
    'original_year', 'track_order', 'part_number', 'disc_track_number', 'broken_file', 'bonus_disc_of_album',
    'suite_part', 'artist_rename'));
