"""An edition Combine's tag saves, run by the Edits Queue writer's own task: one Edit Tags save per album, one after
another, each under the album key its files hold just before it runs. A save that fails ends the job with a
reason naming the album; one job runs at a time."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from music_app.routes import musicbrainz_corrections_writer_asgi as writer_module
from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter

ALBUMS = [
    {"title": "Tidal Atlas (CD 1)", "paths": ["K/01 - North Shore.flac"],
     "updates": {"K/01 - North Shore.flac": {"album": "Tidal Atlas", "disc_number": "1", "total_discs": "2"}}},
    {"title": "Tidal Atlas (CD 2)", "paths": ["K/2-01 - South Reef.flac"],
     "updates": {"K/2-01 - South Reef.flac": {"album": "Tidal Atlas", "disc_number": "2", "total_discs": "2"}}},
]


@pytest.fixture
def world(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes

    saves: list[dict] = []
    keys = {"K/01 - North Shore.flac": "harbor::tidal atlas (cd 1)", "K/2-01 - South Reef.flac": "harbor::tidal atlas (cd 2)"}
    reads: list[list[str]] = []
    results: list[object] = []

    async def run_edit_tags_payload(request, payload, *, history_scope, **_kwargs):
        saves.append({"payload": payload, "scope": history_scope})
        # An earlier save can change a later album's key: the next read must see it.
        keys["K/2-01 - South Reef.flac"] = "harbor::tidal atlas (cd 2, regrouped)"
        return results.pop(0) if results else {"ok": True}

    def current_album_key(_config, library_id, paths):
        reads.append(list(paths))
        found = {keys.get(path) for path in paths}
        return next(iter(found)) if len(found) == 1 and None not in found else None

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", run_edit_tags_payload)
    monkeypatch.setattr("music_app.services.album_folder_combine.current_album_key", current_album_key)
    class NoFileSteps:
        def __getattr__(self, name):
            pytest.fail(f"a tag job moves no file ({name})")

    monkeypatch.setattr(writer_module, "_file_steps", lambda _config: NoFileSteps())
    history: list[tuple[dict, object]] = []
    monkeypatch.setattr("music_app.services.log_history.append_log_history",
                        lambda _config, entry, *, scope: history.append((entry, scope)))
    app = SimpleNamespace(state=SimpleNamespace(config={}, library_state={"scan_in_progress": False}))
    return SimpleNamespace(writer=MusicBrainzCorrectionsWriter(app), saves=saves, reads=reads, keys=keys,
                           results=results, history=history)


def _run(world, albums=ALBUMS):
    async def go():
        job = world.writer.start_tag_job(actor_account_id=7, library_id=1, albums=albums)
        await world.writer.write_requested()
        return job
    return asyncio.run(go())


def test_each_album_saves_in_turn_under_the_key_its_files_hold_just_before(world):
    started = _run(world)
    assert started["running"] is True and started["albums"] == 2
    assert [save["payload"]["album"]["key"] for save in world.saves] == [
        "harbor::tidal atlas (cd 1)", "harbor::tidal atlas (cd 2, regrouped)"]
    assert world.reads == [ALBUMS[0]["paths"], ALBUMS[1]["paths"]], "each key is read just before its save"
    assert [save["payload"]["updates"] for save in world.saves] == [ALBUMS[0]["updates"], ALBUMS[1]["updates"]]
    assert all(save["payload"]["confirmed"] is True for save in world.saves)
    assert {(save["scope"].account_id, save["scope"].origin_kind) for save in world.saves} == {(7, "background")}
    assert world.writer.tag_job(started["id"]) == {
        "id": started["id"], "running": False, "albums": 2, "saved": 2, "error": None}


def test_a_failed_save_ends_the_job_naming_its_album(world):
    world.results.append({"ok": False, "error": "locked"})
    started = _run(world)
    assert len(world.saves) == 1, "the next album never saves after a failure"
    assert world.history == [], "a save that failed is Edit Tags' own failure entry, not a Combine tag entry"
    job = world.writer.tag_job(started["id"])
    assert job["running"] is False and job["saved"] == 0
    assert job["error"] == ('The tags of "Tidal Atlas (CD 1)" were not written. '
                            "Combine again to write the tags that are left.")


def test_files_no_longer_one_album_end_the_job_before_saving(world):
    world.keys["K/01 - North Shore.flac"] = None
    started = _run(world)
    assert world.saves == []
    assert world.writer.tag_job(started["id"])["error"].startswith('The tags of "Tidal Atlas (CD 1)" were not written.')


def test_one_tag_job_runs_at_a_time_and_an_unknown_job_is_none(world):
    async def go():
        first = world.writer.start_tag_job(actor_account_id=7, library_id=1, albums=ALBUMS)
        second = world.writer.start_tag_job(actor_account_id=7, library_id=1, albums=ALBUMS)
        await world.writer.write_requested()
        return first, second
    first, second = asyncio.run(go())
    assert first is not None and second is None
    assert world.writer.tag_job("nope") is None


def test_each_saved_album_reaches_log_history_with_its_tags_old_to_new(world):
    albums = [{**ALBUMS[1], "previous": {"K/2-01 - South Reef.flac": {
        "album": "Tidal Atlas (CD 2)", "disc_number": 1, "total_discs": None}}}]
    _run(world, albums)
    [(entry, scope)] = world.history
    assert (scope.library_id, scope.account_id, scope.origin_kind) == (1, 7, "background")
    assert (entry["event_type"], entry["album"], entry["file_names"]) == (
        "album_combine_tags", "Tidal Atlas (CD 2)", ["2-01 - South Reef.flac"])
    assert entry["message"] == ('2-01 - South Reef.flac: Album "Tidal Atlas (CD 2)" → "Tidal Atlas", '
                                'Disc "1" → "2", Discs (blank) → "2"')
