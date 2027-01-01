-- MusicBrainz Delivery 2, album separation slice 3: the parts a tag album separates into (0422) become
-- albums. A part album other than the one keeping the album's key is keyed "<album key>::part::<digest>"
-- and shares its parent's artist, title, year and edition, so it takes its own key as its semantic
-- identity discriminator, as a separate release does; local_albums_semantic_identity_key then holds
-- one album per part. Every other album is decided exactly as 0035 decides it.
--
-- No row is rewritten and nothing is backfilled: no album key holds "::part::" until the relation pass or
-- the one-time regroup backfill separates an album, so every album keeps its key and identity as today.
--
-- library.album_keep_together holds the user's keep-together decisions: an Edit Tags save that puts tracks of
-- several folders on one album records those folders under the album's base key, and separation leaves that
-- album whole. Only an Edit Tags save writes it (album_separation_postgres.record_edit_tags_keep_together); a
-- scan, the watcher and the backfill never do, and a later Edit Tags save that takes the folders apart
-- clears it. It starts empty.
-- Rollback: move part albums' tracks back to their base keys, drop the trigger, the function, the index and
-- album_keep_together, and re-create 0035's discriminator function.

create or replace function library.set_local_album_semantic_discriminator()
returns trigger
language plpgsql
as $$
begin
  if position('::part::' in new.album_key) > 0 then
    new.semantic_identity_discriminator := new.album_key;
  elsif exists (
    select 1
    from library.local_artists as artists
    join library.separate_releases as separate_releases
      on separate_releases.library_id = new.library_id
     and separate_releases.release_key = concat_ws(
           '::',
           lower(
             btrim(
               coalesce(
                 nullif(btrim(new.metadata ->> 'album_artist'), ''),
                 artists.name,
                 ''
               )
             )
           ),
           lower(btrim(new.title)),
           nullif(
             lower(btrim(coalesce(new.metadata ->> 'edition', ''))),
             ''
           )
         )
    where artists.id = new.artist_id
      and artists.library_id = new.library_id
  ) then
    new.semantic_identity_discriminator := new.album_key;
  else
    new.semantic_identity_discriminator := '';
  end if;
  return new;
end;
$$;

-- A part album's family is its base key: the album keeping the key and every "<key>::part::<digest>" album.
-- The separation pass reads a family by base key through this index, never by scanning keys.
create index if not exists local_albums_part_family_idx
  on library.local_albums (library_id, split_part(album_key, '::part::', 1));

-- Only the separation pass, which marks its call with album_haven.album_separation_move, moves a track
-- between the albums of one family (the base key's album and its "::part::" albums), in either direction.
-- Any other write that would do so (a scan, watcher or tag edit rebuilding the tag album under its base key,
-- or an album list built before the pass last moved the track) leaves the track where the pass put it; the
-- pass re-decides from the new tags. A write that gives the track an album of another family (a new title,
-- artist, year or edition: an Edit Tags move) goes through unchanged.
-- The trigger fires only when album_id changes, and then runs one statement that probes the albums' primary
-- key for the two album ids.
create or replace function library.keep_local_track_on_its_album_part()
returns trigger
language plpgsql
as $$
begin
  if coalesce(current_setting('album_haven.album_separation_move', true), '') <> 'on'
     and exists (
       select 1
       from library.local_albums as previous
       join library.local_albums as next
         on next.id = new.album_id
        and split_part(next.album_key, '::part::', 1) = split_part(previous.album_key, '::part::', 1)
       where previous.id = old.album_id
         and (position('::part::' in previous.album_key) > 0 or position('::part::' in next.album_key) > 0)
     )
  then
    new.album_id := old.album_id;
  end if;
  return new;
end;
$$;

create or replace trigger local_tracks_keep_album_part
before update of album_id on library.local_tracks
for each row
when (old.album_id is not null and new.album_id is not null and old.album_id is distinct from new.album_id)
execute function library.keep_local_track_on_its_album_part();

-- The separation pass's one write that moves tracks between the albums of one family. It gives each target
-- part key an album (copied from the family's base album: artist, title, year and metadata, nothing chosen
-- for the album), moves the given tracks there, and moves what was chosen for each moved track with it:
-- its MusicBrainz tag exceptions and its track-level MusicBrainz assertions. Everything chosen for the whole
-- album stays on the base album. Returns every album key that gained or lost a track. Keyed by the given
-- tracks and keys; the flag is set only for this call.
create or replace function library.move_album_part_tracks(
  target_library_id bigint,
  track_ids bigint[],
  target_keys text[]
)
returns setof text
language plpgsql
as $$
begin
  perform set_config('album_haven.album_separation_move', 'on', true);

  insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)
  select base.library_id, base.artist_id, targets.target_key, base.title, base.release_year, base.metadata
  from (select distinct target_key from unnest(target_keys) as target_key
        where position('::part::' in target_key) > 0) as targets
  join library.local_albums as base
    on base.library_id = target_library_id
   and base.album_key = split_part(targets.target_key, '::part::', 1)
  on conflict (library_id, album_key) do nothing;

  return query
  with moves as (
    select * from unnest(track_ids, target_keys) as moves(track_id, target_key)
  ), previous as (
    select tracks.id as track_id, tracks.album_id, albums.album_key
    from moves
    join library.local_tracks as tracks on tracks.id = moves.track_id and tracks.library_id = target_library_id
    join library.local_albums as albums on albums.id = tracks.album_id
  ), moved as (
    update library.local_tracks as tracks
    set album_id = albums.id
    from moves
    join library.local_albums as albums
      on albums.library_id = target_library_id and albums.album_key = moves.target_key
    where tracks.id = moves.track_id
      and tracks.library_id = target_library_id
      and tracks.album_id is distinct from albums.id
    returning tracks.id as track_id, albums.id as album_id, albums.album_key
  ), exceptions as (
    update library.local_album_tag_exceptions as exceptions
    set album_key = moved.album_key
    from moved
    where exceptions.library_id = target_library_id
      and exceptions.local_track_id = moved.track_id
      and exceptions.album_key is distinct from moved.album_key
    returning exceptions.id
  ), assertions as (
    update library.local_mbid_assertions as assertions
    set album_id = moved.album_id
    from moved
    where assertions.track_id = moved.track_id
      and assertions.target_kind = 'track'
      and assertions.album_id is distinct from moved.album_id
    returning assertions.id
  ), compared as (
    -- The albums the tracks left and joined hold other songs now: their artist's albums are compared with
    -- MusicBrainz again, one job per artist (an album with no artist gets its own), as for a new album.
    insert into ops.metadata_enrichment_jobs (
      library_id, local_artist_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at,
      created_at, updated_at)
    select distinct target_library_id, albums.artist_id,
           case when albums.artist_id is null then albums.id end,
           case when albums.artist_id is null then 'album' else 'artist' end,
           'musicbrainz_album_releases', 'album_separated', 'queued', now(), now(), now()
    from library.local_albums as albums
    where albums.library_id = target_library_id
      and albums.id in (select moved.album_id from moved
                        union select previous.album_id from previous join moved using (track_id))
    on conflict do nothing
    returning id
  )
  select moved.album_key from moved
  union
  select previous.album_key from previous join moved using (track_id);

  perform set_config('album_haven.album_separation_move', '', true);
end;
$$;

create table if not exists library.album_keep_together (
  library_id bigint not null,
  -- The album's base key (before any "::part::"), as album_separation_parts keys a family.
  album_key text not null,
  -- The folder as album_separation_parts holds it: "<library_root_id>/<physical folder key>".
  folder text not null,
  decided_by text not null default 'user',
  account_id bigint references app.accounts(id) on delete set null,
  decided_at timestamptz not null default now(),
  primary key (library_id, album_key, folder),
  constraint album_keep_together_album_fkey foreign key (library_id, album_key)
    references library.local_albums (library_id, album_key) on update cascade on delete cascade,
  constraint album_keep_together_folder_check check (btrim(folder) <> ''),
  constraint album_keep_together_decided_by_check check (decided_by = 'user')
);

-- An account's removal clears its decisions' account by this index, not a scan.
create index if not exists album_keep_together_account_idx
  on library.album_keep_together (account_id) where account_id is not null;

comment on table library.album_keep_together is
  'Folders a user kept on one album in an Edit Tags save; separation leaves that album whole. Never inferred.';

revoke all on table library.album_keep_together from public;

do $$ begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on library.album_keep_together to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on library.album_keep_together to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant all privileges on library.album_keep_together to album_haven_migrator;
  end if;
end $$;
