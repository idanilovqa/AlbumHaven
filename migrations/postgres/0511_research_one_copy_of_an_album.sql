-- depends on: 0510_add_page_lists_and_later_steps.sql
-- MusicBrainz Delivery 3: an album the library holds more than once is researched as one copy of it. While the stored
-- duplicate results (0268) are out of date for it, it waits for them, a day at most. Additive only.

alter table library.research_queue drop constraint if exists research_queue_waits_for_check;
alter table library.research_queue add constraint research_queue_waits_for_check
  check (waits_for in ('copies', 'matching', 'discogs', 'linked_pages', 'page_lists', 'youtube'));
-- When the album was first found waiting for them. It goes with the entry, which is done once the album is.
alter table library.research_queue add column if not exists copies_waiting_since timestamptz;

-- jsonb-bound: per research answer, at most 8 entries: the 4 rounds of 0505, and free steps that settled it later.
alter table library.research_answers drop constraint if exists research_answers_rounds_check;
alter table library.research_answers add constraint research_answers_rounds_check
  check (jsonb_typeof(rounds) = 'array' and jsonb_array_length(rounds) <= 8);
