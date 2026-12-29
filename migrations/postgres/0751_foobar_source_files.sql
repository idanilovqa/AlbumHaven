-- depends on: 0750_foobar_import.sql
-- foobar2000's database and a playback statistics file are chosen separately, and either is enough. kind and
-- location now name the database (its folder, or a lone customdb_sqlite.db); an export chosen before moves to the
-- statistics columns. uploaded: the file came through the browser, so it is read once and cannot be followed.
-- Additive but for the moved rows. Rollback: move them back (kind = statistics_kind, location =
-- statistics_location, source_stamp = statistics_stamp where kind is null), then drop the new columns, restore the
-- kind check and set kind and location not null.
alter table integration.foobar_sources
  add column if not exists uploaded boolean not null default false,
  add column if not exists statistics_kind text check (statistics_kind in ('xml', 'text', 'index')),
  add column if not exists statistics_location text,
  add column if not exists statistics_stamp text not null default '',
  add column if not exists statistics_uploaded boolean not null default false;

alter table integration.foobar_sources
  drop constraint if exists foobar_sources_kind_check,
  alter column kind drop not null,
  alter column location drop not null;

update integration.foobar_sources
set statistics_kind = kind, statistics_location = location, statistics_stamp = source_stamp,
    kind = null, location = null, source_stamp = ''
where kind in ('xml', 'text');

alter table integration.foobar_sources
  add constraint foobar_sources_kind_check check (kind in ('folder', 'customdb'));
