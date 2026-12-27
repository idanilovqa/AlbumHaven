"""The user's cover wins over an automatic write of the same album that is already under way in another process.

The server and the background worker each hold their own copy of the lock per album folder, so only the publication
lock keeps their files apart. Each test starts the user's save at the worst moment: the automatic job has passed its
check for a user's choice and holds the publication lock, and has not written its file yet.
Generated images and a throwaway database only.
"""
from __future__ import annotations

import base64
import functools
import json
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from music_app.services import cover_workflow
from tests.e2e.support import isolatedPostgres
from tests.py.test_shared_folder_cover_choice_postgres import (  # noqa: F401
    JOIN_SECONDS, _album_row, _jpeg, _Logger, _run_job, _sha, shared, watcher_repair_inventory,
)

pytestmark = pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)


_PROCESS = threading.local()


@contextmanager
def _in_the_server():
    _PROCESS.name = "server"
    try:
        yield
    finally:
        _PROCESS.name = "worker"


@pytest.fixture(autouse=True)
def two_processes(monkeypatch):
    """The server and the worker each lock their own copy of a folder's lock. One process that takes its copy twice
    would wait for itself, so that fails here instead."""
    locks, guard = {}, threading.Lock()

    def acquire(folder):
        process = getattr(_PROCESS, "name", "worker")
        with guard:
            lock = locks.setdefault((process, str(folder)), threading.Lock())
        assert lock.acquire(timeout=JOIN_SECONDS), f"the {process} waits for its own folder lock"
        return f"{process}:{folder}", lock

    monkeypatch.setattr(cover_workflow, "_acquire_local_cover_selection_lock", acquire)


def _persist(shared):
    """What the save-remote route hands its queued save."""
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services import state

    accepted_order = routes._accept_cover_save(shared.config)

    def persist(track_paths, cover_path, *, commit_guard=None, **changes):
        def commit_selection(commit_action):
            commit = functools.partial(state.run_authoritative_cover_commit_for_state, shared.state, commit_action)
            return commit() if commit_guard is None else commit_guard(commit)

        return routes.persist_cover_selection_for_tracks(
            track_paths, cover_path, **changes, commit_guard=commit_selection, accepted_order=accepted_order)

    return persist, accepted_order


def _save_online(shared, monkeypatch, image):
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services import cover_lookup_runtime as runtime
    from music_app.services.cover_provider_candidates import SelectedRemoteImage

    updates = []
    monkeypatch.setattr(runtime, "update_cover_lookup_task", lambda _task, **fields: updates.append(fields))
    monkeypatch.setattr(runtime, "_publish_save_runtime_phase_metrics", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(runtime, "download_remote_cover_to_folder", functools.partial(
        cover_workflow.download_remote_cover_to_folder,
        fetch_remote_image_func=lambda *_args, **_kwargs: SimpleNamespace(payload=image)))
    persist, accepted_order = _persist(shared)

    def save():
        runtime._run_cover_lookup_save_remote_task(
            "cover-save", shared.config, _Logger(), shared.state, "AlbumHavenTests/1.0", shared.target.parent,
            set(shared.paths_b), "candidate",
            SelectedRemoteImage(id="candidate", url="https://img.example.test/chosen.jpg", source="itunes",
                                source_label="Apple Music", width=900, height=900, art_kind="cover"),
            apply_cover_selection_for_tracks=routes.apply_cover_path_for_tracks,
            persist_cover_selection_for_tracks=persist,
            accepted_order=accepted_order,
        )
        assert [update["status"] for update in updates] == ["completed"], updates

    return save


def _paste(shared, _monkeypatch, image):
    from music_app.routes import api_wave_d_asgi_routes as routes

    context = cover_workflow.CoverAlbumContext(album_root=shared.target.parent, track_paths=set(shared.paths_b))
    data_url = "data:image/jpeg;base64," + base64.b64encode(image).decode()

    def save():
        saved = routes._save_pasted_cover(shared.config, _Logger(), shared.state, context, data_url)
        assert isinstance(saved, tuple), saved.body

    return save


def _assert_the_users_cover_stands(shared, expected):
    row = _album_row(shared, shared.b)
    assert row["origin"] == "user"
    assert Path(row["cover_path"]) == shared.target
    assert shared.target.read_bytes() == expected, "the automatic picture stayed in the file the user picked"
    assert row["revision"] == _sha(expected), "the album records other bytes than the user's picture"


@pytest.mark.parametrize("save_with", (_save_online, _paste))
@pytest.mark.parametrize("art", ("newer", "chosen"))
def test_live_the_users_save_wins_over_an_automatic_write_under_way(shared, save_with, art, monkeypatch):
    """A new picture is written after the automatic one; a smaller copy of the album's own cover only selects that
    file, which is put back."""
    image = _jpeg(art, 900 if art == "newer" else 200)
    expected = (cover_workflow.prepare_remote_cover_bytes_for_authoritative_write(image)
                if art == "newer" else shared.chosen_bytes)
    save, failures = save_with(shared, monkeypatch, image), []

    def run_save():
        try:
            with _in_the_server():
                save()
        except BaseException as error:  # shown by the test's own thread
            failures.append(error)

    user = threading.Thread(target=run_save, daemon=True)

    def save_while_the_job_holds_the_lock():
        user.start()
        user.join(3)  # the save gets as far as it can without the lock

    result = _run_job(shared, monkeypatch, under_lock=save_while_the_job_holds_the_lock)
    user.join(JOIN_SECONDS)

    assert not user.is_alive(), "the user's save and the job wait for each other"
    assert result["downloaded"] == 1, "the automatic job wrote nothing, so this proves nothing"
    assert not failures, failures
    _assert_the_users_cover_stands(shared, expected)


def test_live_an_ordered_save_keeps_its_downloaded_cover_over_an_automatic_write(shared, monkeypatch):
    """The ordered save downloads cover.jpg before its transaction; an automatic write in between is undone."""
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services.cache import persist_ordered_cover_selection_for_config

    image, generation = _jpeg("newer", 900), uuid4()
    monkeypatch.setattr(routes, "fetch_remote_cover_bytes", lambda _url, config: (image, "image/jpeg"))

    def offer_the_candidate():
        with isolatedPostgres._connect(shared.setup_url) as connection:
            connection.execute("delete from library.local_album_cover_candidate_snapshots where album_id = %s",
                               (shared.b["id"],))
            connection.execute(
                """insert into library.local_album_cover_candidate_snapshots
                     (album_id, search_generation, search_kind, status, candidates)
                   values (%s, %s, 'manual', 'completed', %s::jsonb)""",
                (shared.b["id"], generation, json.dumps([{
                    "id": "candidate", "source": "itunes", "source_label": "Apple Music", "art_kind": "cover",
                    "url": "https://img.example.test/chosen.jpg", "width": 900, "height": 900}])))
            connection.commit()

    offer_the_candidate()
    payload = {
        "expected_revision": 0, "mutation_id": str(uuid4()),
        "references": [{"kind": "remote", "candidate_id": "candidate", "candidate_generation": str(generation)}],
    }
    downloads = []

    def download():
        with _in_the_server():
            downloads.append(routes._download_online_cover_choices(
                shared.config, album_id=shared.b["id"], album_root=shared.target.parent, payload=payload))

    result = _run_job(shared, monkeypatch, under_lock=download)
    assert result["downloaded"] == 1, "the automatic job wrote nothing, so this proves nothing"
    offer_the_candidate()  # the job recorded its own search

    with _in_the_server():
        saved = persist_ordered_cover_selection_for_config(
            shared.config, track_paths=set(shared.paths_b), album_root=shared.target.parent,
            expected_album_id=shared.b["id"], **payload, downloads=downloads[0].paths,
            settle_written=downloads[0].settle_written)

    assert saved["changed"] is True
    _assert_the_users_cover_stands(
        shared, cover_workflow.prepare_remote_cover_bytes_for_authoritative_write(image))
