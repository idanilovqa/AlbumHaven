-- depends on: 0700_create_cover_judgments.sql
-- A release's own cover that another copy of the library read in the archive's small size: enough to tell whether an
-- album shows the same picture, never to offer or to put in. The cover itself is downloaded when it is needed for that.
alter table library.album_cover_pictures add column if not exists only_compared boolean not null default false;
