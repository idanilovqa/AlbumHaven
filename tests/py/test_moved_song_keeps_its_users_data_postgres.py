"""A moved song and its album stay the same database records with a new path, so what the user gave them stays.

One check of the records per way, and one check per kind of the user's data. The ways: the app's move out of New
Arrivals to the library and to the hoard (the route's handler), a folder renamed or moved to another library folder
while the watcher runs, and a rename no event reported, found by a catch-up or by a Full Rescan.
Real tagged FLAC files, the app's own writes and reads, a throwaway database. A failure says what is lost and
whether its rows are still stored under the old path.
"""
import shutil
import struct
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import decode_json
from tests.py.live_route_scans import live_asgi_app
from tests.py.test_isolated_postgres_live import _finish_live_reconciliation, watcher_repair_inventory  # noqa: F401
from tests.py.test_missing_album_reachability_postgres import _scan
from tests.py.test_moved_album_cover_path_postgres import _choose_with_the_local_select_route
from tests.py.test_shared_folder_cover_choice_postgres import _jpeg

ALBUM = "Moved Album"
SONG = "01 First.flac"
PLAYED = "2026-12-01T10:00:00+00:00"


def _write_song(path, title, number):
    from mutagen.flac import FLAC

    # 44.1 kHz, 2 channels, 16 bits, 60 seconds.
    packed = (44100 << 44) | (1 << 41) | (15 << 36) | (44100 * 60)
    info = struct.pack(">HH", 4096, 4096) + bytes(6) + packed.to_bytes(8, "big") + bytes(16)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fLaC" + bytes((0x80,)) + len(info).to_bytes(3, "big") + info + bytes(4096))
    audio = FLAC(path)
    for key, value in {"title": title, "album": ALBUM, "artist": "Owner", "albumartist": "Owner",
                       "tracknumber": str(number), "date": "2026"}.items():
        audio[key] = [value]
    audio.save()


def _connect(library):
    return isolatedPostgres._connect(library.setup_url)


def _song_row(library, path):
    with _connect(library) as connection:
        return connection.execute(
            """select t.id as track_id, t.track_key, a.album_key, a.metadata, a.cover_path
               from library.local_track_files f join library.local_tracks t on t.id = f.track_id
               left join library.local_albums a on a.id = t.album_id where f.private_path = %s""",
            (str(path),),
        ).fetchone()


# --- One kind of the user's data each: the app's own write, the app's own read at a path, its stored rows.

def _preferences(library):
    from music_app.services.track_preferences_postgres import PostgresTrackPreferencesStore

    return PostgresTrackPreferencesStore(library.config)


def _save_preference(library, path, **overlay):
    _preferences(library).save_track_preference(
        path, {"rating": None, "love_tier": "off", **overlay},
        account_id=library.account_id, library_id=library.library_id)


def _read_preference(field):
    return lambda library, path: (_preferences(library).load_track_preferences(
        [path], account_id=library.account_id, library_id=library.library_id).get(path) or {}).get(field)


def _save_play(library, path):
    from music_app.services.listen_history_postgres import PostgresListenHistoryAdapter

    PostgresListenHistoryAdapter(library.config).save_items(
        [{"id": "play-1", "path": path, "played_at": PLAYED, "scrobbled": True}])


def _save_measured_listen(library, path):
    with _connect(library) as connection:
        connection.execute(
            """insert into integration.listen_history (library_id, account_id, track_id, track_key, played_at,
                 source_family, source_entry_id, scrobble_status, measurement_version, device_id, session_id,
                 measured_listened_seconds, max_measured_contiguous_seconds, last_sequence, finalized)
               values (%s, %s, %s, %s, %s, 'rendered_local_listen_session', 'measured-1', 'scrobbled',
                       'rendered-pcm-v1', %s, %s, 60, 60, 1, true)""",
            (library.library_id, library.account_id, _song_row(library, path)["track_id"], path, PLAYED,
             uuid4(), uuid4()))


def _read_plays(library, path):
    from music_app.services.listen_history_postgres import PostgresListenHistoryAdapter

    return PostgresListenHistoryAdapter(library.config).load_scrobbled_play_count_lookup([path]).get(path, 0)


def _save_exception(library, path):
    from music_app.services.rule_state_postgres import RuleStatePostgresAdapter

    assert RuleStatePostgresAdapter(library.config).upsert_exception_overrides({path: "Interview"}) == "applied"


def _read_exception(library, path):
    from music_app.services.rule_state_postgres import RuleStatePostgresAdapter

    return RuleStatePostgresAdapter(library.config).load_exception_overrides().get(path)


def _loops(library):
    from music_app.services.saved_loops_postgres import SavedLoopsPostgresAdapter

    return SavedLoopsPostgresAdapter(library.config)


def _save_loop(library, path):
    _loops(library).add_scoped_loop(account_id=library.account_id, library_id=library.library_id, item={
        "id": "loop-1", "source_path": path, "path": str(library.loops / "loop-1.wav"),
        "start_seconds": 1, "end_seconds": 5})


def _read_loops(library, path):
    """The loops the app lists for the song at this path."""
    song = f"track:{_song_row(library, path)['track_id']}"
    items = _loops(library).load_scoped_loops(account_id=library.account_id, library_id=library.library_id)
    return [item["id"] for item in items if item["song_key"] == song]


def _save_album_rating(library, path):
    with _connect(library) as connection:
        connection.execute(
            """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
               values (%s, %s, %s, 8, 'user')
               on conflict (account_id, library_id, album_key) do update set rating = 8, provenance = 'user'""",
            (library.account_id, library.library_id, _song_row(library, path)["album_key"]))


def _read_album_rating(library, path):
    from music_app.services.album_ratings_postgres import PostgresAlbumRatingsService

    key = _song_row(library, path)["album_key"]
    return (PostgresAlbumRatingsService(library.config).load_album_ratings([key]).get(key) or {}).get("rating")


def _choose_cover(library, path):
    album = _song_row(library, path)
    chosen = Path(path).parent / "chosen.jpg"
    paths = {str(song) for song in Path(path).parent.glob("*.flac")}
    _choose_with_the_local_select_route(library, library.config, album, paths, chosen)


def _read_cover_choice(library, path):
    album = _song_row(library, path)
    cover = Path(album["cover_path"] or "missing")
    return (album["metadata"].get("cover_selection_origin"), cover.name, cover.parent == Path(path).parent,
            cover.is_file())


KINDS = {
    "song_rating": (lambda l, p: _save_preference(l, p, rating=4), _read_preference("rating"), 4,
                    "select 1 from app.track_preferences where track_key = %(path)s and rating = 4"),
    "love": (lambda l, p: _save_preference(l, p, love_tier="loved"), _read_preference("love_tier"), "loved",
             "select 1 from app.track_preferences where track_key = %(path)s and love_tier = 'loved'"),
    "scrobbled_play": (_save_play, _read_plays, 1,
                       "select 1 from integration.listen_history where track_key = %(path)s"),
    "measured_listen": (_save_measured_listen, _read_plays, 1,
                        "select 1 from integration.listen_history where track_id = %(track_id)s"),
    "song_exception": (_save_exception, _read_exception, "Interview",
                       "select 1 from library.exception_overrides where track_key = %(path)s"),
    "saved_loop": (_save_loop, _read_loops, ["loop-1"],
                   "select 1 from app.saved_loops where track_id = %(track_id)s"),
    "album_rating": (_save_album_rating, _read_album_rating, 8,
                     "select 1 from app.album_ratings where album_key = %(album_key)s and rating = 8"),
    "cover_choice": (_choose_cover, _read_cover_choice, ("user", "chosen.jpg", True, True),
                     "select 1 from library.local_albums where album_key = %(album_key)s"
                     " and metadata->>'cover_selection_origin' = 'user'"),
}


# --- The three ways.

def _entries(root, folder):
    from music_app.services.metadata import read_metadata_for_file

    category = {"new_arrivals_roots": "new_arrivals", "main_library_roots": "main_library"}.get(root["category"], "hoard")
    return [{**read_metadata_for_file(path), "path": str(path), "library_root_id": root["id"],
             "library_root_category": category, "cover_path": str(folder / "cover.jpg")}
            for path in sorted(folder.glob("*.flac"))]


def _seed(library, root, relative):
    folder = Path(root["path"]) / relative
    _write_song(folder / SONG, "First", 1)
    _write_song(folder / "02 Second.flac", "Second", 2)
    (folder / "cover.jpg").write_bytes(_jpeg("newer", 1200))
    (folder / "chosen.jpg").write_bytes(_jpeg("chosen", 600))
    library.seed(*_entries(root, folder))
    return folder


def _reconcile(library, request):
    from music_app.services.exception_overrides import load_exception_overrides
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    result = TargetedLibraryReconciler(
        library.config, repository=library.adapter, root_definitions=library.roots,
        exception_overrides_provider=lambda: load_exception_overrides(library.config),
        wait=lambda _seconds: None,
    ).reconcile(request)
    assert result.health == "healthy", result.health


def _move_by_app(action, root_index):
    def move(library, folder, monkeypatch):
        from music_app.routes.api_wave_a_asgi_routes import _utilities_move_album_response

        album_key = _song_row(library, folder / SONG)["album_key"]
        app = live_asgi_app(library, library.scratch, monkeypatch)
        # The route's own handler: capability.move is unavailable, so the policy refuses the request itself.
        response = _utilities_move_album_response(SimpleNamespace(app=app), {
            "confirmed": True, "action": action, "album_key": album_key})
        assert response.status_code == 200, decode_json(response.body)
        return next(Path(library.roots[root_index]["path"]).rglob(SONG)).parent
    return move


def _rename(folder, target=None):
    target = target or folder.with_name("Renamed Folder")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(folder, target)
    return target


def _report_the_move(library, folder, moved):
    from music_app.services.library_event_coordinator import TargetedMove, TargetedReconciliationRequest

    source, destination = (next(root for root in library.roots if path.is_relative_to(root["path"]))
                           for path in (folder, moved))
    _reconcile(library, TargetedReconciliationRequest(root_id=destination["id"], moves=(TargetedMove(
        source=folder, destination=moved, source_root_id=source["id"], destination_root_id=destination["id"],
        is_directory=True),)))


def _move_seen_by_the_watcher(root_index):
    def move(library, folder, _monkeypatch):
        moved = _rename(folder, Path(library.roots[root_index]["path"]) / "Owner" / "Renamed Folder")
        _report_the_move(library, folder, moved)
        return moved
    return move


def _rename_found_by_a_catch_up(library, folder, _monkeypatch):
    from music_app.services.library_event_coordinator import TargetedReconciliationRequest

    renamed, root = _rename(folder), Path(library.roots[0]["path"])
    _reconcile(library, TargetedReconciliationRequest(
        root_id=library.roots[0]["id"], paths=frozenset({root}), deleted_subtrees=frozenset({root})))
    return renamed


def _rename_found_by_a_full_rescan(library, folder, _monkeypatch):
    renamed = _rename(folder)
    _scan(library, _entries(library.roots[0], renamed))
    return renamed


# Each way, and the root its album starts in: 0 the main library, 1 the hoard, 2 New Arrivals.
WAYS = {
    "app_move_to_library": (_move_by_app("move_to_library", 0), 2),
    "app_move_to_hoard": (_move_by_app("move_to_hoard", 1), 2),
    "watched_rename": (_move_seen_by_the_watcher(0), 0),
    "watched_move_to_another_root": (_move_seen_by_the_watcher(1), 0),
    "unseen_rename_catch_up": (_rename_found_by_a_catch_up, 0),
    "unseen_rename_full_rescan": (_rename_found_by_a_full_rescan, 0),
}


@pytest.fixture
def library(watcher_repair_inventory, tmp_path, monkeypatch):  # noqa: F811
    from music_app.services import state
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    fixture = watcher_repair_inventory
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    arrivals = {"id": "repair-arrivals", "path": str(tmp_path / "New Arrivals"), "category": "new_arrivals_roots"}
    main, hoard = fixture.roots
    for root in (main, hoard, arrivals):
        Path(root["path"]).mkdir(parents=True, exist_ok=True)
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [main], "hoarding_library_roots": [hoard], "new_arrivals_roots": [arrivals],
        "move_policy": {"move_new_arrivals_to": hoard["id"]}})
    fixture.roots.append(arrivals)
    # The journal is drained in the test, not by a background thread that outlives it.
    monkeypatch.setattr(state, "queue_journaled_relation_drain", lambda *_args, **_kwargs: None)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        owner = connection.execute(
            """select b.account_id, l.id as library_id from app.bootstrap_owners b
               join library.libraries l on l.owner_account_id = b.account_id and l.name = 'Local Library'
                 and l.library_kind = 'local' where b.owner_key = 'local-bootstrap-owner'""").fetchone()
        connection.execute(
            "insert into library.library_memberships (library_id, account_id, membership_role)"
            " values (%s, %s, 'owner') on conflict (library_id, account_id) do nothing",
            (owner["library_id"], owner["account_id"]))
    actor = CurrentActor(
        state=ActorState.ACTIVE, account_id=owner["account_id"], session_id=1, username_display="Move test",
        is_bootstrap_owner=True, current_library_id=owner["library_id"],
        library_relationships=(LibraryRelationship(owner["library_id"], "owner", True),))
    return SimpleNamespace(**vars(fixture), actor=actor, account_id=owner["account_id"],
                           library_id=owner["library_id"], loops=tmp_path / "Loops", scratch=tmp_path)


@pytest.mark.parametrize("way", WAYS)
def test_live_a_moved_song_and_its_album_stay_the_same_records(library, monkeypatch, way):
    move, root_index = WAYS[way]
    folder = _seed(library, library.roots[root_index], "Owner/Old Folder")

    def records(path):
        with _connect(library) as connection:
            return connection.execute(
                """select f.id as file, t.id as song, a.id as album from library.local_track_files f
                   join library.local_tracks t on t.id = f.track_id join library.local_albums a on a.id = t.album_id
                   where f.private_path = %s""", (str(path),)).fetchone()

    before = records(folder / SONG)
    new_folder = move(library, folder, monkeypatch)
    _finish_live_reconciliation(library.config)

    after, left = records(new_folder / SONG), records(folder / SONG)
    assert after is not None, "the moved song is not in the library"
    kept = {name: after[name] == before[name] for name in ("album", "song", "file")}
    assert kept == {"album": True, "song": True, "file": True} and left is None, (
        f"{way}: same record {kept}; a record left under the old path: {left is not None}")


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("way", WAYS)
def test_live_the_users_data_follows_a_moved_song(library, monkeypatch, way, kind):
    save, read, expected, stored_rows = KINDS[kind]
    move, root_index = WAYS[way]
    folder = _seed(library, library.roots[root_index], "Owner/Old Folder")
    old_path = str(folder / SONG)
    before = _song_row(library, old_path)
    save(library, old_path)
    assert read(library, old_path) == expected, "the test did not store what it checks"

    new_folder = move(library, folder, monkeypatch)
    if way.startswith("app_move") and kind == "song_exception":
        # The app moves an album; a song kept out of it goes along with the folder, and the watcher reports that.
        _report_the_move(library, folder, new_folder)
    _finish_live_reconciliation(library.config)

    new_path = str(new_folder / SONG)
    after = _song_row(library, new_path)
    assert after is not None, "the moved song is not in the library"
    found = read(library, new_path)
    with _connect(library) as connection:
        kept = len(connection.execute(stored_rows, {
            "path": old_path, "track_id": before["track_id"], "album_key": before["album_key"]}).fetchall())
        old_track = connection.execute(
            "select 1 from library.local_tracks where id = %s", (before["track_id"],)).fetchone() is not None
    assert found == expected, (
        f"{kind} LOST by {way}: now {found!r}; rows still stored under the old name: {kept}; "
        f"same track row: {after['track_id'] == before['track_id']}; old track row still there: {old_track}")
