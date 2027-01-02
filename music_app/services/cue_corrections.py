from __future__ import annotations

import logging
import re
from collections.abc import Mapping

import psycopg
from psycopg.types.json import Jsonb

from music_app.services.cue_external_writer import cue_timestamp
from music_app.services.postgres_connections import pooled_connection
from music_app.services.runtime_shutdown import create_daemon_executor

_LOGGER = logging.getLogger(__name__)
# One worker: a sheet's album edits reach its album in the order they were saved.
_SHEET_FIELDS_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-cue-sheet")


EDITABLE_METADATA_FIELDS = frozenset({
    "title",
    "artist",
    "album",
    "album_artist",
    "genre",
    "year",
    "track_number",
    "disc_number",
})


# The fields a CUE sheet holds once for all its tracks (TITLE, PERFORMER, REM DATE, REM GENRE). Set on one track,
# they apply to the whole sheet: its tracks are one album, the album of the image they play.
_SHEET_FIELDS = ("album", "album_artist", "year", "genre")


# The shortest a track may become when a moved boundary pushes its neighbours along: one second.
_MIN_TRACK_FRAMES = 75


# A sheet the Edits Queue wrote corrections into, for its Undo: its old bytes and its inactive copy.
_RECORD_SHEET_WRITE_SQL = """/* cue_record_sheet_write */
    insert into library.musicbrainz_cue_sheet_writes
      (library_id, album_key, cue_path, previous_content, content, inactive_path, images, album_fields, written_at)
    values (%s, %s, %s, %s, %s, %s, %s, %s, now()) returning id"""
# Whether the sheet holds, byte for byte, what the app last wrote there: the one-file album's own sheet (its primary
# key), or the album's latest correction of it not undone (the album index). Such a sheet already has its copy.
_WRITTEN_BY_APP_SQL = """/* cue_written_by_app */
    select exists (
      select 1 from library.musicbrainz_written_cue_sheets written
      where written.library_id = %(library_id)s and written.album_key = %(album_key)s
        and written.cue_path = %(cue_path)s and written.content = %(content)s
    ) or coalesce((
      select corrected.content = %(content)s from library.musicbrainz_cue_sheet_writes corrected
      where corrected.library_id = %(library_id)s and corrected.album_key = %(album_key)s
        and corrected.cue_path = %(cue_path)s and corrected.undone_at is null
      order by corrected.id desc limit 1
    ), false) as written"""


# One track of a program, and the rating an account holds for its album.
_RATED_TRACK_SQL = """/* cue_rated_track */
    select segment.track_id, held.rating
    from library.cue_track_segments segment
    join library.local_tracks track on track.id = segment.track_id
    join library.local_albums album on album.id = track.album_id
    join app.album_ratings held on held.account_id = %s and held.library_id = album.library_id
      and held.album_key = album.album_key
    where segment.program_id = %s order by segment.program_ordinal limit 1"""


class CueCorrectionError(ValueError):
    pass


def _effective_start(row: Mapping[str, object]) -> int:
    return row["start_frame"] if row["corrected_start"] is None else row["corrected_start"]


def _lock_program(connection, library_id: int, program_id: int) -> None:
    connection.execute(
        """/* cue_lock_program */
        select id from library.cue_programs where library_id = %s and id = %s for update""",
        (library_id, program_id),
    )


def _with_sheet_fields(entry: Mapping[str, object], sheet_fields: Mapping[str, str]) -> dict[str, object]:
    """An image's scan entry with a sheet's album fields, as an Edit Tags save of the image would write them."""
    updated = dict(entry)
    for field, value in sheet_fields.items():
        text = value.strip()
        if field == "year":
            updated["year"] = int(text) if text.isdigit() else None
            updated["release_date"] = text or None
        else:
            updated[field] = text or None
    return updated


def sheet_field_values(entry: Mapping[str, object]) -> dict[str, str]:
    """An image's scan entry's album fields as a sheet holds them (``_with_sheet_fields`` reversed); empty when unset."""
    values = {field: str(entry.get(field) or "") for field in _SHEET_FIELDS}
    values["year"] = str(entry.get("release_date") or entry.get("year") or "")
    return values


def save_sheet_fields_in_background(service: "CueCorrectionService", *, program_id: int,
                                    sheet_fields: Mapping[str, str], rated_by: int | None = None) -> None:
    """The structural save of a sheet's album fields, off the request like an Edit Tags save's finalize."""
    try:
        service.save_sheet_fields_to_image_album(program_id=program_id, sheet_fields=sheet_fields, rated_by=rated_by)
    except Exception:
        _LOGGER.exception("CUE program %s: its album fields were not saved to its album.", program_id)


def cascade_cue_boundaries(starts: list[int], image_end: int, index: int, start_frame: int) -> list[int]:
    """The starts of one image's tracks once track [index] starts at [start_frame].

    Every neighbour the new start would overlap moves along with it, keeping each track at least a second long;
    a start that leaves no such room for the tracks before or after it is refused with the allowed range.
    (utility-loaders-and-cover-lookup.js `cascadeCueBoundaries` previews the same rule.)
    """
    earliest = index * _MIN_TRACK_FRAMES
    latest = image_end - (len(starts) - index) * _MIN_TRACK_FRAMES
    if not earliest <= start_frame <= latest:
        raise CueCorrectionError(
            "This time leaves no room for the other tracks. "
            f"Choose a time from {cue_timestamp(earliest)} to {cue_timestamp(latest)}."
        )
    moved = list(starts)
    moved[index] = start_frame
    for position in range(index - 1, -1, -1):
        moved[position] = min(moved[position], moved[position + 1] - _MIN_TRACK_FRAMES)
    for position in range(index + 1, len(moved)):
        moved[position] = max(moved[position], moved[position - 1] + _MIN_TRACK_FRAMES)
    return moved


class CueCorrectionService:
    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect=None,
        external_writer=None,
        write_enabled=None,
    ) -> None:
        self._config = dict(config)
        self._database_url = self._config.get("ALBUM_HAVEN_APP_DATABASE_URL")
        self._connect = connect or pooled_connection
        self._external_writer = external_writer
        self._write_enabled = write_enabled or self._library_writes_tags

    def _rating_writer(self, account_id: int):
        from music_app.services.edit_tags_album_rating import AlbumRatingWriter

        return AlbumRatingWriter(self._config, account_id)

    def _library_writes_tags(self, library_id: int) -> bool:
        if self._config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
            return False
        from music_app.services.library_roots import (
            METADATA_CORRECTIONS_WRITE_TAGS,
            load_library_root_settings,
        )

        # The media host's settings, read the same way as the library data-corrections route. Passing only
        # library_id took the scoped path, which also requires the media host id, so opening any CUE album's
        # structure failed with "Library is not the configured media host" (owner 2026-11-17).
        del library_id
        return (
            load_library_root_settings(self._config).get("metadata_corrections")
            == METADATA_CORRECTIONS_WRITE_TAGS
        )

    @staticmethod
    def _scope(actor: object, *, owner: bool = False) -> tuple[int, int]:
        account_id = getattr(actor, "account_id", None)
        library_id = getattr(actor, "current_library_id", None)
        relationships = getattr(actor, "library_relationships", ()) or ()
        relationship = next(
            (
                item
                for item in relationships
                if getattr(item, "library_id", None) == library_id
            ),
            None,
        )
        if not isinstance(account_id, int) or not isinstance(library_id, int) or relationship is None:
            raise CueCorrectionError("Current library membership is required.")
        if owner and not bool(getattr(relationship, "is_primary_owner", False)):
            raise CueCorrectionError("Current library owner access is required.")
        return account_id, library_id

    @staticmethod
    def _identity(value: object) -> str:
        identity = str(value or "").strip()
        if not identity.startswith("cue:") or len(identity) > 256:
            raise CueCorrectionError("Invalid CUE track identity.")
        return identity

    @staticmethod
    def _is_owner(actor: object, library_id: int) -> bool:
        return any(
            getattr(item, "library_id", None) == library_id
            and bool(getattr(item, "is_primary_owner", False))
            for item in (getattr(actor, "library_relationships", ()) or ())
        )

    def _target(self, connection, *, library_id: int, cue_segment_ref: str):
        row = connection.execute(
            """/* cue_correction_target */
            select s.track_id, s.program_id, s.program_ordinal, s.start_frame, s.end_frame,
                   p.revision_sha256
            from library.cue_track_segments s
            join library.local_tracks t on t.id = s.track_id
            join library.cue_programs p on p.id = s.program_id
            where t.library_id = %s and t.track_key = %s
              and p.library_id = t.library_id and p.is_active and p.is_valid""",
            (library_id, cue_segment_ref),
        ).fetchone()
        if row is None:
            raise CueCorrectionError("CUE track is unavailable.")
        return row

    @staticmethod
    def _check_restore(
        connection, *, library_id: int, target: Mapping[str, object],
    ) -> None:
        """Refuse a start restored to the sheet's that would overlap a neighbour as playback will span it.

        Playback runs each track from its corrected start to the next track's corrected start. The program
        lock keeps two simultaneous edits of neighbours from each passing against the other's old time.
        """
        program_id, ordinal = target["program_id"], target["program_ordinal"]
        _lock_program(connection, library_id, program_id)
        rows = connection.execute(
            """/* cue_boundary_neighbours */
            select s.program_ordinal, s.start_frame, s.end_frame,
                   (select (c.payload->>'start_frame')::bigint
                    from library.cue_corrections c
                    where c.library_id = %s and c.track_id = s.track_id
                      and c.base_program_id = s.program_id
                      and c.correction_kind = 'boundary' and c.status = 'active'
                    order by c.updated_at desc, c.id desc limit 1) as corrected_start
            from library.cue_track_segments s
            where s.program_id = %s and s.program_ordinal = any(%s::integer[])""",
            (library_id, program_id, [ordinal - 1, ordinal + 1]),
        ).fetchall()
        neighbours = {row["program_ordinal"]: row for row in rows}
        previous, following = neighbours.get(ordinal - 1), neighbours.get(ordinal + 1)
        # Uncorrected, the track starts where the sheet says and the previous track ends where it says.
        if previous is not None and _effective_start(previous) >= previous["end_frame"]:
            raise CueCorrectionError(
                "Restoring this start would overlap the track before it. Restore that track's start first."
            )
        if following is not None and following["corrected_start"] is not None \
                and target["start_frame"] >= following["corrected_start"]:
            raise CueCorrectionError(
                "Restoring this start would overlap the track after it. Restore that track's start first."
            )

    @staticmethod
    def _boundary_moves(
        connection, *, library_id: int, target: Mapping[str, object], start_frame: int,
    ) -> list[dict[str, int]]:
        """The starts a moved boundary sets: the target's and every neighbour it pushes along (owner 2026-12-05,
        "the border of the next cue track index should move. no overlapping").

        Only the tracks of the target's image move; the program lock keeps simultaneous edits from crossing.
        """
        program_id = target["program_id"]
        _lock_program(connection, library_id, program_id)
        rows = connection.execute(
            """/* cue_program_boundaries */
            select s.track_id, s.program_ordinal, s.media_source_id, s.start_frame, s.end_frame,
                   (select (c.payload->>'start_frame')::bigint
                    from library.cue_corrections c
                    where c.library_id = %s and c.track_id = s.track_id
                      and c.base_program_id = s.program_id
                      and c.correction_kind = 'boundary' and c.status = 'active'
                    order by c.updated_at desc, c.id desc limit 1) as corrected_start
            from library.cue_track_segments s
            where s.program_id = %s
            order by s.program_ordinal""",
            (library_id, program_id),
        ).fetchall()
        media = next(row["media_source_id"] for row in rows if row["track_id"] == target["track_id"])
        image = [row for row in rows if row["media_source_id"] == media]
        index = next(position for position, row in enumerate(image) if row["track_id"] == target["track_id"])
        starts = cascade_cue_boundaries([_effective_start(row) for row in image], image[-1]["end_frame"], index,
                                        start_frame)
        return [
            {"track_id": row["track_id"], "start_frame": start, "source_start_frame": row["start_frame"]}
            for row, start in zip(image, starts)
            if row["track_id"] == target["track_id"] or start != _effective_start(row)
        ]

    @staticmethod
    def _metadata_corrections(
        connection, *, library_id: int, program_id: int, fields_by_track: Mapping[int, Mapping[str, str]],
        sheet_fields: dict[str, str],
    ) -> list[tuple[int, dict[str, object]]]:
        """The metadata correction each track gets: each edited track's fields, and a sheet field on every track of
        the program. Each keeps the fields its active correction already holds (the editor sends only the fields
        the edit changed, so replacing the correction lost an earlier edit's)."""
        rows = connection.execute(
            """/* cue_program_metadata */
            select s.track_id, metadata.payload -> 'fields' as fields
            from library.cue_track_segments s
            left join lateral (
                select c.payload from library.cue_corrections c
                where c.library_id = %s and c.track_id = s.track_id
                  and c.base_program_id = s.program_id
                  and c.correction_kind = 'metadata' and c.status = 'active'
                order by c.updated_at desc, c.id desc limit 1
            ) metadata on true
            where s.program_id = %s and (%s or s.track_id = any(%s))
            order by s.program_ordinal""",
            (library_id, program_id, bool(sheet_fields), list(fields_by_track)),
        ).fetchall()
        corrections = []
        for row in rows:
            held = row.get("fields") if isinstance(row.get("fields"), Mapping) else {}
            edited = {**sheet_fields, **fields_by_track.get(row["track_id"], {})}
            corrections.append((row["track_id"], {"fields": {**held, **edited}}))
        return corrections

    @staticmethod
    def _store_correction(connection, *, library_id: int, account_id: int | None, program_id: int, track_id: int,
                          kind: str, payload: Mapping[str, object]) -> int:
        """The track's active correction of ``kind`` retired, then the new one stored; its id."""
        # The active correction is retired by its own statement first: in one statement a data-modifying CTE need
        # not run before the insert, so a second edit of a track hit cue_corrections_active_kind_idx (owner
        # 2026-11-21, "Cannot edit CUE"). Both run in the connection's one transaction.
        connection.execute(
            """/* cue_retire_correction */
            update library.cue_corrections
            set status = 'restored', restored_at = now(), updated_at = now()
            where library_id = %s and track_id = %s
              and correction_kind = %s and status = 'active'""",
            (library_id, track_id, kind),
        )
        return connection.execute(
            """/* cue_store_correction */
            insert into library.cue_corrections (
                library_id, track_id, account_id, base_program_id,
                correction_kind, payload
            ) values (%s, %s, %s, %s, %s, %s)
            returning id""",
            (library_id, track_id, account_id, program_id, kind, Jsonb(dict(payload))),
        ).fetchone()["id"]

    def apply_track_fields(self, *, library_id: int, album_key: str, account_id: int | None,
                           fields_by_track: Mapping[int, Mapping[str, str]]) -> list[int]:
        """Corrections from outside the editor (the Edits Queue's MusicBrainz corrections) on tracks a CUE sheet
        plays, saved as the editor saves an edit: each track's own fields, a sheet field (album, album artist, year,
        genre) on every track of its program; then each sheet written (as the library's setting allows) and its
        album fields saved to its album. Each sheet as it was is kept beside it as an inactive copy, and its old bytes
        in Postgres, for its Undo; their ids are returned. CueCorrectionError says why they were not."""
        by_program: dict[int, dict[int, dict[str, str]]] = {}
        sheets: dict[int, dict[str, str]] = {}
        with self._connect(self._database_url) as connection:
            programs = {row["track_id"]: row["program_id"] for row in connection.execute(
                """/* cue_programs_of_tracks */
                select s.track_id, s.program_id
                from library.cue_track_segments s
                join library.cue_programs p on p.id = s.program_id
                where p.library_id = %s and s.track_id = any(%s) and p.is_active and p.is_valid""",
                (library_id, list(fields_by_track)),
            ).fetchall()}
            if set(programs) != set(fields_by_track):
                raise CueCorrectionError("A CUE track is unavailable.")
            for track_id, fields in fields_by_track.items():
                if not set(fields) <= EDITABLE_METADATA_FIELDS:
                    raise CueCorrectionError("A CUE sheet cannot hold this change.")
                program_id = programs[track_id]
                sheet = sheets.setdefault(program_id, {})
                for field in _SHEET_FIELDS:
                    if field in fields and sheet.setdefault(field, fields[field]) != fields[field]:
                        raise CueCorrectionError(
                            f"Two changes write different values to one CUE sheet's {field.replace('_', ' ')}.")
                by_program.setdefault(program_id, {})[track_id] = {
                    field: value for field, value in fields.items() if field not in _SHEET_FIELDS}
            for program_id, own in by_program.items():
                _lock_program(connection, library_id, program_id)
                for track_id, payload in self._metadata_corrections(
                        connection, library_id=library_id, program_id=program_id, fields_by_track=own,
                        sheet_fields=sheets[program_id]):
                    self._store_correction(connection, library_id=library_id, account_id=account_id,
                                           program_id=program_id, track_id=track_id, kind="metadata",
                                           payload=payload)
        from music_app.services.cue_external_writer import CueExternalWriteConflict, CueExternalWriteService

        writer = self._external_writer or CueExternalWriteService(self._config)
        writes = []
        for program_id in by_program:
            saved = self.save_sheet_fields_to_image_album(program_id=program_id, sheet_fields=sheets[program_id]) \
                if sheets[program_id] else None
            images, before = (saved or {}).get("images") or [], (saved or {}).get("before") or {}
            album_fields = {field: {"old": old, "new": sheets[program_id][field].strip()}
                            for field, old in before.items()}
            if not self._write_enabled(library_id):
                continue
            try:
                written = writer.write_program(
                    library_id=library_id, program_id=program_id, backup=False,
                    written_by_app=lambda cue_path, content: self._written_by_app(
                        library_id=library_id, album_key=album_key, cue_path=cue_path, content=content))
            except CueExternalWriteConflict as error:
                raise CueCorrectionError(str(error)) from error
            if written.get("written_to_tags"):
                with self._connect(self._database_url) as connection:
                    writes.append(connection.execute(
                        _RECORD_SHEET_WRITE_SQL,
                        (library_id, album_key, written["path"], written["previous"], written["content"],
                         written.get("inactive"), images, Jsonb(album_fields)),
                    ).fetchone()["id"])
        return writes

    def _written_by_app(self, *, library_id: int, album_key: str, cue_path: str, content: bytes) -> bool:
        with self._connect(self._database_url) as connection:
            return bool(connection.execute(_WRITTEN_BY_APP_SQL, {
                "library_id": library_id, "album_key": album_key, "cue_path": cue_path,
                "content": content}).fetchone()["written"])

    def save_sheet_fields_to_image_album(self, *, program_id: int | None, sheet_fields: Mapping[str, str],
                                         images: list[str] | None = None,
                                         rated_by: int | None = None) -> dict[str, object]:
        """Save a sheet's album fields as an Edit Tags save of its image would, so the change shows on the card,
        in Album Details, search and the artist tree (owner, Sandbox1 2026-12-07: "Any tag change should be
        immediately seen in the app, regardless of the format"). The editor shows it at once optimistically.

        A CUE track belongs to the album of the image it plays (`_write_cue_program_revision`), so the image's
        entry takes the fields and the inventory's structural edit moves or renames that album; the sheet's tracks
        follow the image in the same transaction. Work is bounded by the program's images and tracks.

        ``images`` names the images when known (an Undo putting back the fields it changed); without a program only
        the images' album is saved. Returns the images and, per field it changed, the value it held before
        (``sheet_field_values``): nothing changed, nothing saved.

        ``rated_by`` names the account that rated the album in the same Apply: its rating is written last, on the
        album the tracks end in, so an album they join never keeps its own instead.
        """
        from music_app.services.cache import persist_structural_tag_edit_for_config
        from music_app.services.empty_local_album_retirement import retire_vacated_local_albums
        from music_app.services.scan_cache_persistence import SaveTransactionHook, select_scan_cache_adapter

        if images is None:
            with self._connect(self._database_url) as connection:
                images = sorted(str(row["private_path"]) for row in connection.execute(
                    """/* cue_program_images */
                    select distinct media.private_path
                    from library.cue_track_segments s
                    join library.cue_media_sources media on media.id = s.media_source_id
                    where s.program_id = %s""",
                    (program_id,),
                ).fetchall())
        previous = select_scan_cache_adapter(self._config).load_file_entries(set(images))
        updated = {path: _with_sheet_fields(entry, sheet_fields) for path, entry in previous.items()}
        changed = {field for path, entry in updated.items() for field in _SHEET_FIELDS
                   if entry.get(field) != previous[path].get(field)}
        if not changed:
            return {"images": images, "before": {}}
        held = sheet_field_values(previous[min(previous)])
        before = {field: held[field] for field in sheet_fields if field in changed}

        def sheet_tracks_follow_their_image(connection) -> None:
            if program_id is None:
                return
            moves = connection.execute(
                """/* cue_tracks_follow_image_album */
                with moved as (
                  select track.id, track.album_id as from_album_id, image.album_id as to_album_id
                  from library.cue_track_segments segment
                  join library.local_tracks track on track.id = segment.track_id
                  join library.cue_media_sources media on media.id = segment.media_source_id
                  join library.local_track_files file on file.private_path = media.private_path
                  join library.local_tracks image
                    on image.id = file.track_id and image.library_id = track.library_id
                  where segment.program_id = %s and track.album_id is distinct from image.album_id
                )
                update library.local_tracks track set album_id = moved.to_album_id, last_seen_at = now()
                from moved where track.id = moved.id
                returning moved.from_album_id, moved.to_album_id""",
                (program_id,),
            ).fetchall()
            retire_vacated_local_albums(connection, {(row["from_album_id"], row["to_album_id"]) for row in moves})
            for row in rated:
                self._rating_writer(rated_by).write_for_track(connection, row["track_id"], row["rating"])

        rated: list[Mapping[str, object]] = []

        def hold_the_typed_rating(connection) -> None:
            if rated_by is not None and program_id is not None:
                rated.extend(connection.execute(_RATED_TRACK_SQL, (rated_by, program_id)).fetchall())

        persist_structural_tag_edit_for_config(
            self._config,
            changed_paths=set(updated),
            previous_file_entries=previous,
            updated_file_entries=updated,
            changed_field_names=changed,
            before_commit=SaveTransactionHook(hold_the_typed_rating, sheet_tracks_follow_their_image),
        )
        return {"images": images, "before": before}

    def image_sheet_fields(self, images: list[str]) -> dict[str, dict[str, str]]:
        """The album fields each indexed image's album holds now, by path (one keyed read of their scan entries)."""
        from music_app.services.scan_cache_persistence import select_scan_cache_adapter

        entries = select_scan_cache_adapter(self._config).load_file_entries(set(images))
        return {path: sheet_field_values(entry) for path, entry in entries.items()}

    def put_back_sheet_fields(self, *, library_id: int, images: list[str], sheet_fields: Mapping[str, str]) -> None:
        """Save album fields back to the images' album as the write saved them, the sheet's tracks following the
        program that plays the images now (the put-back sheet's, indexed again). A field already back saves nothing."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(
                """/* cue_program_of_images */
                select s.program_id
                from library.cue_media_sources media
                join library.cue_track_segments s on s.media_source_id = media.id
                join library.cue_programs p on p.id = s.program_id
                where media.library_id = %s and media.private_path = any(%s) and p.is_active and p.is_valid
                order by s.program_id desc limit 1""",
                (library_id, list(images)),
            ).fetchone()
        self.save_sheet_fields_to_image_album(program_id=row["program_id"] if row else None,
                                              sheet_fields=sheet_fields, images=list(images))

    def load_editor(self, *, actor: object, cue_segment_ref: object) -> dict[str, object]:
        _account_id, library_id = self._scope(actor)
        can_edit_structure = self._is_owner(actor, library_id)
        identity = self._identity(cue_segment_ref)
        with self._connect(self._database_url) as connection:
            rows = connection.execute(
                """/* cue_editor_tracks */
                select t.track_key as cue_segment_ref, t.title, s.program_id,
                       p.source_kind,
                       p.revision_sha256,
                       coalesce((boundary.payload->>'start_frame')::bigint, s.start_frame) as start_frame,
                       s.end_frame, s.internal_indexes, media.private_path as media_path,
                       metadata.payload->'fields' as metadata_correction,
                       boundary.id is not null as boundary_corrected,
                       metadata.id is not null as metadata_corrected
                from library.local_tracks selected
                join library.cue_track_segments selected_segment on selected_segment.track_id = selected.id
                join library.cue_track_segments s on s.program_id = selected_segment.program_id
                join library.local_tracks t on t.id = s.track_id
                join library.cue_programs p on p.id = s.program_id
                left join library.cue_media_sources media
                  on media.id = s.media_source_id and media.library_id = t.library_id
                left join lateral (
                    select c.id, c.payload from library.cue_corrections c
                    where c.library_id = t.library_id and c.track_id = t.id
                      and c.base_program_id = p.id
                      and c.correction_kind = 'boundary' and c.status = 'active'
                    order by c.updated_at desc, c.id desc limit 1
                ) boundary on true
                left join lateral (
                    select c.id, c.payload from library.cue_corrections c
                    where c.library_id = t.library_id and c.track_id = t.id
                      and c.base_program_id = p.id
                      and c.correction_kind = 'metadata' and c.status = 'active'
                    order by c.updated_at desc, c.id desc limit 1
                ) metadata on true
                where selected.library_id = %s and selected.track_key = %s
                  and p.library_id = selected.library_id and p.is_active and p.is_valid
                order by s.program_ordinal""",
                (library_id, identity),
            ).fetchall()
        if not rows:
            raise CueCorrectionError("CUE track is unavailable.")
        writes_source = (
            rows[0].get("source_kind") == "external"
            and self._write_enabled(library_id)
        )
        can_restore_source = False
        if writes_source:
            from music_app.services.cue_external_writer import (
                CueExternalWriteConflict,
                CueExternalWriteService,
            )

            writer = self._external_writer or CueExternalWriteService(self._config)
            try:
                can_restore_source = writer.has_retained_revision(
                    library_id=library_id,
                    program_id=rows[0]["program_id"],
                )
            except CueExternalWriteConflict:
                pass
        tracks = []
        for row in rows:
            metadata = row.get("metadata_correction")
            metadata = metadata if isinstance(metadata, Mapping) else {}
            track = {
                "cue_segment_ref": row["cue_segment_ref"],
                "title": str(metadata.get("title") or row.get("title") or ""),
                **dict(metadata),
                "cue_boundary_corrected": bool(row.get("boundary_corrected")),
                "cue_metadata_corrected": bool(row.get("metadata_corrected")),
            }
            if can_edit_structure:
                track["cue_structure"] = {
                    "base_revision_sha256": row["revision_sha256"],
                    "start_frame": row["start_frame"],
                    "end_frame": row["end_frame"],
                    "internal_indexes": row.get("internal_indexes") or [],
                    # The name of the image file this track plays. Its raw path would leave this response as an
                    # opaque track reference (the track-reference boundary), useless as a label.
                    "media_file_name": re.split(r"[\\/]", str(row.get("media_path") or ""))[-1],
                }
            tracks.append(track)
        return {
            "base_revision_sha256": rows[0]["revision_sha256"],
            "can_edit_structure": can_edit_structure,
            "can_restore_source": can_restore_source,
            "writes_source": writes_source,
            "tracks": tracks,
        }

    def apply(self, *, actor: object, payload: object) -> dict[str, object]:
        if not isinstance(payload, Mapping):
            raise CueCorrectionError("Invalid CUE correction.")
        kind = str(payload.get("kind") or "")
        if kind not in {"boundary", "metadata"}:
            raise CueCorrectionError("Invalid CUE correction kind.")
        account_id, library_id = self._scope(actor, owner=kind == "boundary")
        identity = self._identity(payload.get("cue_segment_ref"))
        revision = str(payload.get("base_revision_sha256") or "")
        if len(revision) != 64 or any(character not in "0123456789abcdef" for character in revision):
            raise CueCorrectionError("Invalid CUE revision.")

        sheet_fields: dict[str, str] = {}
        # Edit Tags' Album Rating is this account's own app rating: never a correction, a sheet's or a file's.
        rates = kind == "metadata" and "album_rating" in payload
        if rates:
            from music_app.services.edit_tags_album_rating import parse_album_rating

            try:
                rating = parse_album_rating(payload["album_rating"])
            except ValueError as error:
                raise CueCorrectionError(str(error)) from error
        with self._connect(self._database_url) as connection:
            target = self._target(
                connection,
                library_id=library_id,
                cue_segment_ref=identity,
            )
            if revision != target["revision_sha256"]:
                raise CueCorrectionError("The CUE program changed. Reload before applying.")
            if kind == "boundary":
                start_frame = payload.get("start_frame")
                if type(start_frame) is not int or start_frame < 0:
                    raise CueCorrectionError("Invalid CUE start time.")
                corrections = [
                    (move["track_id"], {"start_frame": move["start_frame"],
                                        "source_start_frame": move["source_start_frame"]})
                    for move in self._boundary_moves(
                        connection, library_id=library_id, target=target, start_frame=start_frame,
                    )
                ]
            else:
                fields = payload.get("fields")
                if (
                    not isinstance(fields, Mapping)
                    or not (fields or rates)
                    or not set(fields).issubset(EDITABLE_METADATA_FIELDS)
                    or any(not isinstance(value, str) or len(value) > 4096 for value in fields.values())
                ):
                    raise CueCorrectionError("Invalid CUE metadata correction.")
                sheet_fields = {field: fields[field] for field in _SHEET_FIELDS if field in fields}
                corrections = self._metadata_corrections(
                    connection, library_id=library_id, program_id=target["program_id"],
                    fields_by_track={target["track_id"]: dict(fields)}, sheet_fields=sheet_fields,
                ) if fields else []

            correction_id = None
            for track_id, correction_payload in corrections:
                stored = self._store_correction(
                    connection, library_id=library_id, account_id=account_id, program_id=target["program_id"],
                    track_id=track_id, kind=kind, payload=correction_payload)
                if track_id == target["track_id"]:
                    correction_id = stored
            if rates:
                try:
                    self._rating_writer(account_id).write_for_track(connection, target["track_id"], rating)
                except psycopg.Error as error:  # the corrections above are rolled back with it
                    _LOGGER.warning("Album rating save failed: %s", type(error).__name__)
                    raise CueCorrectionError("The album rating could not be saved. Try again.") from error
        result = {"ok": True, "correction_id": correction_id}
        if sheet_fields:
            _SHEET_FIELDS_EXECUTOR.submit(
                save_sheet_fields_in_background, self, program_id=target["program_id"], sheet_fields=sheet_fields,
                **({"rated_by": account_id} if rates else {}),
            )
        if corrections and self._write_enabled(library_id) and payload.get("write_source") is not False:
            from music_app.services.cue_external_writer import (
                CueExternalWriteConflict,
                CueExternalWriteService,
            )

            writer = self._external_writer or CueExternalWriteService(self._config)
            try:
                write_result = writer.write_program(
                    library_id=library_id,
                    program_id=target["program_id"],
                )
            except CueExternalWriteConflict as error:
                raise CueCorrectionError(str(error)) from error
            result.update({
                key: write_result[key]
                for key in ("written_to_tags", "write_reason", "program_id")
                if key in write_result
            })
        return result

    def restore(
        self,
        *,
        actor: object,
        cue_segment_ref: object,
        kind: object,
    ) -> dict[str, object]:
        correction_kind = str(kind or "")
        if correction_kind not in {"boundary", "metadata", "source"}:
            raise CueCorrectionError("Invalid CUE correction kind.")
        _account_id, library_id = self._scope(actor, owner=correction_kind == "boundary")
        identity = self._identity(cue_segment_ref)
        if correction_kind == "source":
            if not self._write_enabled(library_id):
                raise CueCorrectionError("Write in tags is disabled for this library.")
            with self._connect(self._database_url) as connection:
                target = self._target(
                    connection,
                    library_id=library_id,
                    cue_segment_ref=identity,
                )
            from music_app.services.cue_external_writer import (
                CueExternalWriteConflict,
                CueExternalWriteService,
            )

            writer = self._external_writer or CueExternalWriteService(self._config)
            try:
                restore_result = writer.restore_program(
                    library_id=library_id,
                    program_id=target["program_id"],
                )
            except CueExternalWriteConflict as error:
                raise CueCorrectionError(str(error)) from error
            return {
                "ok": True,
                **{
                    key: restore_result[key]
                    for key in ("restored_source", "restore_reason", "program_id")
                    if key in restore_result
                },
            }
        with self._connect(self._database_url) as connection:
            if correction_kind == "boundary":
                target = self._target(connection, library_id=library_id, cue_segment_ref=identity)
                self._check_restore(connection, library_id=library_id, target=target)
            row = connection.execute(
                """/* cue_restore_correction */
                update library.cue_corrections c
                set status = 'restored', restored_at = now(), updated_at = now()
                from library.local_tracks t
                where c.library_id = %s
                  and c.correction_kind = %s and c.status = 'active'
                  and t.id = c.track_id and t.library_id = c.library_id
                  and t.track_key = %s
                returning c.id""",
                (library_id, correction_kind, identity),
            ).fetchone()
        return {"ok": True, "restored": row is not None}
