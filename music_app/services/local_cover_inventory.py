from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import threading
import time

from psycopg.types.json import Jsonb

from music_app.services.postgres_connections import pooled_connection, session_connection


_LIBRARY = """select libraries.id from library.libraries as libraries
join app.bootstrap_owners as owners on owners.account_id = libraries.owner_account_id
where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
and libraries.library_kind = 'local' limit 1"""
# Names one publish of one listing: its time, which two folders' listings do not share as their revisions do.
_VERSION = "(extract(epoch from updated_at) * 1000000)::bigint::text"


# A listing published before images carried a picture signature (an unreadable image's is null, which counts).
_UNSIGNED = """exists(select 1 from jsonb_array_elements(candidates) as listed
    where not listed ? 'picture_signature')"""

_STORAGE_UNAVAILABLE = "Local artwork storage is unavailable. Checking again shortly."
_RETRY_SECONDS = 30
_SIGNATURE_BACKFILL_BATCH = 100  # folders per signature backfill batch, well below the 512 finish marks kept
_UNRESOLVED_FOLDER_RETRY_SECONDS = 3600
_FULL_RESCAN = "full rescan"  # an invalidation retry's kind; any other retry's key starts with its paths
# File times are coarse (2 s on FAT), so a scan's check reaches this far behind the last one's start.
_SCAN_CHECK_OVERLAP_SECONDS = 2.0


def root_key(root: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(root)))


def _below(folder):
    return folder.rstrip(os.sep) + os.sep


def _at_or_above_a_root(folder, roots):
    return any(folder == root or root.startswith(_below(folder)) for root in roots)


def _strictly_below_a_root(folder, roots):
    """As strings, without the filesystem: below a configured root and not at or above any of them."""
    return any(folder.startswith(_below(root)) for root in roots) and not _at_or_above_a_root(folder, roots)


def local_inventory_root_for_tracks(config, track_paths):
    """Read-only discovery folder for an album the strict cover-write resolver declines.

    Albums spread over several folders (disc folders with free-form names, or copies in two
    places) still have local art. Disc folders of one album share their album folder when it holds
    only that album; otherwise the folder holding most of the tracks is used. Never a library root
    or anything above one.
    Returns None when no track file exists (storage really is unavailable) or no folder fits."""
    from collections import Counter

    from music_app.services.cover_workflow import holds_only_album_tracks
    from music_app.services.library_roots import configured_library_root_paths_snapshot

    # The live config, as the repository reads it: a copy would reload the roots on every call.
    roots = [root_key(root) for root in configured_library_root_paths_snapshot(config)]
    folders = Counter(Path(root_key(path)).parent for path in track_paths if Path(path).is_file())
    if not folders:
        return None

    def below_a_root(folder):
        return _strictly_below_a_root(str(folder), roots)

    parents = {folder.parent for folder in folders}
    shared = next(iter(parents))
    # Owner (12-07): a shared folder that also holds other albums is theirs too, never this album's folder.
    if len(folders) > 1 and len(parents) == 1 and below_a_root(shared) and holds_only_album_tracks(
        shared, [root_key(path) for path in track_paths], config,
    ):
        return shared
    folder = min(folders, key=lambda candidate: (-folders[candidate], str(candidate)))
    return folder if below_a_root(folder) else None


def watch_request_relocates_tracks(request, image_extensions):
    """Whether a watcher batch can change which folder an album's art is in.

    BUGFIX-19 (owner): a rewritten track (tags or embedded art after a save) stays in its folder, so
    it keeps its album's known art folder; only removed or moved tracks, or removed folders, change it."""
    relocated = [*request.deleted_paths, *(path for move in request.moves for path in (move.source, move.destination))]
    return bool(request.deleted_subtrees) or any(
        Path(path).suffix.lower() not in image_extensions for path in relocated
    )


def local_inventory_tracks_exist(track_paths):
    return any(Path(path).is_file() for path in track_paths)


def context_key(paths):
    return hashlib.sha256(json.dumps(sorted({root_key(path) for path in paths})).encode()).hexdigest()


def _prefix_range(folders):
    """The "C"-order range of every path below each folder: what migration 0292 indexes."""
    prefixes = sorted(_below(folder) for folder in folders)
    return prefixes, [prefix[:-1] + chr(ord(prefix[-1]) + 1) for prefix in prefixes]


class LocalCoverScanCheck:
    """What one library scan saw change in the album art folders, per library root.

    Known limit: an image overwritten in place with its old modification time is not seen."""

    def __init__(self, started_at, checked_at, *, full_rescan=False):
        """``checked_at`` is None when it could not be read: tracks alone are checked and no time advances."""
        self._started_at = started_at
        self._times_unknown = checked_at is None and not full_rescan
        self._checked_at = {} if full_rescan else dict(checked_at or {})
        self._full_rescan = full_rescan
        self._changed = set()

    def changed_since(self, root_id):
        """When to look for changed folders and images from; None looks at track changes only."""
        checked_at = self._checked_at.get(root_id)
        return None if checked_at is None else float(checked_at) - _SCAN_CHECK_OVERLAP_SECONDS

    def note(self, path, root, since, read_stat):
        from music_app.services.generated_preview_storage import is_generated_cover_artifact, is_managed_preview_path

        try:
            if read_stat().st_mtime < since:
                return
        except OSError:
            return  # removed during the walk: its folder's own time records that
        if not is_managed_preview_path(path) and not is_generated_cover_artifact(Path(path), root):
            self._changed.add(str(path))

    def apply(self, worker, *, previous, scanned, readable_root_ids):
        """Invalidate what changed; return each readable root's new check time, or none to check again.

        An empty previous cache says nothing about which tracks changed, so it never means all of them."""
        if not self._full_rescan:
            changed, removed = set(self._changed), []
            for path, entry in previous.items():
                current = scanned.get(path)
                if current is None:
                    if entry.get("library_root_id") in readable_root_ids:
                        removed.append(path)
                elif (entry.get("mtime"), entry.get("size")) != (current.get("mtime"), current.get("size")):
                    changed.add(path)
            if previous:
                changed.update(path for path in scanned if path not in previous)
            marked = not changed or worker.invalidate_or_retry(sorted(changed))
            if removed:
                # Always attempted: the next scan's previous cache no longer holds a removed track.
                marked = worker.invalidate_or_retry(removed, context_changed=True) and marked
            if not marked or self._times_unknown:
                return {}
        return {root_id: self._started_at for root_id in readable_root_ids}


class _WorkQueue:
    """The keys this process was given: by an open, or by a change the watcher, a scan or a root change found.

    Never a stored backlog: after a restart that waits for its album to be opened."""

    def __init__(self):
        self._lock = threading.Lock()
        self._opened = {}
        self._changed = {}
        self._taken_was_opened = False

    def add(self, keys, *, foreground=False, delay=0.0):
        due = time.monotonic() + delay
        with self._lock:
            for key in keys:
                queued = min(due, self._opened.get(key, due), self._changed.get(key, due))
                if foreground or key in self._opened:
                    self._changed.pop(key, None)
                    self._opened[key] = queued
                else:
                    self._changed[key] = queued

    def _due(self, background):
        now = time.monotonic()
        for pending in (self._opened, self._changed) if background else (self._opened,):
            for key, due in pending.items():
                if due <= now:
                    return pending, key
        return None, None

    def waiting(self, *, background):
        with self._lock:
            return self._due(background)[1] is not None

    def depth(self):
        """How many keys an open and a change are each waiting on, for a request's diagnostics."""
        with self._lock:
            return len(self._opened), len(self._changed)

    def take(self, *, background):
        with self._lock:
            pending, key = self._due(background)
            if key is not None:
                del pending[key]
            self._taken_was_opened = pending is self._opened
            return key

    @property
    def taken_was_opened(self):
        """Whether the key just taken was asked for by an open, which a stored row's flag never says."""
        return self._taken_was_opened

    def put_back(self, key, *, delay=0.0):
        """The key just taken is not done: it waits its delay where it was."""
        self.add([key], foreground=self._taken_was_opened, delay=delay)

    def retry(self, key, *, delay):
        """An unavailable answer: an open asks again after its delay; a change waits for the next change or open."""
        if self._taken_was_opened:
            self.add([key], foreground=True, delay=delay)


class _UnresolvedContexts:
    """The unresolved contexts this process is working or waiting on, by every folder above their tracks.

    An invalidation looks up only the folders it changed, however much work is queued."""

    def __init__(self):
        self._lock = threading.Lock()
        self._keys_below = {}
        self._folders = {}

    def track(self, key, paths):
        folders = {root_key(parent) for path in paths for parent in Path(path).parents}
        with self._lock:
            self._folders[key] = folders
            for folder in folders:
                self._keys_below.setdefault(folder, set()).add(key)

    def forget(self, key):
        with self._lock:
            for folder in self._folders.pop(key, ()):
                keys = self._keys_below[folder]
                keys.discard(key)
                if not keys:
                    del self._keys_below[folder]

    def below(self, folders):
        with self._lock:
            return sorted({key for folder in folders for key in self._keys_below.get(folder, ())})


class LocalCoverInventoryRepository:
    def __init__(self, config, *, connect=None):
        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect
        # The roots the last lookup read, so a scheduled retry can run without reading them again.
        self.last_roots = None

    def _roots(self):
        """The configured roots as keys, from the snapshot; read before a lease is taken."""
        from music_app.services.library_roots import configured_library_root_paths_snapshot

        roots = [root_key(root) for root in configured_library_root_paths_snapshot(self._config)]
        self.last_roots = tuple(roots)
        return roots

    def _usable_root(self, connection, key, row, roots):
        """A stored folder the configured roots still allow; any other makes that one context unresolved."""
        stored = row["root_path"] if row else None
        if not stored or _strictly_below_a_root(stored, roots):
            return stored
        connection.execute(
            f"""update library.local_cover_inventory_contexts
                set root_path = null, retry_after = null, revision = revision + 1
                where library_id = ({_LIBRARY}) and context_key = %(key)s and revision = %(revision)s""",
            {"key": key, "revision": row["revision"]},
        )
        connection.commit()
        return None

    def _connection(self):
        if not self._database_url:
            raise RuntimeError("Postgres is required for local cover inventory.")
        return self._connect(self._database_url) if self._connect else pooled_connection(
            self._database_url, workload="cover_inventory"
        )

    @contextmanager
    def work_slot(self):
        # One filesystem reader across all servers sharing this database: a session advisory lock, so it is
        # held on a session lease nobody borrows next (BI-15), never a pooled one. Closing the lease ends
        # the session, which releases the lock even where the unlock below could not run.
        if not self._database_url:
            raise RuntimeError("Postgres is required for local cover inventory.")
        lease = self._connect(self._database_url) if self._connect else session_connection(self._database_url)
        with lease as connection:
            acquired = bool(connection.execute(
                "select pg_try_advisory_lock(hashtextextended('albumhaven-local-cover-inventory', 0)) as acquired"
            ).fetchone()["acquired"])
            connection.commit()
            try:
                yield acquired
            finally:
                if acquired:
                    try:
                        connection.execute("select pg_advisory_unlock(hashtextextended('albumhaven-local-cover-inventory', 0))")
                        connection.commit()
                    except Exception:
                        connection.close()
                        raise

    def get(self, root):
        if not _strictly_below_a_root(root_key(root), self._roots()):
            return None  # nothing at, above or outside the configured roots is shown or served
        with self._connection() as connection:
            row = connection.execute(
                f"""select candidates, error, {_VERSION} as version, indexed_revision > 0 as available,
                    indexed_revision = revision as complete, {_UNSIGNED} as unsigned
                    from library.local_cover_inventories
                    where library_id = ({_LIBRARY}) and root_path = %(root)s""",
                {"root": root_key(root)},
            ).fetchone()
        return dict(row) if row else None

    def request_picture_signatures(self, root):
        """Queue a listing stored before picture signatures existed to be read again, once (owner 2026-12-08).

        Only this folder is marked, and only while its listing is current and unsigned; the stored listing keeps
        answering until the worker publishes the signed one."""
        with self._connection() as connection:
            row = connection.execute(
                f"""update library.local_cover_inventories set revision = revision + 1, retry_after = null
                    where library_id = ({_LIBRARY}) and root_path = %(root)s
                      and indexed_revision = revision and {_UNSIGNED}
                    returning root_path""",
                {"root": root_key(root)},
            ).fetchone()
            connection.commit()
        return row is not None

    def next_signature_backfill_batch(self, limit):
        """The one-time signature backfill's next primary-key batch (owner 2026-12-08, migration 0363).

        Marks the batch's current unsigned listings to be read again and returns every unsigned one, so a
        batch an interrupted pass marked is queued again. None once the completion marker is written (or
        there is no local library): from then on a start reads this one row and nothing else."""
        with self._connection() as connection:
            connection.execute(
                f"""insert into library.local_cover_signature_backfill (library_id, total_folders)
                    select library_id, (select count(*) from library.local_cover_inventories as listed
                      where listed.library_id = local.library_id)
                    from ({_LIBRARY}) as local(library_id)
                    where not exists(select 1 from library.local_cover_signature_backfill as started
                      where started.library_id = local.library_id)
                    on conflict (library_id) do nothing"""
            )
            state = connection.execute(
                f"""select after_root_path, walked_folders, total_folders, completed_at is not null as completed
                    from library.local_cover_signature_backfill where library_id = ({_LIBRARY}) for update"""
            ).fetchone()
            if state is None or state["completed"]:
                connection.commit()
                return None
            rows = connection.execute(
                f"""with batch as (
                      select root_path, indexed_revision = revision as current, {_UNSIGNED} as unsigned
                      from library.local_cover_inventories
                      where library_id = ({_LIBRARY}) and root_path > coalesce(%(after)s, '')
                      order by root_path limit %(limit)s
                    ), marked as (
                      update library.local_cover_inventories as listed
                      set revision = listed.revision + 1, retry_after = null from batch
                      where listed.library_id = ({_LIBRARY}) and listed.root_path = batch.root_path
                        and batch.current and batch.unsigned
                      returning listed.root_path)
                    select root_path, unsigned from batch order by root_path""",
                {"after": state["after_root_path"], "limit": limit},
            ).fetchall()
            if not rows:
                connection.execute(
                    f"""update library.local_cover_signature_backfill set completed_at = now()
                        where library_id = ({_LIBRARY})"""
                )
            connection.commit()
        if not rows:
            return None
        return {
            "roots": [row["root_path"] for row in rows if row["unsigned"]],
            "through": rows[-1]["root_path"], "walked": len(rows),
            "done": state["walked_folders"], "total": state["total_folders"],
        }

    def advance_signature_backfill(self, through, walked):
        """Past a batch whose folders were all listed: a restart resumes after it."""
        with self._connection() as connection:
            connection.execute(
                f"""update library.local_cover_signature_backfill
                    set after_root_path = %(through)s, walked_folders = walked_folders + %(walked)s
                    where library_id = ({_LIBRARY}) and completed_at is null""",
                {"through": through, "walked": walked},
            )
            connection.commit()

    def root_for_tracks(self, paths):
        if not paths:
            return None
        roots, key = self._roots(), context_key(paths)
        with self._connection() as connection:
            row = connection.execute(
                f"""select root_path, revision from library.local_cover_inventory_contexts
                    where library_id = ({_LIBRARY}) and context_key = %(key)s and track_paths = %(paths)s""",
                {"key": key, "paths": Jsonb(sorted({root_key(path) for path in paths}))},
            ).fetchone()
            stored = self._usable_root(connection, key, row, roots)
        return Path(stored) if stored else None

    def listing_version(self, paths):
        """The version of the listing these tracks' album shows, or None while it has none.

        One statement over two primary keys, for an open lookup that asks whether its folder changed."""
        roots = self._roots()
        with self._connection() as connection:
            row = connection.execute(
                f"""select listed.root_path, {_VERSION} as version
                    from library.local_cover_inventory_contexts as context
                    join library.local_cover_inventories as listed using (library_id, root_path)
                    where context.library_id = ({_LIBRARY}) and context.context_key = %(key)s""",
                {"key": context_key(paths)},
            ).fetchone()
        return row["version"] if row and _strictly_below_a_root(row["root_path"], roots) else None

    def stored_context(self, key):
        with self._connection() as connection:
            row = connection.execute(
                f"""select track_paths, root_path, revision from library.local_cover_inventory_contexts
                    where library_id = ({_LIBRARY}) and context_key = %(key)s""",
                {"key": key},
            ).fetchone()
        return dict(row) if row else None

    def request_context(self, paths, *, foreground=True):
        roots = self._roots()
        with self._connection() as connection:
            row = connection.execute(
                f"""insert into library.local_cover_inventory_contexts
                    (library_id, context_key, track_paths, foreground_requested)
                    select ({_LIBRARY}), %(key)s, %(paths)s, %(foreground)s
                    on conflict (library_id, context_key) do update set foreground_requested =
                    library.local_cover_inventory_contexts.foreground_requested or excluded.foreground_requested,
                    retry_after = case
                        -- An open retries an unresolved folder's hour-long deferral once it is {_RETRY_SECONDS} s old;
                        -- a claim and the short deferral are never that far ahead.
                        when excluded.foreground_requested
                          and library.local_cover_inventory_contexts.retry_after > now() + interval '{_RETRY_SECONDS} seconds'
                          and library.local_cover_inventory_contexts.retry_after
                            <= now() + interval '{_UNRESOLVED_FOLDER_RETRY_SECONDS - _RETRY_SECONDS} seconds'
                        then null else library.local_cover_inventory_contexts.retry_after end
                    returning root_path, revision, error""",
                {"key": context_key(paths), "paths": Jsonb(sorted({root_key(path) for path in paths})), "foreground": foreground},
            ).fetchone()
            connection.commit()
            if not row:
                return {}
            stored = self._usable_root(connection, context_key(paths), row, roots)
        return {"root_path": stored, "error": row.get("error")}

    def defer_context(self, key, revision, *, delay_seconds=_RETRY_SECONDS, error=_STORAGE_UNAVAILABLE):
        with self._connection() as connection:
            connection.execute(
                f"""update library.local_cover_inventory_contexts
                    set error = case when %(delay)s > 0 then %(error)s else error end,
                    retry_after = now() + %(delay)s * interval '1 second'
                    where library_id = ({_LIBRARY}) and context_key = %(key)s and revision = %(revision)s""",
                {"key": key, "revision": revision, "delay": delay_seconds, "error": error},
            )
            connection.commit()

    def next_context(self, key):
        """Claim one queued context, if it still has to be resolved.

        A deferred one is not claimed: ``retry_in`` then says in how many seconds its row is due."""
        with self._connection() as connection:
            row = connection.execute(
                f"""with pending as (
                      select library_id, context_key, track_paths, foreground_requested, revision, retry_after
                      from library.local_cover_inventory_contexts
                      where library_id = ({_LIBRARY}) and context_key = %(key)s and root_path is null for update
                    ), claimed as (
                      update library.local_cover_inventory_contexts as context
                      set retry_after = now() + interval '{_RETRY_SECONDS} seconds' from pending
                      where context.library_id = pending.library_id and context.context_key = pending.context_key
                        and (pending.retry_after is null or pending.retry_after <= now())
                      returning context.context_key)
                    select pending.context_key, pending.track_paths, pending.foreground_requested, pending.revision,
                      case when claimed.context_key is null
                        then extract(epoch from pending.retry_after - now())::float8 end as retry_in
                    from pending left join claimed on claimed.context_key = pending.context_key""",
                {"key": key},
            ).fetchone()
            connection.commit()
        return dict(row) if row else None

    def publish_context(self, key, revision, root, *, foreground):
        self.request(root, foreground=foreground)
        with self._connection() as connection:
            connection.execute(
                f"""update library.local_cover_inventory_contexts set root_path = %(root)s,
                    retry_after = null, error = null, foreground_requested = false where library_id = ({_LIBRARY}) and context_key = %(key)s
                    and revision = %(revision)s""",
                {"key": key, "root": root_key(root), "revision": revision},
            )
            connection.commit()

    def request(self, root, *, foreground=True):
        with self._connection() as connection:
            connection.execute(
                f"""insert into library.local_cover_inventories (library_id, root_path, foreground_requested)
                    select ({_LIBRARY}), %(root)s, %(foreground)s
                    on conflict (library_id, root_path) do update set foreground_requested =
                    library.local_cover_inventories.foreground_requested or excluded.foreground_requested""",
                {"root": root_key(root), "foreground": foreground},
            )
            connection.commit()

    def invalidate_paths(
        self, paths, *, context_changed=False, subtree_paths=(), pending_contexts_below=lambda folders: (),
    ):
        paths, subtree_paths = list(paths), list(subtree_paths)
        if not paths and not subtree_paths:
            return [], []
        return self.invalidate_paths_under(
            self._roots(), paths, context_changed=context_changed, subtree_paths=subtree_paths,
            pending_contexts_below=pending_contexts_below,
        )

    def invalidate_paths_under(
        self, library_roots, paths, *, context_changed=False, subtree_paths=(), pending_contexts_below=lambda folders: (),
    ):
        """Mark what is at, above or (for subtrees) below these paths; return the listings and contexts marked.

        Every lookup is by key or by a migration 0292 range, hence the explicit "C" collation and the
        arrays: an OR over a join would read the whole table. An unresolved context has no indexed
        folder, so only the caller's own work below the changed folders is matched by track path.

        Nothing at or above a configured root is marked: a deleted or moved root, or a drive that is
        gone, is unavailable storage and keeps its stored listings."""
        paths, subtree_paths, library_roots = list(paths), list(subtree_paths), list(library_roots)
        if not paths and not subtree_paths:
            return [], []

        def inside(folders):
            return {folder for folder in folders if not _at_or_above_a_root(folder, library_roots)}

        paths = [path for path in paths if not _at_or_above_a_root(root_key(path), library_roots)]
        subtrees = inside({root_key(path) for path in subtree_paths})
        ancestors = {root_key(parent) for value in paths for parent in Path(value).parents}
        ancestors.update(root_key(path) for path in paths)
        ancestors.update(subtrees)
        ancestors = inside(ancestors)
        if not ancestors:
            return [], []
        prefixes, prefix_ends = _prefix_range(subtrees)
        parameters = {"roots": sorted(ancestors), "prefixes": prefixes, "prefix_ends": prefix_ends}
        # A disc folder's listing also holds the art beside the disc folders (UI-2), so an image changed in a
        # folder marks the disc folders listed directly below it too.
        image_extensions = {str(extension).lower() for extension in self._config.get("IMAGE_EXTENSIONS") or ()}
        image_folders = inside({root_key(Path(path).parent) for path in paths if Path(path).suffix.lower() in image_extensions})
        below_changed = """array(select listed.root_path
                from unnest(%(prefixes)s::text[], %(prefix_ends)s::text[]) as changed(prefix, prefix_end)
                join library.local_cover_inventories as listed on listed.library_id = ({library})
                  and listed.root_path collate "C" >= changed.prefix
                  and listed.root_path collate "C" < changed.prefix_end)""".format(library=_LIBRARY)
        affected_roots = f"%(roots)s::text[] || {below_changed}" if subtrees else "%(roots)s::text[]"
        if context_changed:
            from music_app.services.cover_workflow import is_disc_like_folder
            disc_parents = {root_key(Path(path).parent) for path in [*paths, *subtrees] if is_disc_like_folder(Path(path))}
            pending_roots = {root_key(Path(path).parent) for path in paths if root_key(path) not in subtrees}
            pending_roots.update(subtrees | disc_parents)
            # A range below a root never becomes that whole root through a path's parent.
            pending_roots, disc_parents = inside(pending_roots), inside(disc_parents)
            parameters["context_prefixes"] = _prefix_range(pending_roots)[0]
            parameters["pending_contexts"] = list(pending_contexts_below(pending_roots))
            parameters["disc_prefixes"], parameters["disc_prefix_ends"] = _prefix_range(disc_parents)
        with self._connection() as connection:
            if image_folders:
                from music_app.services.cover_workflow import is_disc_like_folder

                folder_prefixes, folder_prefix_ends = _prefix_range(image_folders)
                below_image_folders = connection.execute(
                    f"""select listed.root_path
                        from unnest(%(image_folder_prefixes)s::text[], %(image_folder_prefix_ends)s::text[])
                          as changed(prefix, prefix_end)
                        join library.local_cover_inventories as listed on listed.library_id = ({_LIBRARY})
                          and listed.root_path collate "C" >= changed.prefix
                          and listed.root_path collate "C" < changed.prefix_end""",
                    {"image_folder_prefixes": folder_prefixes, "image_folder_prefix_ends": folder_prefix_ends},
                ).fetchall()
                parameters["roots"] = sorted({*parameters["roots"], *(
                    row["root_path"] for row in below_image_folders
                    if root_key(Path(row["root_path"]).parent) in image_folders
                    and is_disc_like_folder(Path(row["root_path"]))
                )})
            listings = connection.execute(
                f"""update library.local_cover_inventories set revision = revision + 1, retry_after = null
                    where library_id = ({_LIBRARY}) and root_path = any({affected_roots})
                    returning root_path""",
                parameters,
            ).fetchall()
            contexts = []
            if context_changed:
                contexts = connection.execute(
                    f"""update library.local_cover_inventory_contexts
                        set root_path = null, retry_after = null, revision = revision + 1
                        where library_id = ({_LIBRARY}) and context_key = any(
                          array(select context_key from library.local_cover_inventory_contexts
                            where library_id = ({_LIBRARY}) and root_path is not null
                              and root_path collate "C" = any(%(roots)s::text[]))
                          || array(select resolved.context_key
                            from unnest(%(prefixes)s::text[] || %(disc_prefixes)s::text[],
                              %(prefix_ends)s::text[] || %(disc_prefix_ends)s::text[]) as changed(prefix, prefix_end)
                            join library.local_cover_inventory_contexts as resolved
                              on resolved.library_id = ({_LIBRARY}) and resolved.root_path is not null
                              and resolved.root_path collate "C" >= changed.prefix
                              and resolved.root_path collate "C" < changed.prefix_end)
                          || array(select unresolved.context_key
                            from library.local_cover_inventory_contexts as unresolved
                            where unresolved.library_id = ({_LIBRARY})
                              and unresolved.context_key = any(%(pending_contexts)s::text[])
                              and unresolved.root_path is null and exists(
                                select 1 from jsonb_array_elements_text(unresolved.track_paths) as track(path)
                                cross join unnest(%(context_prefixes)s::text[]) as changed(prefix)
                                where starts_with(track.path, changed.prefix))))
                        returning context_key""",
                    parameters,
                ).fetchall()
            connection.commit()
        return [row["root_path"] for row in listings], [row["context_key"] for row in contexts]

    def invalidate_all(self, readable_roots, configured_roots):
        """A Full Rescan: mark everything below the roots it read, by migration 0292 ranges.

        A root it could not read, even one inside a readable root, is unavailable storage and keeps
        its stored listings and folders. An unresolved context has no folder, so its tracks decide.
        Both root lists come from the scan that pinned them, so no root settings are loaded here."""
        readable = {root_key(root) for root in readable_roots}
        if not readable:
            return [], []
        prefixes, prefix_ends = _prefix_range(readable)
        parameters = {
            "rebuild_prefixes": prefixes, "rebuild_prefix_ends": prefix_ends,
            "kept_prefixes": sorted({_below(root_key(root)) for root in configured_roots} - {_below(root) for root in readable}),
        }
        kept = """not exists(select 1 from unnest(%(kept_prefixes)s::text[]) as kept(prefix)
            where starts_with({path}, kept.prefix))"""
        with self._connection() as connection:
            listings = connection.execute(
                f"""update library.local_cover_inventories set revision = revision + 1, retry_after = null
                    from unnest(%(rebuild_prefixes)s::text[], %(rebuild_prefix_ends)s::text[]) as readable(prefix, prefix_end)
                    where library_id = ({_LIBRARY}) and root_path collate "C" >= readable.prefix
                      and root_path collate "C" < readable.prefix_end and {kept.format(path="root_path")}
                    returning root_path""",
                parameters,
            ).fetchall()
            contexts = connection.execute(
                f"""update library.local_cover_inventory_contexts set root_path = null, retry_after = null,
                    revision = revision + 1
                    where library_id = ({_LIBRARY}) and context_key = any(
                      array(select resolved.context_key
                        from unnest(%(rebuild_prefixes)s::text[], %(rebuild_prefix_ends)s::text[]) as readable(prefix, prefix_end)
                        join library.local_cover_inventory_contexts as resolved
                          on resolved.library_id = ({_LIBRARY}) and resolved.root_path is not null
                          and resolved.root_path collate "C" >= readable.prefix
                          and resolved.root_path collate "C" < readable.prefix_end
                        where {kept.format(path="resolved.root_path")})
                      || array(select unresolved.context_key from library.local_cover_inventory_contexts as unresolved
                        where unresolved.library_id = ({_LIBRARY}) and unresolved.root_path is null and exists(
                          select 1 from jsonb_array_elements_text(unresolved.track_paths) as track(path)
                          cross join unnest(%(rebuild_prefixes)s::text[]) as readable(prefix)
                          where starts_with(track.path, readable.prefix) and {kept.format(path="track.path")})))
                    returning context_key""",
                parameters,
            ).fetchall()
            connection.commit()
        return [row["root_path"] for row in listings], [row["context_key"] for row in contexts]

    def remove_path(self, path):
        roots = [root_key(parent) for parent in Path(path).parents]
        with self._connection() as connection:
            listings = connection.execute(
                f"""update library.local_cover_inventories as inventory
                    set candidates = (select coalesce(jsonb_agg(candidate), '[]'::jsonb)
                        from jsonb_array_elements(inventory.candidates) as candidate
                        where ops.cover_path_key(candidate ->> 'path', %(case_insensitive)s)
                      <> ops.cover_path_key(%(path)s, %(case_insensitive)s)),
                        revision = revision + 1, retry_after = null
                    where library_id = ({_LIBRARY}) and root_path = any(%(roots)s::text[]) returning root_path""",
                {"roots": roots, "path": root_key(path), "case_insensitive": os.name == "nt"},
            ).fetchall()
            connection.commit()
        return [row["root_path"] for row in listings]

    def next_pending(self, root):
        """Claim one queued listing, if it still has to be read.

        A deferred one is not claimed: ``retry_in`` then says in how many seconds its row is due."""
        with self._connection() as connection:
            row = connection.execute(
                f"""with pending as (
                      select library_id, root_path, revision, foreground_requested, retry_after
                      from library.local_cover_inventories
                      where library_id = ({_LIBRARY}) and root_path = %(root)s and indexed_revision < revision
                      for update
                    ), claimed as (
                      update library.local_cover_inventories as inventory
                      set retry_after = now() + interval '5 minutes' from pending
                      where inventory.library_id = pending.library_id and inventory.root_path = pending.root_path
                        and (pending.retry_after is null or pending.retry_after <= now())
                      returning inventory.root_path)
                    select pending.root_path, pending.revision, pending.foreground_requested,
                      case when claimed.root_path is null
                        then extract(epoch from pending.retry_after - now())::float8 end as retry_in
                    from pending left join claimed on claimed.root_path = pending.root_path""",
                {"root": root},
            ).fetchone()
            connection.commit()
        return dict(row) if row else None

    def publish(self, root, revision, candidates):
        with self._connection() as connection:
            row = connection.execute(
                f"""update library.local_cover_inventories set candidates = %(candidates)s,
                    indexed_revision = revision, updated_at = now(), retry_after = null, error = null, foreground_requested = false
                    where library_id = ({_LIBRARY}) and root_path = %(root)s
                    and revision = %(revision)s returning root_path""",
                {"root": root_key(root), "revision": revision, "candidates": Jsonb(candidates)},
            ).fetchone()
            if row is not None:
                _record_published_cover_hashes(connection, candidates)
            connection.commit()
        return row is not None

    def defer(self, root, revision, *, delay_seconds=_RETRY_SECONDS):
        with self._connection() as connection:
            connection.execute(
                f"""update library.local_cover_inventories set retry_after = now() + %(delay)s * interval '1 second',
                    error = case when %(delay)s > 0 then 'Local artwork could not be read. Checking again shortly.' else error end
                    where library_id = ({_LIBRARY}) and root_path = %(root)s
                    and revision = %(revision)s""",
                {"root": root_key(root), "revision": revision, "delay": delay_seconds},
            )
            connection.commit()


def _record_published_cover_hashes(connection, candidates):
    """Record, beside each album whose cover_path is one of the published images, that file's hash.

    An album row an older scan wrote may carry no cover_revision; its gallery card then names its cover by
    this hash, as Cover Look Up does, instead of a per-process token. The hash is kept apart from
    cover_revision (metadata.cover_file_hash, with the path it describes) because a stored revision is how
    a saved art choice is recognized; cover ownership and selection never read it. Only the published
    folder's albums are matched, by exact cover path (index 0319).
    """
    hashes = {
        str(candidate["path"]): str(candidate["sha256"])
        for candidate in candidates
        if candidate.get("path") and candidate.get("sha256")
    }
    if not hashes:
        return
    connection.execute(
        f"""update library.local_albums as albums
            set metadata = albums.metadata || jsonb_build_object('cover_file_hash', published.recorded)
            from (
              select path, jsonb_build_object('path', path, 'sha256', sha256) as recorded
              from unnest(%(paths)s::text[], %(hashes)s::text[]) as hashed(path, sha256)
            ) as published
            where albums.library_id = ({_LIBRARY}) and albums.cover_path = published.path
              and albums.metadata -> 'cover_file_hash' is distinct from published.recorded""",
        {"paths": list(hashes), "hashes": list(hashes.values())},
    )


def discover_local_cover_inventory(root, config, *, cancel_requested=None):
    from music_app.services.cover_state import _file_sha256, iter_local_cover_candidates, local_cover_candidate_order
    from music_app.services.cover_workflow import is_disc_like_folder, shared_disc_parent_folder
    from music_app.services.covers import image_dimensions
    from music_app.services.library_roots import get_library_roots
    from music_app.services.picture_signature import picture_signature

    # Roots are stored by case-folded key; scan from the folder's real spelling so listed paths match the
    # album's own paths. realpath also follows junctions, so it is used only when it names the same folder.
    real_root = os.path.realpath(str(root))
    if root_key(real_root) == root_key(root):
        root = real_root
    def list_folder(folder, **options):
        return iter_local_cover_candidates(
            folder, image_extensions=set(config["IMAGE_EXTENSIONS"]),
            image_dimensions=image_dimensions,
            is_squareish_cover=lambda width, height: width > 0 and height > 0 and abs(width - height) / max(width, height) <= 0.18,
            active_cover_path=None,
            cancel_requested=cancel_requested,
            **options,
        )

    candidates = list_folder(Path(root))
    # UI-2 (owner): a disc folder's listing also holds the art directly beside the disc folders (never a
    # sibling disc's), which belongs to every disc, so an album holding only some discs lists it too.
    shared = shared_disc_parent_folder(Path(root), get_library_roots(config)) if is_disc_like_folder(Path(root)) else None
    if shared is not None:
        candidates = sorted([*candidates, *list_folder(shared, top_level_only=True)], key=local_cover_candidate_order)
    for candidate in candidates:
        candidate["sha256"] = _file_sha256(Path(candidate["path"]), cancel_requested=cancel_requested)
        # Owner 2026-12-08: Cover Look Up compares pictures by this stored value, never by re-reading files.
        candidate["picture_signature"] = picture_signature(Path(candidate["path"]))
    return candidates


class LocalCoverInventoryWorker:
    """One background filesystem reader of what this process was given; Postgres coalesces requests by root.

    It never works through a stored backlog or the library's albums. Each database has one server."""

    _INVALIDATION_RETRY_BASE_SECONDS = 1.0
    _INVALIDATION_RETRY_MAX_SECONDS = 60.0

    def __init__(self, config, *, repository=None, logger=None):
        self.config = config
        self.repository = repository or LocalCoverInventoryRepository(config)
        self._logger = logger or logging.getLogger("music_app")
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._invalidation_retry_lock = threading.Lock()
        self._invalidation_retries = {}
        self._contexts = _WorkQueue()
        self._listings = _WorkQueue()
        self._rechecks = _WorkQueue()
        self._unresolved = _UnresolvedContexts()
        self._foreground_at = time.monotonic()
        # What the worker has finished since start, so a request waiting for one folder is woken by
        # the worker instead of polling Postgres (freeze guard BI-05). Each finish takes the next ticket.
        self._finished = threading.Condition()
        self._finished_ticket = 0
        self._finished_marks = {}  # key -> (ticket of its last finish, monotonic time of it)
        self._working = None  # what the worker is reading now, for a request's diagnostics
        self._signature_backfill = None
        # For /status while the one-time signature backfill runs: folders walked of the total; None otherwise.
        self.signature_backfill_progress = None

    def _mark_finished(self, key):
        with self._finished:
            self._finished_ticket += 1
            self._finished_marks.pop(key, None)  # the oldest finish is dropped first
            self._finished_marks[key] = (self._finished_ticket, time.monotonic())
            if len(self._finished_marks) > 512:
                self._finished_marks.pop(next(iter(self._finished_marks)))
            self._finished.notify_all()

    def finished_ticket(self):
        """Taken before a request's first read: its waits then count every finish after it.

        FTC-COVERS-019P: a request that began counting only when it began waiting missed a folder the
        worker listed while the request was still reading Postgres, and slept to its deadline."""
        with self._finished:
            return self._finished_ticket

    def _wait_for_mark(self, key, since, timeout):
        """How the wait ended: already finished, woken by the worker, or at the deadline; and when the
        worker last finished the key."""
        started = time.monotonic()
        with self._finished:
            finished_at = self._finished_marks.get(key, (0, None))[1]
            finished = lambda: self._finished_marks.get(key, (0, None))[0] > since
            already = finished()
            woken = already or self._finished.wait_for(finished, timeout=max(0.0, timeout))
        return {
            "outcome": "finished_before_wait" if already else "woken" if woken else "deadline",
            "waited_ms": round((time.monotonic() - started) * 1000),
            "timeout_ms": round(max(0.0, timeout) * 1000),
            "last_finished_before_wait_ms": None if finished_at is None else round((started - finished_at) * 1000),
        }

    def wait_for_context(self, paths, since, timeout):
        """Wait until the worker has resolved the folder of these tracks after ticket `since`, or until `timeout`."""
        return self._wait_for_mark(("context", context_key(paths)), since, timeout)

    def wait_for_listing(self, root, since, timeout):
        """Wait until the worker has listed this folder after ticket `since`, or until `timeout`."""
        return self._wait_for_mark(("root", root_key(root)), since, timeout)

    def queue_depth(self):
        """What this process's worker has queued and is reading at a request's start; no paths."""
        depth = {"working": self._working}
        for name, queue in (("contexts", self._contexts), ("listings", self._listings), ("rechecks", self._rechecks)):
            depth[f"{name}_opened"], depth[f"{name}_changed"] = queue.depth()
        return depth

    def note_foreground_activity(self):
        self._foreground_at = time.monotonic()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="albumhaven-local-cover-inventory", daemon=True)
        self._thread.start()
        self._signature_backfill = threading.Thread(
            target=self._run_signature_backfill, name="albumhaven-cover-signature-backfill", daemon=True,
        )
        self._signature_backfill.start()

    async def stop(self):
        self._stop.set()
        self._wake.set()
        for thread in (self._thread, self._signature_backfill):
            if thread:
                await asyncio.to_thread(thread.join, 30)
                if thread.is_alive():
                    raise TimeoutError("Local cover inventory worker did not stop in time.")

    def request(self, root):
        self.repository.request(root)
        self._listings.add([root_key(root)], foreground=True)
        self._wake.set()

    def request_picture_signatures(self, root):
        """An opened folder listed before picture signatures existed is read again ahead of the backfill."""
        if self.repository.request_picture_signatures(root):
            self._listings.add([root_key(root)], foreground=True)
            self._wake.set()

    def _run_signature_backfill(self):
        """One-time (owner 2026-12-08): listings stored before picture signatures are read again, a primary-key
        batch at a time, behind every open; the worker thread lists them. The completion marker row ends it for
        good, and a restart resumes after the last batch whose folders were all listed."""
        try:
            while not self._stop.is_set():
                try:
                    batch = self.repository.next_signature_backfill_batch(_SIGNATURE_BACKFILL_BATCH)
                except Exception:
                    self._logger.exception("Cover signature backfill failed; retrying.")
                    self._stop.wait(_RETRY_SECONDS)
                    continue
                if batch is None:
                    return
                self.signature_backfill_progress = {"done": batch["done"], "total": batch["total"]}
                since = self.finished_ticket()
                self._listings.add(batch["roots"])
                self._wake.set()
                if not self._wait_for_listings(batch["roots"], since):
                    return
                try:
                    self.repository.advance_signature_backfill(batch["through"], batch["walked"])
                except Exception:
                    # The batch is read again; its listed folders are signed now and are not queued again.
                    self._logger.exception("Cover signature backfill failed; retrying.")
                    self._stop.wait(_RETRY_SECONDS)
        finally:
            self.signature_backfill_progress = None

    def _wait_for_listings(self, roots, since):
        """Until the worker has finished every one of these folders after ticket `since`; False at shutdown."""
        waiting = {("root", root) for root in roots}
        with self._finished:
            while waiting and not self._stop.is_set():
                waiting = {key for key in waiting if self._finished_marks.get(key, (0, None))[0] <= since}
                if waiting:
                    self._finished.wait(1.0)
        return not waiting

    def request_context(self, paths):
        result = self.repository.request_context(paths)
        key = context_key(paths)
        if not (result or {}).get("root_path"):
            self._unresolved.track(key, paths)
        self._contexts.add([key], foreground=True)
        self._wake.set()
        return result

    def recheck_context(self, paths):
        """An open shows the stored folder at once; this only queues resolving that album again."""
        self._rechecks.add([context_key(paths)], foreground=True)
        self._wake.set()

    def _queue_changed(self, changed):
        listings, contexts = changed
        self._listings.add(listings)
        self._contexts.add(contexts)

    def _invalidate(self, paths, *, context_changed, subtree_paths):
        self._queue_changed(self.repository.invalidate_paths(
            paths, context_changed=context_changed, subtree_paths=subtree_paths,
            pending_contexts_below=self._unresolved.below,
        ))

    def invalidate_paths(self, paths, *, context_changed=False, subtree_paths=()):
        self._invalidate(list(paths), context_changed=context_changed, subtree_paths=list(subtree_paths))
        self._wake.set()

    def invalidate_or_retry(self, paths, *, context_changed=False, subtree_paths=()):
        try:
            self.invalidate_paths(paths, context_changed=context_changed, subtree_paths=subtree_paths)
        except Exception:
            self._logger.exception("Could not mark changed local cover listings; retrying.")
            self.schedule_invalidation_retry(paths, context_changed=context_changed, subtree_paths=subtree_paths)
            return False
        return True

    def schedule_invalidation_retry(self, paths, *, context_changed=False, subtree_paths=()):
        """Retry later under the roots the failed attempt read; a retry never reads them itself."""
        key = (
            tuple(sorted({root_key(path) for path in paths})),
            bool(context_changed),
            tuple(sorted({root_key(path) for path in subtree_paths})),
            getattr(self.repository, "last_roots", None),
        )
        if not key[0] and not key[2]:
            return
        with self._invalidation_retry_lock:
            self._invalidation_retries.setdefault(key, (time.monotonic(), 0))
        self._wake.set()

    def _retry_scheduled_invalidation(self):
        now = time.monotonic()
        with self._invalidation_retry_lock:
            due = next(
                (
                    (key, state)
                    for key, state in self._invalidation_retries.items()
                    if state[0] <= now
                ),
                None,
            )
        if due is None:
            return
        key, state = due
        try:
            if key[0] == _FULL_RESCAN:
                self._queue_changed(self.repository.invalidate_all(key[1], key[2]))
            else:
                paths, context_changed, subtree_paths, roots = key
                if roots is None:
                    raise LookupError("The roots this invalidation was scheduled under are unknown; waiting.")
                self._queue_changed(self.repository.invalidate_paths_under(
                    roots, paths, context_changed=context_changed, subtree_paths=subtree_paths,
                    pending_contexts_below=self._unresolved.below,
                ))
        except Exception:
            attempts = state[1] + 1
            delay = min(
                self._INVALIDATION_RETRY_BASE_SECONDS
                * (2 ** min(attempts - 1, 6)),
                self._INVALIDATION_RETRY_MAX_SECONDS,
            )
            with self._invalidation_retry_lock:
                if self._invalidation_retries.get(key) == state:
                    self._invalidation_retries[key] = (now + delay, attempts)
            self._logger.exception(
                "Local cover inventory invalidation retry failed; retrying in %.1f seconds.",
                delay,
            )
            return
        with self._invalidation_retry_lock:
            if self._invalidation_retries.get(key) == state:
                self._invalidation_retries.pop(key, None)

    def rescan(self, readable_roots, *, configured):
        """An owner-started Full Rescan: the one whole-library invalidation, of the roots it could read.

        ``configured`` is every root the scan pinned. It runs after the scan published, so a failure
        is retried like any invalidation, never lost."""
        roots = tuple(sorted({root_key(root) for root in readable_roots}))
        if not roots:
            return
        pinned = tuple(sorted({root_key(root) for root in configured}))
        try:
            self._queue_changed(self.repository.invalidate_all(roots, pinned))
        except Exception:
            self._logger.exception("Could not mark the Full Rescan's local cover listings; retrying.")
            with self._invalidation_retry_lock:
                self._invalidation_retries.setdefault((_FULL_RESCAN, roots, pinned), (time.monotonic(), 0))
        self._wake.set()

    def remove_path(self, path):
        self._listings.add(self.repository.remove_path(path))
        self._wake.set()

    def _cancel_requested(self, foreground):
        if self._stop.is_set():
            return True
        if foreground:
            return False
        return (
            time.monotonic() - self._foreground_at <= 5
            or self._contexts.waiting(background=False)
            or self._listings.waiting(background=False)
            or self._rechecks.waiting(background=False)
        )

    def _recheck_context(self, key):
        """Resolve an opened album's stored folder again and publish it only if it differs."""
        from music_app.services.cover_workflow import resolve_album_root_from_track_paths

        stored = self.repository.stored_context(key)
        if not stored or not stored["root_path"]:
            return  # unresolved: its own request resolves it
        tracks = set(stored["track_paths"])
        try:
            current = resolve_album_root_from_track_paths(self.config, tracks, cancel_requested=self._stop.is_set)
            current = current or local_inventory_root_for_tracks(self.config, tracks)
        except (OSError, ValueError):
            return  # unavailable storage, or shutdown, keeps the stored answer
        if current and root_key(current) != stored["root_path"] and not self._stop.is_set():
            self.repository.publish_context(key, stored["revision"], current, foreground=True)
            self._listings.add([root_key(current)], foreground=True)
            self._mark_finished(("context", key))

    def _run(self):
        while not self._stop.is_set():
            self._wake.wait(1.0)
            self._wake.clear()
            if self._stop.is_set():
                return
            background = time.monotonic() - self._foreground_at > 5
            if not (
                self._invalidation_retries
                or self._contexts.waiting(background=background)
                or self._listings.waiting(background=background)
                or self._rechecks.waiting(background=background)
            ):
                continue  # an idle poll reads nothing and takes no work slot
            key = root = None
            try:
                with self.repository.work_slot() as admitted:
                    if not admitted:
                        continue
                    self._retry_scheduled_invalidation()
                    if opened := self._rechecks.take(background=background):
                        self._recheck_context(opened)
                    key = self._contexts.take(background=background)
                    context = self.repository.next_context(key) if key else None
                    if context:
                        self._unresolved.track(key, context["track_paths"])
                    elif key:
                        self._unresolved.forget(key)  # resolved, or gone
                    if context and context.get("retry_in") is not None:
                        self._contexts.put_back(key, delay=context["retry_in"])
                        context = None
                    if context:
                        from music_app.services.cover_workflow import resolve_album_root_from_track_paths
                        # A stored row's flag may be an older open's; only this process's queue says who asked.
                        foreground = self._contexts.taken_was_opened
                        self._working = "context_opened" if foreground else "context_changed"
                        cancelled = lambda: self._cancel_requested(foreground)
                        try:
                            album_root = resolve_album_root_from_track_paths(self.config, set(context["track_paths"]), cancel_requested=cancelled)
                            if cancelled():
                                raise InterruptedError("Local cover context resolution cancelled")
                            # NEW-003: the alert must tell the truth. Files that exist are never
                            # "unavailable"; an album spread over several folders still gets its art.
                            album_root = album_root or local_inventory_root_for_tracks(self.config, context["track_paths"])
                            if album_root:
                                self.repository.publish_context(context["context_key"], context["revision"], album_root, foreground=foreground)
                                self._listings.add([root_key(album_root)], foreground=foreground)
                                self._unresolved.forget(key)
                            elif local_inventory_tracks_exist(context["track_paths"]):
                                self.repository.defer_context(context["context_key"], context["revision"], delay_seconds=_UNRESOLVED_FOLDER_RETRY_SECONDS, error=None)
                                self._contexts.retry(key, delay=_UNRESOLVED_FOLDER_RETRY_SECONDS)
                            else:
                                self.repository.defer_context(context["context_key"], context["revision"])
                                self._contexts.retry(key, delay=_RETRY_SECONDS)
                            self._mark_finished(("context", context["context_key"]))
                        except InterruptedError:
                            self.repository.defer_context(context["context_key"], context["revision"], delay_seconds=0)
                            self._contexts.put_back(key)
                        except (OSError, ValueError):
                            self.repository.defer_context(context["context_key"], context["revision"])
                            self._contexts.retry(key, delay=_RETRY_SECONDS)
                    key = self._working = None
                    if self._stop.is_set():
                        return
                    root = self._listings.take(background=background)
                    pending = self.repository.next_pending(root) if root else None
                    if root and pending is None:
                        self._mark_finished(("root", root))  # already listed: nothing waits on it any longer
                    if pending and pending.get("retry_in") is not None:
                        self._listings.put_back(root, delay=pending["retry_in"])
                        pending = None
                    if pending:
                        self._working = "listing_opened" if self._listings.taken_was_opened else "listing_changed"
                        cancelled = lambda: self._cancel_requested(self._listings.taken_was_opened)
                        try:
                            candidates = discover_local_cover_inventory(pending["root_path"], self.config, cancel_requested=cancelled)
                            if cancelled():
                                raise InterruptedError("Local cover inventory refresh cancelled")
                            self.repository.publish(pending["root_path"], pending["revision"], candidates)
                            self._mark_finished(("root", root_key(pending["root_path"])))
                        except InterruptedError:
                            self.repository.defer(pending["root_path"], pending["revision"], delay_seconds=0)
                            self._listings.put_back(root)
                        except OSError:
                            self.repository.defer(pending["root_path"], pending["revision"])
                            self._listings.retry(root, delay=_RETRY_SECONDS)
                            self._mark_finished(("root", root_key(pending["root_path"])))
            except Exception:
                # A database failure loses no work this process was given.
                if key:
                    self._contexts.put_back(key, delay=_RETRY_SECONDS)
                if root:
                    self._listings.put_back(root, delay=_RETRY_SECONDS)
                self._logger.exception("Local cover inventory refresh failed.")
                self._stop.wait(5.0)
            finally:
                self._working = None
