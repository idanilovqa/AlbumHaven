-- depends on: 0526_ask_about_each_album_once.sql
-- MusicBrainz Delivery 3: the free steps of album research run by themselves for every album without a match, once for the album
-- as it is: what each found is kept, "nothing" included. The steps made stay with the album, for its question's signature.
-- Rollback: drop the index and both columns.
alter table library.album_research_states add column if not exists free_signature text;
alter table library.album_research_states add column if not exists free_steps text[] not null default '{}'
  check (cardinality(free_steps) <= 20);

-- Albums that YouTube, the last free step, was not asked about yet.
create index if not exists album_research_states_later_look_idx on library.album_research_states (library_id, album_key)
  where research_group = 1 and free_signature is not null and not free_steps @> array['youtube'];

-- Which steps an album had was not kept so far: those that wait for a run go through them once more.
update library.research_queue set compared_at = null
where subject_kind = 'album' and priority = 1 and compared_at is not null;
