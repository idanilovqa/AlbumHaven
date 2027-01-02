-- depends on: 0713_replace_wrong_covers.sql
-- MusicBrainz Delivery 9: once album research has settled by a web page which album one is, or has a hint that its cover
-- belongs to something else, its cover is looked at again, whoever put it there; also when the names were corrected
-- afterwards. What the look may do is unchanged: a chosen cover stays, and paid questions wait for their approval.
-- Additive only; nothing stored is changed, and nothing is put in a queue here.
-- Rollback: drop the three triggers, the functions below, then the columns.

alter table library.album_cover_states
  -- What had settled the album at the last finished look (album_settled_by): each is a reason for one look.
  add column if not exists settled_by text check (settled_by ~ '^[0-9a-f]{32}$'),
  -- A hint speaks against its cover: it goes before the other existing covers.
  add column if not exists looks_next boolean not null default false;
alter table library.album_cover_verdicts
  -- md5 of the hint the question told of. An answer that knew none does not outweigh it.
  add column if not exists weighed_hint text check (weighed_hint ~ '^[0-9a-f]{32}$');

-- The web pages that say which album it is, at most two, the library owner's own choice first: {url, title, artist}.
-- None while the answer that found them still waits for its second opinion. A page the app itself decided on is that of a
-- longer edition, kept beside the album's own.
create or replace function library.album_proving_pages(of_library_id bigint, of_album_key text)
returns jsonb language sql stable set search_path = pg_catalog as $$
  select coalesce(jsonb_agg(jsonb_build_object('url', proving.url, 'title', proving.title, 'artist', proving.artist)
                            order by proving.chosen_at, proving.url), '[]'::jsonb)
  from (
    select pages.url, pages.title, pages.artist, pages.chosen_at
    from library.web_release_pages pages
    where pages.library_id = of_library_id and pages.album_key = of_album_key and pages.rejected_at is null
      and (pages.chosen_at is not null or pages.proves_album and pages.decided_by is distinct from 'app' and exists (
        select 1 from library.research_answers answers
        where answers.library_id = of_library_id and answers.album_key = of_album_key and answers.subject_kind = 'album'
          and answers.is_current and answers.verdict = 'same' and not answers.second_opinion_due))
    order by pages.chosen_at, pages.url limit 2
  ) proving
$$;

-- What album research noticed about the cover the album still shows: {belongs_to, url, cover_revision}. The column is
-- Delivery 3's; read by name, so that neither migration needs the other.
create or replace function library.shown_cover_hint(of_library_id bigint, of_album_key text, metadata jsonb)
returns jsonb language sql stable set search_path = pg_catalog as $$
  select noticed.hint
  from library.research_answers answers
  cross join lateral (select to_jsonb(answers) -> 'cover_hint' as hint) noticed
  where answers.library_id = of_library_id and answers.album_key = of_album_key and answers.subject_kind = 'album'
    and answers.is_current and not answers.second_opinion_due and jsonb_typeof(noticed.hint) = 'object'
    and noticed.hint ->> 'cover_revision' = metadata ->> 'cover_revision'
$$;

-- The pages, the hint and the names of an album that research settled; null for any other.
create or replace function library.album_settled_by(of_album_id bigint)
returns text language sql stable set search_path = pg_catalog as $$
  select md5(jsonb_build_array(
    jsonb_path_query_array(known.pages, '$[*].url'), known.hint, coalesce(albums.corrected_title, albums.title),
    coalesce(albums.corrected_album_artist, artists.name), albums.corrected_release_year)::text)
  from library.local_albums albums
  left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
  cross join lateral (
    select library.album_proving_pages(albums.library_id, albums.album_key) as pages,
           library.shown_cover_hint(albums.library_id, albums.album_key, albums.metadata) as hint) known
  where albums.id = of_album_id and (known.pages <> '[]'::jsonb or known.hint is not null)
$$;

create or replace function library.look_at_cover_of_settled_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare
  album library.local_albums%rowtype;
  settled text;
begin
  select * into album from library.local_albums where library_id = new.library_id and album_key = new.album_key;
  settled := library.album_settled_by(album.id);
  if settled is null or not exists (select 1 from library.album_cover_states
                                    where album_id = album.id and settled_by is distinct from settled) then
    return null;
  end if;
  -- An album without a cover, or with one of the app's.
  perform library.wait_for_cover(array[album.id], array['confirmed', 'not_sure', 'not_found', 'released_without_cover']);
  -- A cover that came with the album, or was chosen, is looked at as an existing one (3). An album that waits already is
  -- looked at now, and one that is being looked at once more.
  update library.album_cover_states states
  set state = 'waiting', priority = case when states.state = 'waiting' then states.priority else 3 end,
      waiting_since = case when states.state = 'waiting' then states.waiting_since else now() end,
      by_id_done = false, attempt_count = 0, next_attempt_at = now(), requeued = states.lease_owner is not null,
      looks_next = library.shown_cover_hint(album.library_id, album.album_key, album.metadata) is not null
  where states.album_id = album.id
    and (states.state = 'waiting' or states.state in ('not_checked', 'confirmed', 'not_sure', 'chosen')
         and (nullif(album.cover_path, '') is not null or nullif(album.metadata ->> 'remote_cover_url', '') is not null));
  return null;
end $$;

-- At the end of the transaction: an answer is written before its pages.
drop trigger if exists web_release_pages_cover on library.web_release_pages;
create constraint trigger web_release_pages_cover
  after insert or update on library.web_release_pages deferrable initially deferred
  for each row when ((new.proves_album or new.chosen_at is not null) and new.rejected_at is null)
  execute function library.look_at_cover_of_settled_album();
drop trigger if exists research_answers_cover on library.research_answers;
create constraint trigger research_answers_cover
  after insert or update on library.research_answers deferrable initially deferred
  for each row when (new.subject_kind = 'album' and new.is_current and not new.second_opinion_due)
  execute function library.look_at_cover_of_settled_album();
drop trigger if exists local_albums_settled_cover on library.local_albums;
create constraint trigger local_albums_settled_cover
  after update of title, artist_id, corrected_title, corrected_album_artist, corrected_release_year
  on library.local_albums deferrable initially deferred
  for each row when (
    (old.title, old.artist_id, old.corrected_title, old.corrected_album_artist, old.corrected_release_year)
      is distinct from (new.title, new.artist_id, new.corrected_title, new.corrected_album_artist, new.corrected_release_year))
  execute function library.look_at_cover_of_settled_album();

revoke all on function library.album_proving_pages(bigint, text), library.shown_cover_hint(bigint, text, jsonb),
  library.album_settled_by(bigint), library.look_at_cover_of_settled_album() from public;
do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant execute on function library.album_proving_pages(bigint, text), library.shown_cover_hint(bigint, text, jsonb),
      library.album_settled_by(bigint) to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.album_proving_pages(bigint, text), library.shown_cover_hint(bigint, text, jsonb),
      library.album_settled_by(bigint) to album_haven_app;
  end if;
end $$;
