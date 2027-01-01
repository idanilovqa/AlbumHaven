-- depends on: 0420_record_discogs_artist_identity_provenance.sql
-- depends on: 0404_compare_discogs_only_albums.sql
-- MusicBrainz Delivery 2: Discogs stands in for MusicBrainz in the Gallery header of an artist MusicBrainz
-- lacks. A Discogs artist keeps the country its profile clearly states, and when its profile was read; a
-- certain Discogs identity keeps the most common genres of the Discogs releases matched to the artist's
-- albums, written by the jobs that store either. The header reads both by primary key.
-- Additive: three columns, the change-event triggers a MusicBrainz artist match already has (0189), and
-- insert-only marks so the existing identity job reads each found identity's artist once more and stores
-- its genres. Rollback leaves the columns unused and the marks as ordinary jobs.

alter table integration.discogs_artists
  add column if not exists country text check (country is null or country ~ '^[A-Z]{2}$'),
  add column if not exists profile_read_at timestamptz;

alter table library.local_artist_discogs_identities
  add column if not exists genres text[] not null default '{}'::text[]
    check (cardinality(genres) <= 3);

-- An open Gallery hears of a changed Discogs identity as it hears of a MusicBrainz match.
do $$
declare
    operation text;
begin
    foreach operation in array array['insert', 'update', 'delete'] loop
        execute format('drop trigger if exists %I on library.local_artist_discogs_identities',
            'change_events_' || operation);
        execute format(
            'create trigger %I after %s on library.local_artist_discogs_identities referencing %s for each statement '
            'execute function library.note_table_change(%L, %L, %L, %L)',
            'change_events_' || operation,
            operation,
            case operation
                when 'delete' then 'old table as changed_old'
                when 'update' then 'old table as changed_old new table as changed_new'
                else 'new table as changed_new'
            end,
            'musicbrainz', 'library', '', '');
    end loop;
end;
$$;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select identities.library_id, identities.local_artist_id, 'artist', 'discogs_artist_identity',
       'discogs_header_details', 'queued', now(), now(), now()
from library.local_artist_discogs_identities identities
where identities.state = 'found'
order by identities.library_id, identities.local_artist_id
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

-- Comparison rules version 9: a Discogs release, which stores no track pairing, pairs with the album by
-- position where it lists exactly the album's tracks and each keeps its title or its length in place, so a
-- new track title is proposed as for a MusicBrainz release. 0404's track trigger also watches a track's
-- length, and the albums with a Discogs release are marked once, insert-only; their approved, kept and
-- undone changes stay as the comparison keeps them.
drop trigger if exists discogs_correction_track_update on library.local_tracks;
create trigger discogs_correction_track_update
  after update of title, artist_id, album_id, disc_number, track_number, duration_seconds on library.local_tracks
  for each row when ((old.title, old.artist_id, old.album_id, old.disc_number, old.track_number, old.duration_seconds)
    is distinct from (new.title, new.artist_id, new.album_id, new.disc_number, new.track_number, new.duration_seconds))
  execute function library.mark_discogs_correction_album();

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
where exists (select 1 from library.local_album_discogs_releases fallback
              where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key)
   or exists (select 1 from library.local_album_discogs_lookups lookup
              where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key
                and lookup.state = 'found');
