-- depends on: 0512_correct_tags_from_web_pages.sql
-- MusicBrainz Delivery 3: a page that proves an album and lists its files in their own order keeps their numbers where the
-- matched MusicBrainz release has another order. 0512's triggers mark the album of a page with pairs alone, so such a page marks
-- its album here, only while its release has another order. The albums that have one already are marked once. No stored match,
-- page or tag is changed.
-- Rollback: drop the triggers and the function made here; the marks are used up by the next refresh.
create or replace function library.mark_reordered_album_of_page()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare page library.web_release_pages;
begin
  if TG_OP = 'DELETE' then page := old; else page := new; end if;
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id
  from library.local_albums albums
  join library.local_album_musicbrainz_releases decision on decision.library_id = albums.library_id and decision.album_key = albums.album_key
  where albums.library_id = page.library_id and albums.album_key = page.album_key and decision.match_quality = 'reordered';
  return null;
end $$;
revoke all on function library.mark_reordered_album_of_page() from public;
drop trigger if exists web_order_page_insert on library.web_release_pages;
create trigger web_order_page_insert after insert on library.web_release_pages
  for each row when (new.proves_album) execute function library.mark_reordered_album_of_page();
drop trigger if exists web_order_page_delete on library.web_release_pages;
create trigger web_order_page_delete after delete on library.web_release_pages
  for each row when (old.proves_album) execute function library.mark_reordered_album_of_page();
drop trigger if exists web_order_page_update on library.web_release_pages;
create trigger web_order_page_update after update of proves_album, title, tracks, rejected_at, decided_by on library.web_release_pages
  for each row when ((old.proves_album or new.proves_album)
                     and (old.proves_album, old.title, old.tracks, old.rejected_at is null, old.decided_by)
                         is distinct from (new.proves_album, new.title, new.tracks, new.rejected_at is null, new.decided_by))
  execute function library.mark_reordered_album_of_page();

insert into library.musicbrainz_correction_refresh_marks (album_id)
select distinct albums.id
from library.web_release_pages pages
join library.local_albums albums on albums.library_id = pages.library_id and albums.album_key = pages.album_key
join library.local_album_musicbrainz_releases decision on decision.library_id = albums.library_id and decision.album_key = albums.album_key
where pages.proves_album and pages.rejected_at is null and decision.match_quality = 'reordered';
