-- depends on: 0516_keep_the_words_of_a_web_fact.sql
-- MusicBrainz Delivery 3: after a first look that found no proof, the stronger model decides from what that look found and
-- makes no search of its own, unless the owner's setting says so. Additive only.

-- The track lists a first answer left for that decision, with lengths seen elsewhere; null once it is made, or without a list.
-- jsonb-bound: per research answer, at most 5 pages with their tracks and 60 song lengths
alter table library.research_answers add column if not exists evidence jsonb;
alter table library.research_answers drop constraint if exists research_answers_evidence_check;
alter table library.research_answers add constraint research_answers_evidence_check
  check (evidence is null or second_opinion_due and jsonb_typeof(evidence) = 'object');

alter table app.album_research_settings add column if not exists second_search boolean not null default false;
