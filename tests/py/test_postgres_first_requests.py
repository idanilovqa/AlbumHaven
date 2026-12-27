"""The reads a start runs on every warm connection: offline, on a connection that records its statements."""
from __future__ import annotations

from contextlib import contextmanager

from music_app.services import artist_labels, musicbrainz_correction_display
from music_app.services.postgres_first_requests import first_request_warmers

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


def test_every_default_connection_runs_a_gallery_pages_correction_and_label_reads_with_values_that_match_nothing():
    """A start's first gallery pages planned these statements themselves, on connections warmed for others."""
    connection = _Recording()

    @contextmanager
    def connect(*_arguments, **_options):
        yield connection

    first_request_warmers(CONFIG)["default"](connect)

    by_statement = dict(connection.statements)
    assert by_statement[musicbrainz_correction_display._PAYLOAD_SQL] == {"album_keys": ["/album-haven-warm-up/none"]}
    label_reads = [parameters["artist_keys"] for _statement, parameters in connection.statements
                   if "artist_keys" in (parameters or {})]
    # Both label reads: a Latin form for the name, and the artists behind its "(qualifier)".
    assert len(label_reads) == 2, connection.statements
    assert all("albumhavenwarmupnone" in key for keys in label_reads for key in keys)


def test_the_warm_reads_change_no_real_page(monkeypatch):
    """They are the page's own functions with their own connection: a page's call takes the pool's, as before."""
    asked = []
    monkeypatch.setattr(musicbrainz_correction_display, "pooled_connection", lambda url: asked.append(url) or 1 / 0)
    monkeypatch.setattr(artist_labels, "pooled_connection", lambda url: asked.append(url) or 1 / 0)

    @contextmanager
    def connect(*_arguments, **_options):
        yield _Recording()

    first_request_warmers(CONFIG)["default"](connect)

    assert asked == []
