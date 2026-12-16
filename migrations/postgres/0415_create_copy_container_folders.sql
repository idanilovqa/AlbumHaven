-- depends on: 0269_index_stray_decision_lookups.sql
-- Copies of an album's songs (copy_folder_links): a folder of loose copies is classified once per changed
-- folder, and an album that is an incomplete copy of a fuller album links to it (incomplete_copy_of), as a
-- stray copy links to its owner (0269). No row is written or inferred here: the one-time pass with the
-- duplicate results' backfill (and its progress) classifies every folder and links every album. It also lets
-- an album carry one MusicBrainz contribution flag per reason (end of file).
--
-- This ordinary build allows reads and blocks writes to library.local_tracks and library.local_albums until
-- it commits. A large database may prebuild the same index names concurrently, in autocommit, first.
-- library.duplicate_identity_text follows the server's ICU version, as in 0269: reindex after changing it.

-- A song's copies elsewhere: the same folded title at the same track number, within 2 s.
create index if not exists local_tracks_title_identity_number_idx
  on library.local_tracks ((library.duplicate_identity_text(title)), track_number, duration_seconds)
  where track_number is not null;

-- The incomplete copies linked to an album.
create index if not exists local_albums_incomplete_copy_owner_idx
  on library.local_albums (library_id, (metadata #>> '{incomplete_copy_of,album_id}'))
  where metadata #>> '{incomplete_copy_of,album_id}' is not null;

-- One row per folder holding live files, keyed as 0088's physical-parent index keys a file's folder.
-- A container of loose copies holds files of at least 3 albums and at least 3 files, and at least 75 %
-- of its files have a copy in another folder (the same folded title, disc and track number, within 2 s).
create table if not exists library.local_folder_copy_classes (
  library_id bigint not null references library.libraries(id) on delete cascade,
  library_root_id bigint not null references library.library_roots(id) on delete cascade,
  folder_key text not null,
  file_count integer not null,
  album_count integer not null,
  copy_file_count integer not null,
  is_copy_container boolean not null,
  classified_at timestamptz not null default now(),
  primary key (library_id, library_root_id, folder_key),
  constraint local_folder_copy_classes_counts_check check (
    file_count > 0 and album_count >= 0 and copy_file_count between 0 and file_count
  )
);

create index if not exists local_folder_copy_classes_container_idx
  on library.local_folder_copy_classes (library_id, library_root_id, folder_key)
  where is_copy_container;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.local_folder_copy_classes to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.local_folder_copy_classes to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.local_folder_copy_classes to album_haven_migrator;
  end if;
end $$;

-- MusicBrainz contribution flags (0191) for Problematic Files kinds of their own (owner, 2026-12-15): one
-- matched album can carry several automatic reasons at once (a release with track lengths missing, lengths
-- that differ, an incomplete copy, a credit that differs or names one artist twice, part numbers in another
-- style), so an album target is unique per reason, and each writer clears only its own reasons. 0410 and 0413
-- set the same check, so any order of the three ends with it. Every existing row keeps its value; no row is written here.
drop index if exists library.musicbrainz_contribution_flags_album_idx;
create unique index if not exists musicbrainz_contribution_flags_album_reason_idx
  on library.musicbrainz_contribution_flags (library_id, album_key, source, reason) where target_kind = 'album';

alter table library.musicbrainz_contribution_flags
  drop constraint if exists musicbrainz_contribution_flags_reason_check;
alter table library.musicbrainz_contribution_flags
  add constraint musicbrainz_contribution_flags_reason_check
  check (reason in ('missing_from_musicbrainz', 'owner_marked', 'musicbrainz_credit_differs',
                    'musicbrainz_tracklist_malformed', 'musicbrainz_track_length_missing',
                    'musicbrainz_lengths_differ', 'musicbrainz_incomplete', 'musicbrainz_no_matching_edition',
                    'credit_repeats_artist', 'part_number_style'));

-- "MBID: Remote info update needed" for track lengths, once, for the releases already decided: an automatic
-- decision whose release lists a track of the compared disc (or of every disc) without a length. The release
-- store keeps it current from now on; 0393's triggers mark each flagged album for Problematic Files. An owner's
-- manual decision raises no automatic flag, as in the release store.
insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)
select decisions.library_id, 'album', decisions.album_key, 'automatic', 'musicbrainz_track_length_missing'
from library.local_album_musicbrainz_releases decisions
join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
where decisions.state = 'release' and decisions.decision_source = 'automatic'
  and exists (
    select 1
    from jsonb_array_elements(releases.media) media(medium)
    cross join lateral jsonb_array_elements(coalesce(media.medium -> 'tracks', '[]'::jsonb)) tracks(track)
    where (decisions.disc_position is null or (media.medium ->> 'position')::integer = decisions.disc_position)
      and coalesce((tracks.track ->> 'length')::numeric, 0) <= 0)
on conflict (library_id, album_key, source, reason) where target_kind = 'album' do nothing;
