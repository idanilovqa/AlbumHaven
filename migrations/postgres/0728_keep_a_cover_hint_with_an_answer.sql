-- depends on: 0500_create_album_research.sql
-- MusicBrainz Delivery 3: what an album's answer noticed about the cover the question showed: that it belongs to something
-- else. {belongs_to, url, cover_revision}, each a text or null; null without such a remark, so also for every answer given
-- before. A hint for the cover check: no answer, match or cover changes by it.
-- Rollback: alter table library.research_answers drop column cover_hint;
-- jsonb-bound: per answer
alter table library.research_answers
  add column if not exists cover_hint jsonb
  constraint research_answers_cover_hint_check check (jsonb_typeof(cover_hint) = 'object' and octet_length(cover_hint::text) <= 8192);
