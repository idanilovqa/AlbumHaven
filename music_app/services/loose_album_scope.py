"""Loose tracks in the MusicBrainz scope: SQL fragments only, so any reader can import them.

A file a folder-membership label sets apart is a loose track (the obsolete stored mixed-folder label
is no label, as album_local_membership.current_membership_label reads it). An album of loose tracks
alone is matched to no release, and a machine decision stored for one before is out of scope: it is
neither shown as a match nor compared for corrections. A person's own choice stays as it is.
"""
from __future__ import annotations

_OBSOLETE_LABEL = "'Mixed album metadata in one folder'"

# ``files`` (a local_track_files alias) is a loose track.
LOOSE_FILE_SQL = (
    "coalesce(nullif(files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}', ''), "
    f"{_OBSOLETE_LABEL}) <> {_OBSOLETE_LABEL}")


def out_of_scope_decision_sql(decision: str, album: str) -> str:
    """True for an automatic decision (a local_album_musicbrainz_releases alias) of an album (a
    local_albums alias) whose live files are all loose tracks. Keyed: the album's tracks and their files."""
    live = f"""from library.local_tracks tracks
              join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
              where tracks.library_id = {album}.library_id and tracks.album_id = {album}.id"""
    return f"""({decision}.decision_source = 'automatic'
          and exists (select 1 {live} and {LOOSE_FILE_SQL})
          and not exists (select 1 {live} and not ({LOOSE_FILE_SQL})))"""
