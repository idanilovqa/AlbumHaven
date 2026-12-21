-- depends on: 0439_mark_bonus_disc_albums_for_problematic_index.sql
-- MusicBrainz Delivery 2, album grouping: one box release held as several local albums.
--
-- The release matcher decides each such album on the box with the box position of its first disc and the
-- diagnostic 'boxset_part_of_local_albums', when two or more local albums of the artist hold disjoint discs of
-- it. The Edits Queue item that makes them one album applies the grouping plan (album_bonus_discs.boxset_plan).
-- The diagnostic and disc position are among the decision's columns 0434's trigger watches, so a change marks the
-- album; no trigger is added.
--
-- Data only for new decisions: no album holds this diagnostic before the matcher writes it, so nothing is marked
-- or re-indexed here and nothing is inferred from existing rows.

alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_diagnostic_check;

alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_diagnostic_check check (
    diagnostic is null
    or diagnostic in ('no_title_match', 'tracks_differ', 'title_only', 'budget_exhausted', 'artist_differs',
                      'duplicate', 'musicbrainz_tracklist_malformed', 'bonus_disc_of_local_album',
                      'boxset_part_of_local_albums')
  );

-- 0439's state check, with the box part as a second diagnostic a release decision may carry.
alter table library.local_album_musicbrainz_releases
  drop constraint if exists local_album_musicbrainz_releases_check;

alter table library.local_album_musicbrainz_releases
  add constraint local_album_musicbrainz_releases_check check (
    (state = 'release' and release_group_mbid is not null and release_mbid is not null
     and (diagnostic is null
          or (diagnostic in ('bonus_disc_of_local_album', 'boxset_part_of_local_albums')
              and disc_position is not null)))
    or (state = 'release_group' and release_group_mbid is not null and release_mbid is null and diagnostic is null)
    or (state = 'unresolved' and release_group_mbid is null and release_mbid is null and diagnostic is not null
        and diagnostic not in ('bonus_disc_of_local_album', 'boxset_part_of_local_albums'))
  );
