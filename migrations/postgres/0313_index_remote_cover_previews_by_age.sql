-- Additive: library.remote_cover_previews (0301) is derived provider data with no user choice, written by
-- key when a Cover Look Up card preview is stored. The writer deletes rows older than its retention period
-- (30 days since written) a bounded batch at a time; this index finds them, never a table sweep. A deleted
-- preview is fetched again from its provider on the next open. Rollback leaves the index unused.
create index if not exists remote_cover_previews_updated_at_idx
  on library.remote_cover_previews (updated_at);
