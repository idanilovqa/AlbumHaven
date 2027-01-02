from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from functools import cache
from pathlib import Path, PureWindowsPath
import uuid

from music_app.services.held_tags import HeldTags, editable_values, put_back_held_tags
from music_app.services.metadata import EASY_TAG_NAMES
from music_app.services.tag_edit_left_alone import (
    ANOTHER_FILE_IN_ITS_PLACE, MAYBE_ANOTHER_FILE, reason_left_alone, write_began,
)


_UNFINISHED_STATUSES = frozenset({"prepared", "files_verified", "recovery_failed"})


def reconcile_tag_edit_intents(
    intents: list[dict[str, object]],
    *,
    read_physical_values: Callable[[str, set[str]], dict[str, str]],
    restore_physical_values: Callable[[str, dict[str, str]], None],
    persist_resolution: Callable[..., None],
    mark_recovery_failed: Callable[[str, object], None],
    resolve_path: Callable[[str], Path] = Path,
    leave_files_alone: Callable[[dict[str, object], dict[str, str]], None] | None = None,
    files_saved_since: Callable[[str], dict[str, bool]] = lambda _intent_id: {},
) -> dict[str, int]:
    """Resolve unfinished intents from real files without trusting UI state. A file that a later save took up
    never gets this record's old tags back, not even where both saves asked for the same value; where that save
    wrote the file whole, this record's own write no longer counts as broken off."""
    summary = {
        "completed": 0,
        "rolled_back": 0,
        "reconciled_external": 0,
        "failed": 0,
    }
    for intent in intents:
        status = str(intent.get("status") or "").strip().casefold()
        if status not in _UNFINISHED_STATUSES:
            continue
        intent_id = str(intent.get("id") or "").strip()
        try:
            changes = _normalized_changes(intent.get("changes"))
            observed: dict[str, dict[str, str]] = {}
            field_states: list[str] = []
            states_by_path: dict[str, set[str]] = {}
            left_alone: dict[str, str] = {}
            saved_since = cache(lambda intent_id=intent_id: files_saved_since(intent_id))  # read once, if at all
            for change in changes:
                if change["left_alone"]:
                    left_alone[change["path"]] = change["left_alone"]
                    continue
                path = change["path"]
                old_values = change["old_values"]
                requested_values = change["requested_values"]
                physical_fields = set(requested_values).difference(
                    {"exception_type", "custom_collection_name"}
                )
                began = bool(physical_fields) and write_began(change, status, resolve_path(path))
                try:
                    actual_values = (
                        {
                            field: _text(value)
                            for field, value in read_physical_values(
                                path,
                                physical_fields,
                            ).items()
                        }
                        if physical_fields
                        else {}
                    )
                except Exception as exc:
                    if not began or _file_not_opened(exc):
                        raise
                    left_alone[path] = reason_left_alone(path, ())
                    continue
                if set(actual_values) != physical_fields:
                    missing = sorted(physical_fields.difference(actual_values))
                    raise RuntimeError(
                        f"Physical tag read omitted fields for {path}: {', '.join(missing)}"
                    )
                observed[path] = actual_values
                for field in physical_fields:
                    actual = actual_values[field]
                    old = _text(old_values[field])
                    requested = _text(requested_values[field])
                    if actual == requested:
                        field_states.append("requested")
                    elif actual == old:
                        field_states.append("old")
                    else:
                        field_states.append("external")
                    states_by_path.setdefault(path, set()).add(field_states[-1])
                reason = reason_left_alone(path, states_by_path[path]) if began else None
                if reason and not saved_since().get(path):
                    left_alone[path] = reason

            if left_alone:
                # The save failed as a whole: its other files get their old tags back, and the record stays open.
                old_values = _physical_values(changes, "old_values")
                put_back = [path for path, states in states_by_path.items()
                            if path not in left_alone and "requested" in states and "external" not in states]
                for path in put_back:
                    if path not in saved_since():
                        restore_physical_values(path, old_values[path])
                leave_files_alone(intent, left_alone)
                summary["left_alone"] = summary.get("left_alone", 0) + 1
                continue

            if "external" in field_states:
                resolution_status = "reconciled_external"
                resolved_values = observed
                exception_source = "old_values"
                last_error = (
                    "External tag values were detected during startup recovery; "
                    "Postgres was reconciled to the real files."
                )
            elif field_states and all(state == "old" for state in field_states):
                resolution_status = "rolled_back"
                resolved_values = _physical_values(changes, "old_values")
                exception_source = "old_values"
                last_error = None
            elif not field_states or all(
                state == "requested" for state in field_states
            ):
                resolution_status = "completed"
                resolved_values = _physical_values(changes, "requested_values")
                exception_source = "requested_values"
                last_error = None
            elif _is_partial_save(changes, states_by_path):
                # EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): some files hold the edit and the others their old
                # values, in an edit that keeps every track in its album: the save the owner accepts as partial.
                resolution_status = "completed"
                resolved_values = {
                    change["path"]: _physical_values([change], (
                        "requested_values" if states_by_path[change["path"]] == {"requested"} else "old_values"
                    ))[change["path"]]
                    for change in changes
                }
                exception_source = "old_values"
                last_error = None
            elif any("requested" in states_by_path.get(path, ()) for path in saved_since()):
                resolution_status = "reconciled_external"
                resolved_values = observed
                exception_source = "old_values"
                last_error = "A later save took up a file of this tag edit; its files stay as they are."
            else:
                resolution_status = "rolled_back"
                resolved_values = _physical_values(changes, "old_values")
                exception_source = "old_values"
                last_error = None
                for path, values in resolved_values.items():
                    restore_physical_values(path, values)

            exception_updates = {
                change["path"]: _app_owned_override(change[exception_source])
                for change in changes
                if any(
                    field in change[exception_source]
                    for field in ("exception_type", "custom_collection_name")
                )
            }
            persist_resolution(
                intent=intent,
                resolved_values=resolved_values,
                exception_updates=exception_updates,
                status=resolution_status,
                last_error=last_error,
            )
            summary[resolution_status] += 1
        except Exception as exc:
            mark_recovery_failed(intent_id, exc)
            summary["failed"] += 1
    return summary


def _newer_exception(
    change: Mapping[str, object], *current: Mapping[str, object] | None,
) -> dict[str, str] | None:
    """The file's exception where it is neither the one the save found nor the one it asked for: chosen since."""
    from music_app.services.metadata import normalize_exception_value

    def values(source: Mapping[str, object]) -> dict[str, str]:
        return {field: _text(normalize_exception_value(source.get(field)) if field == "exception_type"
                             else source.get(field))
                for field in ("exception_type", "custom_collection_name") if field in change["requested_values"]}

    known = (values(change["old_values"]), values(change["requested_values"]))
    return next((held for held in map(values, filter(None, current)) if held not in known), None)


def _file_not_opened(error: BaseException) -> bool:
    """The file is held, away or refused: nothing is known about what it contains."""
    from music_app.services.edit_workflows import _error_chain

    return any(isinstance(cause, OSError) for cause in _error_chain(error))


def _is_partial_save(changes: list[dict[str, object]], states_by_path: dict[str, set[str]]) -> bool:
    """Each file wholly edited or wholly old, and no field that places a track in its album."""
    from music_app.services.edit_workflows import ALBUM_IDENTITY_EDIT_FIELDS

    return (
        all(len(states) == 1 for states in states_by_path.values())
        and not any(ALBUM_IDENTITY_EDIT_FIELDS.intersection(change["requested_values"]) for change in changes)
    )


def _normalized_changes(raw_changes: object) -> list[dict[str, object]]:
    if not isinstance(raw_changes, list) or not raw_changes:
        raise ValueError("Tag edit recovery requires recorded changes.")
    changes: list[dict[str, object]] = []
    for raw_change in raw_changes:
        if not isinstance(raw_change, Mapping):
            raise ValueError("Tag edit recovery change is malformed.")
        path = _text(raw_change.get("path"))
        old_values = raw_change.get("old_values")
        requested_values = raw_change.get("requested_values")
        if (
            not path
            or not isinstance(old_values, Mapping)
            or not isinstance(requested_values, Mapping)
            or set(old_values) != set(requested_values)
        ):
            raise ValueError("Tag edit recovery values are incomplete.")
        # A save journaled before ratings moved into the app may name the rating tag: recovery never writes it.
        old_values = {str(key): value for key, value in old_values.items() if key != "album_rating"}
        # Records from before saves kept the files' own tags have only the library's reading of them.
        held_tags = raw_change.get("held_tags")
        if isinstance(held_tags, Mapping):
            held_tags = {name: values for name, values in held_tags.items() if name in EASY_TAG_NAMES.values()}
            old_values = {**old_values, **editable_values(held_tags, old_values)}
        changes.append(
            {
                "path": path,
                "held_tags": held_tags,
                "old_values": {key: _text(value) for key, value in old_values.items()},
                "requested_values": {
                    str(key): _text(value)
                    for key, value in requested_values.items()
                    if key != "album_rating"
                },
                "file_before": raw_change.get("file_before"),
                "file_number": raw_change.get("file_number"),
                "left_alone": _text(raw_change.get("left_alone")),
            }
        )
    return changes


def _physical_values(
    changes: list[dict[str, object]],
    value_key: str,
) -> dict[str, dict[str, str]]:
    return {
        str(change["path"]): {
            field: _text(value)
            for field, value in dict(change[value_key]).items()
            if field not in {"exception_type", "custom_collection_name"}
        }
        for change in changes
    }


def _text(value: object) -> str:
    return str(value or "").strip()


def _app_owned_override(values: dict[str, object]) -> object:
    exception_type = _text(values.get("exception_type"))
    if "custom_collection_name" not in values:
        return exception_type
    return {
        "exception_type": exception_type,
        "custom_collection_name": _text(values.get("custom_collection_name")),
    }


def reconcile_unfinished_tag_edit_intents_on_startup(runtime: object) -> dict[str, int]:
    """Recover only journals whose owning writer session has released its lease."""
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.tag_edit_catch_up import wait_for_the_library
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    config = getattr(runtime, "config")
    repository = PostgresTagEditIntentRepository(config)
    root_identity = library_root_cache_identity(config)
    summary = {"completed": 0, "rolled_back": 0, "reconciled_external": 0, "failed": 0}
    # No whole-projection readiness or preparation here (case 56): each edit is saved through the keyed
    # tag-save path, which journals its albums for the relation owner.
    for candidate in repository.load_unfinished_intents(
        library_root_identity=root_identity
    ):
        with repository.claim_unfinished_intent(
            str(candidate["id"]), library_root_identity=root_identity,
        ) as claimed:
            if claimed is None:
                continue
            result = _reconcile_claimed_tag_edit_intent(runtime, repository, claimed, at_start=True)
            if result.get("waiting"):
                wait_for_the_library(config, str(candidate["id"]))
            for key, count in result.items():
                summary[key] = summary.get(key, 0) + count
    return summary


def _reconcile_claimed_tag_edit_intent(runtime, repository, claimed_intent, *, at_start=False):
    from music_app.services.cache import persist_structural_tag_edit_for_config
    from music_app.services.scan_cache_persistence import TARGETED_TAG_EDIT_FIELDS, select_scan_cache_adapter
    from music_app.services.library_roots import iter_library_root_paths, resolve_media_path_within_roots
    from music_app.services.metadata import (
        apply_text_repairs_to_file,
        read_editable_tag_values,
        read_metadata_for_file,
    )

    config = getattr(runtime, "config")
    logger = getattr(runtime, "logger")
    root_paths = iter_library_root_paths(config)

    def resolve_recovery_path(raw_path: str) -> Path:
        resolved = resolve_media_path_within_roots(raw_path, root_paths)
        if resolved is None:
            raise RuntimeError(
                "Tag edit recovery path is not one configured existing media file: "
                f"{raw_path}"
            )
        return resolved

    resolved_recovery_paths: dict[str, Path] = {}
    recoverable_intents: list[dict[str, object]] = []
    file_cache: dict[str, dict[str, object]] = {}
    preflight_failures = 0
    # EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): a partial save stopped before its record dropped the files it
    # could not save. A recorded file that is missing from disk, inside the configured roots, held no edit: it
    # leaves the record, and recovery completes the files that are there.
    unsaved_paths: list[str] = []
    try:
        changes = _normalized_changes(claimed_intent.get("changes"))
    except Exception:
        changes = []
    # Where the file's library folder is not there (an unplugged drive), a missing file says nothing.
    written = any(change["file_before"] or change["left_alone"] for change in changes)
    away_roots = [root for root in root_paths if not root.is_dir()] if written else []
    for change in changes:
        raw_path = str(change["path"])
        if (change["file_before"] or change["left_alone"]) and any(
            Path(raw_path).is_relative_to(root) for root in away_roots
        ):
            continue
        if resolve_media_path_within_roots(raw_path, root_paths, require_file=False, require_exists=False) is None:
            continue
        if (found := resolve_media_path_within_roots(raw_path, root_paths)) is not None:
            resolved_recovery_paths[raw_path] = found
        else:
            unsaved_paths.append(raw_path)
    if _songs_may_have_moved(changes, resolved_recovery_paths, set(unsaved_paths), repository, at_start=at_start):
        # The record takes the songs' new paths when the library finds them (moved_track_files), and is settled then.
        logger.info("Tag edit recovery waits for the library to find %s moved file(s)", len(changes))
        if claimed_intent.get("status") != "recovery_failed":
            # Its page shows the edit until the save has an answer, and this can take until the next start.
            repository.mark_recovery_failed(
                str(claimed_intent["id"]), "None of its files is at its place. The library may still find them elsewhere.")
        return {"completed": 0, "rolled_back": 0, "reconciled_external": 0, "failed": 0, "waiting": 1}
    # A file renamed since the save lies elsewhere, and its path holds another song: that one is never written.
    replaced = _paths_holding_another_song(
        changes, resolved_recovery_paths, select_scan_cache_adapter(config), logger,
    )
    if replaced:
        _name_files_left_alone(config, replaced, {})
        unsaved_paths.extend(replaced)
    if unsaved_paths and len(unsaved_paths) == len(changes):
        # The record keeps its files: one without any is not a record the database takes.
        repository.mark_terminal(
            str(claimed_intent.get("id") or "").strip(),
            status="rolled_back",
            last_error="Every file of this tag edit is missing or has another file in its place.",
        )
        return {"completed": 0, "rolled_back": 1, "reconciled_external": 0, "failed": 0}
    # The record drops them in the statement that finishes it.
    narrowing = {"unsaved_paths": unsaved_paths} if unsaved_paths else {}
    if unsaved_paths:
        claimed_intent = {
            **claimed_intent,
            "changes": [change for change in claimed_intent["changes"] if change["path"] not in unsaved_paths],
        }
    for intent in [claimed_intent]:
        intent_id = str(intent.get("id") or "").strip()
        try:
            for change in _normalized_changes(intent.get("changes")):
                raw_path = str(change["path"])
                if raw_path not in resolved_recovery_paths:
                    resolved_recovery_paths[raw_path] = resolve_recovery_path(raw_path)
            recorded_paths = {str(change["path"]) for change in intent["changes"]}
            file_cache = select_scan_cache_adapter(config).load_file_entries(recorded_paths)
            if any(path not in file_cache for path in recorded_paths):
                raise RuntimeError("Postgres inventory is missing a selected tag edit recovery file.")
        except Exception as exc:
            repository.mark_recovery_failed(intent_id, exc, **narrowing)
            preflight_failures += 1
            continue
        recoverable_intents.append(intent)

    def mark_recovery_failed(intent_id: str, error: object) -> None:
        logger.error(
            "Tag edit recovery failed intent_id=%s",
            intent_id,
            exc_info=(type(error), error, getattr(error, "__traceback__", None)),
        )
        repository.mark_recovery_failed(intent_id, error, **narrowing)

    def persist_resolution(
        *,
        intent: dict[str, object],
        resolved_values: dict[str, dict[str, str]],
        exception_updates: dict[str, object],
        status: str,
        last_error: str | None,
    ) -> None:
        intent_id = _text(intent.get("id"))
        changed_entries: dict[str, dict[str, object]] = {}
        recorded_changes = _normalized_changes(intent.get("changes"))
        exceptions_since = repository.exceptions_set_since(intent_id) if exception_updates else {}
        for change in recorded_changes:
            path = str(change["path"])
            baseline_entry = file_cache.get(path)
            if not isinstance(baseline_entry, dict):
                raise RuntimeError(
                    "Postgres inventory has no track for recovery path "
                    f"{path}; loaded_entries={len(file_cache)}"
                )
            physical_values = resolved_values.get(path, {})
            if physical_values:
                refreshed_entry = read_metadata_for_file(
                    resolved_recovery_paths[path]
                )
                resolved_entry = {**baseline_entry, **refreshed_entry}
            else:
                resolved_entry = dict(baseline_entry)
            if path in exception_updates and (
                newer := _newer_exception(change, exceptions_since.get(path), baseline_entry)
            ) is not None:
                del exception_updates[path]
                resolved_entry.update({field: value or None for field, value in newer.items()})
            elif path in exception_updates:
                override = exception_updates[path]
                if isinstance(override, dict):
                    resolved_entry["exception_type"] = override.get("exception_type") or None
                    resolved_entry["custom_collection_name"] = (
                        override.get("custom_collection_name") or None
                    )
                else:
                    resolved_entry["exception_type"] = override or None
                    resolved_entry["custom_collection_name"] = None
            # Owner rule (2026-11-29): the file's non-empty Album tag makes the track that album's; an
            # exception recorded beside it is cleared, so the two never coexist after recovery.
            if _text(resolved_entry.get("album")) and _text(resolved_entry.get("exception_type")):
                resolved_entry["exception_type"] = None
                resolved_entry["custom_collection_name"] = None
                exception_updates[path] = (
                    {"exception_type": "", "custom_collection_name": ""}
                    if isinstance(exception_updates.get(path), dict) else ""
                )
            changed_entries[path] = resolved_entry

        repository_hook = lambda connection: repository.complete_in_transaction(
            connection,
            intent_id,
            exception_updates=exception_updates,
            status=status,
            last_error=last_error,
            **narrowing,
        )
        persist_structural_tag_edit_for_config(
            config,
            changed_paths=set(changed_entries),
            previous_file_entries=file_cache,
            updated_file_entries=changed_entries,
            changed_field_names=(
                {field for change in recorded_changes for field in change["requested_values"]}
                | {field for path, entry in changed_entries.items() for field in TARGETED_TAG_EDIT_FIELDS
                   if _text(file_cache[path].get(field)) != _text(entry.get(field))}
            ),
            before_commit=repository_hook,
            # The live tag save's keyed path: after the commit, the journaled albums go to the relation
            # owner (persist_structural_tag_edit queues it; it returns quietly while relations are not ready).
            rebuild_relation_projection=False,
        )

    def leave_files_alone(intent: dict[str, object], reasons: dict[str, str]) -> None:
        recorded = {str(change["path"]): change for change in intent["changes"]}
        new = {path: reason for path, reason in reasons.items() if not recorded[path].get("left_alone")}
        if new:  # An earlier start, or the save itself, has named the others.
            # Named first: a stop in between names them twice rather than never.
            _name_files_left_alone(config, new, file_cache[min(new)])
        if new or len(recorded) > len(reasons):
            # The other files are settled: kept in the record, a later save of theirs would be put back too.
            repository.leave_files_alone(_text(intent.get("id")), reasons)

    # By path alone: this call settles one record, which names a file once. Another record of the same file is
    # settled by a call of its own, and a tag that no longer has that record's value stays.
    held_by_path = {
        change["path"]: HeldTags(dict(change["held_tags"]), change["requested_values"])
        for intent in recoverable_intents
        for change in _normalized_changes(intent["changes"])
        if isinstance(change["held_tags"], Mapping)
    }

    def restore_physical_values(path: str, values: dict[str, str]) -> None:
        if path in held_by_path:
            put_back_held_tags(resolved_recovery_paths[path], held_by_path[path])
        else:
            apply_text_repairs_to_file(resolved_recovery_paths[path], values)

    summary = reconcile_tag_edit_intents(
        recoverable_intents,
        read_physical_values=lambda path, fields: read_editable_tag_values(
            resolved_recovery_paths[path],
            fields,
        ),
        restore_physical_values=restore_physical_values,
        persist_resolution=persist_resolution,
        mark_recovery_failed=mark_recovery_failed,
        resolve_path=resolved_recovery_paths.__getitem__,
        leave_files_alone=leave_files_alone,
        files_saved_since=repository.files_saved_since,
    )
    summary["failed"] += preflight_failures
    logger.info(
        "Tag edit recovery completed completed=%s rolled_back=%s external=%s failed=%s left_alone=%s",
        summary["completed"],
        summary["rolled_back"],
        summary["reconciled_external"],
        summary["failed"],
        summary.get("left_alone", 0),
    )
    return summary


def _songs_may_have_moved(
    changes: list[dict[str, object]], files: Mapping[str, Path], missing: set[str], repository: object, *, at_start: bool,
) -> bool:
    """None of the record's files is at its place, and the library does not know yet what became of one of them: it
    still holds that file there. Once it has missed one, the file may still be found elsewhere until the next start.
    A record with a file at its place is settled now: a later save of that file must not be put back."""
    from music_app.services.edited_songs import file_number
    from music_app.services.storage_devices import file_identity

    numbers: dict[str, str] = {}
    for change in changes:
        path = str(change["path"])
        if not change["file_number"]:
            return False
        if path not in missing:
            try:
                number = file_number(file_identity(files[path], files[path].stat()))
            except (KeyError, OSError):
                return False  # Its folder is away, or it cannot be reached: the recovery reports it.
            if not number or number == change["file_number"]:
                return False
        numbers[path] = str(change["file_number"])
    return bool(numbers) and bool(repository.files_known_at(numbers, also_missed=not at_start))


def _paths_holding_another_song(
    changes: list[dict[str, object]], files: Mapping[str, Path], adapter: object, logger: object,
) -> dict[str, str]:
    """The recorded paths where another file lies than the one the save was made for, or may lie, with the reason.
    `files`: the recorded paths with a file on disk."""
    from music_app.services.edited_songs import file_number, same_length
    from music_app.services.metadata import read_metadata_for_file
    from music_app.services.storage_devices import file_identity

    replaced: dict[str, str] = {}
    unnumbered: dict[str, Path] = {}
    for change in changes:
        path = str(change["path"])
        if (found := files.get(path)) is None:
            continue
        try:
            number = file_number(file_identity(found, found.stat()))
        except OSError:
            continue  # The recovery itself reports a file it cannot reach.
        if change["file_number"] and number:
            if number != change["file_number"]:
                replaced[path] = ANOTHER_FILE_IN_ITS_PLACE
        elif not change["left_alone"] and set(change["requested_values"]).difference(
            {"exception_type", "custom_collection_name"}
        ):
            unnumbered[path] = found
    if unnumbered:
        # A record from before saves kept the number, or a drive without numbers: the song's length must fit.
        logger.info("Tag edit recovery compares %s files by length: their record has no file number", len(unnumbered))
        entries = adapter.load_file_entries(set(unnumbered))
        for path, found in unnumbered.items():
            if path not in entries:
                continue
            try:
                current = read_metadata_for_file(found)
            except Exception:
                continue  # As above: the recovery reads it next and reports it.
            if not same_length(entries[path], current):
                replaced[path] = MAYBE_ANOTHER_FILE
    return replaced


def _name_files_left_alone(config: object, reasons: Mapping[str, str], entry: Mapping[str, object]) -> None:
    from music_app.services import log_history

    names = {path: PureWindowsPath(path).name for path in sorted(reasons)}
    log_history.append_log_history(config, {
        "id": uuid.uuid4().hex,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": "Tag edit failed",
        "artist": _text(entry.get("album_artist")),
        "album": _text(entry.get("album")),
        "file_count": len(names),
        "file_names": list(names.values()),
        "failed_files": [{"name": name, "reason": reasons[path]} for path, name in names.items()],
    }, scope=log_history.resolve_media_host_history_scope(config))
