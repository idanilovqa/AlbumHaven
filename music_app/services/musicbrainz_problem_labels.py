"""The library owner's MusicBrainz album labels in Problematic Files, stored in the persisted index (migration 0393).

"MBID: Album not found" (MusicBrainz has no release of it), "MBID: Extra local tracks" (a leftover song set MusicBrainz
has on no release), the exact edition's tracks and audio discs the files lack ("MBID: Missing tracks", "MBID: Missing
CD"), "Data Correction Needed" (an album in the stored "needed" correction group, or one the user
unlinked from MusicBrainz, with its suggested releases, until a match is picked) and "MBID:
Artist undecided" (a split name's album with suggested artists, with its candidates) are read here for the albums
one index batch evaluates, and written into their items: a page reads them with its items and adds no statement. A
flagged album with no other problem is listed by its labels alone. "Discogs: Missing the album" and "Discogs: Missing
the edition" (discogs_lacks) are read and marked the same way (0537). 0393's, 0424's, 0425's, 0430's and 0434's
triggers mark an album whenever one of these inputs changes. Only the library owner sees them: ``owner_view`` takes them out of
an item for anyone else, and ``PAGE_OWNER_FILTER`` keeps the label-only items off their pages.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.album_local_extras import EXTRA_LOCAL_TRACKS_LABEL
from music_app.services.discogs_lacks import (
    DISCOGS_LACKS_SQL,
    LACKS_ALBUM_LABEL,
    LACKS_EDITION_LABEL,
    lacks_detail,
    shown_lacks,
)
from music_app.services.album_page_requests_postgres import LINK_SQL, album_link
from music_app.services.album_research_note import research_note
from music_app.services.album_research_postgres import SHOWN_PAGE_SQL
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.musicbrainz_unlink_rules import suggestions_only_sql
from music_app.services.musicbrainz_client import VIDEO_FORMATS, artist_url, release_group_url, release_url
from music_app.services.musicbrainz_corrections import DATA_CORRECTION_LABEL
from music_app.services.musicbrainz_corrections_postgres import NEEDED_SECTION
from music_app.services.musicbrainz_enrichment_postgres import (
    ARTIST_UNDECIDED_CANDIDATES_SQL,
    MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL,
    MUSICBRAINZ_ARTIST_UNDECIDED_LABEL,
)
from music_app.services.album_page_fit import supported_replacements
from music_app.services.release_suggestion_rule import songs_support

# MusicBrainz's own gap, not the local copy's: its decided release lacks track lengths.
REMOTE_INFO_LABEL = "MBID: Remote info update needed"
# Its reason an item stores for the album's detail (musicbrainz_remote_reasons): the release group carries no genre.
REMOTE_GENRE_REASON = "genre"
GENRE_MISSING_FLAG = "musicbrainz_genre_missing"
# The exact edition's tracks no file holds, on a disc that holds files; and an edition the matcher found the files to
# hold only part of, in order (its partial-copy flag).
MISSING_TRACKS_LABEL = "MBID: Missing tracks"
# An audio disc of the exact edition no file holds; a video disc no file holds (a bonus DVD) is no problem.
MISSING_CD_LABEL = "MBID: Missing CD"
# The album is the bonus disc of another local album's edition (album_bonus_discs): the Edits Queue item that adds
# it to that album is waiting.
BONUS_DISC_LABEL = "MBID: Bonus disc of another album"
# A track of the exact edition several files hold as its parts (merged pairs).
TRACKS_NEED_COMBINING_LABEL = "MBID: Tracks need combining"
# The album's edition is rare: its decided release a bootleg or a pseudo-release, or its Discogs release unofficial.
RARE_EDITION_LABEL = "MBID: Rare edition"
# The album's one file holds the whole decided release by length (the matcher's signal): split it into its tracks.
ONE_FILE_LABEL = "File split suggested"
# MusicBrainz has no edition the files match, a problem of the local copy's (red), for either reason or both, listed
# once: the release matcher's best fit both lacks some of the files' tracks and holds others (its closest edition,
# with the tracks the files add up to), or the album's Discogs lookup found an edition MusicBrainz lacks (Discogs lists
# it, or only the files hold it, 0452). An album MusicBrainz has no release of at all is "MBID: Album not found" alone.
EDITION_MISSING_LABEL = "MBID: Edition missing on MusicBrainz"
# The album holds a disc (or part) of an edition another album holds the rest of, and no album holds it whole (the
# matcher's 'release_part_elsewhere' signal on both decisions). Nothing combines them; Combine may.
EDITION_PART_LABEL = "MBID: Edition split across albums"
EDITION_PART_SIGNAL = "release_part_elsewhere"
# The album is its decided release title for title, with lengths that differ a little in one way: all in one
# proportion (another playback speed) or all longer or all shorter by seconds (the matcher's signals on the decision).
LENGTHS_DIFFER_LABEL = "MBID: Lengths differ slightly"
LENGTHS_DIFFER_SIGNALS = ("speed_shifted", "length_offset")
# An album whose files are all gone, with no label of ``LABELS`` beside it. Anyone may see it.
FILES_MISSING_REASON = "Files missing"
# Earlier names and the labels that replaced them: an item stored under one is read under the new name until its album
# is evaluated again, and a filter saved under one asks for the new one.
RETIRED_LABELS = {"MBID: No matching edition": EDITION_MISSING_LABEL,
                  "MusicBrainz has no info": MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL,
                  "MusicBrainz: artist undecided": MUSICBRAINZ_ARTIST_UNDECIDED_LABEL}
RETIRED_REASONS = {**RETIRED_LABELS, "Album not found": FILES_MISSING_REASON}
# Album research (0500) could not settle what the album is; found nowhere, it is "MBID: Album not found" too.
MATCH_NOT_CONFIRMED_LABEL = "MBID: Match not confirmed"
# Tracks whose recording on the album's edition is in doubt (Delivery 5's track identities, 0560): the edition has
# another title or another length at the track's place, or the place is unclear. Song info names the recording.
UNCLEAR_RECORDINGS_LABEL = "MBID: Recordings unclear"
UNCLEAR_RECORDING_REASONS = ("title_conflict", "length_conflict", "credit_conflict", "position_unclear",
                             "recording_missing", "provider_exhausted")
# The album is matched and neither MusicBrainz nor Discogs gives it a type; 0600 stores and marks it. An album without
# a match has no type for that reason alone: the labels of the missing match say it, and this one stays away.
UNKNOWN_TYPE_LABEL = "MBID: Unknown album type"
# MusicBrainz, Discogs and the web were each asked about the album and none names a performer on it but guests; 0626
# keeps that per album and marks it. A source not asked yet says nothing.
LINEUP_UNKNOWN_LABEL = "MBID: Lineup unknown"
# The cover check found it wrong, did not replace it and suggests another (0716). One chosen in the app is told by itself.
WRONG_COVER_LABEL = "Cover looks wrong"
# Discogs states that an artist is a member of a band and MusicBrainz relates the two in no way: an entry of its own
# (missing_relationships), never an album's label.
MISSING_RELATIONSHIP_LABEL = "MBID: Missing relationship"
LABELS = frozenset({MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL, EXTRA_LOCAL_TRACKS_LABEL, DATA_CORRECTION_LABEL, REMOTE_INFO_LABEL,
                    MISSING_TRACKS_LABEL, MISSING_CD_LABEL,
                    TRACKS_NEED_COMBINING_LABEL, MUSICBRAINZ_ARTIST_UNDECIDED_LABEL, RARE_EDITION_LABEL,
                    ONE_FILE_LABEL, EDITION_MISSING_LABEL, EDITION_PART_LABEL,
                    BONUS_DISC_LABEL, LENGTHS_DIFFER_LABEL, LACKS_ALBUM_LABEL, LACKS_EDITION_LABEL,
                    MATCH_NOT_CONFIRMED_LABEL, UNCLEAR_RECORDINGS_LABEL, UNKNOWN_TYPE_LABEL, WRONG_COVER_LABEL,
                    LINEUP_UNKNOWN_LABEL, MISSING_RELATIONSHIP_LABEL})
ALBUM_ITEM_KEY_PREFIX = "musicbrainz-album:"
ALBUM_ENTITY_KIND = "musicbrainz_album"
RELATIONSHIP_ENTITY_KIND = "musicbrainz_relationship"
_LABEL_FIELDS = ("musicbrainz_album_key", "musicbrainz_correction", "musicbrainz_remote_lengths",
                 "musicbrainz_artist_undecided", "musicbrainz_unlinked", "musicbrainz_edition_gaps",
                 "musicbrainz_edition_mapping", "musicbrainz_copied_lengths", "musicbrainz_tracks_to_combine",
                 "musicbrainz_one_file", "musicbrainz_edition_missing", "musicbrainz_edition_parts",
                 "musicbrainz_bonus_disc_of", "musicbrainz_rare_suggestions", "discogs_lacks", "musicbrainz_research",
                 "musicbrainz_web_facts", "musicbrainz_web_match", "musicbrainz_link", "musicbrainz_unclear_recordings",
                 "cover_doubt", "cover_suggestion")
# Whether a persisted index item (``item``) carries a label or a label's field, as ``label_item`` wrote them.
ITEM_LABELLED_SQL = """(item ?| %(musicbrainz_label_fields)s::text[]
      or item -> 'problem_reasons' ?| %(musicbrainz_labels)s::text[])"""
# The link an album without a certain match offers, and the key it is sent with, are no label: the page keeps both from
# the album's row, so its detail needs no read for them.
_LINK_FIELDS = frozenset({"musicbrainz_album_key", "musicbrainz_link"})
ITEM_LABELLED_PARAMETERS = {"musicbrainz_label_fields": [field for field in _LABEL_FIELDS if field not in _LINK_FIELDS],
                            "musicbrainz_labels": sorted({*LABELS, *RETIRED_LABELS})}
_CORRECTION_FIELDS = ("correction_count", "auto_count", "review_count", "review_whole")

# A flagged album's release tracks without a length (its compared disc, or every disc), each with the local track
# at its place: a stored pairing's, or the file at an unconfirmed place (an unpaired release position that names
# one), else the same disc and number. Read by key (the decision's and the release's
# primary keys, the album's tracks); only for an album with the flag.
_REMOTE_LENGTH_ROWS_SQL = """
      select count(*)::integer as total,
             coalesce(jsonb_agg(jsonb_build_object(
               'disc_number', remote.disc, 'track_number', remote.position,
               'title_here', local_track.title, 'length_here', local_track.duration_seconds,
               'title_musicbrainz', remote.title) order by remote.disc, remote.position)
               filter (where remote.missing), '[]'::jsonb) as rows
      from library.local_album_musicbrainz_releases decisions
      join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      cross join lateral (
        select (media.medium ->> 'position')::integer as disc, (tracks.track ->> 'position')::integer as position,
               tracks.track ->> 'title' as title,
               coalesce((tracks.track ->> 'length')::numeric, 0) <= 0 as missing
        from jsonb_array_elements(releases.media) media(medium)
        cross join lateral jsonb_array_elements(coalesce(media.medium -> 'tracks', '[]'::jsonb)) tracks(track)
        where decisions.disc_position is null or (media.medium ->> 'position')::integer = decisions.disc_position
      ) remote
      left join lateral (
        select tracks.title, tracks.duration_seconds from library.local_tracks tracks
        where tracks.library_id = albums.library_id and tracks.album_id = albums.id
          and (
            exists (select 1 from jsonb_array_elements(decisions.track_pairing || decisions.unpaired_release_positions)
                      pairs(pair)
                    where (pairs.pair ->> 'release_disc')::integer = remote.disc
                      and (pairs.pair ->> 'release_position')::integer = remote.position
                      and (pairs.pair ->> 'disc_number')::integer = coalesce(nullif(tracks.disc_number, 0), 1)
                      and (pairs.pair ->> 'track_number')::integer = tracks.track_number)
            or (jsonb_array_length(decisions.track_pairing) = 0
                and tracks.track_number = remote.position
                and (decisions.disc_position is not null or coalesce(nullif(tracks.disc_number, 0), 1) = remote.disc)))
        order by tracks.id limit 1
      ) local_track on true
      where decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
        and decisions.state = 'release'
        and exists (select 1 from library.musicbrainz_contribution_flags flags
                    where flags.library_id = albums.library_id and flags.album_key = albums.album_key
                      and flags.target_kind = 'album' and flags.source = 'automatic'
                      and flags.reason = 'musicbrainz_track_length_missing')
"""

# A video medium (a bonus DVD) is no disc of the album: it is never missing and never counted.
_VIDEO_FORMATS_SQL = ", ".join(f"'{name}'" for name in sorted(VIDEO_FORMATS))
_VIDEO_MEDIUM_SQL = (f"(lower(coalesce(medium ->> 'format', '')) in ({_VIDEO_FORMATS_SQL})"
                     " or lower(coalesce(medium ->> 'format', '')) like '%%video side%%')")

# An album decided on an exact edition (a release, not a best fit), by key (the decision's and the release's primary
# keys, and 0190's index on decisions by release for the release's other albums): the release tracks its stored
# pairing leaves without a file, on a disc that holds files, and the audio discs no file holds (a video disc is a
# bonus disc); no row when the decision is another. An album matched as one disc of a larger release lacks only that
# disc's tracks, and the release's other discs unless the disc is a work of its own (it has its own title), the
# album's title names its disc ("CD2", "(Disc 2)"), or another album holds them. 0434 marks it when its decision, a
# decision on its release or the release's discs change.
_EDITION_GAPS_SQL = f"""
      select decisions.release_mbid,
             jsonb_path_query_array(jsonb_agg(media.gaps order by media.disc), '$[*][*]') as missing_tracks,
             coalesce(jsonb_agg(media.disc_info order by media.disc)
                      filter (where media.missing and not media.video), '[]'::jsonb) as missing_discs
      from library.local_album_musicbrainz_releases decisions
      join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      cross join lateral (
        select decisions.disc_position is not null and (
                 albums.title ~* '(^|[^[:alnum:]])(cd|disc|disk)[[:space:]]*[0-9]+'
                 or exists (select 1 from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium)
                            where (medium ->> 'position')::integer = decisions.disc_position
                              and btrim(coalesce(medium ->> 'title', '')) <> '')) as own_disc,
               (select count(*) from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium)
                where not {_VIDEO_MEDIUM_SQL}) as audio_disc_count,
               -- A box split over albums holding different discs: only the album on the lowest disc lists the CDs
               -- none holds, a titled disc included.
               coalesce(bool_or(others.disc_position <> decisions.disc_position), false) as split,
               not coalesce(bool_or((others.disc_position, others.album_key)
                                    < (decisions.disc_position, decisions.album_key)), false) as lowest
        from library.local_album_musicbrainz_releases others
        where others.release_mbid = decisions.release_mbid and others.library_id = decisions.library_id
          and others.album_key <> decisions.album_key and others.state = 'release'
      ) matched
      cross join lateral (
        select listed.disc, listed.video,
               not listed.held and (case when matched.split then matched.lowest else not matched.own_disc end)
               and not (
                 decisions.disc_position is not null
                 and exists (select 1 from library.local_album_musicbrainz_releases others
                             where others.release_mbid = decisions.release_mbid
                               and others.library_id = decisions.library_id
                               and others.album_key <> decisions.album_key and others.state = 'release'
                               and (others.disc_position is null or others.disc_position = listed.disc)))
                 as missing,
               jsonb_build_object('position', listed.number, 'format', listed.medium ->> 'format',
                                  'title', listed.medium ->> 'title', 'track_count', listed.track_count,
                                  'disc_count', matched.audio_disc_count) as disc_info,
               case when listed.held then (
                 select coalesce(jsonb_agg(jsonb_build_object(
                          'disc', listed.number, 'position', gaps.position,
                          'title', (select track ->> 'title' from jsonb_array_elements(listed.medium -> 'tracks')
                                      tracks(track)
                                    where (track ->> 'position')::integer = gaps.position limit 1),
                          'disc_track_count', listed.track_count) order by gaps.position), '[]'::jsonb)
                 from (select (pair ->> 'release_position')::integer as position
                       from jsonb_array_elements(decisions.unpaired_release_positions) unpaired(pair)
                       where not (pair ? 'track_number') and (pair ->> 'release_disc')::integer = listed.disc) gaps)
               else '[]'::jsonb end as gaps
        from (
         -- A disc is named by its place among the audio discs: a bonus DVD before the CDs leaves them CD 1 and 2.
         select raw.*, case when raw.video then raw.disc
                            else count(*) filter (where not raw.video) over (order by raw.disc) end as number
         from (
          select medium, (medium ->> 'position')::integer as disc,
                 jsonb_array_length(coalesce(medium -> 'tracks', '[]'::jsonb)) as track_count,
                 {_VIDEO_MEDIUM_SQL} as video,
                 (medium ->> 'position')::integer is not distinct from decisions.disc_position
                   or exists (select 1 from jsonb_array_elements(
                                decisions.track_pairing || decisions.unpaired_release_positions) pairs(pair)
                              where (pair ->> 'release_disc')::integer = (medium ->> 'position')::integer
                                and pair ? 'track_number') as held
          from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium)
         ) raw
        ) listed
      ) media
      where decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
        and decisions.state = 'release' and not decisions.no_matching_edition
      group by decisions.release_mbid
"""

# The release track lengths of a decision's stored pairing, in seconds: a pairing entry's length_delta_s is the
# summed local length less the release track's.
_RELEASE_TRACKS_SQL = """
          select (medium ->> 'position')::integer as disc, (track ->> 'position')::integer as position,
                 track ->> 'title' as title, (track ->> 'length')::numeric / 1000 as seconds
          from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium)
          cross join lateral jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) tracks(track)"""

# The release tracks of a decision that several local tracks pair with, by key, with their summed local length. A
# best fit's (``parts`` false) are any such tracks, with the local track numbers; the exact edition's (``parts``) are
# its merged pairs held by 2 or more distinct files (by the entry's local_track_id, else its disc and track number
# in the album) whose lengths add up to the release track's, within 2 s a file, while none alone is as long: copies
# of a medley at its full length are no parts. Each file is listed once, and "Together" is their own sum.
_PAIR_FILE_KEY = """coalesce('id:' || (pair ->> 'local_track_id'),
                   coalesce(nullif((pair ->> 'disc_number')::integer, 0), 1) || ':' || (pair ->> 'track_number'))"""


def _joined_tracks_sql(*, parts: bool) -> str:
    decision = "not decisions.no_matching_edition" if parts else "decisions.no_matching_edition"
    merged = "where pair ->> 'joined' = 'merged'" if parts else ""
    held = f"count(distinct {_PAIR_FILE_KEY})" if parts else "count(*)"
    together = "round(files.seconds, 1)" if parts else "round(listed.seconds + joined.delta, 1)"
    adds_up = ("\n        and abs(files.seconds - listed.seconds) <= 2 * files.file_count and not files.one_whole"
               if parts else "")
    local = (f"jsonb_agg(distinct jsonb_build_object('key', {_PAIR_FILE_KEY}, 'pair', pair)) as entries" if parts else
             "jsonb_agg((pair ->> 'track_number')::integer order by (pair ->> 'track_number')::integer) as local_tracks")
    local_field = "'files', files.files" if parts else "'local_tracks', joined.local_tracks"
    files_join = f"""
      cross join lateral (
        select jsonb_agg(jsonb_build_object('track_number', file.track_number, 'title', file.title,
                                            'length_s', round(file.duration_seconds))
                         order by file.disc, file.track_number) as files,
               count(*) as file_count, sum(file.duration_seconds) as seconds,
               bool_or(abs(file.duration_seconds - listed.seconds) <= 2) as one_whole
        from (select distinct on (entry ->> 'key') entry -> 'pair' as pair
              from jsonb_array_elements(joined.entries) entries(entry)) entries
        join lateral (
          select tracks.track_number, tracks.title, tracks.duration_seconds,
                 coalesce(nullif(tracks.disc_number, 0), 1) as disc
          from library.local_tracks tracks
          where tracks.library_id = albums.library_id and tracks.album_id = albums.id
            and case when pair ? 'local_track_id' then tracks.id = (pair ->> 'local_track_id')::bigint
                     else tracks.track_number = (pair ->> 'track_number')::integer
                          and coalesce(nullif(tracks.disc_number, 0), 1)
                              = coalesce(nullif((pair ->> 'disc_number')::integer, 0), 1) end
          limit 1) file on true) files""" if parts else ""
    return f"""
      select decisions.release_mbid,
             jsonb_agg(jsonb_build_object('disc', joined.disc, 'position', joined.position, 'title', listed.title,
                                          'length_s', round(listed.seconds), {local_field},
                                          'local_s', {together})
                       order by joined.disc, joined.position) as tracks
      from library.local_album_musicbrainz_releases decisions
      join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      cross join lateral (
        select (pair ->> 'release_disc')::integer as disc, (pair ->> 'release_position')::integer as position,
               {local}, max((pair ->> 'length_delta_s')::numeric) as delta
        from jsonb_array_elements(decisions.track_pairing) pairs(pair)
        {merged}
        group by 1, 2 having {held} > 1) joined
      join lateral ({_RELEASE_TRACKS_SQL}) listed on listed.disc = joined.disc and listed.position = joined.position{files_join}
      where decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
        and decisions.state = 'release' and {decision}
        and listed.seconds > 0 and joined.delta is not null{adds_up}
      group by decisions.release_mbid
"""


# An album no edition matches, decided on the closest one (MBID Info's best fit): the release tracks its tracks add
# up to. 0434 marks it.
_EDITION_MAPPING_SQL = _joined_tracks_sql(parts=False)
# The exact edition's tracks several files hold as its parts (merged pairs): the files and their sum are the proof.
# 0434 marks it.
_TRACKS_TO_COMBINE_SQL = _joined_tracks_sql(parts=True)

# MusicBrainz's own data, by key: tracks of the decided release sharing one title and one length to the second (a
# length copied from one track to another), each with its file's length when a file pairs with it. 0434 marks it.
_COPIED_LENGTHS_SQL = f"""
      select decisions.release_mbid,
             jsonb_agg(jsonb_build_object('disc', copied.disc, 'position', copied.position, 'title', copied.title,
                                          'length_s', copied.length_s, 'local_s', (
                         select round(copied.seconds + (pair ->> 'length_delta_s')::numeric, 1)
                         from jsonb_array_elements(decisions.track_pairing) pairs(pair)
                         where (pair ->> 'release_disc')::integer = copied.disc
                           and (pair ->> 'release_position')::integer = copied.position limit 1))
                       order by copied.disc, copied.position) as tracks
      from library.local_album_musicbrainz_releases decisions
      join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      cross join lateral (
        select listed.*, round(listed.seconds) as length_s,
               count(*) over (partition by library.duplicate_identity_text(listed.title), round(listed.seconds))
                 as sharing
        from ({_RELEASE_TRACKS_SQL}) listed
        where listed.seconds > 0 and library.duplicate_identity_text(listed.title) <> '') copied
      where decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
        and decisions.state = 'release' and copied.sharing > 1
      group by decisions.release_mbid
"""

# The automatic album flags a label lists: "album not found", "no matching edition", and "remote info update needed"
# for every other reason (MusicBrainz's own data needs the update: missing track lengths, a release group without a
# genre (0964), and the Edits Queue's credit naming one artist twice, suite parts numbered in another style, or a
# recording without its work). The flags of what Discogs lacks ('missing_from_discogs', 'discogs_lacks_web_facts') give
# no label: its own edition check says that, once.
_LABEL_REASONS = ", ".join(f"'{reason}'" for reason in (
    "missing_from_musicbrainz", "musicbrainz_no_matching_edition", "musicbrainz_incomplete",
    "musicbrainz_track_length_missing", "credit_repeats_artist", "part_number_style", GENRE_MISSING_FLAG,
    "musicbrainz_lacks_web_facts", "musicbrainz_work_link_missing"))

# A split name's album left undecided with some evidence (0259's suggestions), by key: its tracks and candidates,
# or null for an album with none, an artist no longer split, or an artist chosen (0177). 0425 and 0424 mark it.
_ARTIST_UNDECIDED_EVIDENCE_SQL = f"""
      select jsonb_build_object(
               'track_count', (select count(*)::integer from library.local_tracks tracks
                               where tracks.library_id = albums.library_id and tracks.album_id = albums.id),
               'candidates', {ARTIST_UNDECIDED_CANDIDATES_SQL}) as evidence
      from library.local_album_artist_suggestions suggestions
      join integration.musicbrainz_artists remote on remote.mbid = suggestions.artist_mbid
      where suggestions.library_id = albums.library_id and suggestions.album_key = albums.album_key
        and exists (select 1 from library.local_artist_musicbrainz_matches matches
                    where matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id
                      and matches.state = 'per_album')
        and not exists (select 1 from library.local_album_artist_identities identities
                        where identities.library_id = albums.library_id and identities.album_key = albums.album_key)
      having count(*) > 0
"""

# One release group the matcher suggests for an album (0427), as MusicBrainz Info lists it.
_SUGGESTION_SQL = """jsonb_build_object(
               'release_group_mbid', suggestions.release_group_mbid, 'title', groups.title,
               'year', substring(groups.first_release_date from 1 for 4)::integer,
               'title_agrees', suggestions.title_agrees, 'tracks_agree', suggestions.tracks_agree,
               'track_count', suggestions.track_count)"""
# An album the user unlinked from MusicBrainz (0271), by key: the release groups the look up suggests for it, the
# ones MusicBrainz Info lists (0427), best first (an empty array when it has none yet), or no row once a match is
# picked. 0430 marks it.
_UNLINKED_SUGGESTIONS_SQL = f"""
      select coalesce(jsonb_agg({_SUGGESTION_SQL}
               order by suggestions.rank) filter (where suggestions.rank is not null), '[]'::jsonb) as suggestions
      from library.local_album_release_unlinks unlinks
      left join library.local_album_musicbrainz_release_suggestions suggestions
        on suggestions.library_id = unlinks.library_id and suggestions.album_key = unlinks.album_key
      left join integration.musicbrainz_release_groups groups on groups.mbid = suggestions.release_group_mbid
      where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key
        and {suggestions_only_sql("unlinks")}
      group by unlinks.album_key
"""

# The other local album of the same artist this album is the bonus disc of: the album decided to the same release
# group on no single disc, through 0408's release-group index. Only for a decision the matcher marked so, and not
# once the user dismissed the Edits Queue item: a 'bonus_disc' exception on this album, read by its key (0439).
_BONUS_DISC_OF_SQL = """
      select jsonb_build_object('album_key', main.album_key, 'title', main.title,
                                'disc_position', decision.disc_position,
                                'disc_title', (select nullif(btrim(medium ->> 'title'), '')
                                               from integration.musicbrainz_releases release
                                               cross join lateral jsonb_array_elements(coalesce(release.media, '[]'::jsonb)) medium
                                               where release.mbid = decision.release_mbid
                                                 and (medium ->> 'position')::integer = decision.disc_position
                                               limit 1)) as main
      from library.local_album_musicbrainz_releases decision
      join library.local_album_musicbrainz_releases main_decision
        on main_decision.release_group_mbid = decision.release_group_mbid
       and main_decision.library_id = decision.library_id and main_decision.state = 'release'
       and main_decision.disc_position is null and main_decision.album_key <> decision.album_key
      join library.local_albums main
        on main.library_id = main_decision.library_id and main.album_key = main_decision.album_key
       and main.artist_id is not distinct from albums.artist_id
      where decision.library_id = albums.library_id and decision.album_key = albums.album_key
        and decision.state = 'release' and decision.diagnostic = 'bonus_disc_of_local_album'
        and decision.disc_position is not null
        and not exists (select 1 from library.local_album_tag_exceptions dismissed
                        where dismissed.library_id = albums.library_id and dismissed.album_key = albums.album_key
                          and dismissed.field = 'bonus_disc')
      order by main.album_key limit 1
"""

# An album's labels, each read by key (0191's flag index, 0288's, 0196's and 0259's primary keys).
# The cover the album shows was found wrong and another is suggested for it (its state row's primary key, 0799 marks
# it). A cover the check is only not sure about is no problem here: its answer stays with the cover's state. With it,
# for the detail: the suggested cover as the album's own row of found covers has it (its primary key), when the shown
# one was checked, and where covers were looked for.
_WRONG_COVER_SQL = """
    select coalesce(covers.suggested_because, '') as reason,
           jsonb_strip_nulls(jsonb_build_object('checked_at', covers.checked_at, 'places', covers.places, 'cover', (
             select jsonb_build_object('id', found.cover -> 'id', 'url', found.cover -> 'url',
                      'thumbnail_url', found.cover -> 'thumbnail_url', 'source', found.cover -> 'source_label',
                      'width', found.cover -> 'width', 'height', found.cover -> 'height', 'year', found.cover -> 'year',
                      'page_url', found.cover -> 'album_url')
             from library.local_album_cover_candidate_snapshots snapshots
             cross join lateral jsonb_array_elements(snapshots.candidates) found(cover)
             where snapshots.album_id = covers.album_id and found.cover ->> 'id' = covers.suggested_candidate_id
             limit 1))) as suggestion
    from library.album_cover_states covers
    where covers.album_id = albums.id and not library.cover_is_chosen(albums.metadata)
      and coalesce(covers.suggested_over = library.shown_cover_key(albums.cover_path, albums.metadata), false)"""
# The album's decided release or its Discogs release (a found lookup, a kept fallback) is a rare edition, with the
# releases the matcher suggests for the album in rank order (0427's primary key). Primary-key and per-album lookups
# only (0450 marks the album when any of them changes, 0430 when its suggestions do).
_RARE_EDITION_SQL = f"""
      select true as rare,
             (select coalesce(jsonb_agg({_SUGGESTION_SQL} order by suggestions.rank), '[]'::jsonb)
              from library.local_album_musicbrainz_release_suggestions suggestions
              join integration.musicbrainz_release_groups groups on groups.mbid = suggestions.release_group_mbid
              where suggestions.library_id = albums.library_id and suggestions.album_key = albums.album_key
             ) as suggestions
      where exists (
        select 1 from library.local_album_musicbrainz_releases decisions
        join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
        where decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
          and decisions.state = 'release' and lower(releases.status) in ('bootleg', 'pseudo-release')
      ) or exists (
        select 1 from integration.discogs_releases releases
        where releases.formats @> '[{{"descriptions": ["Unofficial Release"]}}]'
          and releases.id in (
            select lookups.discogs_release_id from library.local_album_discogs_lookups lookups
            where lookups.library_id = albums.library_id and lookups.album_key = albums.album_key
              and lookups.state = 'found'
            union all
            select kept.discogs_release_id from library.local_album_discogs_releases kept
            where kept.library_id = albums.library_id and kept.album_key = albums.album_key))
"""

# An album of one file the matcher found to hold its whole decided release: that release's length and its tracks.
# The decision's and the release's primary keys; the album's own tracks.
_ONE_FILE_SQL = """
      select decisions.release_mbid::text as release_mbid,
             (select count(*) from jsonb_array_elements(releases.media) media(medium)
              cross join lateral jsonb_array_elements(coalesce(media.medium -> 'tracks', '[]'::jsonb)) tracks(track)
             )::integer as track_count,
             round((select coalesce(sum((tracks.track ->> 'length')::numeric), 0)
                    from jsonb_array_elements(releases.media) media(medium)
                    cross join lateral jsonb_array_elements(coalesce(media.medium -> 'tracks', '[]'::jsonb))
                      tracks(track)) / 1000)::integer as total_seconds
      from library.local_album_musicbrainz_releases decisions
      join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
      where decisions.library_id = albums.library_id and decisions.album_key = albums.album_key
        and decisions.state = 'release' and 'whole_release_in_one_file' = any(decisions.signals)
        and (select count(*) from library.local_tracks tracks
             where tracks.library_id = albums.library_id and tracks.album_id = albums.id) = 1
"""

# What the album's Discogs lookup says MusicBrainz lacks, with the Discogs release it found, and whether MusicBrainz
# knows the album at all: its release group is decided, or a release of its title has other tracks. The lookup's and
# the decision's primary keys, 0191's flag index.
_EDITION_MISSING_SQL = """
      select lookups.mb_needs_update as source,
             case when lookups.state = 'found' then lookups.discogs_release_id end as discogs_release_id,
             exists (select 1 from library.local_album_musicbrainz_releases decided
                     where decided.library_id = lookups.library_id and decided.album_key = lookups.album_key
                       and decided.release_group_mbid is not null)
             or exists (select 1 from library.musicbrainz_contribution_flags flags
                        where flags.library_id = lookups.library_id and flags.album_key = lookups.album_key
                          and flags.target_kind = 'album' and flags.source = 'automatic'
                          and flags.reason = 'musicbrainz_no_matching_edition') as album_known
      from library.local_album_discogs_lookups lookups
      where lookups.library_id = albums.library_id and lookups.album_key = albums.album_key
        and lookups.mb_needs_update is not null
"""

# The other albums holding a part of the edition this album holds a part of: decided on the same release with the same
# signal. The decision's primary key, then 0190's index on decisions by release.
_EDITION_PARTS_SQL = f"""
      select coalesce(own.disc_position, 1) as disc_number,
             (select count(*) from integration.musicbrainz_releases releases
              cross join lateral jsonb_array_elements(releases.media) media(medium)
              where releases.mbid = own.release_mbid and not {_VIDEO_MEDIUM_SQL})::integer as total_discs,
             jsonb_agg(jsonb_build_object('album_key', others.album_key, 'title', partners.title,
                                          'disc_number', coalesce(others.disc_position, 1))
                       order by coalesce(others.disc_position, 1), others.album_key) as others
      from library.local_album_musicbrainz_releases own
      join library.local_album_musicbrainz_releases others
        on others.library_id = own.library_id and others.release_mbid = own.release_mbid
       and others.state = 'release' and others.album_key <> own.album_key
       and '{EDITION_PART_SIGNAL}' = any(others.signals)
      join library.local_albums partners
        on partners.library_id = others.library_id and partners.album_key = others.album_key
      where own.library_id = albums.library_id and own.album_key = albums.album_key
        and own.state = 'release' and '{EDITION_PART_SIGNAL}' = any(own.signals)
      group by own.disc_position, own.release_mbid
"""
# The album's decision, by its key, when it names a release under one of the signals.
_LENGTHS_DIFFER_SQL = f"""
      select 1 from library.local_album_musicbrainz_releases decided
      where decided.library_id = albums.library_id and decided.album_key = albums.album_key
        and decided.state = 'release'
        and decided.signals && array[{", ".join(f"'{signal}'" for signal in LENGTHS_DIFFER_SIGNALS)}]::text[]
"""

# The album's current research answer when it leaves the album open: found nowhere, not settled, or a wrong match with
# no MusicBrainz release to propose instead. By 0500's index on current answers; 0501 marks it.
_RESEARCH_SQL = """
      select answers.verdict, jsonb_build_object(
               'asked_state', answers.asked_state, 'verdict', answers.verdict, 'reason', answers.reason, 'check_note', answers.check_note,
               'sources', answers.sources, 'replacements', answers.replacements, 'tried', answers.tried,
               'searches', jsonb_array_length(answers.searched), 'provider', answers.provider,
               'visited', (select coalesce(jsonb_agg(jsonb_build_object('url', visited.url, 'opened', visited.opened) order by visited.id), '[]'::jsonb)
                           from (select steps.id, steps.url, steps.opened from library.research_steps steps
                                 where steps.library_id = answers.library_id and steps.album_key = answers.album_key and steps.url is not null
                                 order by steps.id desc limit 40) visited),
               -- The titles shown now, corrected ones first, of the songs its pages have in another length: three a page at most.
               'song_titles', (select jsonb_object_agg(tracks.id, coalesce(tracks.corrected_title, tracks.title)) from library.local_tracks tracks
                               where tracks.library_id = answers.library_id and tracks.id in (
                                 select (song ->> 'id')::bigint from jsonb_array_elements(answers.tried) page
                                 cross join lateral jsonb_array_elements(coalesce(page -> 'fit' -> 'apart', '[]'::jsonb)) song))) as answer
      from library.research_answers answers
      where answers.library_id = albums.library_id and answers.album_key = albums.album_key
        and answers.subject_kind = 'album' and answers.is_current
        and answers.about = 'album'
        and (answers.verdict in ('not_sure', 'not_found')
             or answers.verdict = 'not_same' and answers.proposed_release_mbid is null)
"""
# A web page that proves an album MusicBrainz lacks and differs from the files in a way it can name (0506).
_WEB_MATCH_SQL = f"""
      select shown.* from ({SHOWN_PAGE_SQL}) shown
      where shown.match_kind <> 'exact' and not exists (
        select 1 from library.local_album_musicbrainz_releases decided
        where decided.library_id = albums.library_id and decided.album_key = albums.album_key
          and decided.state in ('release', 'release_group'))
"""

# Whether the owner may connect the album to a page of their own, and how that stands: an album without a MusicBrainz release,
# a Discogs release and a page that proves it, one whose match is in doubt, and one with such a page already.
_LINK_ROW_SQL = f"""
      select link.* from ({LINK_SQL}) link
      where link.state is not null or link.connected_url is not null or research.verdict is not null
         or not exists (select 1 from library.local_album_musicbrainz_releases decided
                        where decided.library_id = albums.library_id and decided.album_key = albums.album_key and decided.state = 'release')
            and {discogs_release_id_sql("albums")} is null and not exists (select 1 from ({SHOWN_PAGE_SQL}) shown)
"""

# What web pages say of the album that a flagged provider lacks: each field once, with how often and one page. The
# facts' unique index by album; only for an album with such a flag.
_WEB_FACTS_SQL = """
      select jsonb_agg(jsonb_build_object('field', found.field, 'count', found.places, 'url', found.url, 'site', found.site)
                       order by found.field) as facts
      from (select facts.field, count(distinct (facts.disc_number, facts.track_number, facts.value))::integer as places,
                   min(facts.url) as url, (array_agg(facts.site order by facts.url))[1] as site
            from library.web_facts facts
            where facts.library_id = albums.library_id and facts.album_key = albums.album_key
              and facts.musicbrainz_has_at is null and facts.field not in ('note', 'genre')
            group by facts.field) found
      where exists (select 1 from library.musicbrainz_contribution_flags flags
                    where flags.library_id = albums.library_id and flags.album_key = albums.album_key
                      and flags.target_kind = 'album' and flags.source = 'automatic'
                      and flags.reason in ('musicbrainz_lacks_web_facts', 'missing_from_discogs', 'discogs_lacks_web_facts'))
"""

# A file and a release track are of one length within this many seconds.
UNCLEAR_LENGTH_TOLERANCE_SECONDS = 2


def unclear_recordings_finding(tracks: list[dict[str, object]]) -> tuple[str | None, list[dict[str, object]]]:
    """What the unclear tracks of an album show together, and each track with what is proposed for it.

    ``rename``: every track's length is the release's at its own place, so the files stand in the release's order and
    only titles differ; a track whose title differs is proposed the release's. ``reorder``: no track's length is the
    release's at its own place, each fits exactly one other place, and those places are the tracks' own places
    exchanged; each track is proposed its place. The two are never mixed: anything else proposes nothing."""
    def number(value: object) -> float | None:
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    def in_place(track: dict[str, object]) -> bool:
        own, remote = number(track.get("seconds")), number(track.get("release_seconds"))
        return own is not None and remote is not None and abs(own - remote) <= UNCLEAR_LENGTH_TOLERANCE_SECONDS

    def other_place(track: dict[str, object]) -> int | None:
        fits = [int(place) for place in track.get("fits") or () if int(place) != int(track.get("position") or 0)]
        return fits[0] if len(fits) == 1 and not in_place(track) else None

    def same(left: object, right: object) -> bool:
        return " ".join(str(left or "").casefold().split()) == " ".join(str(right or "").casefold().split())

    if tracks and all(in_place(track) and track.get("release_title") for track in tracks):
        renamed = [{**track, **({} if same(track.get("title"), track["release_title"]) else {
            "proposed": {"field": "title", "old": track.get("title"), "new": track["release_title"]}})} for track in tracks]
        return ("rename" if any("proposed" in track for track in renamed) else None), renamed
    places = [other_place(track) for track in tracks]
    if tracks and None not in places and sorted(places) == sorted(int(track.get("position") or 0) for track in tracks):
        return "reorder", [{**track, "proposed": {"field": "position", "old": track.get("position"), "new": place}}
                           for track, place in zip(tracks, places)]
    return None, [dict(track) for track in tracks]


# The album's tracks with an unclear recording, by its tracks' key; no row for an album without one. Titles as shown.
_UNCLEAR_RECORDINGS_SQL = f"""
      select max(identity.release_mbid::text) as release_mbid,
             jsonb_agg(jsonb_build_object(
               'track_id', tracks.id, 'disc', coalesce(nullif(tracks.disc_number, 0), 1),
               'position', coalesce(tracks.corrected_track_number, tracks.track_number),
               'title', coalesce(tracks.corrected_title, tracks.title), 'reason', identity.reason,
               'seconds', tracks.duration_seconds,
               -- What the release has at the track's place, and the places on that disc whose length is the file's.
               'release_title', place.title, 'release_seconds', place.length_ms / 1000.0,
               -- The two artists, where it is they that differ.
               'artist', case when identity.reason = 'credit_conflict' then tracks.metadata ->> 'artist' end,
               'release_artist', case when identity.reason = 'credit_conflict' then (
                 select recording.artist_credit from integration.musicbrainz_recordings recording
                 where recording.mbid = place.recording_mbid) end,
               'fits', (select coalesce(jsonb_agg(other.track_position order by other.track_position), '[]'::jsonb)
                        from integration.musicbrainz_release_recordings other
                        where other.release_mbid = identity.release_mbid
                          and other.medium_position = coalesce(identity.release_disc, nullif(tracks.disc_number, 0), 1)
                          and abs(other.length_ms / 1000.0 - tracks.duration_seconds) <= {UNCLEAR_LENGTH_TOLERANCE_SECONDS}))
               order by tracks.disc_number, tracks.track_number, tracks.id) as tracks
      from library.local_tracks tracks
      join library.local_track_identities identity on identity.track_id = tracks.id
      -- By the release table's key: one row.
      left join integration.musicbrainz_release_recordings place
        on place.release_mbid = identity.release_mbid
       and place.medium_position = coalesce(identity.release_disc, nullif(tracks.disc_number, 0), 1)
       and place.track_position = coalesce(identity.release_position, tracks.corrected_track_number, tracks.track_number)
      where tracks.library_id = albums.library_id and tracks.album_id = albums.id
        and identity.state = 'unresolved'
        and identity.reason in ({", ".join(f"'{reason}'" for reason in UNCLEAR_RECORDING_REASONS)})
      having count(*) > 0
"""

# By the row's key.
_LINEUP_UNKNOWN_SQL = """
      select 1 from library.album_lineup_sources lineup
      where lineup.library_id = albums.library_id and lineup.album_key = albums.album_key and lineup.unknown
"""

_ALBUM_LABELS_ROW_SQL = f"""
    select albums.id as album_id, albums.album_key, albums.title as album_title, albums.release_year as year,
           albums.cover_path, artists.id as local_artist_id, artists.name as artist_name,
           exists (select 1 from library.local_tracks tracks
                   join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
                   where tracks.library_id = albums.library_id and tracks.album_id = albums.id) as has_files,
           array(
             select found.label from (
               select case flags.reason when 'missing_from_musicbrainz' then %(not_found)s::text
                        when 'musicbrainz_no_matching_edition' then %(edition_missing)s::text
                        when 'musicbrainz_incomplete' then %(missing_tracks)s::text
                        else %(remote)s::text end as label,
                      case flags.reason when 'missing_from_musicbrainz' then 0
                        when 'musicbrainz_no_matching_edition' then 1
                        when 'musicbrainz_incomplete' then 1 else 2 end as position
               from library.musicbrainz_contribution_flags flags
               where flags.library_id = albums.library_id and flags.album_key = albums.album_key
                 and flags.target_kind = 'album' and flags.source = 'automatic'
                 and flags.reason in ({_LABEL_REASONS})
                 -- What Discogs lacks is one label: a flag about its information never stands beside it.
                 and not (discogs_lacks.missing is not null
                          and flags.reason in ('missing_from_discogs', 'discogs_lacks_web_facts'))
               union
               select %(extra)s::text, 1
               from library.local_album_musicbrainz_leftovers leftovers
               where leftovers.library_id = albums.library_id and leftovers.album_key = albums.album_key
                 and leftovers.outcome = 'none'
               union
               select %(missing_tracks)s::text, 1 where jsonb_array_length(gaps.missing_tracks) > 0
               union
               -- A bonus disc's edition holds the main album's disc too: it is no missing CD of this album.
               select %(missing_cd)s::text, 1 where jsonb_array_length(gaps.missing_discs) > 0 and bonus.main is null
               union
               select %(bonus_disc)s::text, 1 where bonus.main is not null
               union
               select %(edition_missing)s::text, 1 where mapping.tracks is not null
               union
               select %(combine)s::text, 1 where combined.tracks is not null
               union
               select %(rare)s::text, 1 where rare.rare
               union
               select %(one_file)s::text, 1 where one_file.release_mbid is not null or web_match.match_kind = 'joined'
               union
               select %(missing_tracks)s::text, 1 where web_match.match_kind in ('missing', 'longer')
               union
               select %(extra)s::text, 1 where web_match.match_kind = 'extra'
               union
               select %(edition_missing)s::text, 1 where edition_missing.album_known
               union
               -- No release of it at all. An album whose artist is open, or that the user unlinked, says nothing here.
               select %(not_found)s::text, 0 where edition_missing.album_known is false
                 and undecided.evidence is null and unlinked.suggestions is null
               union
               select case discogs_lacks.missing when 'album' then %(lacks_album)s::text
                                                 else %(lacks_edition)s::text end, 2
               where discogs_lacks.missing is not null
               union
               select %(edition_part)s::text, 1 where edition_parts.others is not null
               union
               select %(not_found)s::text, 1 where research.verdict = 'not_found'
               union
               select %(match_not_confirmed)s::text, 1 where research.verdict in ('not_sure', 'not_same')
               union
               select %(unclear)s::text, 1 where unclear.tracks is not null
               union
               select %(remote)s::text, 2 where copied.tracks is not null
               union
               select %(lengths_differ)s::text, 2 where exists ({_LENGTHS_DIFFER_SQL})
               union
               select %(correction)s::text, 3 where unlinked.suggestions is not null
               union
               select %(undecided)s::text, 4 where undecided.evidence is not null
               union
               select %(unknown_type)s::text, 5 from library.local_album_types types
               where types.album_id = albums.id and types.album_type = 'unknown'
                 and exists (select 1 from library.local_album_musicbrainz_releases decision
                             where decision.library_id = albums.library_id and decision.album_key = albums.album_key
                               and decision.state in ('release', 'release_group'))
               union
               select %(wrong_cover)s::text, 6 where wrong_cover.reason is not null
               union
               select %(lineup_unknown)s::text, 7 where exists ({_LINEUP_UNKNOWN_SQL})
             ) found group by found.label order by min(found.position)) as labels,
           undecided.evidence as artist_undecided, unlinked.suggestions as unlinked_suggestions,
           gaps.release_mbid as gaps_release_mbid, gaps.missing_tracks, gaps.missing_discs, bonus.main as bonus_disc_of,
           mapping.release_mbid as mapping_release_mbid, mapping.tracks as mapping_tracks,
           copied.release_mbid as copied_release_mbid, copied.tracks as copied_tracks,
           combined.release_mbid as combined_release_mbid, combined.tracks as combined_tracks,
           one_file.release_mbid as one_file_release_mbid, one_file.track_count as one_file_track_count,
           one_file.total_seconds as one_file_total_seconds,
           edition_missing.source as edition_missing_source,
           edition_missing.discogs_release_id as edition_missing_discogs_release_id,
           discogs_lacks.missing as discogs_missing, discogs_lacks.searched as discogs_searched,
           discogs_lacks.proposed as discogs_proposed,
           edition_parts.disc_number as edition_part_disc, edition_parts.total_discs as edition_part_total_discs,
           edition_parts.others as edition_part_others, rare.suggestions as rare_suggestions,
           research.answer as research_answer, web_facts.facts as web_facts,
           web_match.url as web_match_url, web_match.site as web_match_site, web_match.match_kind as web_match_kind,
           to_jsonb(link) as link,
           web_match.match_note as web_match_note, web_match.tracks as web_match_tracks, web_match.cuts as web_match_cuts,
           unclear.release_mbid as unclear_release_mbid, unclear.tracks as unclear_tracks,
           exists (select 1 from library.local_album_musicbrainz_correction_groups groups
                   where groups.library_id = albums.library_id and groups.album_key = albums.album_key
                     and groups.section = '{NEEDED_SECTION}') as needs_correction,
           stored.correction_count, stored.auto_count, stored.review_count, stored.review_whole,
           wrong_cover.reason as cover_doubt, wrong_cover.suggestion as cover_suggestion,
           remote_lengths.rows as remote_length_rows, remote_lengths.total as remote_length_total,
           exists (select 1 from library.musicbrainz_contribution_flags flags
                   where flags.library_id = albums.library_id and flags.album_key = albums.album_key
                     and flags.target_kind = 'album' and flags.source = 'automatic'
                     and flags.reason = '{GENRE_MISSING_FLAG}') as remote_genre_missing
    from library.local_albums albums
    -- Looked up per album (offset 0): a plain join lets the planner read and sort the whole table for one album.
    left join lateral (
      select own.id, own.name from library.local_artists own
      where own.library_id = albums.library_id and own.id = albums.artist_id
      offset 0
    ) artists on true
    left join lateral (
      select own.correction_count, own.auto_count, own.review_count, own.review_whole
      from library.local_album_musicbrainz_corrections own
      where own.library_id = albums.library_id and own.album_key = albums.album_key
      offset 0
    ) stored on true
    left join lateral ({_REMOTE_LENGTH_ROWS_SQL}) remote_lengths on true
    left join lateral ({_ARTIST_UNDECIDED_EVIDENCE_SQL}) undecided on true
    left join lateral ({_UNLINKED_SUGGESTIONS_SQL}) unlinked on true
    left join lateral ({_EDITION_GAPS_SQL}) gaps on true
    left join lateral ({_EDITION_MAPPING_SQL}) mapping on true
    left join lateral ({_COPIED_LENGTHS_SQL}) copied on true
    left join lateral ({_BONUS_DISC_OF_SQL}) bonus on true
    left join lateral ({_TRACKS_TO_COMBINE_SQL}) combined on true
    left join lateral ({_RARE_EDITION_SQL}) rare on true
    left join lateral ({_WRONG_COVER_SQL}) wrong_cover on true
    left join lateral ({_ONE_FILE_SQL}) one_file on true
    left join lateral ({_EDITION_MISSING_SQL}) edition_missing on true
    left join lateral ({_EDITION_PARTS_SQL}) edition_parts on true
    left join lateral ({DISCOGS_LACKS_SQL}) discogs_lacks on true
    left join lateral ({_RESEARCH_SQL}) research on true
    left join lateral ({_WEB_FACTS_SQL}) web_facts on true
    left join lateral ({_WEB_MATCH_SQL}) web_match on true
    left join lateral ({_LINK_ROW_SQL}) link on true
    left join lateral ({_UNCLEAR_RECORDINGS_SQL}) unclear on true
"""
# For the index backfill (once, with its progress): the albums listed by a label alone.
LABELLED_ALBUM_IDS_SQL = f"""
    select albums.id as album_id
    from library.local_albums albums
    where albums.library_id = %(library_id)s and (
      exists (select 1 from library.musicbrainz_contribution_flags flags
              where flags.library_id = albums.library_id and flags.album_key = albums.album_key
                and flags.target_kind = 'album' and flags.source = 'automatic'
                and flags.reason in ({_LABEL_REASONS}))
      or exists (select 1 from library.local_album_musicbrainz_leftovers leftovers
                 where leftovers.library_id = albums.library_id and leftovers.album_key = albums.album_key
                   and leftovers.outcome = 'none')
      or exists (select 1 from library.local_album_artist_suggestions suggestions
                 where suggestions.library_id = albums.library_id and suggestions.album_key = albums.album_key)
      or exists (select 1 from library.local_album_release_unlinks unlinks
                 where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key
                   and {suggestions_only_sql("unlinks")})
      or exists (select 1 from ({_EDITION_GAPS_SQL}) gaps
                 where jsonb_array_length(gaps.missing_tracks) + jsonb_array_length(gaps.missing_discs) > 0)
      or exists ({_EDITION_MAPPING_SQL})
      or exists ({_COPIED_LENGTHS_SQL})
      or exists ({_BONUS_DISC_OF_SQL})
      or exists ({_TRACKS_TO_COMBINE_SQL})
      or exists ({_RARE_EDITION_SQL})
      or exists ({_WRONG_COVER_SQL})
      or exists ({_ONE_FILE_SQL})
      or exists ({_EDITION_MISSING_SQL})
      or exists ({_EDITION_PARTS_SQL})
      or exists ({_LENGTHS_DIFFER_SQL})
      or exists ({DISCOGS_LACKS_SQL})
      or exists ({_RESEARCH_SQL})
      or exists ({_WEB_MATCH_SQL})
      or exists ({_UNCLEAR_RECORDINGS_SQL})
      or exists ({_LINEUP_UNKNOWN_SQL})
      or exists (select 1 from library.local_album_types types
                 where types.album_id = albums.id and types.album_type = 'unknown'))
"""
# The library owner's first page counts the albums needing a correction (its filter offers them) in its own statement:
# the stored totals, one row per group (0260).
CORRECTION_ALBUM_COUNT_SQL = f"""(
    select coalesce(sum(counts.album_count), 0)::integer from library.musicbrainz_correction_group_counts counts
    where counts.library_id = ({{library}}) and counts.section = '{NEEDED_SECTION}')"""
# Only the library owner's pages list the items a label alone lists.
PAGE_OWNER_FILTER = f"""
          and (%(musicbrainz_owner)s
               or (items.item ->> 'entity_kind' in ('{ALBUM_ENTITY_KIND}', '{RELATIONSHIP_ENTITY_KIND}')) is not true)"""


# The parameters ``album_labels_column`` reads with.
LABEL_PARAMETERS = {"not_found": MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL, "extra": EXTRA_LOCAL_TRACKS_LABEL,
                    "remote": REMOTE_INFO_LABEL,
                    "undecided": MUSICBRAINZ_ARTIST_UNDECIDED_LABEL, "correction": DATA_CORRECTION_LABEL,
                    "missing_tracks": MISSING_TRACKS_LABEL, "missing_cd": MISSING_CD_LABEL,
                    "combine": TRACKS_NEED_COMBINING_LABEL, "rare": RARE_EDITION_LABEL, "one_file": ONE_FILE_LABEL,
                    "edition_missing": EDITION_MISSING_LABEL, "edition_part": EDITION_PART_LABEL,
                    "bonus_disc": BONUS_DISC_LABEL, "lengths_differ": LENGTHS_DIFFER_LABEL,
                    "lacks_album": LACKS_ALBUM_LABEL, "lacks_edition": LACKS_EDITION_LABEL,
                    "match_not_confirmed": MATCH_NOT_CONFIRMED_LABEL,
                    "unclear": UNCLEAR_RECORDINGS_LABEL, "unknown_type": UNKNOWN_TYPE_LABEL,
                    "wrong_cover": WRONG_COVER_LABEL,
                    "lineup_unknown": LINEUP_UNKNOWN_LABEL}


def album_labels_column(*, library_id: str, album_id: str) -> str:
    """A column of an index batch's own statement: the album's labels as one JSON object, null when it has none and the
    owner has no page to give for it.
    The batch adds no statement for them (the bounded maintenance contract). The caller's row must not be named
    ``albums``: the statement names its own albums so, and would then compare each album with itself."""
    return f"""(
      select to_jsonb(labelled) from ({_ALBUM_LABELS_ROW_SQL}
        where albums.library_id = {library_id} and albums.id = {album_id}) labelled
      where cardinality(labelled.labels) > 0 or labelled.needs_correction or labelled.link is not null)"""


def labels_by_album(rows: Iterable[Mapping[str, object]], column: str = "musicbrainz_labels",
                    ) -> dict[int, dict[str, object]]:
    """The labelled albums of a batch's rows (``album_labels_column``), by album id."""
    return {int(labels["album_id"]): dict(labels) for row in rows if isinstance(labels := row.get(column), Mapping)}


def correction_payload(album: Mapping[str, object]) -> dict[str, object]:
    """The correction a listed album carries: its key and counts (its rows come with the album's detail)."""
    return {"album_key": str(album["album_key"]),
            **{field: album.get(field) for field in _CORRECTION_FIELDS if field in album}}


def label_item(item: dict[str, object], album: Mapping[str, object]) -> dict[str, object]:
    """An album's item with its labels: the flags after its own problems, then a needed correction."""
    reasons = list(item.get("problem_reasons") or [])
    added = [*(album.get("labels") or ()), *((DATA_CORRECTION_LABEL,) if album.get("needs_correction") else ())]
    labelled = {**item, "problem_reasons": list(dict.fromkeys([*reasons, *added]))}
    if album.get("labels") or album.get("link"):
        labelled["musicbrainz_album_key"] = str(album["album_key"])
    if remote := remote_lengths(album):
        labelled["musicbrainz_remote_lengths"] = remote
    labelled.update(remote_reasons(album))
    if album.get("needs_correction"):
        labelled["musicbrainz_correction"] = correction_payload(album)
    if album.get("artist_undecided"):
        labelled["musicbrainz_artist_undecided"] = artist_undecided(str(album["album_key"]), album)
    if album.get("unlinked_suggestions") is not None:
        labelled["musicbrainz_unlinked"] = unlinked(str(album["album_key"]), album)
    labelled.update(edition_details(album))
    return labelled


def remote_lengths(album: Mapping[str, object]) -> dict[str, object] | None:
    """The release's tracks without a length, of how many; none when the label has only other reasons."""
    rows = list(album.get("remote_length_rows") or [])
    if REMOTE_INFO_LABEL not in (album.get("labels") or ()) or not rows:
        return None
    return {"field": "track length", "missing": len(rows), "total": album.get("remote_length_total") or 0,
            "rows": rows}


def remote_reasons(album: Mapping[str, object]) -> dict[str, object]:
    """The label's reason an item stores for its detail: the album's release group carries no genre."""
    if REMOTE_INFO_LABEL not in (album.get("labels") or ()) or not album.get("remote_genre_missing"):
        return {}
    return {"musicbrainz_remote_reasons": [REMOTE_GENRE_REASON]}


def album_item(album: Mapping[str, object]) -> dict[str, object]:
    """An album listed by its flags alone, as a summary row; its detail is the row itself."""
    album_key = str(album["album_key"])
    remote = remote_lengths(album)
    return {
        **({"musicbrainz_remote_lengths": remote} if remote else {}),
        **remote_reasons(album),
        "key": f"{ALBUM_ITEM_KEY_PREFIX}{album_key}",
        "entity_kind": ALBUM_ENTITY_KIND,
        "musicbrainz_album_key": album_key,
        "local_artist_id": album.get("local_artist_id"),
        "name": str(album.get("album_title") or "").strip() or "Unknown Album",
        "album_artist": str(album.get("artist_name") or "").strip() or "Unknown Artist",
        "year": album.get("year"),
        "cover_path": album.get("cover_path") or None,
        "problem_reasons": list(album.get("labels") or [MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL]),
        "detail_loaded": False,
        **({"musicbrainz_artist_undecided": artist_undecided(album_key, album)} if album.get("artist_undecided") else {}),
        **({"musicbrainz_unlinked": unlinked(album_key, album)} if album.get("unlinked_suggestions") is not None
           else {}),
        **edition_details(album),
    }


def artist_undecided(album_key: str, album: Mapping[str, object]) -> dict[str, object]:
    """"MBID: Artist undecided": the album's candidate artists, the favoured one first."""
    evidence = album["artist_undecided"]
    return {
        "album_key": album_key,
        "artist_name": str(album.get("artist_name") or "").strip() or "Unknown Artist",
        "track_count": evidence.get("track_count"),
        "candidates": [{**candidate, "musicbrainz_url": artist_url(candidate.get("artist_mbid"))}
                       for candidate in evidence.get("candidates") or []],
    }


def suggested_releases(suggestions: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """The matcher's suggested releases, each with its MusicBrainz page; ``supported_only`` leaves out, as an item is read,
    those without the album's songs."""
    return [{**suggestion, "musicbrainz_url": release_group_url(suggestion.get("release_group_mbid"))}
            for suggestion in suggestions]


def unlinked(album_key: str, album: Mapping[str, object]) -> dict[str, object]:
    """An unlinked album's suggested releases."""
    return {"album_key": album_key, "suggestions": suggested_releases(album["unlinked_suggestions"])}


def edition_gaps(album: Mapping[str, object]) -> dict[str, object] | None:
    """The exact edition's tracks and discs the files lack, with its MusicBrainz page; none when it lacks nothing."""
    lacking = {field: list(album.get(field) or []) for field in ("missing_tracks", "missing_discs")}
    if album.get("bonus_disc_of"):
        # A bonus disc's edition holds the main album's disc too: it lacks no CD.
        lacking["missing_discs"] = []
    if not any(lacking.values()):
        return None
    release = album.get("gaps_release_mbid")
    return {"album_key": str(album["album_key"]), "release_mbid": release, "musicbrainz_url": release_url(release),
            **lacking}


def edition_details(album: Mapping[str, object]) -> dict[str, object]:
    """What the decided edition says about the album's tracklist: its gaps, the tracks a best fit sums local tracks
    into, its tracks repeating one title and one length, and its tracks several files hold as parts; each with the
    release's MusicBrainz page; the album whose edition holds it as a bonus disc; and the releases suggested in place
    of a rare edition; what album research said when it could not settle the album; and the web page that proves it with
    a difference; how the album stands with a page its owner gives; and what the cover check
    doubts, with the cover it suggests."""
    details: dict[str, object] = {}
    if doubt := album.get("cover_doubt"):
        details["cover_doubt"] = str(doubt)
    if suggestion := album.get("cover_suggestion"):
        details["cover_suggestion"] = dict(suggestion)
    if gaps := edition_gaps(album):
        details["musicbrainz_edition_gaps"] = gaps
    for field, prefix in (("musicbrainz_edition_mapping", "mapping"), ("musicbrainz_copied_lengths", "copied"),
                          ("musicbrainz_tracks_to_combine", "combined"),
                          ("musicbrainz_unclear_recordings", "unclear")):
        if tracks := album.get(f"{prefix}_tracks"):
            release = album.get(f"{prefix}_release_mbid")
            details[field] = {"album_key": str(album["album_key"]), "release_mbid": release,
                              "musicbrainz_url": release_url(release), "tracks": list(tracks)}
            if prefix == "unclear":
                details[field]["finding"], details[field]["tracks"] = unclear_recordings_finding(list(tracks))
    if album.get("bonus_disc_of"):
        details["musicbrainz_bonus_disc_of"] = dict(album["bonus_disc_of"])
    if release := album.get("one_file_release_mbid"):
        details["musicbrainz_one_file"] = {
            "album_key": str(album["album_key"]), "release_mbid": release, "musicbrainz_url": release_url(release),
            "track_count": album.get("one_file_track_count"), "total_seconds": album.get("one_file_total_seconds")}
    if source := album.get("edition_missing_source"):
        release = album.get("edition_missing_discogs_release_id")
        details["musicbrainz_edition_missing"] = {
            "source": source, "discogs_url": f"https://www.discogs.com/release/{release}" if release else None}
    if missing := album.get("discogs_missing"):
        details["discogs_lacks"] = lacks_detail(str(album["album_key"]), missing, album.get("discogs_searched") or {},
                                                proposed=bool(album.get("discogs_proposed")))
    if others := album.get("edition_part_others"):
        details["musicbrainz_edition_parts"] = {"disc_number": album.get("edition_part_disc"),
                                                 "total_discs": album.get("edition_part_total_discs"),
                                                 "others": list(others)}
    if suggestions := album.get("rare_suggestions"):
        details["musicbrainz_rare_suggestions"] = suggested_releases(suggestions)
    if answer := album.get("research_answer"):
        details["musicbrainz_research"] = research_note(answer)
    if kind := album.get("web_match_kind"):
        # A file that holds several of the page's tracks: where each begins in it. A split is only proposed, and the
        # one-file split above works from a MusicBrainz release, not yet from these.
        starts = zip(album.get("web_match_tracks") or [], album.get("web_match_cuts") or [])
        details["musicbrainz_web_match"] = {
            "url": album.get("web_match_url"), "site": album.get("web_match_site"), "kind": kind, "note": album.get("web_match_note"),
            "tracks": [{"title": track.get("title"), "file": cut["number"], "file_disc": cut["disc"], "start_s": cut["start"] / 1000,
                        "length_s": (track.get("length") or 0) / 1000} for track, cut in starts]}
    if link := album.get("link"):
        details["musicbrainz_link"] = album_link(link)
    if facts := album.get("web_facts"):
        details["musicbrainz_web_facts"] = list(facts)
    return details


# Every album holding a part of the edition ``album_key`` holds a part of, the album itself included; the edition's
# title and its audio discs (a video disc is none). Combine's input: read by key, the same rule as the label.
# The album asked about: by its library and key (Combine), or by its id (an opened detail, which knows no library).
_EDITION_MEMBERS_SQL = f"""
    with asked as (
      select owned.library_id, owned.album_key from library.local_albums owned
      where (owned.library_id, owned.album_key) = (%(library_id)s, %(album_key)s) or owned.id = %(album_id)s
    )
    select releases.mbid::text as release_mbid, releases.title,
           (select count(*) from jsonb_array_elements(releases.media) media(medium)
            where not {_VIDEO_MEDIUM_SQL})::integer as total_discs,
           members.album_key, coalesce(members.disc_position, 1) as disc_number, own.library_id
    from asked
    join library.local_album_musicbrainz_releases own
      on own.library_id = asked.library_id and own.album_key = asked.album_key
    join integration.musicbrainz_releases releases on releases.mbid = own.release_mbid
    join library.local_album_musicbrainz_releases members
      on members.library_id = own.library_id and members.release_mbid = own.release_mbid
     and members.state = 'release' and %(signal)s = any(members.signals)
    join library.local_albums albums
      on albums.library_id = members.library_id and albums.album_key = members.album_key
    where own.state = 'release' and %(signal)s = any(own.signals)
    order by coalesce(members.disc_position, 1), members.album_key
"""
_EDITION_MEMBER_FIELDS = ("release_mbid", "title", "total_discs", "album_key", "disc_number", "library_id")


def _edition(connection, *, library_id: object = None, album_key: object = None,
             album_id: object = None) -> dict[str, object] | None:
    rows = [row if isinstance(row, Mapping) else dict(zip(_EDITION_MEMBER_FIELDS, row))
            for row in connection.execute(_EDITION_MEMBERS_SQL, {
                "library_id": library_id, "album_key": album_key, "album_id": album_id,
                "signal": EDITION_PART_SIGNAL}).fetchall()]
    if len(rows) < 2:
        return None
    first = rows[0]
    return {"edition_ref": {"release_mbid": first["release_mbid"]}, "title": first["title"],
            "total_discs": first["total_discs"], "library_id": first["library_id"],
            "discs": [{"album_key": row["album_key"], "disc_number": row["disc_number"]} for row in rows]}


def edition_parts(connection, library_id: object, album_key: str) -> dict[str, object] | None:
    """The edition ``album_key`` holds part of, as Combine reads it: ``{edition_ref, title, total_discs, library_id,
    discs: [{album_key, disc_number}]}``, every member album in disc order; None when the album holds no part of an
    edition another album holds the rest of. One keyed statement."""
    return _edition(connection, library_id=library_id, album_key=album_key)


def edition_parts_of_album(connection, album_id: object) -> dict[str, object] | None:
    """``edition_parts`` for the album with this id, its library read from the album: an opened detail's lookup."""
    return _edition(connection, album_id=album_id)


def labelled_items(items: list[tuple[int | None, dict[str, object]]], albums: Mapping[int, Mapping[str, object]],
                   ) -> list[tuple[int, dict[str, object]]]:
    """``items`` (album id, item) with their albums' labels, and an item of its own for each flagged album
    that has none. An album whose files are gone gets neither: what MusicBrainz says of it needs no work."""
    listed = set()
    result = []
    for album_id, item in items:
        album = albums.get(album_id) if album_id is not None and item.get("entity_kind") is None else None
        if album is not None and album.get("has_files"):
            listed.add(album_id)
            item = label_item(item, album)
        result.append((album_id, item))
    result.extend((album_id, album_item(album)) for album_id, album in albums.items()
                  if album_id not in listed and album.get("labels") and album.get("has_files"))
    return result


def current_names(item: dict[str, object]) -> dict[str, object]:
    """A stored item with its retired reasons under their present names. "MBID: Album not found" stands alone: an item
    stored with the edition label beside it loses that one; "Files missing" has no label at all beside it. Of the Discogs
    releases stored as suggestions those that still may be one are left (``shown_lacks``)."""
    if lacks := item.get("discogs_lacks"):
        item = {**item, "discogs_lacks": shown_lacks(lacks)}
    reasons = item.get("problem_reasons") or ()
    if not any(reason in RETIRED_REASONS for reason in reasons):
        return item
    named = dict.fromkeys(RETIRED_REASONS.get(reason, reason) for reason in reasons)
    if FILES_MISSING_REASON in named:
        return owner_view({**item, "problem_reasons": list(named)}, False)
    if MUSICBRAINZ_ALBUM_NOT_FOUND_LABEL in named:
        named.pop(EDITION_MISSING_LABEL, None)
    return {**item, "problem_reasons": list(named)}


def stored_names(reasons: Iterable[str]) -> list[str]:
    """The names stored items may hold ``reasons`` under: each one's present name and its retired ones."""
    asked = list(reasons)
    return [*asked, *(retired for retired, present in RETIRED_REASONS.items() if present in asked)]


def _supported(suggestions: Iterable[Mapping[str, object]]) -> list[Mapping[str, object]]:
    return [suggestion for suggestion in suggestions if songs_support(suggestion.get("tracks_agree"), suggestion.get("track_count"))]


def supported_only(item: dict[str, object]) -> dict[str, object]:
    """A stored item without the releases that do not have the album's songs (``release_suggestion_rule``), whichever
    rule was in force when it was stored: nothing is computed again for them."""
    if not any(field in item for field in ("musicbrainz_unlinked", "musicbrainz_rare_suggestions", "musicbrainz_research")):
        return item
    shown = dict(item)
    if unlinked_album := item.get("musicbrainz_unlinked"):
        shown["musicbrainz_unlinked"] = {**unlinked_album, "suggestions": _supported(unlinked_album.get("suggestions") or ())}
    if (rare := shown.pop("musicbrainz_rare_suggestions", None)) and (supported := _supported(rare)):
        shown["musicbrainz_rare_suggestions"] = supported
    if note := item.get("musicbrainz_research"):
        shown["musicbrainz_research"] = {**note, "replacements": supported_replacements(note.get("replacements") or (), note.get("pages") or ())}
    return shown


def owner_view(item: dict[str, object], owner: bool) -> dict[str, object]:
    """``item`` as the actor may see it: without the labels unless the actor owns the library."""
    if owner:
        return supported_only(item)
    if not (LABELS & set(item.get("problem_reasons") or ()) or any(field in item for field in _LABEL_FIELDS)):
        return item
    return {**{key: value for key, value in item.items() if key not in _LABEL_FIELDS},
            "problem_reasons": [reason for reason in item.get("problem_reasons") or () if reason not in LABELS]}


def owner_reasons(reasons: Iterable[str], owner: bool) -> list[str]:
    """The filter reasons the actor may see or ask for, a retired name read as its present one."""
    present = dict.fromkeys(RETIRED_REASONS.get(reason, reason) for reason in reasons)
    return [reason for reason in present if owner or reason not in LABELS]


def carry_labels(item: Mapping[str, object], detail: dict[str, object]) -> dict[str, object]:
    """The opened first album's detail with its row's labels: the client spreads the detail over the row."""
    reasons = list(detail.get("problem_reasons") or [])
    carried = {**detail, "problem_reasons": [*reasons, *(label for label in item.get("problem_reasons") or ()
                                                        if label in LABELS and label not in reasons)]}
    carried.update({field: item[field] for field in _LABEL_FIELDS if field in item})
    return carried
