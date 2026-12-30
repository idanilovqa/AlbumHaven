-- depends on: 0512_correct_tags_from_web_pages.sql
-- Whether a page is on the artist's own site, Bandcamp or the official website: of pages that show an album equally well it
-- is the one that counts, and its link comes first.
alter table library.web_release_pages add column if not exists artists_own boolean not null default false;

-- A Bandcamp address says it by itself. No other page kept before is known to be the artist's.
update library.web_release_pages set artists_own = true
where not artists_own and (site = 'bandcamp.com' or site like '%.bandcamp.com');
