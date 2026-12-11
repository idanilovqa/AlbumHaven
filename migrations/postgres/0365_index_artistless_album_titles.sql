-- Additive (owner-approved 2026-12-09, ledger 0365): a structural save looks up the same release by artist and
-- title. An album with an artist has local_albums_semantic_identity_key for that; an album with no artist had no
-- keyed index, and an unanalysed planner walked a library_id-prefixed index over every album. This index serves
-- that lookup by key. It records no user choice and changes no rows; rollback drops it unused.
create index if not exists local_albums_artistless_title_idx
  on library.local_albums (library_id, lower(btrim(title)))
  where artist_id is null;
