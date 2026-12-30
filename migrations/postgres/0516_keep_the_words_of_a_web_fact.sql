-- depends on: 0515_keep_genres_and_told_facts.sql
-- MusicBrainz Delivery 3: roles and genres have one name each; the page's own words for them stay beside it. Additive only.
alter table library.web_facts add column if not exists written text;
alter table library.web_facts drop constraint if exists web_facts_written_check;
alter table library.web_facts add constraint web_facts_written_check
  check (written is null or field in ('person', 'member', 'genre') and char_length(written) between 1 and 256);
