-- depends on: 0502_create_web_facts.sql
-- MusicBrainz Delivery 3: genres from web pages, and what an album's answer tells about its artist. Additive only.
--
-- A genre ranks below MusicBrainz's and Discogs': it fills a gap and is never written into either's data. Its basis says
-- whether the page names it ('stated') or the provider concluded it from a text ('judged'); a judged one is for browsing
-- alone and is never offered for a submission.
alter table library.web_facts
  add column if not exists basis text,
  -- The album whose answer told this about its artist: the next answer about that album replaces it.
  add column if not exists told_by_album_key text;
alter table library.web_facts drop constraint if exists web_facts_field_check;
alter table library.web_facts add constraint web_facts_field_check
  check (field in ('date', 'label', 'catalogue_number', 'length', 'person', 'note', 'country', 'begin', 'end', 'member', 'genre'));
alter table library.web_facts drop constraint if exists web_facts_basis_check;
alter table library.web_facts add constraint web_facts_basis_check
  check (case when field = 'genre' then basis is not null and basis in ('stated', 'judged') and subject_kind <> 'track'
              else basis is null end);
alter table library.web_facts drop constraint if exists web_facts_told_by_check;
alter table library.web_facts add constraint web_facts_told_by_check
  check (told_by_album_key is null or subject_kind = 'artist');
alter table library.web_facts drop constraint if exists web_facts_told_by_fkey;
alter table library.web_facts add constraint web_facts_told_by_fkey
  foreign key (library_id, told_by_album_key) references library.local_albums(library_id, album_key)
  on update cascade on delete cascade;
create index if not exists web_facts_told_by_idx on library.web_facts (library_id, told_by_album_key)
  where told_by_album_key is not null;
-- Two albums may tell the same of their artist: each keeps its own.
drop index if exists library.web_facts_artist_idx;
create unique index web_facts_artist_idx on library.web_facts (
  library_id, local_artist_id, field, md5(value), md5(coalesce(role, '')), md5(url), coalesce(told_by_album_key, ''))
  where local_artist_id is not null;
