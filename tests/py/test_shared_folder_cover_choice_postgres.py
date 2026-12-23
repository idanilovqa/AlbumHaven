"""An automatic job never writes a file that is another album's user choice (main cover or local second artbox),
whether the art differs or is the same and whoever owns the job's album. It suggests instead.
A file only the job's own album selected keeps the same-art, legacy and backup rules, in a folder of that album alone.
A folder of two identified albums is left out of the automatic cover lookup (owner, 2026-12-02): no job, no search,
no suggestion and no write. A job that still spans such a folder (entries without album ids) is refused at its write
(mixed_album_folder), so each refusal names its rule.

An automatic cover job of album B shares a file with album A, whose user selects it before the job, during the job
before its publication lock, or between that lock and its commit (option C: the user's bytes win).
Generated images and a throwaway database only.
"""
import asyncio
import hashlib
import io
import json
import threading
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _finish_live_startup, watcher_repair_inventory  # noqa: F401

JOIN_SECONDS = 30
REFUSED_BY = {
    "same_folder": "mixed_album_folder",
    "cd_subfolder": "mixed_album_folder",
    "one_album_folder": "automatic_write_blocked_by_user_selection",
}
# B's folder also holds identified tracks of A, so the planner leaves it out of the automatic lookup.
SKIPPED_BY_THE_PLANNER = {"same_folder", "cd_subfolder"}


class _Logger:
    handlers = ()
    propagate = False

    def __getattr__(self, _name):
        return lambda *_args, **_kwargs: None


def _jpeg(art, edge):
    image = Image.new("RGB", (edge, edge), "white")
    draw = ImageDraw.Draw(image)
    if art == "newer":
        draw.polygon(((0, edge), (edge // 2, 0), (edge, edge)), fill="green")
    elif art == "chosen":
        draw.rectangle((0, 0, edge // 2, edge), fill="navy")
        draw.ellipse((edge // 2, edge // 4, edge, edge * 3 // 4), fill="red")
    else:
        for index in range(0, 8):
            top = index * edge // 8
            draw.rectangle((0, top, edge, top + edge // 16), fill="black")
        draw.rectangle((edge // 3, 0, edge * 2 // 3, edge), fill="yellow")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=92)
    return buffer.getvalue()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


class _Shared(SimpleNamespace):
    def __repr__(self):  # pytest prints arguments of failed asserts; the database URLs carry passwords
        return "<shared albums>"


@pytest.fixture
def shared(watcher_repair_inventory, request):
    """Album A (the user's) and album B (the job's) around one image file."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    layout = request.param
    if layout == "same_folder":
        theirs = [fixture.entry("Owner/Shared/01.flac", album="Chosen Album")]
        other = fixture.entry("Owner/Shared/09.flac", album="Other Album")
    elif layout == "one_album_folder":  # B's folder holds B alone, inside A's album root
        theirs = [
            fixture.entry("Owner/Shared/CD1/01.flac", album="Chosen Album"),
            {**fixture.entry("Owner/Shared/CD2/02.flac", album="Chosen Album"), "disc_number": 2},
        ]
        other = fixture.entry("Owner/Shared/Bonus/09.flac", album="Other Album")
    else:
        theirs = [
            fixture.entry("Owner/Shared/CD1/01.flac", album="Chosen Album"),
            {**fixture.entry("Owner/Shared/CD2/02.flac", album="Chosen Album"), "disc_number": 2},
        ]
        other = fixture.entry("Owner/Shared/CD1/09.flac", album="Other Album")
    target = Path(other["path"]).parent / "cover.jpg"
    chosen_bytes = _jpeg("chosen", 300)  # small, so the automatic repair wants to replace it
    target.write_bytes(chosen_bytes)
    fixture.seed(*theirs, other)
    config = {**fixture.config, "IMAGE_EXTENSIONS": {".jpg"}}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        albums = {
            row["title"]: row
            for row in connection.execute(
                "select id, title, album_key from library.local_albums where title in ('Chosen Album', 'Other Album')"
            ).fetchall()
        }
    paths_a, paths_b = {entry["path"] for entry in theirs}, {other["path"]}
    entries = PostgresLibraryBrowseRepository(config).build_track_file_entries_by_paths(paths_a | paths_b)
    from music_app.services.library import build_albums_from_file_cache

    return _Shared(
        refused_by=REFUSED_BY[layout], skipped=layout in SKIPPED_BY_THE_PLANNER,
        setup_url=fixture.setup_url, config=config, target=target, chosen_bytes=chosen_bytes,
        a=albums["Chosen Album"], b=albums["Other Album"], paths_a=paths_a, paths_b=paths_b,
        state={"file_cache": entries, "albums": build_albums_from_file_cache(entries, set()),
               "cover_generation": 0, "scan_generation": 0},
    )


def _album_row(shared, album):
    with isolatedPostgres._connect(shared.setup_url) as connection:
        return connection.execute(
            """select cover_path, metadata ->> 'cover_revision' as revision,
                      metadata ->> 'cover_selection_origin' as origin,
                      metadata ->> 'selected_local_cover_source_path' as source
               from library.local_albums where id = %s""",
            (album["id"],),
        ).fetchone()


def _artbox_row(shared, *, who="a"):
    album = shared.a if who == "a" else shared.b
    with isolatedPostgres._connect(shared.setup_url) as connection:
        return connection.execute(
            "select source_kind, cover_path from library.local_album_additional_artworks where album_id = %s",
            (album["id"],),
        ).fetchone()


def _select_main(shared, _monkeypatch, *, who="a", source=None):
    """The real local-select response, as the route's thread runs it."""
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services.cover_workflow import CoverAlbumContext, resolve_album_root_from_track_paths

    album, paths = (shared.a, shared.paths_a) if who == "a" else (shared.b, shared.paths_b)
    root = resolve_album_root_from_track_paths(shared.config, paths)
    context = CoverAlbumContext(album_root=root, track_paths=set(paths))
    inventory = asyncio.run(routes._selected_cover_inventory_state(shared.config, shared.state, paths))
    response = routes._utilities_cover_lookup_local_select_response(
        inventory, context, {"key": album["album_key"]}, shared.config, str(source or shared.target),
        _Logger(), shared.state, None, perf_counter(),
    )
    return response.status_code, json.loads(response.body)


def _select_artbox(shared, monkeypatch, *, who="a"):
    """The real second-artbox route; only request parsing and album resolution are supplied."""
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services.cover_workflow import CoverAlbumContext, resolve_album_root_from_track_paths

    album, paths = (shared.a, shared.paths_a) if who == "a" else (shared.b, shared.paths_b)
    root = resolve_album_root_from_track_paths(shared.config, paths)
    context = CoverAlbumContext(album_root=root, track_paths=set(paths))

    async def payload(_request):
        # The second artbox takes an ordered list of up to three covers (12969837a); this is a one-cover choice.
        return {"slot": 1, "covers": [{"source_kind": "local", "source_path": str(shared.target)}]}

    async def album_context(_request, _payload):
        return {"key": album["album_key"]}, context, album["id"], None

    monkeypatch.setattr(routes, "_json_payload", payload)
    monkeypatch.setattr(routes, "_app_config", lambda _request: shared.config)
    monkeypatch.setattr(routes, "_additional_artwork_album_context", album_context)
    monkeypatch.setattr(routes, "_library_state", lambda _request: shared.state)
    monkeypatch.setattr(routes, "_app_logger", lambda _request: _Logger())
    response = asyncio.run(
        routes.utilities_cover_lookup_additional_artwork(SimpleNamespace(state=SimpleNamespace(current_actor=None)))
    )
    return response.status_code, json.loads(response.body)


def _run_job(shared, monkeypatch, *, art="different", at_guard=None, under_lock=None, merged=False, unidentified=False,
             before_publish=lambda: None):
    """The real planner, run and guard for album B. Returns only after proving a job reached the write guard."""
    from music_app.services import cover_refresh_execution as execution
    from music_app.services import state
    from music_app.services.cover_provider_candidates import CoverCandidate
    from music_app.services.cover_refresh_planning import build_cover_refresh_jobs
    from music_app.services.cover_refresh_runtime import cover_pass_file_cache_snapshot

    offered = _jpeg("chosen" if art == "same" else "different", 1400)
    searched, guarded = [], []

    def search(**_kwargs):
        searched.append(True)
        return CoverCandidate(source="itunes", url="https://img.example.test/cover.jpg", score=1.0,
                              width=1400, height=1400, raw_bytes=offered), []

    build_guard = execution._build_automatic_cover_write_guard

    def observed_guard(**kwargs):
        guard = build_guard(**kwargs)

        def enter(write_action, **options):
            guarded.append(True)
            if at_guard:
                at_guard()  # after the provider's checks, before any lock
            return guard(write_action, **options)

        return enter

    persist = execution.persist_cover_selection_in_shared_transaction

    def observed_persist(*args, **options):
        commit_guard = options.get("commit_guard")
        if commit_guard and under_lock:
            def holding_the_lock(commit):
                under_lock()  # the publication lock is held and nothing is committed
                return commit_guard(commit)

            options["commit_guard"] = holding_the_lock
        return persist(*args, **options)

    monkeypatch.setattr(execution.cover_refresh_provider, "search_primary_remote_cover", search)
    monkeypatch.setattr(execution, "_build_automatic_cover_write_guard", observed_guard)
    monkeypatch.setattr(execution, "persist_cover_selection_in_shared_transaction", observed_persist)
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    # Plan as a library run does, from both albums' entries as they are stored now.
    everything = shared.paths_a | shared.paths_b
    entries = PostgresLibraryBrowseRepository(shared.config).build_track_file_entries_by_paths(everything)
    if merged:  # entries without album ids whose tags agree: the only shape this planner puts into one job
        tags = {field: entries[next(iter(shared.paths_b))].get(field)
                for field in ("album", "album_artist", "artist", "edition", "year")}
        entries = {path: {**entry, **tags, "album_id": None} for path, entry in entries.items()}
    if unidentified:  # B's entries as a cache holds them before it knows their album
        entries = {path: {**entry, "album_id": None} if path in shared.paths_b else entry
                   for path, entry in entries.items()}
    # As every cover pass does before planning: the stored selection (path, origin, provenance) joins the entries.
    shared.state["file_cache"].update(cover_pass_file_cache_snapshot(entries, shared.config))
    # The run saves its cache after every job and before it publishes to the runtime.
    cache = SimpleNamespace(get=lambda _key: None, set=lambda *_args: None, save=before_publish)
    planner_log = []
    planned = build_cover_refresh_jobs(
        shared.state["file_cache"], logger=SimpleNamespace(verbose=lambda *args: planner_log.append(args)),
    )
    jobs = [job for job in planned if set(job["track_paths"]) & shared.paths_b]
    if shared.skipped and not merged:
        assert not [job for job in planned if Path(job["folder"]) == shared.target.parent], (
            "a folder of two albums was queued for the automatic cover lookup")
        reasons = {(sample["folder"], sample["reason"])
                   for *_counts, samples in planner_log for sample in samples if sample["album"] == "Other Album"}
        assert reasons == {(str(shared.target.parent), "mixed_album_folder")}, "B was left out for another reason"
        if at_guard:
            at_guard()  # the user saves while the pass runs; nothing of this pass touches the folder
        assert not searched and not guarded, "a skipped folder was searched"
        return None
    assert len(jobs) == 1, "album B's job was not planned, so this proves nothing"
    if merged:
        assert set(jobs[0]["track_paths"]) >= shared.paths_b | {min(shared.paths_a)}, "the entries did not merge"
    else:
        assert set(jobs[0]["track_paths"]) == shared.paths_b, "one job holds both albums' tracks"
        assert jobs[0]["album_id"] == (None if unidentified else shared.b["id"])
    result = execution.run_cover_jobs(
        get_state=lambda: shared.state, config=shared.config, logger=_Logger(), cache_lock=state._CACHE_LOCK,
        jobs=jobs, separate_release_keys=set(),
        file_cache={path: dict(entry) for path, entry in shared.state["file_cache"].items()},  # a pass's snapshot
        image_extensions={".jpg"}, user_agent="AlbumHavenTests/1.0", cover_cache=cache,
    )
    assert searched and guarded, "the job never reached its write guard, so this proves nothing"
    assert result["processed"] == 1
    return result


CHOICES = {"main": _select_main, "second_artbox": _select_artbox}
# The read of what the user clicked: the main cover reads its one image, the second artbox its ordered covers in one
# call (12969837a). A test that acts right after that read wraps the one its choice makes.
CHOSEN_READERS = {"main": "read_chosen_image", "second_artbox": "read_chosen_images"}
EVERY_WINDOW = [(layout, choice) for choice in CHOICES for layout in REFUSED_BY]
# A folder of two albums refuses before the commit, so only a one-album folder has a lock-to-commit window.
COMMIT_WINDOW = [("one_album_folder", choice) for choice in CHOICES]


def _improvements(shared):
    with isolatedPostgres._connect(shared.setup_url) as connection:
        row = connection.execute(
            "select automatic_improvement_revision as revision, status"
            " from library.local_album_cover_candidate_snapshots where album_id = %s",
            (shared.b["id"],),
        ).fetchone()
    return dict(row) if row else None


def _assert_refused_and_suggested(shared, result):
    if shared.skipped:  # left out of the lookup: nothing searched, so nothing to suggest
        assert result is None
        assert _improvements(shared) is None, "a folder left out of the lookup got a suggestion"
        return
    detail = result["job_results"][0]
    assert result["downloaded"] == 0
    assert result["failed"] == 0, "a refusal is not a failed job"
    assert shared.refused_by in (detail.get("reason"), detail.get("search_reason")), "another rule refused"
    assert _improvements(shared) == {"revision": 1, "status": "completed"}, "the improvement was not suggested"


def _assert_choice_kept(shared, choice):
    assert shared.target.read_bytes() == shared.chosen_bytes, "the job replaced another album's choice"
    if choice == "main":
        row = _album_row(shared, shared.a)
        assert row["origin"] == "user"
        assert row["revision"] == _sha(shared.chosen_bytes), "other bytes were recorded as the user's choice"
        assert Path(row["cover_path"]).read_bytes() == shared.chosen_bytes
    else:
        assert dict(_artbox_row(shared)) == {"source_kind": "local", "cover_path": str(shared.target.resolve())}


@pytest.mark.parametrize(("shared", "choice"), EVERY_WINDOW, indirect=["shared"])
def test_live_a_choice_made_before_the_job_is_never_overwritten(shared, choice, monkeypatch):
    assert CHOICES[choice](shared, monkeypatch)[0] == 200
    album, artbox, other = _album_row(shared, shared.a), _artbox_row(shared), _album_row(shared, shared.b)

    result = _run_job(shared, monkeypatch)

    _assert_choice_kept(shared, choice)
    _assert_refused_and_suggested(shared, result)
    assert (_album_row(shared, shared.a), _artbox_row(shared)) == (album, artbox), "the block or its recovery changed A"
    assert _album_row(shared, shared.b)["origin"] != "user" and other["origin"] != "user"


@pytest.mark.parametrize(("shared", "choice"), EVERY_WINDOW, indirect=["shared"])
def test_live_a_choice_made_after_the_guard_and_before_the_lock_wins(shared, choice, monkeypatch):
    saved = []

    result = _run_job(shared, monkeypatch, at_guard=lambda: saved.append(CHOICES[choice](shared, monkeypatch)))

    assert [status for status, _body in saved] == [200]
    _assert_choice_kept(shared, choice)
    _assert_refused_and_suggested(shared, result)


@pytest.mark.parametrize(("shared", "choice"), COMMIT_WINDOW, indirect=["shared"])
def test_live_a_choice_made_between_the_lock_and_the_commit_wins(shared, choice, monkeypatch):
    saved = []
    user = threading.Thread(target=lambda: saved.append(CHOICES[choice](shared, monkeypatch)), daemon=True)

    def select_while_the_job_holds_the_lock():
        user.start()
        user.join(2)  # long enough to read the chosen bytes and then wait, or to finish if nothing makes it wait

    _run_job(shared, monkeypatch, under_lock=select_while_the_job_holds_the_lock)
    user.join(JOIN_SECONDS)

    assert not user.is_alive(), "the user's save and the job deadlocked"
    assert [status for status, _body in saved] == [200]
    _assert_choice_kept(shared, choice)
    other = _album_row(shared, shared.b)
    assert other["revision"] in (None, _sha(shared.chosen_bytes)), "B still records bytes that are no longer in the file"


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_without_a_user_choice_the_automatic_write_still_happens(shared, monkeypatch):
    assert _run_job(shared, monkeypatch)["downloaded"] == 1
    assert shared.target.read_bytes() != shared.chosen_bytes
    assert _album_row(shared, shared.b)["revision"] == _sha(shared.target.read_bytes())


def _forget_provenance(shared):
    """B's selection as a legacy one: user-owned, without proof of an in-app choice."""
    with isolatedPostgres._connect(shared.setup_url) as connection:
        connection.execute(
            "update library.local_albums set metadata = metadata - 'cover_selection_provenance' where id = %s",
            (shared.b["id"],),
        )
        connection.execute(
            """update library.local_track_files files
               set metadata = files.metadata #- '{scan_cache,file_entry,cover_selection_provenance}'
               from library.local_tracks tracks where tracks.id = files.track_id and tracks.album_id = %s""",
            (shared.b["id"],),
        )
        connection.commit()


@pytest.mark.parametrize("job_album", ["automatic", "user_owned", "legacy_user_owned"])
@pytest.mark.parametrize(("shared", "choice"), EVERY_WINDOW, indirect=["shared"])
def test_live_same_art_never_replaces_another_albums_choice(shared, choice, job_album, monkeypatch):
    if job_album != "automatic":
        assert _select_main(shared, monkeypatch, who="b")[0] == 200
        if job_album == "legacy_user_owned":
            _forget_provenance(shared)
    assert CHOICES[choice](shared, monkeypatch)[0] == 200
    album, artbox = _album_row(shared, shared.a), _artbox_row(shared)

    result = _run_job(shared, monkeypatch, art="same")

    _assert_choice_kept(shared, choice)
    _assert_refused_and_suggested(shared, result)
    assert (_album_row(shared, shared.a), _artbox_row(shared)) == (album, artbox)


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_an_albums_own_same_art_upgrade_is_still_written(shared, monkeypatch):
    assert _select_main(shared, monkeypatch, who="b")[0] == 200  # nobody else chose this file
    result = _run_job(shared, monkeypatch, art="same")
    detail = result["job_results"][0]
    assert result["downloaded"] == 1, {
        key: detail.get(key) for key in ("reason", "search_reason", "error", "error_type", "recovery_conflict")
    }
    assert shared.target.read_bytes() != shared.chosen_bytes
    assert _album_row(shared, shared.b)["revision"] == _sha(shared.target.read_bytes())
    assert _album_row(shared, shared.b)["origin"] == "user"


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_different_art_never_replaces_the_jobs_own_second_artbox(shared, monkeypatch):
    assert _select_artbox(shared, monkeypatch, who="b")[0] == 200  # nobody else chose this file
    chosen = _artbox_row(shared, who="b")

    result = _run_job(shared, monkeypatch, art="different")

    assert shared.target.read_bytes() == shared.chosen_bytes, "the job replaced its own album's second artbox"
    _assert_refused_and_suggested(shared, result)
    assert _artbox_row(shared, who="b") == chosen


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_same_art_still_upgrades_the_jobs_own_second_artbox(shared, monkeypatch):
    assert _select_artbox(shared, monkeypatch, who="b")[0] == 200  # nobody else chose this file
    chosen = _artbox_row(shared, who="b")

    assert _run_job(shared, monkeypatch, art="same")["downloaded"] == 1

    assert shared.target.read_bytes() != shared.chosen_bytes
    assert _album_row(shared, shared.b)["revision"] == _sha(shared.target.read_bytes())
    assert _artbox_row(shared, who="b") == chosen


@pytest.mark.parametrize("shared", list(REFUSED_BY), indirect=True)
def test_live_a_repeated_refusal_suggests_once(shared, monkeypatch):
    assert _select_main(shared, monkeypatch)[0] == 200
    for _ in range(2):
        with monkeypatch.context() as patches:
            result = _run_job(shared, patches)
        _assert_choice_kept(shared, "main")
        _assert_refused_and_suggested(shared, result)  # still revision 1: no new alert on each run


@pytest.mark.parametrize("shared", ["same_folder"], indirect=True)
def test_live_one_job_over_two_albums_never_writes_a_choice(shared, monkeypatch):
    assert _select_main(shared, monkeypatch)[0] == 200
    album = _album_row(shared, shared.a)
    result = _run_job(shared, monkeypatch, art="same", merged=True)
    _assert_choice_kept(shared, "main")
    assert _album_row(shared, shared.a) == album
    detail = result["job_results"][0]
    assert shared.refused_by in (detail.get("reason"), detail.get("search_reason")), (
        "nothing written is not proof: the job must refuse, for its folder's rule")


@pytest.mark.parametrize(("shared", "choice"), COMMIT_WINDOW, indirect=["shared"])
def test_live_a_job_without_an_album_id_never_writes_another_albums_choice(shared, choice, monkeypatch):
    assert CHOICES[choice](shared, monkeypatch)[0] == 200

    result = _run_job(shared, monkeypatch, art="same", unidentified=True)

    _assert_choice_kept(shared, choice)
    assert result["downloaded"] == 0
    detail = result["job_results"][0]
    assert shared.refused_by in (detail.get("reason"), detail.get("search_reason")), "another rule refused"


@pytest.mark.parametrize(("shared", "choice"), COMMIT_WINDOW, indirect=["shared"])
def test_live_a_write_back_survives_the_runs_runtime_publication(shared, choice, monkeypatch):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    # B already shows the file automatically, so written back it looks just as it did when the run started.
    PostgresScanCacheAdapter(shared.config).persist_cover_selection(
        track_paths=shared.paths_b, selected_cover_path=shared.target, cover_revision=_sha(shared.chosen_bytes),
        cover_selection_origin="automatic", local_cover_width=300, local_cover_height=300,
    )
    saved = []
    user = threading.Thread(target=lambda: saved.append(CHOICES[choice](shared, monkeypatch)), daemon=True)

    def select_while_the_job_holds_the_lock():
        user.start()
        user.join(2)

    _run_job(shared, monkeypatch, under_lock=select_while_the_job_holds_the_lock,
             before_publish=lambda: user.join(JOIN_SECONDS))

    assert [status for status, _body in saved] == [200]
    assert shared.target.read_bytes() == shared.chosen_bytes
    assert _album_row(shared, shared.b)["revision"] == _sha(shared.chosen_bytes)
    for path in shared.paths_b:
        entry = shared.state["file_cache"][path]
        assert entry["cover_revision"] == _sha(shared.chosen_bytes), "the runtime shows the replaced revision"
        assert entry["local_cover_width"] == 300, "the runtime shows the replaced size"
    shown = [album for album in shared.state["albums"]
             if shared.paths_b & {str(track.path) for track in album.tracks}]
    assert shown and all(album.cover_revision == _sha(shared.chosen_bytes) for album in shown), (
        "the runtime's album shows the replaced revision")


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_a_write_back_over_the_saving_albums_own_automatic_write_stays_the_users(shared, monkeypatch):
    saved = []
    user = threading.Thread(target=lambda: saved.append(_select_main(shared, monkeypatch, who="b")), daemon=True)

    def select_while_the_job_holds_the_lock():
        user.start()
        user.join(2)

    _run_job(shared, monkeypatch, under_lock=select_while_the_job_holds_the_lock,
             before_publish=lambda: user.join(JOIN_SECONDS))

    assert [status for status, _body in saved] == [200]
    assert shared.target.read_bytes() == shared.chosen_bytes
    row = _album_row(shared, shared.b)
    assert (row["origin"], row["revision"]) == ("user", _sha(shared.chosen_bytes))
    for path in shared.paths_b:
        entry = shared.state["file_cache"][path]
        assert entry.get("cover_selection_origin") == "user", "the runtime calls the user's choice automatic"
        assert entry["cover_revision"] == _sha(shared.chosen_bytes)
    shown = [album for album in shared.state["albums"]
             if shared.paths_b & {str(track.path) for track in album.tracks}]
    assert shown and all(album.cover_selection_origin == "user" for album in shown), (
        "the runtime's album calls the user's choice automatic")


@pytest.mark.parametrize(("shared", "choice"), COMMIT_WINDOW, indirect=["shared"])
def test_live_a_write_back_that_cannot_complete_fails_the_save_readably(shared, choice, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services import cover_workflow

    album, artbox = _album_row(shared, shared.a), _artbox_row(shared)
    replace = cover_workflow._atomic_replace_file_bytes

    def refuse_the_clicked_bytes(path, raw_bytes, **options):
        if Path(path).resolve() == shared.target.resolve() and raw_bytes == shared.chosen_bytes:
            raise PermissionError("the clicked image's file is read-only")
        return replace(path, raw_bytes, **options)

    monkeypatch.setattr(cover_workflow, "_atomic_replace_file_bytes", refuse_the_clicked_bytes)
    monkeypatch.setattr(routes, "_atomic_replace_file_bytes", refuse_the_clicked_bytes, raising=False)
    saved = []
    user = threading.Thread(target=lambda: saved.append(CHOICES[choice](shared, monkeypatch)), daemon=True)

    def select_while_the_job_holds_the_lock():
        user.start()
        user.join(2)

    _run_job(shared, monkeypatch, under_lock=select_while_the_job_holds_the_lock)
    user.join(JOIN_SECONDS)

    assert not user.is_alive(), "the save never finished"
    assert len(saved) == 1, "the save gave no response"
    status, body = saved[0]
    assert status >= 400 and body["ok"] is False, "the save reported success without its bytes"
    assert "could not be" in body["error"], "the failure is not readable"
    assert (_album_row(shared, shared.a), _artbox_row(shared)) == (album, artbox), "the failed save was recorded"
    written = shared.target.read_bytes()
    assert written != shared.chosen_bytes
    assert _album_row(shared, shared.b)["revision"] == _sha(written), "the database records bytes the file lacks"


def _assert_failed_readably_and_wrote_nothing(shared, saved, album, artbox, newer, root_cover):
    assert shared.target.read_bytes() == newer, "the waiting save overwrote newer bytes"
    assert len(saved) == 1, "the waiting save gave no response"
    status, body = saved[0]
    assert status == 409 and body["ok"] is False, "the waiting save reported success"
    assert "that image changed, choose again" in body["error"].casefold(), "the failure is not readable"
    assert (_album_row(shared, shared.a), _artbox_row(shared)) == (album, artbox), "the failed save was recorded"
    assert not root_cover.exists(), "the failed save left a promoted file"


@pytest.mark.parametrize(("shared", "choice"), COMMIT_WINDOW, indirect=["shared"])
def test_live_an_edit_outside_the_app_while_the_save_waits_fails_it_readably(shared, choice, monkeypatch):
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

    album, artbox = _album_row(shared, shared.a), _artbox_row(shared)
    root_cover, newer, saved = shared.target.parent.parent / "cover.jpg", _jpeg("newer", 600), []
    user = threading.Thread(target=lambda: saved.append(CHOICES[choice](shared, monkeypatch)), daemon=True)
    with isolatedPostgres._connect(shared.setup_url) as holder:
        holder.execute(inventory_publication_advisory_lock_sql())
        user.start()
        user.join(2)  # it has read the chosen bytes and waits for the publication lock
        shared.target.write_bytes(newer)
        holder.rollback()
    user.join(JOIN_SECONDS)

    assert not user.is_alive(), "the waiting save never finished"
    _assert_failed_readably_and_wrote_nothing(shared, saved, album, artbox, newer, root_cover)


@pytest.mark.parametrize(("shared", "choice"), COMMIT_WINDOW, indirect=["shared"])
def test_live_another_albums_user_save_while_the_save_waits_writes_nothing_so_both_stand(shared, choice, monkeypatch):
    # Owner 2026-12-06: "when I select already existing local cover NOTHING should get rewritten - that cover is just
    # selected." B's user picks another file of the shared folder while A's save waits for that folder: B's pick
    # writes nothing, so A's chosen bytes are unchanged and both saves stand.
    from music_app.services import cover_workflow

    root_cover, newer = shared.target.parent.parent / "cover.jpg", _jpeg("newer", 600)
    source = shared.target.parent / "newer.jpg"
    source.write_bytes(newer)
    holds_the_folder, may_finish = threading.Event(), threading.Event()
    acquire = cover_workflow._acquire_local_cover_selection_lock
    others, saved = [], []

    def hold_after_acquiring(folder):
        held = acquire(folder)
        if threading.current_thread() is other and Path(folder) == shared.target.parent:
            holds_the_folder.set()  # B's save holds the folder's lock
            assert may_finish.wait(JOIN_SECONDS)
        return held

    monkeypatch.setattr(cover_workflow, "_acquire_local_cover_selection_lock", hold_after_acquiring)
    other = threading.Thread(
        target=lambda: others.append(_select_main(shared, monkeypatch, who="b", source=source)), daemon=True,
    )
    user = threading.Thread(target=lambda: saved.append(CHOICES[choice](shared, monkeypatch)), daemon=True)
    other.start()
    reached = holds_the_folder.wait(JOIN_SECONDS)
    user.start()
    user.join(2)  # it has read the chosen bytes and waits for the folder
    may_finish.set()
    other.join(JOIN_SECONDS)
    user.join(JOIN_SECONDS)

    assert reached and not other.is_alive() and not user.is_alive(), "the saves never finished"
    assert [status for status, _body in others] == [200]
    assert [status for status, _body in saved] == [200], "a pick that wrote nothing failed the waiting save"
    assert source.read_bytes() == newer and not root_cover.exists(), "a selection wrote a file"
    _assert_choice_kept(shared, choice)
    row = _album_row(shared, shared.b)
    assert (row["origin"], row["revision"], Path(row["cover_path"])) == ("user", _sha(newer), source)


@pytest.mark.parametrize(("shared", "choice"), EVERY_WINDOW, indirect=["shared"])
def test_live_both_writers_finish_when_they_queue_on_the_publication_lock(shared, choice, monkeypatch):
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

    saved, failures = [], []

    def job():
        try:
            _run_job(shared, monkeypatch)
        except BaseException as error:  # reported on the test's thread
            failures.append(error)

    job_thread = threading.Thread(target=job, daemon=True)
    user = threading.Thread(target=lambda: saved.append(CHOICES[choice](shared, monkeypatch)), daemon=True)
    with isolatedPostgres._connect(shared.setup_url) as holder:
        holder.execute(inventory_publication_advisory_lock_sql())
        job_thread.start()
        job_thread.join(1.5)
        user.start()
        user.join(1.5)
        holder.rollback()
    job_thread.join(JOIN_SECONDS)
    user.join(JOIN_SECONDS)

    assert not job_thread.is_alive() and not user.is_alive(), "lock-order deadlock"
    assert failures == []
    assert [status for status, _body in saved] == [200]
    _assert_choice_kept(shared, choice)


def _ownership(shared, album):
    with isolatedPostgres._connect(shared.setup_url) as connection:
        return dict(connection.execute(
            """select metadata ->> 'cover_selection_origin' as origin,
                      metadata ->> 'cover_selection_provenance' as provenance
               from library.local_albums where id = %s""",
            (album["id"],),
        ).fetchone())


@pytest.mark.parametrize("job_album", ["user_owned", "legacy_user_owned"])
@pytest.mark.parametrize(("shared", "choice", "who"), [
    ("one_album_folder", "main", "a"),
    ("one_album_folder", "main", "b"),
    ("one_album_folder", "second_artbox", "a"),  # B's own is refused before any lock: the next test
], indirect=["shared"])
def test_live_a_click_wins_over_a_same_art_upgrade_of_a_user_owned_album(shared, choice, job_album, who, monkeypatch):
    assert _select_main(shared, monkeypatch, who="b")[0] == 200
    if job_album == "legacy_user_owned":
        _forget_provenance(shared)
    owned = _ownership(shared, shared.b)
    saved = []
    user = threading.Thread(
        target=lambda: saved.append(CHOICES[choice](shared, monkeypatch, who=who)), daemon=True,
    )

    def select_while_the_job_holds_the_lock():
        user.start()
        user.join(2)

    result = _run_job(shared, monkeypatch, art="same", under_lock=select_while_the_job_holds_the_lock,
                            before_publish=lambda: user.join(JOIN_SECONDS))
    user.join(JOIN_SECONDS)

    assert not user.is_alive(), "the user's save and the job deadlocked"
    assert result["downloaded"] == 1, "no upgrade was written, so this proves nothing"
    assert [status for status, _body in saved] == [200], "the click lost to the automatic upgrade"
    kept = shared.target.read_bytes() == shared.chosen_bytes
    assert kept, "the file holds the job's bytes"
    if who == "a":
        _assert_choice_kept(shared, choice)
    assert _album_row(shared, shared.b)["revision"] == _sha(shared.chosen_bytes)
    if (who, choice) == ("b", "main"):  # the click is itself B's explicit choice
        owned["provenance"] = "explicit"
    assert _ownership(shared, shared.b) == owned, "the write-back changed who owns B's cover"
    for path in shared.paths_b:
        assert shared.state["file_cache"][path].get("cover_selection_origin") == "user", "the runtime lost the owner"


@pytest.mark.parametrize("job_album", ["user_owned", "legacy_user_owned"])
@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_an_albums_main_cover_is_refused_as_its_own_second_artbox_during_an_upgrade(shared, job_album, monkeypatch):
    assert _select_main(shared, monkeypatch, who="b")[0] == 200  # the clicked file is B's main cover
    if job_album == "legacy_user_owned":
        _forget_provenance(shared)
    owned = _ownership(shared, shared.b)
    saved = []
    user = threading.Thread(target=lambda: saved.append(_select_artbox(shared, monkeypatch, who="b")), daemon=True)

    def click_while_the_job_holds_the_lock():
        user.start()
        user.join(2)

    result = _run_job(shared, monkeypatch, art="same", under_lock=click_while_the_job_holds_the_lock)
    user.join(JOIN_SECONDS)

    assert not user.is_alive(), "the refused click waited for a lock"
    assert result["downloaded"] == 1, "no upgrade was written, so this proves nothing"
    assert saved == [(409, {"ok": False, "error": "This art is already in the first artbox"})]
    assert _artbox_row(shared, who="b") is None, "the refused click saved an artbox"
    upgraded = shared.target.read_bytes() != shared.chosen_bytes
    assert upgraded, "the refused click wrote over the job's file"
    assert _album_row(shared, shared.b)["revision"] == _sha(shared.target.read_bytes())
    assert _ownership(shared, shared.b) == owned, "the refused click changed who owns B's cover"
    assert owned["origin"] == "user"


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_an_albums_own_artbox_click_is_refused_once_its_first_automatic_cover_is_that_file(shared, monkeypatch):
    """Owner 2026-12-08: same picture never in both artboxes, automatic first cover included.

    The click waits for the job's publication; once the job's automatic cover is that file, the second artbox
    refuses it readably and nothing of the job's write is undone."""
    assert _album_row(shared, shared.b)["cover_path"] is None, "B already has a cover, so this proves nothing"
    saved = []
    user = threading.Thread(target=lambda: saved.append(_select_artbox(shared, monkeypatch, who="b")), daemon=True)

    def click_while_the_job_holds_the_lock():
        user.start()
        user.join(2)

    result = _run_job(shared, monkeypatch, under_lock=click_while_the_job_holds_the_lock,
                      before_publish=lambda: user.join(JOIN_SECONDS))
    user.join(JOIN_SECONDS)

    assert not user.is_alive(), "the user's save and the job deadlocked"
    assert result["downloaded"] == 1, "no automatic cover was written, so this proves nothing"
    assert saved == [(409, {"ok": False, "error": "This art is already in the first artbox"})]
    assert _artbox_row(shared, who="b") is None, "the refused click saved an artbox"
    written = shared.target.read_bytes()
    assert written != shared.chosen_bytes, "the refused click wrote its bytes back over the job's cover"
    row = _album_row(shared, shared.b)
    assert Path(row["cover_path"]).resolve() == shared.target.resolve(), "the job's cover is not B's first artbox"
    assert (row["origin"], row["revision"]) == ("automatic", _sha(written))
    for path in shared.paths_b:
        assert shared.state["file_cache"][path].get("cover_selection_origin") == "automatic"


@pytest.mark.parametrize(("shared", "choice"), COMMIT_WINDOW, indirect=["shared"])
def test_live_an_outside_edit_recorded_as_automatic_still_fails_the_save_readably(shared, choice, monkeypatch):
    from music_app.services import cover_refresh_execution as execution
    from music_app.services import state, user_cover_choice
    from music_app.services.scan_cache_persistence import shared_scan_cache_connection

    album, artbox = _album_row(shared, shared.a), _artbox_row(shared)
    root_cover, edited = shared.target.parent.parent / "cover.jpg", _jpeg("newer", 600)
    reader = CHOSEN_READERS[choice]
    read, recorded = getattr(user_cover_choice, reader), []

    def read_then_edited_outside(connect, path):
        chosen = read(connect, path)
        shared.target.write_bytes(edited)
        # The real recovery: it writes no file, it records the file it finds with origin 'automatic'.
        with shared_scan_cache_connection(shared.config):  # as a cover run holds it
            recorded.append(execution._recover_existing_cover_selection(
                config=shared.config,
                job={"folder": shared.target.parent, "track_paths": sorted(shared.paths_b)},
                cover_path=shared.target,
                file_cache={path: dict(shared.state["file_cache"][path]) for path in shared.paths_b},
                get_state=lambda: shared.state, library_state=shared.state, cache_lock=state._CACHE_LOCK,
                scan_generation=0, cover_generation=0,
            ))
        return chosen

    monkeypatch.setattr(user_cover_choice, reader, read_then_edited_outside)
    saved = [CHOICES[choice](shared, monkeypatch)]

    assert recorded == [(True, False)], "the edit was not recorded, so this proves nothing"
    assert _album_row(shared, shared.b)["origin"] == "automatic"
    untouched = shared.target.read_bytes() == edited
    assert untouched, "the save overwrote an edit made outside the app"
    _assert_failed_readably_and_wrote_nothing(shared, saved, album, artbox, edited, root_cover)


def _record_stamped_write(shared, data, stamped_album):
    """As the automatic guard will commit it; `stamped_album` is whose write the stamp says it was."""
    with isolatedPostgres._connect(shared.setup_url) as connection:
        connection.execute(
            """update library.local_albums
               set cover_path = %(path)s,
                   metadata = coalesce(metadata, '{}'::jsonb) || jsonb_build_object(
                     'cover_selection_origin', 'automatic', 'cover_revision', %(revision)s::text,
                     'cover_automatic_write', jsonb_build_object(
                       'album_id', %(stamped)s::bigint, 'revision', %(revision)s::text, 'id', gen_random_uuid()::text))
               where id = %(album)s""",
            {"path": str(shared.target), "revision": _sha(data), "stamped": stamped_album["id"],
             "album": shared.b["id"]},
        )
        connection.commit()


@pytest.mark.parametrize("window", ["copied_by_a_merge", "users_save_of_the_same_bytes"])
@pytest.mark.parametrize(("shared", "choice"), COMMIT_WINDOW, indirect=["shared"])
def test_live_a_stamp_that_is_not_this_albums_last_write_still_fails_the_save_readably(
    shared, choice, window, monkeypatch,
):
    from music_app.services import user_cover_choice

    album, artbox = _album_row(shared, shared.a), _artbox_row(shared)
    root_cover, newer = shared.target.parent.parent / "cover.jpg", _jpeg("newer", 600)
    reader = CHOSEN_READERS[choice]
    read, others = getattr(user_cover_choice, reader), []

    def read_then_the_other_write(connect, path):
        chosen = read(connect, path)
        monkeypatch.setattr(user_cover_choice, reader, read)  # only the waiting save's own read
        shared.target.write_bytes(newer)
        if window == "copied_by_a_merge":
            # As library.reconcile_removed_separate_release (0035) leaves the survivor: another album's stamp.
            _record_stamped_write(shared, newer, shared.a)
        else:
            _record_stamped_write(shared, newer, shared.b)
            others.append(_select_main(shared, monkeypatch, who="b")[0])  # B's user picks those bytes
        return chosen

    monkeypatch.setattr(user_cover_choice, reader, read_then_the_other_write)
    saved = [CHOICES[choice](shared, monkeypatch)]

    assert others == ([] if window == "copied_by_a_merge" else [200]), "the other save failed, so this proves nothing"
    untouched = shared.target.read_bytes() == newer
    assert untouched, "a stamp that is no proof let the save overwrite the file"
    _assert_failed_readably_and_wrote_nothing(shared, saved, album, artbox, newer, root_cover)
    if others:
        with isolatedPostgres._connect(shared.setup_url) as connection:
            left = connection.execute(
                "select metadata -> 'cover_automatic_write' as stamp from library.local_albums where id = %s",
                (shared.b["id"],),
            ).fetchone()["stamp"]
        assert left is None, "a user's save left a stamp that proves an automatic write"


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_the_automatic_write_stamp_reaches_no_client_payload(shared, monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    assert _run_job(shared, monkeypatch)["downloaded"] == 1
    with isolatedPostgres._connect(shared.setup_url) as connection:
        stamp = connection.execute(
            "select metadata -> 'cover_automatic_write' as stamp from library.local_albums where id = %s",
            (shared.b["id"],),
        ).fetchone()["stamp"]
    assert stamp, "the job's write was not stamped, so this proves nothing"
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready

    # The gallery is its published page (the whole-library root read is deleted, audit 2026-12-09 S9).
    ensure_gallery_projection_ready(shared.config)
    repository = PostgresLibraryBrowseRepository(shared.config)
    payloads = {
        "album details": repository.build_album_detail_payload_by_id(shared.b["id"]),
        "album cards": repository.build_album_payloads_by_track_paths(shared.paths_b),
        "gallery": repository.build_root_startup_preview_payload(query_params={"gallery_page_size": 50}),
        "artist": repository.build_selected_artist_payload(query_params={"artist": "Owner"}),
        "search": repository.build_search_payload(query_params={"q": "Other Album", "surface": "albums"}),
        "sidebar": repository.build_root_sidebar_payload(query_params={}),
        "problematic files": repository.build_problematic_files_payload(),
        "problematic album": repository.build_problematic_album_payload_by_track_paths(shared.paths_b),
        "runtime entries": repository.build_track_file_entries_by_paths(shared.paths_b),
        "cover state": repository.build_cover_state_entries_by_paths(shared.paths_b),
        "save response": _select_main(shared, monkeypatch)[1],
    }
    sent = {name: json.dumps(payload, default=str) for name, payload in payloads.items()}
    for name in ("album details", "album cards", "gallery", "artist", "search", "runtime entries"):
        assert "Other Album" in sent[name], f"{name} does not show the album, so this proves nothing"
    leaks = [name for name, payload in sent.items() if "cover_automatic_write" in payload or stamp["id"] in payload]
    assert leaks == [], "the stamp reached a client"


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_a_third_albums_later_pick_of_the_automatic_write_is_never_replaced(shared, monkeypatch):
    """Newest accepted save wins (0322): A's waiting save was accepted before the third album's pick of the file."""
    from music_app.services import user_cover_choice

    with isolatedPostgres._connect(shared.setup_url) as connection:
        third = dict(connection.execute(
            """insert into library.local_albums (library_id, album_key, title)
               select library_id, 'generated-third-album', 'Third Album' from library.local_albums where id = %s
               returning id, album_key""",
            (shared.b["id"],),
        ).fetchone())
        connection.commit()
    picker = _Shared(**{**vars(shared), "a": third, "paths_a": shared.paths_b})
    album, artbox = _album_row(shared, shared.a), _artbox_row(shared)
    root_cover = shared.target.parent.parent / "cover.jpg"
    read, newer, picks = user_cover_choice.read_chosen_image, _jpeg("newer", 600), []

    def read_then_a_later_pick(connect, path):
        chosen = read(connect, path)
        monkeypatch.setattr(user_cover_choice, "read_chosen_image", read)
        shared.target.write_bytes(newer)
        _record_stamped_write(shared, newer, shared.b)
        picks.append(_select_artbox(picker, monkeypatch)[0])  # the third album's user picks what the file shows now
        return chosen

    monkeypatch.setattr(user_cover_choice, "read_chosen_image", read_then_a_later_pick)
    saved = [_select_main(shared, monkeypatch)]

    assert picks == [200], "the later pick was not saved, so this proves nothing"
    kept = shared.target.read_bytes() == newer
    assert kept, "the waiting save replaced a later accepted pick"
    _assert_failed_readably_and_wrote_nothing(shared, saved, album, artbox, newer, root_cover)
    assert dict(_artbox_row(picker, who="a")) == {"source_kind": "local", "cover_path": str(shared.target.resolve())}


def _image(shared, name, art, edge):
    """An image in A's first disc folder, inside A's album root."""
    path = Path(min(shared.paths_a)).parent / name
    data = _jpeg(art, edge)
    path.write_bytes(data)
    return path, data


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_a_delayed_older_save_never_replaces_the_albums_newer_save(shared, monkeypatch):
    """The user picks X, then Y; X's save waited and finishes last. The album keeps Y, and X fails readably."""
    from music_app.services import user_cover_choice

    older, older_bytes = _image(shared, "older.jpg", "different", 500)
    newest, newest_bytes = _image(shared, "newest.jpg", "newer", 500)
    root_cover = shared.target.parent.parent / "cover.jpg"
    read, newer_saves = user_cover_choice.read_chosen_image, []

    def read_then_the_newer_save(connect, path):
        chosen = read(connect, path)  # X is accepted here, before it waits
        monkeypatch.setattr(user_cover_choice, "read_chosen_image", read)
        newer_saves.append(_select_main(shared, monkeypatch, source=newest))
        return chosen

    monkeypatch.setattr(user_cover_choice, "read_chosen_image", read_then_the_newer_save)
    status, body = _select_main(shared, monkeypatch, source=older)

    assert [saved[0] for saved in newer_saves] == [200], "the newer save failed, so this proves nothing"
    assert (status, body) == (409, {"ok": False, "error": user_cover_choice.NEWER_SAVE_MESSAGE})
    row = _album_row(shared, shared.a)
    assert (row["origin"], row["revision"]) == ("user", _sha(newest_bytes)), "the older save replaced the newer one"
    # Owner 2026-12-06: the newer pick is the chosen file itself; no cover.jpg copy is made.
    assert Path(row["cover_path"]) == newest and not root_cover.exists()
    assert row["source"] == str(newest)
    assert older.read_bytes() == older_bytes and newest.read_bytes() == newest_bytes


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_a_later_save_of_the_album_still_applies(shared, monkeypatch):
    """The order only drops older saves: X, then Y, then X again, each in turn, ends on X."""
    older, older_bytes = _image(shared, "older.jpg", "different", 500)
    newest, newest_bytes = _image(shared, "newest.jpg", "newer", 500)
    for source, data in ((older, older_bytes), (newest, newest_bytes), (older, older_bytes)):
        assert _select_main(shared, monkeypatch, source=source)[0] == 200
        row = _album_row(shared, shared.a)
        assert (row["origin"], row["revision"], row["source"]) == ("user", _sha(data), str(source))


@pytest.mark.parametrize("shared", ["same_folder"], indirect=True)
def test_live_two_albums_in_one_folder_each_keep_their_own_pick(shared, monkeypatch):
    """A and B share one folder. A's pick waits; B's user picks another image after it and saves first.

    Owner 2026-12-06: "when I select already existing local cover NOTHING should get rewritten - that cover is just
    selected." Neither pick writes the folder, so they no longer meet in one cover.jpg: each album keeps the file
    its user picked, and every image is unchanged.
    """
    from music_app.services import user_cover_choice

    folder = shared.target.parent
    older, older_bytes = folder / "older.jpg", _jpeg("different", 500)
    newest, newest_bytes = folder / "newest.jpg", _jpeg("newer", 500)
    older.write_bytes(older_bytes)
    newest.write_bytes(newest_bytes)
    read, others = user_cover_choice.read_chosen_image, []

    def read_then_b_picks(connect, path):
        chosen = read(connect, path)
        monkeypatch.setattr(user_cover_choice, "read_chosen_image", read)
        others.append(_select_main(shared, monkeypatch, who="b", source=newest))
        return chosen

    monkeypatch.setattr(user_cover_choice, "read_chosen_image", read_then_b_picks)
    status, body = _select_main(shared, monkeypatch, source=older)

    assert [saved[0] for saved in others] == [200], "B's save failed, so this proves nothing"
    other = _album_row(shared, shared.b)
    assert other["origin"] == "user" and other["revision"] == _sha(newest_bytes)
    assert Path(other["cover_path"]) == newest, "A's save changed B's pick"
    assert status == 200, body
    mine = _album_row(shared, shared.a)
    assert (mine["origin"], mine["revision"], Path(mine["cover_path"])) == ("user", _sha(older_bytes), older)
    assert older.read_bytes() == older_bytes and newest.read_bytes() == newest_bytes
    assert shared.target.read_bytes() == shared.chosen_bytes, "a pick wrote the folder's cover.jpg"


@pytest.mark.parametrize("shared", ["one_album_folder"], indirect=True)
def test_live_a_cover_the_user_sets_during_a_scan_wins_over_the_scans_pick(shared, monkeypatch):
    """The scan read A with an automatic pick; while it ran the user picked X, then Y, and X's save finished last.
    The newest accepted save (Y) wins (0322), and the scan's save keeps it instead of its own pick, without being
    discarded: it still publishes what else it found and reports the kept cover for the runtime library."""
    from music_app.services import user_cover_choice
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    adapter = PostgresScanCacheAdapter(shared.config)
    repository = PostgresLibraryBrowseRepository(shared.config)
    scan_revision = adapter.load_cover_mutation_revision()  # the scan starts
    automatic, automatic_bytes = _image(shared, "folder.jpg", "different", 800)
    scanned = repository.build_track_file_entries_by_paths(shared.paths_a | shared.paths_b)
    for path in shared.paths_a:  # the scan's own pick for A, as it read the folder
        scanned[path] = {**scanned[path], "cover_path": str(automatic), "cover_revision": _sha(automatic_bytes),
                         "cover_selection_origin": "automatic"}
    renamed = next(iter(shared.paths_b))
    scanned[renamed] = {**scanned[renamed], "title": "Renamed By The Scan"}

    # While the scan runs: X is accepted and waits, Y saves, then X finishes last.
    older, _older_bytes = _image(shared, "older.jpg", "different", 500)
    read, newer_saves = user_cover_choice.read_chosen_image, []

    def read_then_the_newer_save(connect, path):
        chosen = read(connect, path)
        monkeypatch.setattr(user_cover_choice, "read_chosen_image", read)
        newer_saves.append(_select_main(shared, monkeypatch))  # Y: the shared target image
        return chosen

    monkeypatch.setattr(user_cover_choice, "read_chosen_image", read_then_the_newer_save)
    assert _select_main(shared, monkeypatch, source=older) == (
        409, {"ok": False, "error": user_cover_choice.NEWER_SAVE_MESSAGE}), "the older save replaced the newer one"
    assert [saved[0] for saved in newer_saves] == [200], "the newer save failed, so this proves nothing"
    chosen = _album_row(shared, shared.a)
    assert (chosen["origin"], chosen["revision"]) == ("user", _sha(shared.chosen_bytes))

    committed = adapter.save_snapshot(scanned, "watcher-repair", 2.0, expected_cover_mutation_revision=scan_revision)

    row = _album_row(shared, shared.a)
    assert (row["origin"], row["revision"], row["cover_path"]) == (
        "user", _sha(shared.chosen_bytes), chosen["cover_path"]), "the scan replaced the user's newest choice"
    stored = repository.build_track_file_entries_by_paths(shared.paths_a | shared.paths_b)
    for path in shared.paths_a:
        assert stored[path]["cover_path"] == chosen["cover_path"], "a track still records the scan's pick"
    assert stored[renamed]["title"] == "Renamed By The Scan", "the scan's other work was thrown away"
    # The kept covers are reported, and the caller lays them over its runtime entries (state.save_relation_snapshot).
    reported = (committed or {}).get("repaired_cover_entries") or {}
    assert set(reported) >= shared.paths_a, "the runtime is not told about the kept cover"
    for path in shared.paths_a:
        assert (reported[path]["cover_selection_origin"], reported[path]["cover_revision"]) == (
            "user", _sha(shared.chosen_bytes)), "the runtime shows the scan's pick"
    runtime = {path: {**entry, **reported.get(path, {})} for path, entry in scanned.items()}
    shown = [album for album in build_albums_from_file_cache(runtime, set())
             if shared.paths_a & {str(track.path) for track in album.tracks}]
    assert shown and {album.cover_revision for album in shown} == {_sha(shared.chosen_bytes)}
