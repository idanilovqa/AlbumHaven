-- 0912_publish_added_releases_to_gallery.sql
--
-- Albums added with Add to Library (0910) are gallery albums (owner request 2026-12-27). Additive: no table or row
-- of the library changes here.
--
-- * release_artist_key(name): an artist's name without accents, case, punctuation and a leading "The", with its
--   index on local_artists: finds the library's own spelling of a catalogue artist by key. A candidate only: the
--   application decides whether two albums are the same (release_identity.py).
-- * lock_gallery_projection(library): holds the local library's gallery state row for the caller's transaction and
--   returns its generation; null for another library.
-- * publish_added_release_membership(library, builder, key, patches): puts one added album into, or takes it out of,
--   every published gallery scope, then moves the gallery one generation on. An added album depends on no scanned
--   file, so its entry is right at any generation: each header is patched at the generation it stands at. A header
--   behind the current generation stays behind and still catches up by its own journal and change log.
--
-- Rollback: drop index library.local_artists_release_key_idx and the three functions.

create or replace function library.release_artist_key(value text)
returns text
language sql
immutable
parallel safe
strict
security invoker
set search_path = pg_catalog
as $function$
  select regexp_replace(btrim(regexp_replace(
    replace(replace(replace(replace(replace(replace(replace(replace(replace(
      regexp_replace(normalize(lower(value collate "und-x-icu"), NFKD) collate "C", U&'[\0300-\036f]+', '', 'g'),
      U&'\00e6', 'ae'), U&'\0153', 'oe'), U&'\00f8', 'o'), U&'\00f0', 'd'), U&'\00df', 'ss'), U&'\0142', 'l'),
      '&', ' and '), '''', ''), U&'\2019', '') collate "und-x-icu",
    '[^[:alnum:]_]+', ' ', 'g')), '^the ', '')
$function$;

create index if not exists local_artists_release_key_idx
  on library.local_artists (library.release_artist_key(name));

create or replace function library.lock_gallery_projection(target_library_id bigint)
returns bigint
language sql
volatile
security definer
set search_path = pg_catalog
as $function$
  select state.generation
  from library.gallery_projection_state state
  where state.library_id = target_library_id and exists (
    select 1 from library.libraries libraries
    join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
      and owners.owner_key = 'local-bootstrap-owner'
    where libraries.id = target_library_id and libraries.name = 'Local Library' and libraries.library_kind = 'local')
  for update of state
$function$;

create or replace function library.publish_added_release_membership(
  target_library_id bigint, projection_builder_version text, added_album_key text, patches jsonb)
returns void
language plpgsql
volatile
security definer
set search_path = pg_catalog
as $function$
declare
  current_generation bigint;
  patch record;
begin
  if added_album_key is null or added_album_key !~ '^added-release::[0-9]+$'
     or jsonb_typeof(patches) is distinct from 'array' then
    raise exception 'Invalid added release publication';
  end if;
  current_generation := library.lock_gallery_projection(target_library_id);
  if current_generation is null then
    raise exception 'Added release publication is outside bootstrap scope';
  end if;
  for patch in
    select headers.scope_key, headers.source_generation, item.expected_generation, item.revision, item.view_state,
      item.rows
    from library.gallery_membership_headers headers
    left join jsonb_to_recordset(patches) as item(
      scope_key text, expected_generation bigint, revision text, view_state jsonb, rows jsonb)
      on item.scope_key = headers.scope_key
    where headers.library_id = target_library_id and headers.builder_version = projection_builder_version
    order by headers.scope_key
  loop
    -- patch_gallery_membership publishes at the state row's generation only. The row is locked here, so no other
    -- transaction sees it stand at this header's generation for the length of the patch.
    update library.gallery_projection_state set generation = patch.source_generation
      where library_id = target_library_id and generation <> patch.source_generation;
    if patch.expected_generation is distinct from patch.source_generation
       or not library.patch_gallery_membership(
         target_library_id, patch.scope_key, patch.source_generation, patch.source_generation,
         projection_builder_version, patch.revision, patch.view_state, array[added_album_key], patch.rows) then
      raise exception 'Gallery membership changed during an added release publication'
        using errcode = 'serialization_failure';
    end if;
  end loop;
  update library.gallery_membership_headers set source_generation = current_generation + 1
    where library_id = target_library_id and builder_version = projection_builder_version
      and source_generation = current_generation;
  update library.gallery_projection_state set generation = current_generation + 1
    where library_id = target_library_id;
end;
$function$;

revoke all on function library.release_artist_key(text), library.lock_gallery_projection(bigint),
  library.publish_added_release_membership(bigint, text, text, jsonb) from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.release_artist_key(text), library.lock_gallery_projection(bigint),
      library.publish_added_release_membership(bigint, text, text, jsonb) to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant execute on function library.release_artist_key(text) to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant execute on function library.release_artist_key(text), library.lock_gallery_projection(bigint),
      library.publish_added_release_membership(bigint, text, text, jsonb) to album_haven_migrator;
  end if;
end $$;
