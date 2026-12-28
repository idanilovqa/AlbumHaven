-- depends on: 0188_create_problematic_files_index.sql
-- Library search decided for every track of every candidate album whether it counts, and read every track title
-- and file name of the library, on each search: 5 to 8 s for a word found in most albums of a 14,673-album
-- library, 1.2 s for one letter. These rows keep, per album, what that work produced. They are derived output
-- only: rebuilt from library data, never read back as user intent.
--
-- 1. search_index_albums: per album, whether it has tracks that count (with their number and duration) and
--    whether it is a missing album (only stale files left, under a root that is still there).
-- 2. search_index_track_texts: the text search matches, in lines. kind 'track': per track artist, for each track
--    that counts its title, the names of its files that are not stale, and their CD names. A track that does not
--    count has no line, so its title finds nothing. kind 'missing_title' and 'missing_file': a missing album's
--    track titles, and the names of its stale files under a root that is still there. At most 200 tracks a row.
-- 3. search_index_dirty_albums: albums whose rows may be out of date. Every album the relation journal marks
--    for Problematic Files (each album, track, file, artist, root and exception-override change) is marked
--    here by a trigger on that mark, and the CUE tables mark here themselves: whether a CUE track counts follows its program and media source,
--    and no journal trigger watched those.
-- 4. search_index_state: the builder version the rows were filled by and the backfill's progress. The
--    application backfills when it is missing or different; search reads the live tables until it is ready.
--
-- Creates empty tables; changes no existing row and replaces no existing function. Rollback: drop the four
-- triggers, the four tables and the functions created here.

create table if not exists library.search_index_state (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  builder_version text not null,
  status text not null check (status in ('building', 'ready')),
  done_albums bigint not null default 0,
  total_albums bigint not null default 0,
  updated_at timestamptz not null default now()
);

create table if not exists library.search_index_albums (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null,
  is_active boolean not null,
  is_missing boolean not null,
  track_count integer not null,
  total_duration_seconds integer not null,
  primary key (library_id, album_id)
);

create table if not exists library.search_index_track_texts (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null,
  kind text not null check (kind in ('track', 'missing_title', 'missing_file')),
  artist_id bigint not null,
  chunk integer not null,
  track_text text not null,
  primary key (library_id, album_id, kind, artist_id, chunk)
);

create table if not exists library.search_index_dirty_albums (
  library_id bigint not null references library.libraries(id) on delete cascade,
  album_id bigint not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  primary key (library_id, album_id)
);

do $indexes$
declare
  trigram_schema text;
begin
  select namespace.nspname
    into trigram_schema
  from pg_catalog.pg_extension extension
  join pg_catalog.pg_namespace namespace
    on namespace.oid = extension.extnamespace
  where extension.extname = 'pg_trgm';

  if trigram_schema is null then
    raise exception using
      errcode = '42704',
      message = 'Extension pg_trgm is not installed.';
  end if;

  -- The hex form, as 0092: trigrams of it do not depend on the database's locale.
  execute pg_catalog.format(
    $index$
      create index if not exists search_index_track_texts_utf8_hex_trgm_idx
      on library.search_index_track_texts using gin (
        library.search_utf8_hex(track_text)
        %I.gin_trgm_ops
      )
    $index$,
    trigram_schema
  );
end
$indexes$;

create or replace function library.mark_search_album_dirty(selected_library_id bigint, selected_album_id bigint)
returns void language sql security definer set search_path = pg_catalog as $$
  insert into library.search_index_dirty_albums (library_id, album_id)
  select selected_library_id, selected_album_id
  where selected_library_id is not null and selected_album_id is not null and selected_album_id <> 0
  on conflict (library_id, album_id) do update set marked_xid = excluded.marked_xid
    where library.search_index_dirty_albums.marked_xid is distinct from excluded.marked_xid;
$$;

-- Every version of library.mark_relation_album_dirty since 0188 marks the album for Problematic Files first, for
-- each album, track, file, artist, root and exception-override change. The search mark follows that mark, so
-- the journal function itself is not replaced here: a later or an earlier-numbered migration that replaces it
-- cannot lose the search mark, and this migration cannot undo theirs. A repeated mark of one transaction writes
-- nothing there and fires nothing here; the search mark of that transaction is already made.
create or replace function library.follow_problematic_album_mark()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  perform library.mark_search_album_dirty(new.library_id, new.album_id);
  return null;
end $$;

drop trigger if exists problematic_index_dirty_albums_search_dirty on library.problematic_index_dirty_albums;
create trigger problematic_index_dirty_albums_search_dirty
  after insert or update on library.problematic_index_dirty_albums
  for each row execute function library.follow_problematic_album_mark();

-- A CUE track counts while its program is active and valid and its media source is there, and a file is set
-- aside while an active program plays its path. Each change marks the albums it can move: those of the
-- program's or the source's tracks, and those holding a file of the source's path.
create or replace function library.capture_search_cue_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  selected record;
begin
  if tg_table_name = 'cue_track_segments' then
    for selected in
      select tracks.library_id, tracks.album_id from library.local_tracks tracks
      where (tg_op <> 'INSERT' and tracks.id = old.track_id) or (tg_op <> 'DELETE' and tracks.id = new.track_id)
    loop perform library.mark_search_album_dirty(selected.library_id, selected.album_id); end loop;
  elsif tg_table_name = 'cue_programs' then
    if tg_op = 'UPDATE' and (old.is_active, old.is_valid, old.library_id)
      is not distinct from (new.is_active, new.is_valid, new.library_id) then return null; end if;
    for selected in
      select distinct tracks.library_id, tracks.album_id
      from library.cue_track_segments segments
      join library.local_tracks tracks on tracks.id = segments.track_id
      where (tg_op <> 'INSERT' and segments.program_id = old.id) or (tg_op <> 'DELETE' and segments.program_id = new.id)
      union
      select distinct tracks.library_id, tracks.album_id
      from library.cue_track_segments segments
      join library.cue_media_sources media on media.id = segments.media_source_id
      join library.local_track_files files on files.private_path = media.private_path
      join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = media.library_id
      where (tg_op <> 'INSERT' and segments.program_id = old.id) or (tg_op <> 'DELETE' and segments.program_id = new.id)
    loop perform library.mark_search_album_dirty(selected.library_id, selected.album_id); end loop;
  else
    if tg_op = 'UPDATE' and (old.library_id, old.private_path, old.library_root_id)
      is not distinct from (new.library_id, new.private_path, new.library_root_id) then return null; end if;
    for selected in
      select distinct tracks.library_id, tracks.album_id
      from library.cue_track_segments segments
      join library.local_tracks tracks on tracks.id = segments.track_id
      where (tg_op <> 'INSERT' and segments.media_source_id = old.id)
         or (tg_op <> 'DELETE' and segments.media_source_id = new.id)
      union
      select distinct tracks.library_id, tracks.album_id
      from library.local_track_files files
      join library.local_tracks tracks on tracks.id = files.track_id
      where (tg_op <> 'INSERT' and tracks.library_id = old.library_id and files.private_path = old.private_path)
         or (tg_op <> 'DELETE' and tracks.library_id = new.library_id and files.private_path = new.private_path)
    loop perform library.mark_search_album_dirty(selected.library_id, selected.album_id); end loop;
  end if;
  return null;
end $$;

drop trigger if exists cue_track_segments_search_dirty on library.cue_track_segments;
create trigger cue_track_segments_search_dirty after insert or update or delete on library.cue_track_segments
  for each row execute function library.capture_search_cue_changes();
drop trigger if exists cue_programs_search_dirty on library.cue_programs;
create trigger cue_programs_search_dirty after insert or update or delete on library.cue_programs
  for each row execute function library.capture_search_cue_changes();
drop trigger if exists cue_media_sources_search_dirty on library.cue_media_sources;
create trigger cue_media_sources_search_dirty after insert or update or delete on library.cue_media_sources
  for each row execute function library.capture_search_cue_changes();

revoke all on function library.mark_search_album_dirty(bigint, bigint), library.capture_search_cue_changes(),
  library.follow_problematic_album_mark() from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.search_index_state, library.search_index_albums,
      library.search_index_track_texts, library.search_index_dirty_albums to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.search_index_state, library.search_index_albums,
      library.search_index_track_texts, library.search_index_dirty_albums to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.search_index_state, library.search_index_albums,
      library.search_index_track_texts, library.search_index_dirty_albums to album_haven_migrator;
  end if;
end $$;
