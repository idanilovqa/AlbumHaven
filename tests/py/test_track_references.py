"""The track reference store's caches, against a recording connection (no database)."""

from music_app.services.track_references import TrackReferenceStore

TRACK = r"C:\Music\Invented Band\First Record\01 Opening.flac"
FOLDER = r"C:\Music\Invented Band\First Record"


class Recorder:
    """Answers like the inventory: only TRACK is a track file of library 1."""

    def __init__(self):
        self.statements = []

    def __call__(self, _url, **_kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params):
        self.statements.append(" ".join(sql.split())[:6])
        library_id, paths = (params["library_id"], params["paths"]) if isinstance(params, dict) else params[:2]
        rows = [{"private_path": TRACK, "reference": "TrackReference00000001"}] if library_id == 1 and TRACK in paths else []
        if sql.lstrip().startswith("select 1"):
            rows = [{"?column?": 1}] if params == (1, TRACK) else []
        return type("Result", (), {"fetchall": lambda _self: rows, "fetchone": lambda _self: rows[0] if rows else None})()


def test_a_path_that_is_no_track_is_asked_again_only_after_its_miss_expires():
    now = [100.0]
    recorder = Recorder()
    store = TrackReferenceStore({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, connect=recorder, clock=lambda: now[0])

    assert store.references_for(1, [TRACK, FOLDER]) == {TRACK: "TrackReference00000001"}
    asked = len(recorder.statements)
    assert store.references_for(1, [TRACK, FOLDER]) == {TRACK: "TrackReference00000001"}
    now[0] += 59
    store.references_for(1, [FOLDER])
    assert len(recorder.statements) == asked
    now[0] += 2
    store.references_for(1, [FOLDER])
    assert len(recorder.statements) > asked


def test_the_legacy_track_check_asks_the_inventory_and_never_trusts_a_miss():
    recorder = Recorder()
    store = TrackReferenceStore({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, connect=recorder)
    store.references_for(1, [FOLDER])

    assert not store.is_track_file(1, FOLDER)
    assert recorder.statements[-1] == "select"
    assert store.is_track_file(1, TRACK)
    store.references_for(1, [TRACK])
    asked = len(recorder.statements)
    # A named file answers from memory.
    assert store.is_track_file(1, TRACK)
    assert len(recorder.statements) == asked
    assert not store.is_track_file(2, TRACK)


def test_a_database_that_cannot_answer_makes_every_track_lookup_not_found():
    import psycopg

    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship
    from music_app.services.track_references import track_path_for_actor

    def unreachable(_url, **_kwargs):
        raise psycopg.OperationalError("pool timeout")

    store = TrackReferenceStore({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, connect=unreachable)
    actor = CurrentActor(state=ActorState.ACTIVE, account_id=1, session_id=1, username_display="Owner",
                         current_library_id=1, library_relationships=(LibraryRelationship(1, "owner", True),))

    assert track_path_for_actor(store, actor, "TrackReference00000001") is None
    assert store.is_track_file(1, TRACK) is False
