-- depends on: 0410_decide_no_release_for_copy_albums.sql
-- depends on: 0463_restore_musicbrainz_label_inputs.sql
-- "MusicBrainz has no info" beside a release the user chose. A release saved by hand left the matcher's automatic
-- flags on its album, and the matcher never decides such an album again, so nothing removed them. A save now removes
-- them itself; this removes, once, those that earlier saves left.
--
-- Only what the matcher said of an album without the right release goes: no release with the album's title, no edition
-- that fits its files, and files that hold a part of an edition. Only from an album whose release was chosen by hand:
-- the matcher raises no flag for one, so each such row is older than the choice. A flag the user set, an album the
-- matcher decided, and every other reason stay.
--
-- One statement, from the decisions made by hand to their flags by key. 0393's delete trigger marks each album it
-- clears, so Problematic Files evaluates those albums again and its list, labels and counts follow. No other stored
-- count or notice reads an album's flags.
-- Rollback: none needed. The rows are the matcher's own findings; an album whose choice is cleared is looked up again.

delete from library.musicbrainz_contribution_flags flags
using library.local_album_musicbrainz_releases decisions
where decisions.decision_source = 'manual' and decisions.state = 'release'
  and flags.library_id = decisions.library_id and flags.album_key = decisions.album_key
  and flags.target_kind = 'album' and flags.source = 'automatic'
  and flags.reason in ('missing_from_musicbrainz', 'musicbrainz_no_matching_edition', 'musicbrainz_incomplete');
