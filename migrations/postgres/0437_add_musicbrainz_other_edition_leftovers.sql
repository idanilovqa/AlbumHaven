-- depends on: 0288_create_album_musicbrainz_leftovers.sql
-- MusicBrainz Delivery 2 (matcher 12): an album's songs that another edition of its own release group holds
-- among its tracks (a bonus track of an expanded edition) are a set of their own, "other_edition", shown under
-- "BONUS FROM ANOTHER EDITION" with that edition linked. ``edition_tracks`` keeps each song's place and title on
-- that edition, from which Edits Queue proposes the edition's title. A set's change refreshes the album's
-- corrections. Additive: existing rows keep their outcome and get an empty list; the matcher's queue fills it.
-- jsonb-bound: per album leftover set (its songs, at most 500)
alter table library.local_album_musicbrainz_leftovers
  add column if not exists edition_tracks jsonb not null default '[]'::jsonb
    check (jsonb_typeof(edition_tracks) = 'array' and jsonb_array_length(edition_tracks) <= 500);

alter table library.local_album_musicbrainz_leftovers
  drop constraint if exists local_album_musicbrainz_leftovers_outcome_check;
alter table library.local_album_musicbrainz_leftovers
  add constraint local_album_musicbrainz_leftovers_outcome_check
    check (outcome in ('edition_disc', 'own_release', 'other_edition', 'none', 'waiting'));
alter table library.local_album_musicbrainz_leftovers
  drop constraint if exists local_album_musicbrainz_leftovers_check;
alter table library.local_album_musicbrainz_leftovers
  add constraint local_album_musicbrainz_leftovers_check
    check (outcome not in ('edition_disc', 'own_release', 'other_edition') or release_mbid is not null);

create or replace function library.mark_musicbrainz_correction_edition_bonus()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if 'other_edition' not in (coalesce(new.outcome, ''), coalesce(old.outcome, '')) then
    return null;  -- only a set on another edition proposes titles
  end if;
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id from library.local_albums albums
  where albums.library_id = coalesce(new.library_id, old.library_id)
    and albums.album_key = coalesce(new.album_key, old.album_key);
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_correction_edition_bonus() from public;

drop trigger if exists musicbrainz_correction_edition_bonus_change on library.local_album_musicbrainz_leftovers;
create trigger musicbrainz_correction_edition_bonus_change
  after insert or update or delete on library.local_album_musicbrainz_leftovers
  for each row execute function library.mark_musicbrainz_correction_edition_bonus();
