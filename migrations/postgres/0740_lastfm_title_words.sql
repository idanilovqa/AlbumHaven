-- Song titles by their words and by their exact name in any alphabet. A database of the C locale neither lowers
-- letters beyond ASCII nor finds them by trigrams, so both go through ICU. Additive but for the index of 0737,
-- which 0740's replaces. Rollback:
--   drop index if exists library.local_tracks_title_words_idx, library.local_tracks_title_fold_idx,
--     integration.lastfm_play_names_title_fold_idx;
--   drop function if exists library.title_words(text), library.title_fold(text);
--   and create the index of 0737 again.
--
-- The two indexes on library.local_tracks hold up its writers while they are built. A large library creates the two
-- functions first and then those indexes with CREATE INDEX CONCURRENTLY, in autocommit, before it applies this.

create or replace function library.title_fold(value text) returns text
language sql immutable parallel safe set search_path to 'pg_catalog'
as $function$ select lower(btrim(coalesce(value, '')) collate "und-x-icu") collate "C" $function$;

-- Every word, and the first and last four letters of a longer one ("abcd*", "*wxyz"), which a misspelled word keeps
-- at one end.
create or replace function library.title_words(value text) returns text[]
language sql immutable parallel safe set search_path to 'pg_catalog'
as $function$
  select coalesce(array_agg(distinct form), '{}')
  from regexp_matches(lower(coalesce(value, '') collate "und-x-icu"), '\w+', 'g') as found(word)
  cross join lateral (values (word[1]), (case when length(word[1]) > 4 then left(word[1], 4) || '*' end),
                             (case when length(word[1]) > 4 then '*' || right(word[1], 4) end)) forms(form)
  where form is not null
$function$;

create index if not exists local_tracks_title_words_idx
  on library.local_tracks using gin (library.title_words(title));

create index if not exists local_tracks_title_fold_idx
  on library.local_tracks (md5(library.title_fold(title)));

create index if not exists lastfm_play_names_title_fold_idx
  on integration.lastfm_play_names (account_id, md5(library.title_fold(title)));

-- Only this one's folding is asked for now.
drop index if exists integration.lastfm_play_names_title_idx;
