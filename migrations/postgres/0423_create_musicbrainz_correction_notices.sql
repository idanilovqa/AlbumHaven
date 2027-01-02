-- MusicBrainz Delivery 2: the notification for data corrections waiting for approval.
--
-- One row per library. The background refresh raises it when an album newly gets a change waiting for approval
-- (it enters the 'needed' section); automatic fixes alone and the reviewer's own decisions never raise it. A raise
-- clears an earlier dismissal. The card's album count is read from the stored section totals, so the row holds
-- no count of its own. Nothing is inserted here: a library has no notification until a refresh raises one.

create table if not exists ops.musicbrainz_correction_notices (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  raised_at timestamptz not null,
  dismissed_at timestamptz
);

revoke all on table ops.musicbrainz_correction_notices from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table ops.musicbrainz_correction_notices to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table ops.musicbrainz_correction_notices to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update on table ops.musicbrainz_correction_notices to album_haven_migrator;
  end if;
end $$;
