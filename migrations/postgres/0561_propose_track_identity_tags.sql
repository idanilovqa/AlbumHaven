-- depends on: 0560_create_musicbrainz_recordings_and_works.sql
-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- MusicBrainz Delivery 5: a track's recording and work ids, composer and lyricist as tag changes, for the albums
-- the library owner asked for, one by one. They are ordinary matcher proposals (0281) of the kind
-- 'track_identity': the Edits Queue lists them for approval, and only its save through Edit Tags writes them.
-- Additive; no album is asked for here.

create table if not exists library.track_identity_tag_requests (
  album_id bigint primary key references library.local_albums(id) on delete cascade,
  library_id bigint not null references library.libraries(id) on delete cascade,
  requested_by_account_id bigint references app.accounts(id) on delete set null,
  requested_at timestamptz not null
);
create index if not exists track_identity_tag_requests_library_idx
  on library.track_identity_tag_requests (library_id);
create index if not exists track_identity_tag_requests_account_idx
  on library.track_identity_tag_requests (requested_by_account_id) where requested_by_account_id is not null;
comment on table library.track_identity_tag_requests is
  'Albums whose MusicBrainz recording ids and credits are proposed as tag changes, asked for one by one.';

-- A save of one of these tags compares its album's files again. Edit Tags stores the values it wrote in the
-- track's metadata; nothing else stores them there.
drop trigger if exists track_identity_track_tags on library.local_tracks;
create trigger track_identity_track_tags
  after update of metadata on library.local_tracks
  for each row when (
    (old.metadata -> 'musicbrainz_recording_id', old.metadata -> 'musicbrainz_work_id',
     old.metadata -> 'composer', old.metadata -> 'lyricist')
    is distinct from
    (new.metadata -> 'musicbrainz_recording_id', new.metadata -> 'musicbrainz_work_id',
     new.metadata -> 'composer', new.metadata -> 'lyricist'))
  execute function library.mark_track_identity_album();

-- The new kind and fields beside the present ones, whatever those are: several changes extend these lists at once.
do $$
declare
  wanted record;
  present text;
begin
  for wanted in
    select * from (values
      ('library.local_album_musicbrainz_proposals', 'local_album_musicbrainz_proposals_kind_check',
       'kind', array['track_identity']),
      ('library.local_album_musicbrainz_proposals', 'local_album_musicbrainz_proposals_field_check',
       'field', array['recording_id', 'work_id', 'composer', 'lyricist']),
      ('library.local_album_musicbrainz_correction_rows', 'local_album_musicbrainz_correction_rows_kind_check',
       'kind', array['track_identity']),
      ('library.local_album_musicbrainz_correction_rows', 'local_album_musicbrainz_correction_rows_field_check',
       'field', array['recording_id', 'work_id', 'composer', 'lyricist']),
      ('library.local_album_tag_exceptions', 'local_album_tag_exceptions_field_check',
       'field', array['recording_id', 'work_id', 'composer', 'lyricist'])
    ) as lists(relation, constraint_name, column_name, added)
  loop
    select pg_get_expr(conbin, conrelid) into present from pg_constraint
    where conrelid = wanted.relation::regclass and conname = wanted.constraint_name;
    if present is null then
      raise exception '% is missing', wanted.constraint_name;
    elsif position(quote_literal(wanted.added[1]) in present) = 0 then
      execute format('alter table %s drop constraint %I', wanted.relation, wanted.constraint_name);
      execute format('alter table %s add constraint %I check ((%s) or %I = any(%L::text[]))',
                     wanted.relation, wanted.constraint_name, present, wanted.column_name, wanted.added);
    end if;
  end loop;
end $$;

revoke all on table library.track_identity_tag_requests from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.track_identity_tag_requests to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.track_identity_tag_requests to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.track_identity_tag_requests to album_haven_migrator;
  end if;
end $$;
