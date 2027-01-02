"""The reads a start runs on every warm connection: offline, on a connection that records its statements."""
from __future__ import annotations

from contextlib import contextmanager

from music_app.services import artist_labels, musicbrainz_correction_display
from music_app.services.postgres_first_requests import first_request_warmers, later_request_warmers

CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@127.0.0.1:1/app"}


class _Recording:
    def __init__(self):
        self.statements = []

    def execute(self, statement, parameters=None):
        self.statements.append((str(statement), parameters))
        return self

    def fetchall(self):
        return []

    def fetchone(self):
        return None


def test_every_gallery_connection_runs_a_gallery_pages_correction_and_label_reads_with_values_that_match_nothing():
    """A start's first gallery pages planned these statements themselves, on connections warmed for others. First
    of all: a start's first page often comes before the warm-up is through."""
    connection = _Recording()

    @contextmanager
    def connect(*_arguments, **_options):
        yield connection

    first_request_warmers(CONFIG)["browse"](connect)

    corrections, *labels = connection.statements[:3]
    assert corrections == (
        musicbrainz_correction_display._PAYLOAD_SQL, {"album_keys": ["/album-haven-warm-up/none"]})
    # Both label reads: a Latin form for the name, and the artists behind its "(qualifier)".
    label_reads = [parameters["artist_keys"] for _statement, parameters in labels]
    assert all("albumhavenwarmupnone" in key for keys in label_reads for key in keys)


def test_a_request_connection_runs_them_too_for_the_pages_that_find_every_gallery_connection_lent():
    connection = _Recording()

    @contextmanager
    def connect(*_arguments, **_options):
        yield connection

    first_request_warmers(CONFIG)["default"](connect)
    assert musicbrainz_correction_display._PAYLOAD_SQL not in dict(connection.statements), "not beside the first page"

    for step in later_request_warmers(CONFIG)["default"]:
        step(connect)
    assert musicbrainz_correction_display._PAYLOAD_SQL in dict(connection.statements)


def test_the_search_and_album_details_plans_are_left_for_after_the_first_page_one_statement_a_step(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository as Repository

    planned = []
    for name in ("plan_search_statements", "plan_album_tracks_statement", "plan_album_detail_statements"):
        monkeypatch.setattr(Repository, name, lambda _self, _name=name: planned.append(_name))

    @contextmanager
    def connect(*_arguments, **_options):
        yield _Recording()

    first_request_warmers(CONFIG)["browse"](connect)
    assert planned == []

    steps = []
    for step in later_request_warmers(CONFIG)["browse"]:
        step(connect)
        steps.append(list(planned))
        planned.clear()
    assert steps == [["plan_search_statements"], ["plan_album_tracks_statement"], ["plan_album_detail_statements"]]


def test_the_warm_reads_change_no_real_page(monkeypatch):
    """They are the page's own functions with their own connection: a page's call takes the pool's, as before."""
    asked = []
    monkeypatch.setattr(musicbrainz_correction_display, "gallery_addition_connection", lambda url: asked.append(url) or 1 / 0)
    monkeypatch.setattr(artist_labels, "gallery_addition_connection", lambda url: asked.append(url) or 1 / 0)

    @contextmanager
    def connect(*_arguments, **_options):
        yield _Recording()

    first_request_warmers(CONFIG)["browse"](connect)

    assert asked == []
