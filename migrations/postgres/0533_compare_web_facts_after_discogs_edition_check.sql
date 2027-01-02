-- depends on: 0502_create_web_facts.sql
-- depends on: 0530_create_album_discogs_editions.sql
-- An album's Discogs edition check says whether Discogs has it: its answer queues the comparison of the album's web
-- facts, as 0502 does for the other matches. Only an album with facts is queued, and no provider is asked. Trigger
-- only; no stored row is changed.
drop trigger if exists local_album_discogs_editions_web_facts on library.local_album_discogs_editions;
create trigger local_album_discogs_editions_web_facts
  after insert or update or delete on library.local_album_discogs_editions
  for each row execute function library.queue_web_fact_check_of_album();
