"""The Series tree pass's queue (migration 0398), without a database."""
from __future__ import annotations

from music_app.services import series_tree_projection
from music_app.worker import REGISTRY, load_registry

CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://series-tree.invalid/db",
          series_tree_projection.ENABLED_KEY: "1"}


def test_the_evaluation_reads_the_named_albums_tracks_with_the_gallerys_eligibility_rule():
    from music_app.services.library_browse_postgres import _eligible_album_tracks_cte_sql

    assert _eligible_album_tracks_cte_sql(candidate_albums_only=True) in series_tree_projection._evaluate_sql()


def test_worker_mode_queues_one_keyed_job_on_the_projections_lane(monkeypatch):
    import music_app.worker as worker

    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda config, kind, **options: queued.append((kind, options)))
    series_tree_projection.queue_maintenance({**CONFIG, "ALBUM_HAVEN_BACKGROUND_MODE": "worker"})
    assert queued == [(series_tree_projection.JOB_KIND, {"dedupe_key": "local"})]
    load_registry()
    assert REGISTRY.kinds[series_tree_projection.JOB_KIND].lane == "projections"


def test_in_process_a_waiting_pass_absorbs_every_later_request(monkeypatch):
    submitted = []
    monkeypatch.setattr(series_tree_projection._EXECUTOR, "submit", lambda *args: submitted.append(args))
    monkeypatch.setattr(series_tree_projection, "_QUEUED", set())
    for _ in range(100):
        series_tree_projection.queue_maintenance(CONFIG)
    assert len(submitted) == 1
    series_tree_projection.queue_maintenance({**CONFIG, "ALBUM_HAVEN_APP_DATABASE_URL": ""})
    series_tree_projection.queue_maintenance({**CONFIG, "SHARED_LIBRARY_BROWSE_ONLY": True,
                                              "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://other.invalid/db"})
    assert len(submitted) == 1


def test_the_pass_backfills_to_completion_then_drains_until_a_short_batch(monkeypatch):
    steps = iter([{"checked": 500, "total": 700, "completed": False},
                  {"checked": 700, "total": 700, "completed": True}, None])
    drains = iter([series_tree_projection.BATCH_SIZE, 3])
    monkeypatch.setattr(series_tree_projection, "backfill_batch", lambda connection, **_kwargs: next(steps))
    monkeypatch.setattr(series_tree_projection, "drain", lambda connection: next(drains))

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            opened.append(1)
            return False

    from music_app.services import library_browse_postgres

    monkeypatch.setattr(library_browse_postgres.PostgresLibraryBrowseRepository, "_connect_to_database",
                        lambda self: Connection())
    reported, checkpoints, opened = [], [], []
    series_tree_projection.maintain(CONFIG, report=reported.append, checkpoint=lambda: checkpoints.append(1))
    assert [step["checked"] for step in reported] == [500, 700]
    assert len(checkpoints) == 3
    assert opened == [1], 'one connection for the whole pass'
