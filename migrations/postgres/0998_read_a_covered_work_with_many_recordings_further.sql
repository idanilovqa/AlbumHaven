-- depends on: 0996_store_why_a_covered_work_has_no_original_band.sql
-- MusicBrainz Delivery 2: cover credits. A covered work with more recordings than one look-up reads is stored
-- as undetermined, 'too_many_recordings' (0996). On a configured mirror such a work is now read further, some
-- pages in an idle pass, and what the pages read so far hold is stored with the work, so a stopped pass goes on
-- from its page. It runs only once the marker row of 0996's pass exists; nothing here creates that row.
-- Additive only: rollback leaves the columns unused; nothing here holds a user choice.

alter table integration.musicbrainz_work_originals
  -- jsonb-bound: per work
  -- {"page", "seen", "uncovered", "earliest"}: the next page, the recordings counted, and at most 100 dated
  -- recordings of the earliest year that are no cover. Null: not begun, or ended.
  add column if not exists recording_browse jsonb
    check (recording_browse is null or jsonb_typeof(recording_browse) = 'object'),
  -- When the further read ended, with a band or without; such a work is not read further again until a look-up
  -- stores it anew.
  add column if not exists recording_browse_ended_at timestamptz;

comment on column integration.musicbrainz_work_originals.recording_browse is
  'How far the further read of a work with many recordings has come; null when not begun or ended.';
comment on column integration.musicbrainz_work_originals.recording_browse_ended_at is
  'When the further read of a work with many recordings ended.';

-- The works still to be read further, taken one at a time in key order.
create index if not exists musicbrainz_work_originals_recording_browse_idx
  on integration.musicbrainz_work_originals (work_mbid)
  where state = 'undetermined' and undetermined_way = 'too_many_recordings' and recording_browse_ended_at is null;
