-- depends on: 0404_compare_discogs_only_albums.sql
-- MusicBrainz Delivery 2, comparison rules version 8 (owner, 2026-12-14). Additive: one trigger function,
-- triggers on the series tables, and insert-only refresh marks. No row is changed or deleted here; the
-- background refresh compares the marked albums again. Approved decisions and Tag exceptions are kept by
-- the comparison itself (an approved or kept change is never withheld).
--
-- 1. An album title keeps its release group's or release's series words, so a change of either series
--    membership or a series name marks the albums matched to it, as 0260 marks a changed release.
-- 2. The albums whose stored rows the new rules may classify, withdraw or re-make are marked once:
--    artist rows ("joined" only where one credit holds every artist of the other; a track artist under
--    another credited form of its own keeps its tag), album titles (numerals, series words, a.k.a.), and
--    track titles changed only in punctuation (wrappers) or by a version word (now only where the track's
--    length agrees), naming a featured artist, or holding a numeral.

create or replace function library.mark_musicbrainz_correction_series()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  changed record;
begin
  if TG_OP = 'DELETE' then
    changed := old;
  else
    changed := new;
  end if;
  if TG_TABLE_NAME = 'musicbrainz_release_group_series' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id
    from library.local_album_musicbrainz_releases decision
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    where decision.release_group_mbid = changed.release_group_mbid;
  elsif TG_TABLE_NAME = 'musicbrainz_release_series' then
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id
    from library.local_album_musicbrainz_releases decision
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    where decision.release_mbid = changed.release_mbid;
  else  -- musicbrainz_series: a renamed series
    insert into library.musicbrainz_correction_refresh_marks (album_id)
    select albums.id
    from library.local_album_musicbrainz_releases decision
    join library.local_albums albums
      on albums.library_id = decision.library_id and albums.album_key = decision.album_key
    where decision.release_group_mbid in (select grouped.release_group_mbid
                                          from integration.musicbrainz_release_group_series grouped
                                          where grouped.series_mbid = changed.mbid)
       or decision.release_mbid in (select released.release_mbid
                                    from integration.musicbrainz_release_series released
                                    where released.series_mbid = changed.mbid);
  end if;
  return null;
end;
$$;
revoke all on function library.mark_musicbrainz_correction_series() from public;

drop trigger if exists musicbrainz_correction_group_series_change on integration.musicbrainz_release_group_series;
create trigger musicbrainz_correction_group_series_change
  after insert or delete on integration.musicbrainz_release_group_series
  for each row execute function library.mark_musicbrainz_correction_series();
drop trigger if exists musicbrainz_correction_release_series_change on integration.musicbrainz_release_series;
create trigger musicbrainz_correction_release_series_change
  after insert or delete on integration.musicbrainz_release_series
  for each row execute function library.mark_musicbrainz_correction_series();
drop trigger if exists musicbrainz_correction_series_rename on integration.musicbrainz_series;
create trigger musicbrainz_correction_series_rename
  after update of name on integration.musicbrainz_series
  for each row when (old.name is distinct from new.name)
  execute function library.mark_musicbrainz_correction_series();

insert into library.musicbrainz_correction_refresh_marks (album_id)
select albums.id
from library.local_albums albums
where exists (
  select 1 from library.local_album_musicbrainz_correction_rows correction
  where correction.library_id = albums.library_id and correction.album_key = albums.album_key
    and (correction.field in ('album', 'album_artist', 'artist')
         or (correction.field = 'title'
             and (correction.kind in ('punctuation', 'edition_suffix')
                  or correction.current_value ~* '\m(feat|ft|featuring)\M'
                  or correction.current_value ~ '[0-9]'
                  or correction.proposed_value ~ '\m[IVXivx]+\M'))));
