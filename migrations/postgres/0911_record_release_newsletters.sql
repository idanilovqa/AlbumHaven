-- 0911_record_release_newsletters.sql
--
-- New Releases reads music newsletters from one mailbox. One row per mail already read, so each daily run opens
-- only new ones and looks again at a recent mail twice (MusicBrainz often lists an album weeks after its mail).
-- The mail itself is never stored: only its Message-ID, the registered source's name and how many albums it gave.
-- Rollback: drop table integration.release_newsletter_mail.

create table if not exists integration.release_newsletter_mail (
  message_id text primary key,
  sender text not null,
  received_at timestamptz,
  read_at timestamptz not null default now(),
  times_read integer not null default 1,
  found_count integer not null default 0
);

revoke all on integration.release_newsletter_mail from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on integration.release_newsletter_mail to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on integration.release_newsletter_mail to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on integration.release_newsletter_mail to album_haven_migrator;
  end if;
end $$;
