-- depends on: 0181_add_cue_virtual_tracks.sql, 0188_create_problematic_files_index.sql
-- Problematic Files lists a CUE sheet whose audio file has no album in the library (owner, 2026-12-11:
-- "Show them in PF list only (not in the library). With proper type."). Such a sheet is stored as an inactive
-- library.cue_programs row with the problem below (scan_cache_persistence.CUE_AUDIO_WITHOUT_ALBUM) and has no
-- album or tracks, so no album mark ever names it. Every change to a sheet that has (or had) that problem marks
-- its source here; the Problematic Files evaluator reads each marked source's latest program by key and writes
-- or removes its one item. Sheets that have the problem already are listed by the Problematic Files backfill
-- (builder version 10, with its progress), never here. Derived output only, never read back as user intent.

create table if not exists library.problematic_dirty_cue_sources (
  library_id bigint not null references library.libraries(id) on delete cascade,
  item_key text not null,
  root_id bigint not null,
  source_kind text not null,
  source_identity text not null,
  marked_xid xid8 not null default pg_current_xact_id(),
  primary key (library_id, item_key)
);

-- The item key names a source without its path (the list sends keys to every reader).
create or replace function library.problematic_cue_source_key(
  selected_root_id bigint, selected_source_kind text, selected_source_identity text
) returns text language sql immutable strict set search_path = pg_catalog as $$
  select 'cue-sheet::' || substr(encode(sha256(convert_to(
    selected_root_id::text || chr(1) || selected_source_kind || chr(1) || selected_source_identity, 'UTF8')), 'hex'), 1, 24);
$$;

create or replace function library.mark_problematic_cue_source(
  selected_library_id bigint, selected_root_id bigint, selected_source_kind text, selected_source_identity text
) returns void language sql security definer set search_path = pg_catalog as $$
  insert into library.problematic_dirty_cue_sources (library_id, item_key, root_id, source_kind, source_identity)
  values (selected_library_id,
    library.problematic_cue_source_key(selected_root_id, selected_source_kind, selected_source_identity),
    selected_root_id, selected_source_kind, selected_source_identity)
  on conflict (library_id, item_key) do update set marked_xid = excluded.marked_xid
    where library.problematic_dirty_cue_sources.marked_xid is distinct from excluded.marked_xid;
$$;

-- A change marks its source when the changed row has or had the problem, or another revision of the source has
-- it (a new valid revision activated beside a stored problem revision clears the entry without touching it).
-- The text is scan_cache_persistence.CUE_AUDIO_WITHOUT_ALBUM.
create or replace function library.capture_problematic_cue_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  problem constant text := 'The audio file this CUE sheet plays has no album in the library.';
begin
  if tg_op <> 'INSERT' and (old.problems ? problem or exists (
      select 1 from library.cue_programs program
      where program.library_id = old.library_id and program.library_root_id = old.library_root_id
        and program.source_kind = old.source_kind and program.source_identity = old.source_identity
        and program.problems ? problem)) then
    perform library.mark_problematic_cue_source(old.library_id, old.library_root_id, old.source_kind,
      old.source_identity);
  end if;
  if tg_op <> 'DELETE' and (new.problems ? problem or exists (
      select 1 from library.cue_programs program
      where program.library_id = new.library_id and program.library_root_id = new.library_root_id
        and program.source_kind = new.source_kind and program.source_identity = new.source_identity
        and program.problems ? problem)) then
    perform library.mark_problematic_cue_source(new.library_id, new.library_root_id, new.source_kind,
      new.source_identity);
  end if;
  return null;
end $$;

drop trigger if exists cue_programs_problematic_dirty on library.cue_programs;
create trigger cue_programs_problematic_dirty after insert or update or delete on library.cue_programs
  for each row execute function library.capture_problematic_cue_changes();

revoke all on library.problematic_dirty_cue_sources from public;
revoke all on function library.problematic_cue_source_key(bigint, text, text) from public;
revoke all on function library.mark_problematic_cue_source(bigint, bigint, text, text) from public;
revoke all on function library.capture_problematic_cue_changes() from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, delete on library.problematic_dirty_cue_sources to album_haven_app;
    grant execute on function library.problematic_cue_source_key(bigint, text, text) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.problematic_dirty_cue_sources to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.problematic_dirty_cue_sources to album_haven_migrator;
    grant execute on function library.problematic_cue_source_key(bigint, text, text) to album_haven_migrator;
  end if;
end $$;
