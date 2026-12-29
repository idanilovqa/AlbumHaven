"""The stored side of untagged-folder matching (0952): a job's folder and its songs, read by key, what was found, and
the regrouping of its songs. Nothing here reads more of the library than one folder and those beside it."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime

from music_app.services.album_local_membership import physical_album_folder_sql, untagged
from music_app.services.filename_evidence import UNKNOWN_ARTISTS, is_placeholder, names_no_album
from music_app.services.loose_track_states import CHANGES
from music_app.services.metadata import normalize_exception_value
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte
from music_app.services.musicbrainz_loose_tracks import JOB_KIND as LOOSE_TRACK_JOB_KIND
from music_app.services.musicbrainz_loose_tracks import LOOSE_TRACK_MATCHER_VERSION, held_values, tag_changes
from music_app.services.musicbrainz_loose_tracks_postgres import (
    _DROP_CHANGES_SQL,
    _SORT_CHANGES_SQL,
    _STORE_CHANGES_SQL,
)
from music_app.services.musicbrainz_release_identity_postgres import EnrichmentJobQueue
from music_app.services.musicbrainz_untagged_folders import JOB_KIND, MAX_BOX_FOLDERS, UNTAGGED_FOLDER_MATCHER_VERSION
from music_app.services.untagged_folder_albums import names_from_folders, same_name

# When a folder is asked about again: MusicBrainz gains releases.
_ASKED_AGAIN_AFTER = "interval '30 days'"
_ASK_AGAIN_BATCH = 50
_FOLDER_SQL = """
    select folders.*, folders.release_group_mbid::text as release_group_mbid,
           folders.release_mbid::text as release_mbid,
           folders.decided_release_mbid::text as decided_release_mbid, folders.marked_xid::text as mark,
           folders.observed_at > now() - """ + _ASKED_AGAIN_AFTER + """ as recent,
           replace(rtrim(roots.root_path, '/' || chr(92)), chr(92), '/') as root_path
    from library.untagged_folder_matches folders
    join library.library_roots roots on roots.id = folders.root_id
"""
# The live files of the folder and of its disc folders, each folder by 0088's index.
_FILES_SQL = f"""
    select files.id as track_file_id, files.track_id, files.private_path as path,
           files.metadata #> '{{scan_cache,file_entry}}' as entry, tracks.duration_seconds,
           case when files.scan_physical_parent = %(folder)s then files.scan_source_directory
                else regexp_replace(files.scan_source_directory, '/[^/]*$', '') end as directory
    from unnest(%(places)s::text[]) as places(place)
    join lateral (select files.* from library.local_track_files files
                  where files.library_root_id = %(root_id)s and files.scan_cache_stale is false
                    and {physical_album_folder_sql("files.private_path")} = places.place offset 0) files on true
    join library.local_tracks tracks on tracks.id = files.track_id
    order by files.id
"""
# The folders beside it that hold such songs, the matched ones left out: a release of the single work stays.
_BESIDE_SQL = """
    where folders.root_id = %(root_id)s and folders.parent_folder = %(parent_folder)s
    order by folders.folder limit %(limit)s
"""
# A tagged album of the release found: a folder that is another copy of it goes by its names, so that both are the same
# album to the app, two copies of it.
_HELD_ALBUM_SQL = """
    select albums.title, coalesce(artists.name, albums.metadata ->> 'album_artist') as artist,
           albums.release_year as year
    from library.local_album_musicbrainz_releases decisions
    join library.local_albums albums
      on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
    left join library.local_artists artists on artists.id = albums.artist_id
    where decisions.library_id = %(library_id)s and decisions.release_group_mbid = %(release_group_mbid)s
      and decisions.state = 'release' and not decisions.no_matching_edition
      and exists (select 1 from library.local_tracks tracks
                  join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
                  where tracks.album_id = albums.id and tracks.library_id = albums.library_id
                    and not (files.id = any(%(file_ids)s::bigint[])))
    order by decisions.release_mbid is distinct from %(release_mbid)s, albums.id
    limit 1
"""
_STORE_FOLDER_SQL = """
    update library.untagged_folder_matches
    set state = %(state)s, reason = %(reason)s, release_group_mbid = %(release_group_mbid)s,
        release_mbid = %(release_mbid)s, album = %(album)s, album_artist = %(album_artist)s,
        release_year = %(release_year)s, songs = %(songs)s::jsonb, decision = %(decision)s,
        decided_release_mbid = %(decided_release_mbid)s,
        asked_signature = %(signature)s, matcher_version = %(matcher_version)s, observed_at = %(observed_at)s
    where id = %(id)s
"""
# After the folder's row (_UNCHANGED_SQL): the stored matches and then the changes of its songs, those it had and those
# it has. In one order for all: a decision takes the folder and then its changes (with_folders_held), a loose track's
# store its match and then its changes, and a file's removal marks its folder (0952) and then drops its song's match and
# changes. So one waits for the other, never both at once.
_HOLD_SONGS_SQL = f"""
    with songs as materialized (
      select matches.library_id, matches.track_id from library.local_track_musicbrainz_matches matches
      where matches.library_id = %(library_id)s
        and (matches.untagged_folder_id = %(id)s or matches.track_id = any(%(track_ids)s::bigint[]))
      order by matches.track_id for update
    )
    select 1 from songs
    join {CHANGES} changes on changes.library_id = songs.library_id and changes.track_id = songs.track_id
    order by changes.track_id, changes.field for update of changes
"""
_UNCHANGED_SQL = """
    select 1 from library.untagged_folder_matches
    where id = %(id)s and marked_xid::text = %(mark)s for update
"""
# A folder that was renamed or moved is a new row. Its songs keep their ids, and their stored matches name the one they
# were in: where more than half came from one that was decided on, that decision, its release and its songs' own
# decisions go with them.
_TAKE_MOVED_DECISION_SQL = """
    with origin as materialized (
      select matches.untagged_folder_id as id
      from library.local_track_musicbrainz_matches matches
      where matches.library_id = %(library_id)s and matches.track_id = any(%(track_ids)s::bigint[])
        and matches.untagged_folder_id <> %(id)s
      group by matches.untagged_folder_id having count(*) * 2 > cardinality(%(track_ids)s::bigint[])
    ), taken as (
      update library.untagged_folder_matches folders
      set decision = moved.decision, decided_release_mbid = moved.decided_release_mbid, state = moved.state,
          reason = moved.reason, release_group_mbid = moved.release_group_mbid, release_mbid = moved.release_mbid,
          album = moved.album, album_artist = moved.album_artist, release_year = moved.release_year,
          songs = moved.songs
      from origin join library.untagged_folder_matches moved on moved.id = origin.id
      where folders.id = %(id)s and folders.decision is null and moved.decision is not null
      returning moved.id
    )
    update library.local_track_musicbrainz_matches matches set untagged_folder_id = %(id)s
    from taken
    where matches.library_id = %(library_id)s and matches.track_id = any(%(track_ids)s::bigint[])
      and matches.untagged_folder_id = taken.id
    returning matches.track_id
"""
# The folders where a folder's matched songs are now: each song by its key, its folder or the one around its disc folder.
_MOVED_TO_SQL = """
    select distinct folders.id
    from library.local_track_musicbrainz_matches matches
    join lateral (select files.library_root_id, files.scan_physical_parent from library.local_track_files files
                  where files.track_id = matches.track_id and files.scan_cache_stale is false offset 0) files on true
    cross join lateral (values (files.scan_physical_parent),
                               (regexp_replace(files.scan_physical_parent, '/[^/]*$', ''))) as around(folder)
    join lateral (select folders.id from library.untagged_folder_matches folders
                  where folders.library_id = matches.library_id and folders.root_id = files.library_root_id
                    and folders.folder = around.folder offset 0) folders on true
    where matches.untagged_folder_id = %(id)s and folders.id <> %(id)s
"""
# A song no longer of the folder's release is a loose track again, compared by itself. A change that was written or
# undone stays for its Undo and its days in the queue, and an approved one until the song is compared by itself.
_LEAVE_FOLDER_SQL = f"""
    with left_songs as (
      update library.local_track_musicbrainz_matches
      set state = 'none', reason = 'missing_tags', untagged_folder_id = null, matcher_version = 0
      where untagged_folder_id = %(id)s and track_id <> all(%(track_ids)s::bigint[])
      returning library_id, track_id
    ), queued as (
      insert into ops.metadata_enrichment_jobs (
        library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
        updated_at)
      select left_songs.library_id, file.id, 'track_file', '{LOOSE_TRACK_JOB_KIND}', 'left_untagged_folder', 'queued',
             0, now(), now(), now()
      from left_songs
      cross join lateral (
        select files.id from library.local_track_files files
        where files.track_id = left_songs.track_id and files.scan_cache_stale is false order by files.id limit 1) file
      on conflict (library_id, local_track_file_id, job_kind)
        where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
      do nothing
    )
    delete from library.local_track_musicbrainz_corrections changes
    using left_songs
    where changes.library_id = left_songs.library_id and changes.track_id = left_songs.track_id
      and changes.written_at is null and changes.decision is null
"""
_STORE_SONG_SQL = """
    insert into library.local_track_musicbrainz_matches (
      library_id, track_id, state, reason, compared_title, compared_artist, compared_album, compared_year,
      compared_seconds, matcher_version, observed_at, untagged_folder_id)
    values (%(library_id)s, %(track_id)s, %(state)s, 'folder_match', %(raw_title)s, %(raw_artist)s, %(raw_album)s,
            %(raw_year)s, %(seconds)s, %(matcher_version)s, %(observed_at)s, %(folder_id)s)
    on conflict (library_id, track_id) do update
      set state = excluded.state, reason = excluded.reason, compared_title = excluded.compared_title,
          compared_artist = excluded.compared_artist, compared_album = excluded.compared_album,
          compared_year = excluded.compared_year, compared_seconds = excluded.compared_seconds,
          matcher_version = excluded.matcher_version, observed_at = excluded.observed_at,
          untagged_folder_id = excluded.untagged_folder_id
"""
_QUEUE_DUE_SQL = _active_library_cte() + """
    , due as materialized (
      select folders.id from active_library
      join library.untagged_folder_matches folders on folders.library_id = active_library.library_id
      where folders.observed_at < %(observed_at)s - """ + _ASKED_AGAIN_AFTER + """
      order by folders.observed_at, folders.id limit %(limit)s
    )
    select library.ask_untagged_folder(due.id, 'untagged_folder_asked_again', -10) from due
"""

# One step of the one-time pass over the albums grouped before placeholder tags of other languages counted as missing
# ones: the next albums by id, and where the pass stands (library.placeholder_album_passes).
_PLACEHOLDER_STEP = 200
_PLACEHOLDER_ALBUMS_SQL = _active_library_cte() + """
    select active_library.library_id, albums.id, albums.title, artists.name as artist
    from active_library
    join library.placeholder_album_passes passes
      on passes.library_id = active_library.library_id and passes.finished_at is null
    left join lateral (
      select albums.id, albums.title, albums.artist_id from library.local_albums albums
      where albums.id > passes.after_album_id and albums.library_id = passes.library_id
      order by albums.id limit %(limit)s) albums on true
    left join library.local_artists artists on artists.id = albums.artist_id
    order by albums.id
"""
_ALBUM_PATHS_SQL = """
    select files.private_path from unnest(%(album_ids)s::bigint[]) as chosen(id)
    join library.local_tracks tracks on tracks.album_id = chosen.id
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
"""
_PLACEHOLDER_PASSED_SQL = """
    update library.placeholder_album_passes
    set after_album_id = coalesce(%(after)s, after_album_id), finished_at = case when %(finished)s then now() end
    where library_id = %(library_id)s
"""
# The same for the songs stored without an artist: the next ones by id, each read by its artist (0962).
_UNNAMED_SONGS_SQL = _active_library_cte() + """
    select active_library.library_id, songs.id, songs.private_path
    from active_library
    join library.placeholder_album_passes passes
      on passes.library_id = active_library.library_id and passes.songs_finished_at is null
    left join lateral (
      select tracks.id, files.private_path
      from library.local_artists artists
      join library.local_tracks tracks
        on tracks.library_id = artists.library_id and tracks.artist_id = artists.id and tracks.id > passes.after_track_id
      join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
      where artists.library_id = passes.library_id and artists.artist_key = any(%(unknown)s)
      order by tracks.id, files.id limit %(limit)s) songs on true
    order by songs.id
"""
_UNNAMED_SONGS_PASSED_SQL = """
    update library.placeholder_album_passes
    set after_track_id = coalesce(%(after)s, after_track_id), songs_finished_at = case when %(finished)s then now() end
    where library_id = %(library_id)s
"""

_PROGRESS_SQL = _active_library_cte() + """
    select count(*) filter (where folders.state <> 'waiting')::integer as compared,
           count(*) filter (where folders.state = 'waiting')::integer as waiting
    from active_library
    join library.untagged_folder_matches folders on folders.library_id = active_library.library_id
"""


class UntaggedFolderJobs(EnrichmentJobQueue):
    job_kind = JOB_KIND

    def __init__(self, config, *, connect=None, regroup=None, scan_running=None) -> None:
        super().__init__(config, connect=connect)
        self._regroup = regroup or _publish
        self._scan_running = scan_running or _library_scan_running

    def load(self, folder_id: int) -> dict[str, object] | None:
        """The folder with its ``songs``, those without artist and album tags or with the ones it gave them, how many
        ``others`` are in it, whether its songs are still to be grouped by the names their folder and files give
        (``named``), and whether it was ``compared`` as it is now."""
        with self._connect(self._database_url) as connection:
            rows = connection.execute(_FOLDER_SQL + " where folders.id = %(id)s", {"id": int(folder_id)}).fetchall()
            folder = self._with_songs(connection, dict(rows[0])) if rows else None
            if folder and folder["songs"] and folder["decision"] is None and self._take_moved_decision(
                    connection, folder):
                folder = self._with_songs(connection, dict(connection.execute(
                    _FOLDER_SQL + " where folders.id = %(id)s", {"id": int(folder_id)}).fetchone()))
            if folder:
                folder["named"] = bool(folder["songs"] and names_from_folders(connection, folder["entries"]))
            return folder

    @staticmethod
    def _take_moved_decision(connection, folder: Mapping[str, object]) -> bool:
        return bool(connection.execute(_TAKE_MOVED_DECISION_SQL, {
            "id": folder["id"], "library_id": folder["library_id"],
            "track_ids": [song["track_id"] for song in folder["songs"]]}).fetchall())

    @staticmethod
    def _with_songs(connection, folder: dict[str, object]) -> dict[str, object]:
        songs, entries, others, directory = [], {}, 0, ""
        for row in connection.execute(_FILES_SQL, {
                "folder": folder["folder"], "root_id": folder["root_id"],
                "places": sorted({folder["folder"], *folder["disc_folders"]})}).fetchall():
            entry = row["entry"] or {}
            entries[str(row["path"])] = entry
            held = entry.get("album_from_folder")
            if normalize_exception_value(entry.get("exception_type")) or entry.get("album_from_names") or not (
                    untagged(entry) or held and same_name(entry.get("album"), held["album"])):
                others += 1
                continue
            directory = row["directory"]
            songs.append({
                "track_file_id": int(row["track_file_id"]), "track_id": int(row["track_id"]), "path": row["path"],
                "name": str(row["path"]).replace("\\", "/")[len(directory) + 1:],
                "title": str(entry.get("title") or ""),
                "track_number": entry.get("track_number"), "disc_number": entry.get("disc_number"),
                "duration_seconds": float(row["duration_seconds"] or 0), "year": str(entry.get("year") or ""),
                **{field: "" if is_placeholder(field, entry.get(field)) else str(entry[field])
                   for field in ("artist", "album")},
                "held": held})
        path = directory[len(str(folder["root_path"])) + 1:]
        signature = hashlib.sha256(json.dumps([path, others > 0, sorted(
            [song["name"], song["title"], str(song["track_number"]), str(song["disc_number"]), song["duration_seconds"]]
            for song in songs)]).encode()).hexdigest()
        return {**folder, "path": path, "parent": path.rpartition("/")[0], "match_songs": folder["songs"],
                "songs": songs, "entries": entries, "others": others, "signature": signature, "compared": bool(
                    folder["recent"] and folder["asked_signature"] == signature
                    and folder["matcher_version"] == UNTAGGED_FOLDER_MATCHER_VERSION)}

    def box_folders(self, folder: Mapping[str, object]) -> list[dict[str, object]]:
        """The folder and the untagged ones beside it, once each of the others was asked about by itself and is no
        certain release: the last one asked asks for them all, once. None while one waits, or for a folder right under
        its library root."""
        if not folder["parent"]:
            return []
        with self._connect(self._database_url) as connection:
            rows = [dict(row) for row in connection.execute(_FOLDER_SQL + _BESIDE_SQL, {
                "root_id": folder["root_id"], "parent_folder": folder["parent_folder"],
                "limit": MAX_BOX_FOLDERS + 1}).fetchall()]
            others = [row for row in rows if row["id"] != folder["id"]
                      and (row["state"] != "certain" or row["reason"] == "box")]
            if not others or len(rows) > MAX_BOX_FOLDERS or any(row["state"] == "waiting" for row in others):
                return []
            beside = [self._with_songs(connection, row) for row in others]
        return [folder, *(row for row in beside if row["songs"] and not row["others"])]

    def store(self, folder: Mapping[str, object], decision: Mapping[str, object], *, observed_at: datetime) -> None:
        """What was found for the folder, and the tags each of its songs gets: in one transaction, by their keys. An
        approved folder keeps the release it was approved with; after an Undo another release only waits for approval.
        Nothing is stored where the folder was changed or decided on meanwhile: it is asked about once more."""
        songs = {song["track_file_id"]: song for song in folder["songs"]}
        decision = _as_approved(folder, decision, songs)
        placed = [song for song in decision["songs"] if song["track_file_id"] in songs]
        folder_key = _folder_key(folder)
        with self._connect(self._database_url) as connection, connection.transaction():
            if not connection.execute(_UNCHANGED_SQL, folder_key).fetchone():
                return
            connection.execute(_HOLD_SONGS_SQL, folder_key)
            held = _one(connection, _HELD_ALBUM_SQL, {
                "library_id": folder["library_id"], "release_group_mbid": decision["release_group_mbid"],
                "release_mbid": decision["release_mbid"], "file_ids": list(songs)}) if placed else {}
            named = bool(held.get("title") and held.get("artist"))
            album = held["title"] if named else decision["album"]
            artist = held["artist"] if named else decision["album_artist"]
            decided = folder["decision"], folder["decided_release_mbid"]
            if decided[0] == "approved" and decided[1] != decision["release_mbid"]:
                decided = None, None  # None of the songs it was approved with is left.
            state = "review" if decided[0] == "undone" and placed and decided[1] != decision["release_mbid"] \
                else decision["state"]
            connection.execute(_LEAVE_FOLDER_SQL, {
                "id": folder["id"], "track_ids": [songs[song["track_file_id"]]["track_id"] for song in placed]})
            kept = []
            for song in placed:
                own = decision["album_artist"] == song["artist"]
                found = {**song, "artist": artist if own else song["artist"]}
                kept.append(found)
                self._store_song(connection, folder, songs[song["track_file_id"]], found, album, state, observed_at)
            connection.execute(_STORE_FOLDER_SQL, {
                "id": folder["id"], "state": state, "reason": decision["reason"],
                "release_group_mbid": decision["release_group_mbid"], "release_mbid": decision["release_mbid"],
                "album": album, "album_artist": artist, "release_year": held.get("year") if named else None,
                "songs": json.dumps(kept), "decision": decided[0], "decided_release_mbid": decided[1],
                "signature": folder["signature"], "matcher_version": UNTAGGED_FOLDER_MATCHER_VERSION,
                "observed_at": observed_at})

    @staticmethod
    def _store_song(connection, folder, song, found, album, state, observed_at) -> None:
        changes = tag_changes({**song, "artist_name": None}, {
            "state": state, "title": found["title"], "album": album, "artist": found["artist"], "year": None,
            "credited": False, "untitled": found["untitled"]})
        params = {
            "library_id": folder["library_id"], "track_id": song["track_id"], "folder_id": folder["id"], "state": state,
            "raw_title": song["title"], "raw_artist": song["artist"], "raw_album": song["album"],
            "raw_year": song["year"], "seconds": song["duration_seconds"],
            "matcher_version": LOOSE_TRACK_MATCHER_VERSION, "observed_at": observed_at,
            # A folder's songs stand together in the queue, in their release's order.
            "artist": folder["folder"].rpartition("/")[2], "title": f"{found['disc']:03d} {found['number']:03d}",
            "album": album,
            "fields": [change["field"] for change in changes], "states": [change["state"] for change in changes],
            "current_values": [change["current_value"] for change in changes],
            "proposed_values": [change["proposed_value"] for change in changes], "held": json.dumps(held_values(song))}
        connection.execute(_STORE_SONG_SQL, params)
        connection.execute(_DROP_CHANGES_SQL, params)
        connection.execute(_SORT_CHANGES_SQL, params)
        if changes:
            connection.execute(_STORE_CHANGES_SQL, params)

    def group_songs(self, folder_id: int) -> bool:
        """Group the folder's songs as its match says now; False while a scan runs, whose work this would undo. Nothing
        is published where they are grouped so already."""
        folder = self.load(folder_id)
        if not folder:
            return True
        placed = {song["track_file_id"]: song for song in folder["match_songs"]} if folder["applies"] else {}
        if all(_grouped(song, placed.get(song["track_file_id"]), folder) for song in folder["songs"]):
            return True
        return self.group_by_names(folder)

    def group_by_names(self, folder: Mapping[str, object]) -> bool:
        """The folder's songs published again, which groups them by its names where they give an album; False while a
        scan runs."""
        if self._scan_running(self._config):
            return False
        self._regroup(self._config, {song["path"] for song in folder["songs"]})
        return True

    def regroup_placeholder_albums(self) -> bool:
        """One step of the one-time pass: the next albums by id, the songs of those named by placeholders
        published again. False with nothing left to do, or while a scan runs."""
        with self._connect(self._database_url) as connection:
            rows = [dict(row) for row in connection.execute(
                _PLACEHOLDER_ALBUMS_SQL, {"limit": _PLACEHOLDER_STEP}).fetchall()]
            if not rows:
                return False
            albums = [row for row in rows if row["id"] is not None]
            unnamed = [row["id"] for row in albums
                       if names_no_album(row["title"])
                       or is_placeholder("album", row["title"]) and is_placeholder("artist", row["artist"])]
            paths = {row["private_path"] for row in connection.execute(
                _ALBUM_PATHS_SQL, {"album_ids": unnamed}).fetchall()} if unnamed else set()
        if paths:
            if self._scan_running(self._config):
                return False
            self._regroup(self._config, paths)
        self._run_with(_PLACEHOLDER_PASSED_SQL, {
            "library_id": rows[0]["library_id"], "after": albums[-1]["id"] if albums else None,
            "finished": len(albums) < _PLACEHOLDER_STEP})
        return True

    def regroup_songs_without_artist(self) -> bool:
        """One step of the one-time pass over the songs stored without an artist: published again, each takes the one
        its folder or the songs beside it name. False with nothing left to do, or while a scan runs."""
        with self._connect(self._database_url) as connection:
            rows = [dict(row) for row in connection.execute(
                _UNNAMED_SONGS_SQL, {"limit": _PLACEHOLDER_STEP, "unknown": ["unknown", *UNKNOWN_ARTISTS]}).fetchall()]
        songs = [row for row in rows if row["id"] is not None]
        if not rows or songs and self._scan_running(self._config):
            return False
        if songs:
            self._regroup(self._config, {row["private_path"] for row in songs})
        self._run_with(_UNNAMED_SONGS_PASSED_SQL, {
            "library_id": rows[0]["library_id"], "after": songs[-1]["id"] if songs else None,
            "finished": len(rows) < _PLACEHOLDER_STEP})
        return True

    def group_later(self, folder: Mapping[str, object]) -> None:
        self._run("select library.ask_untagged_folder(%(id)s, 'untagged_folder_box', 0)", folder)

    def ask_again_if_marked(self, folder: Mapping[str, object]) -> None:
        """At once where the mark is of a decision made meanwhile."""
        self._run("select library.ask_untagged_folder(id, 'untagged_folder_changed',"
                  " case when decision is distinct from %(decision)s then 100 else 0 end)"
                  " from library.untagged_folder_matches where id = %(id)s and marked_xid::text <> %(mark)s", folder)

    def forget(self, folder: Mapping[str, object]) -> None:
        """No untagged song is left in the folder, unless one came since. Where its songs are now, their folder takes the
        decision on them first."""
        with self._connect(self._database_url) as connection:
            moved_to = [row["id"] for row in connection.execute(_MOVED_TO_SQL, {"id": folder["id"]}).fetchall()
                        ] if folder["decision"] else []
        for folder_id in moved_to:
            self.load(folder_id)
        with self._connect(self._database_url) as connection, connection.transaction():
            if connection.execute(_UNCHANGED_SQL, _folder_key(folder)).fetchone():
                connection.execute(_HOLD_SONGS_SQL, _folder_key(folder))
                connection.execute(_LEAVE_FOLDER_SQL, {"id": folder["id"], "track_ids": []})
                connection.execute("delete from library.untagged_folder_matches where id = %(id)s",
                                   {"id": folder["id"]})

    def asked(self, folder: Mapping[str, object], *, observed_at: datetime) -> None:
        self._run("update library.untagged_folder_matches set observed_at = %(observed_at)s where id = %(id)s",
                  {**folder, "observed_at": observed_at})

    def compared_counts(self) -> tuple[int, int]:
        """How many folders are compared and how many still wait for their first comparison."""
        row = self._one(_PROGRESS_SQL, {})
        return int(row.get("compared") or 0), int(row.get("waiting") or 0)

    def queue_due(self, *, observed_at: datetime) -> int:
        with self._connect(self._database_url) as connection:
            return len(connection.execute(_QUEUE_DUE_SQL, {
                "observed_at": observed_at, "limit": _ASK_AGAIN_BATCH}).fetchall())

    def _run(self, sql: str, folder: Mapping[str, object]) -> None:
        self._run_with(sql, {key: folder.get(key) for key in ("id", "mark", "decision", "observed_at")})

    def _run_with(self, sql: str, params: Mapping[str, object]) -> None:
        with self._connect(self._database_url) as connection:
            connection.execute(sql, params)


def _folder_key(folder: Mapping[str, object]) -> dict[str, object]:
    return {"id": folder["id"], "mark": folder["mark"], "library_id": folder["library_id"],
            "track_ids": [song["track_id"] for song in folder["songs"]]}


def _as_approved(folder: Mapping[str, object], decision: Mapping[str, object],
                 songs: Mapping[int, object]) -> Mapping[str, object]:
    """What is stored for a folder: what was found, or the release it was approved with, while it has a song of it."""
    if folder["decision"] != "approved" or folder["decided_release_mbid"] in (None, decision["release_mbid"]) \
            or folder["decided_release_mbid"] != folder["release_mbid"]:
        return decision
    kept = [song for song in folder["match_songs"] if song["track_file_id"] in songs]
    return {**{key: folder[key] for key in ("state", "reason", "release_group_mbid", "release_mbid", "album",
                                            "album_artist")}, "songs": kept} if kept else decision


def _grouped(own: Mapping[str, object], song: Mapping[str, object] | None, folder: Mapping[str, object]) -> bool:
    """Whether a song is grouped as its folder's match says: with its album (``song``: the match's), or by itself."""
    held = own["held"]
    if not (held and song):
        return not held and not song
    if not own["track_number"] and held.get("track_number") != (song["number"] or None):
        return False
    return (held["album"], held["album_artist"], held["artist"], held.get("title", song["title"])) == (
        folder["album"], folder["album_artist"], song["artist"], song["title"])


def _one(connection, sql: str, params: Mapping[str, object]) -> dict[str, object]:
    return dict(connection.execute(sql, params).fetchone() or {})


def _publish(config: Mapping[str, object], paths: set[str]) -> None:
    """The songs' stored scan entries published again: the publication reads their folder's match
    (untagged_folder_albums) and patches the albums they leave and join."""
    from music_app.services.cache import _select_runtime_scan_cache_adapter, save_cache_updates_to_disk_for_config

    settings = dict(config)
    entries = _select_runtime_scan_cache_adapter(settings).load_file_entries(paths)
    save_cache_updates_to_disk_for_config(settings, entries)


def _library_scan_running(config: Mapping[str, object]) -> bool:
    from music_app.services.problematic_index import library_scan_running

    return library_scan_running(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))
