-- depends on: 0621_create_artist_biographies.sql
-- MusicBrainz Delivery 7: an artist MusicBrainz lacks has its biography from its certain Discogs identity (0621),
-- which was queued only when that identity was stored. An artist whose MusicBrainz match ends later now waits for
-- its Discogs profile too, by the identity's key. A matched artist without a text, whose certain Discogs identity is found after the look-up, is looked up again
-- (its Discogs artist is known now). Rollback: drop the three triggers and the two functions.

create or replace function library.want_discogs_artist_biography_unmatched()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  insert into integration.artist_biographies (subject_kind, subject_id, due_at)
  select 'discogs', identities.discogs_artist_id::text, now()
  from library.local_artist_discogs_identities identities
  where identities.library_id = old.library_id and identities.local_artist_id = old.local_artist_id
    and identities.state = 'found' and identities.certainty_tier is null
    and identities.discogs_artist_id is not null
  -- One taken off the list while no artist of the library was it waits again.
  on conflict (subject_kind, subject_id) do update set due_at = excluded.due_at
    where artist_biographies.due_at is null;
  return null;
end;
$$;
revoke all on function library.want_discogs_artist_biography_unmatched() from public;

drop trigger if exists discogs_artist_biography_match_ended on library.local_artist_musicbrainz_matches;
create trigger discogs_artist_biography_match_ended
  after update of state on library.local_artist_musicbrainz_matches
  for each row when (old.state in ('matched', 'per_album') and new.state not in ('matched', 'per_album'))
  execute function library.want_discogs_artist_biography_unmatched();
drop trigger if exists discogs_artist_biography_match_removed on library.local_artist_musicbrainz_matches;
create trigger discogs_artist_biography_match_removed
  after delete on library.local_artist_musicbrainz_matches
  for each row when (old.state in ('matched', 'per_album'))
  execute function library.want_discogs_artist_biography_unmatched();

create or replace function library.want_artist_biography_with_discogs()
returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  update integration.artist_biographies waiting set due_at = now()
  from library.local_artist_musicbrainz_matches matches
  where matches.library_id = new.library_id and matches.local_artist_id = new.local_artist_id
    and matches.state = 'matched' and waiting.subject_kind = 'musicbrainz'
    -- A text from Discogs may be another Discogs artist's now.
    and waiting.subject_id = matches.artist_mbid::text and (waiting.body is null or waiting.source = 'discogs')
    and (waiting.due_at is null or waiting.due_at > now());
  return null;
end;
$$;
revoke all on function library.want_artist_biography_with_discogs() from public;

drop trigger if exists artist_biography_with_discogs on library.local_artist_discogs_identities;
create trigger artist_biography_with_discogs
  after insert or update of state, discogs_artist_id, certainty_tier on library.local_artist_discogs_identities
  for each row when (new.state = 'found' and new.certainty_tier is null)
  execute function library.want_artist_biography_with_discogs();
