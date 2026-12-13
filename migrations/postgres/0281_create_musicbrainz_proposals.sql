-- depends on: 0278_add_automatic_musicbrainz_correction_kinds.sql
-- MusicBrainz Delivery 2: the matcher's own proposals for an album (an original year, a title
-- from a numbered sequence, a disc of a split release, a bonus disc). Edits Queue's background
-- refresh reads them per marked album and merges them with its release comparison; its decisions,
-- undo and skips stay its own. Additive only, and no backfill.
create table if not exists library.local_album_musicbrainz_proposals (
  library_id bigint not null,
  album_key text not null,
  field text not null check (field in (
    'album', 'album_artist', 'title', 'artist', 'disc_number', 'disc_total', 'track_number', 'year')),
  -- 0 for the album's own fields, else the local disc and track.
  disc_number integer not null default 0 check (disc_number >= 0),
  track_number integer not null default 0 check (track_number >= 0),
  current_value text not null check (char_length(current_value) <= 2048),
  proposed_value text not null check (char_length(proposed_value) between 1 and 2048),
  -- Sent only where the values alone can't show the kind; Edits Queue classifies the rest.
  kind text check (kind is null or kind in ('sequence_title', 'disc_split', 'bonus_disc', 'original_year')),
  -- The MusicBrainz evidence behind the proposal.
  release_group_mbid uuid,
  release_mbid uuid,
  observed_at timestamptz not null,
  primary key (library_id, album_key, field, disc_number, track_number),
  foreign key (library_id, album_key) references library.local_albums(library_id, album_key)
    on update cascade on delete cascade
);

comment on table library.local_album_musicbrainz_proposals is
  'The matcher''s proposed values for an album; Edits Queue merges them into its correction rows.';

-- A changed proposal marks its album, so the refresh compares it again (0260's marker).
drop trigger if exists musicbrainz_proposal_change on library.local_album_musicbrainz_proposals;
create trigger musicbrainz_proposal_change
  after insert or update or delete on library.local_album_musicbrainz_proposals
  for each row execute function library.mark_musicbrainz_correction_album();

revoke all on table library.local_album_musicbrainz_proposals from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table library.local_album_musicbrainz_proposals to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant select, insert, update, delete on table library.local_album_musicbrainz_proposals to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table library.local_album_musicbrainz_proposals to album_haven_migrator;
  end if;
end $$;
