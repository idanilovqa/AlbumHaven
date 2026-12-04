-- 0315_revoke_unused_copy_retirement.sql
-- Migration 0180 added library.retire_confirmed_duplicate_copy_files, a SECURITY DEFINER function that deletes
-- track file rows, and granted EXECUTE to album_haven_app. Nothing calls it: no application code, script or
-- deployment step. It also matches names with plain lower() rather than 0118's accent fold, so it could
-- disagree with the duplicate identity everything else uses. An uncalled privileged delete path is attack
-- surface only, so the app role loses it (PR #159 review M9).
--
-- 0180 is already applied to deployed databases and stays unchanged; this file only revokes. The function is
-- kept, owned by the migrator, so a later reviewed migration can either wire it up correctly or drop it.
-- Additive privilege change: no rows change.

do $$
begin
  if to_regprocedure('library.retire_confirmed_duplicate_copy_files(bigint, jsonb, jsonb)') is not null
     and exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    revoke execute on function library.retire_confirmed_duplicate_copy_files(bigint, jsonb, jsonb)
      from album_haven_app;
  end if;
end;
$$;
