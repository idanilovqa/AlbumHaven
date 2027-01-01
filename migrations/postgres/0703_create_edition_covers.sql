-- depends on: 0701_queue_existing_cover_checks.sql
-- Second covers: the front pictures of an album's other editions, what was said about them, and which were added to its
-- artbox. Reading them is free; what costs money waits for an approval of its own (app.edition_cover_settings).

-- The same approval as for cover checks (0700): off until an administrator approves a number of albums and a cost limit.
create table if not exists app.edition_cover_settings (like app.cover_check_settings including all);

create index if not exists research_calls_edition_cover_idx on ops.research_calls (started_at)
  where task in ('edition_pair', 'edition_pair_again');

create table if not exists library.album_edition_checks (
  album_id bigint primary key references library.local_albums(id) on delete cascade,
  state text not null default 'waiting' check (state in ('waiting', 'nothing_to_add', 'added')),
  -- Its editions' pictures were read, and this many differ from its cover: what they are is asked under an approval.
  pictures_done boolean not null default false,
  open_pictures smallint not null default 0 check (open_pictures between 0 and 6),
  reason text check (reason is null or char_length(reason) between 1 and 600),
  -- What the album said of its cover's origin before covers were added: the artbox's own says 'automatic', so this is the
  -- only record from which an addition could be told from, or put back to, what was there.
  origin_before text check (origin_before is null or char_length(origin_before) <= 64),
  -- Which of the artbox's covers was the album's only one before: "Undo" in Cover Look Up keeps this one alone.
  kept_selection_id text check (kept_selection_id is null or char_length(kept_selection_id) between 1 and 200),
  -- The approval this album was counted for.
  checked_under timestamptz,
  checked_at timestamptz,
  attempt_count integer not null default 0 check (attempt_count >= 0),
  next_attempt_at timestamptz not null default now(),
  lease_owner text check (lease_owner is null or char_length(lease_owner) between 1 and 200),
  lease_expires_at timestamptz,
  requeued boolean not null default false,
  check ((lease_owner is null) = (lease_expires_at is null))
);
create index if not exists album_edition_checks_due_idx
  on library.album_edition_checks (pictures_done, next_attempt_at, album_id) include (open_pictures) where state = 'waiting';

create table if not exists library.album_edition_pictures (
  id bigint generated always as identity primary key,
  library_id bigint not null,
  album_key text not null,
  url text not null check (char_length(url) between 8 and 4096 and url ~ '^https://'),
  thumbnail_url text not null check (char_length(thumbnail_url) between 8 and 4096 and thumbnail_url ~ '^https://'),
  source text not null check (source in ('cover_art_archive', 'discogs')),
  -- The release group or Discogs master it was listed under: after another match it counts no more.
  found_by text not null check (char_length(found_by) between 1 and 64),
  year smallint,
  edition text check (edition is null or char_length(edition) between 1 and 120),
  album_url text not null check (char_length(album_url) <= 2048),
  signature text check (signature is null or char_length(signature) between 1 and 1100),
  problem text check (problem in ('unreadable', 'too_small', 'not_square')),
  -- Added to the artbox then. It is never added again, so one the user takes out stays out.
  added_at timestamptz,
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade,
  check (signature is not null or problem is not null)
);
create unique index if not exists album_edition_pictures_url_idx
  on library.album_edition_pictures (library_id, album_key, md5(url));

alter table library.album_cover_pair_verdicts
  add column if not exists cleaner text check (cleaner in ('first', 'second')),
  -- The first model was not sure, and the stronger one is still to be asked.
  add column if not exists second_opinion_due boolean not null default false;

-- Which edition a downloaded cover is from: its year with its country or label.
alter table library.local_cover_provenance
  add column if not exists edition text check (edition is null or char_length(edition) between 1 and 120);

create or replace function library.wait_for_edition_covers(changed_library_id bigint, changed_album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  insert into library.album_edition_checks as checks (album_id)
  select albums.id from library.local_albums albums
  where albums.library_id = changed_library_id and albums.album_key = any(changed_album_keys)
  order by albums.id
  on conflict (album_id) do update
  set state = 'waiting', pictures_done = false, open_pictures = 0, attempt_count = 0, next_attempt_at = now(),
      requeued = checks.lease_owner is not null
$$;

-- Every way an album comes to another release already ends here (0700): its editions are looked at anew too.
create or replace function library.wait_for_cover_of_release_change(changed_library_id bigint, changed_album_keys text[])
returns void language sql set search_path = pg_catalog as $$
  select library.wait_for_cover(array(select albums.id from library.local_albums albums
                                      where albums.library_id = changed_library_id and albums.album_key = any(changed_album_keys)),
                                array['waiting', 'confirmed', 'not_sure', 'not_found', 'released_without_cover']);
  select library.wait_for_edition_covers(changed_library_id, changed_album_keys)
$$;

-- Once, in one pass: every album that is matched to a release.
insert into library.album_edition_checks (album_id)
select albums.id
from library.local_albums albums
join (
  select library_id, album_key from library.local_album_musicbrainz_releases where state <> 'unresolved'
  union
  select library_id, album_key from library.local_album_discogs_releases
  union
  select library_id, album_key from library.local_album_discogs_lookups where state = 'found'
  union
  select library_id, album_key from library.local_album_discogs_editions where state = 'matched'
) matched using (library_id, album_key)
order by albums.id
on conflict do nothing;

revoke all on function library.wait_for_edition_covers(bigint, text[]) from public;
revoke all on table app.edition_cover_settings, library.album_edition_checks, library.album_edition_pictures from public;
revoke all on sequence library.album_edition_pictures_id_seq from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table app.edition_cover_settings, library.album_edition_checks, library.album_edition_pictures to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update on table app.edition_cover_settings to album_haven_app;
    grant select, insert, update, delete on table library.album_edition_checks, library.album_edition_pictures to album_haven_app;
    grant usage, select on sequence library.album_edition_pictures_id_seq to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table app.edition_cover_settings, library.album_edition_checks,
      library.album_edition_pictures to album_haven_migrator;
    grant usage, select on sequence library.album_edition_pictures_id_seq to album_haven_migrator;
  end if;
end $$;
