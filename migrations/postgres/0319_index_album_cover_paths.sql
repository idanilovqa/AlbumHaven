-- Additive: when the local cover inventory publishes a folder's images with their hashes, it records each
-- image's hash beside the albums whose cover is that image (metadata.cover_file_hash, never cover_revision).
-- This index finds those albums by exact cover path, never by a table sweep. It records no user choice;
-- rollback leaves it unused.
create index if not exists local_albums_cover_path_idx
  on library.local_albums (library_id, cover_path)
  where cover_path is not null;
