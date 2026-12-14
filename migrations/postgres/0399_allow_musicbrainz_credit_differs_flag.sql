-- depends on: 0191_create_discogs_fallback_identity.sql
-- MusicBrainz Delivery 2 (owner, 2026-12-14): an album whose matched release credits fewer or
-- other artists than its local collaboration tag, where Discogs's release credit names them all,
-- keeps its release match and its tag and is flagged "MBID: Remote info update needed" with its
-- own reason. Constraint only: no row changes here.
alter table library.musicbrainz_contribution_flags
  drop constraint if exists musicbrainz_contribution_flags_reason_check;
alter table library.musicbrainz_contribution_flags
  add constraint musicbrainz_contribution_flags_reason_check
  check (reason in ('missing_from_musicbrainz', 'owner_marked', 'musicbrainz_credit_differs'));
