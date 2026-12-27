"""The background job that reads sound files does a bounded piece of its queue a run."""
import contextlib
import logging
from types import SimpleNamespace

from music_app.services import lastfm_fingerprints as fingerprints
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair

_JOB_ID = "py:services/lastfm_fingerprints.py#run_fingerprint_job"


class _Connection:
    def __init__(self, counts):
        self.counts = counts

    def execute(self, *_statement):
        self.counts.count("sql_statements")
        return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    def commit(self):
        self.counts.count("transactions")


def test_a_fingerprint_run_opens_at_most_its_share_of_the_waiting_files(monkeypatch):
    from tests.py.test_library_route_bounded_contracts import _registered

    def run(waiting: int) -> OperationCounts:
        counts, rests = OperationCounts(), []
        files = [{"track_file_id": number, "private_path": f"{number}.flac", "file_size_bytes": 1, "modified_at": None}
                 for number in range(waiting)]

        def digest(path):
            counts.count("open_calls")
            if path == "0.flac":
                raise OSError
            return b"digest"

        def fingerprint(_path, _executable, _checkpoint):
            counts.count("open_calls")
            return b"sound"

        monkeypatch.setattr("music_app.services.postgres_connections.leased_connection",
                            lambda *_args, **_options: contextlib.nullcontext(_Connection(counts)))
        monkeypatch.setattr("music_app.services.ffmpeg_runtime.resolve_ffmpeg_executable", lambda: "ffmpeg")
        monkeypatch.setattr("music_app.worker.database_url", lambda _config: "")
        monkeypatch.setattr("music_app.worker.web_runs_background", lambda _config: False)
        monkeypatch.setattr(fingerprints, "_queue", lambda _config, delay: rests.append(delay))
        monkeypatch.setattr(fingerprints, "files_without_digest", lambda _connection, limit: files[:limit])
        monkeypatch.setattr(fingerprints, "due_files", lambda _connection, limit: files[:limit])
        monkeypatch.setattr(fingerprints, "audio_digest", digest)
        monkeypatch.setattr(fingerprints, "fingerprint_file", fingerprint)
        monkeypatch.setattr(fingerprints, "save_fingerprint", lambda *_arguments: set())
        fingerprints.run_fingerprint_job(SimpleNamespace(
            config={}, checkpoint=lambda: None, progress=lambda **_fields: None, logger=logging.getLogger(__name__)))
        # Both kinds of work were done, and the next run comes soon.
        assert counts.open_calls == min(waiting, fingerprints.DIGEST_FILES) + min(waiting, fingerprints.RUN_FILES)
        assert rests == [fingerprints.MIN_REST_SECONDS]
        return counts

    measure_scale_pair(run=run, **_registered(_JOB_ID))
