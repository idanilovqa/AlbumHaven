-- 0311_index_album_cover_min_edge.sql
-- After a quick or full rescan the cover pass searches every album whose art is missing or poor (owner,
-- 2026-11-29). It reads those albums a page at a time, worst art first, through this index instead of a
-- whole-library pass: the shorter edge of an album's local cover (0 when it has no cover file or its size is
-- not known), then the album id as the page position. Derived from columns the app
-- already keeps current; it records no user choice.

create or replace function library.album_cover_min_edge(cover_path text, metadata jsonb)
returns integer
language sql
immutable
parallel safe
set search_path = pg_catalog
as $$
  select case
    when nullif(cover_path, '') is null then 0
    when jsonb_typeof(metadata -> 'local_cover_width') = 'number'
     and jsonb_typeof(metadata -> 'local_cover_height') = 'number'
      then greatest(0, least(
        (metadata ->> 'local_cover_width')::numeric,
        (metadata ->> 'local_cover_height')::numeric,
        2147483647
      ))::integer
    else 0
  end
$$;

create index if not exists local_albums_cover_min_edge_idx
  on library.local_albums (library_id, library.album_cover_min_edge(cover_path, metadata), id);

revoke all on function library.album_cover_min_edge(text, jsonb) from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.album_cover_min_edge(text, jsonb) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant execute on function library.album_cover_min_edge(text, jsonb) to album_haven_migrator;
  end if;
end;
$$;
