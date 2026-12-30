-- depends on: 0537_label_albums_discogs_lacks.sql
-- MusicBrainz Delivery 4: an album the library holds more than once is compared with Discogs as one copy of it. While
-- the stored duplicate results (0268) are out of date for it, its job waits for them, a day at most. Additive only.
--
-- 0537's search_left now also holds what the comparison found so far ("searched", "others"), so an answer made again
-- keeps the stored one, and its label, until the new comparison has ended.

-- When an album of the job was first found waiting for them. It goes with the job, which ends once none waits.
alter table ops.metadata_enrichment_jobs add column if not exists copies_waiting_since timestamptz;
