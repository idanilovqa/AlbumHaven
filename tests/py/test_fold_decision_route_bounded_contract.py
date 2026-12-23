"""The fold decision route reads the edited albums, never the library (owner, 2026-11-22)."""
from __future__ import annotations

from contextlib import nullcontext

from tests.py.asgi_testing import create_test_asgi_app, decode_json, run_asgi_request
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.in_process_route_proofs import in_process_proof

PATHS = ("/music/Artist/Copy/01.flac", "/music/Artist/Copy/02.flac")


class _Rows:
    def __init__(self, rows, counts):
        self._rows, self._counts = rows, counts

    def fetchone(self):
        rows = self.fetchall()
        return rows[0] if rows else None

    def fetchall(self):
        self._counts.returned_rows += len(self._rows)
        return list(self._rows)


class _Library:
    """One edited album in a library of ``albums``: a read that names no edited album returns them all."""

    def __init__(self, albums, counts, revisions=None):
        self.albums, self.counts = albums, counts
        # Each read of the inventory revision takes the next one: a commit landing while the route decides.
        self.revisions = iter(revisions) if revisions is not None else None

    def execute(self, query, params=None):
        self.counts.sql_statements += 1
        text = " ".join(str(query).split()).lower()
        if text.startswith("set local statement_timeout"):
            rows = []
        elif "jsonb_to_recordset" in text and params and params.get("album_ids") == [1]:
            rows = [{
                "id": 1, "album_key": "artist::twin réléase", "track_paths": list(PATHS),
                "folds_into": ["/music/Artist/Twin/01.flac"], "folds_into_key": "artist::twin release",
                "was_folded": False, "was_folded_into_key": None, "was_folded_into": None,
            }]
        elif "copies.track_id" in text and params and set(params["paths"]) == set(PATHS):
            rows = [{
                "private_path": path, "library_id": 1, "track_id": number, "album_id": 1,
                "title": f"Song {number}", "disc_number": 1, "track_number": number, "duration_seconds": 180,
                "album_key": "artist::other release", "artist_id": 1, "release_year": 2026, "copies": 1,
            } for number, path in enumerate(PATHS, 1)]
        elif "owner.name as album_owner" in text and params:
            rows = [{
                "private_path": path, "track_id": number, "album_id": 1, "track_metadata": {},
                "album_key": "artist::other release", "album_owner": "Artist",
            } for number, path in enumerate(PATHS, 1)]
        elif "count(*) as files" in text and params and params.get("album_id") == 1:
            rows = [{"files": 2}]
        elif "candidates.album_key" in text and params and params.get("source_album_id") == 1:
            rows = []
        elif "separate_releases.release_key" in text:
            rows = []
        elif "inventory_mutation_revision" in text:
            rows = [{"inventory_mutation_revision": next(self.revisions) if self.revisions else 7}]
        else:
            rows = [{"id": index} for index in range(self.albums)]
        return _Rows(rows, self.counts)

    def rollback(self):
        pass


def _repository(counts, stored=PATHS):
    class Repository:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, paths):
            counts.candidate_rows += len(paths)
            return {
                path: {
                    "path": path, "album": "Other Release", "album_artist": "Artist", "artist": "Artist",
                    "year": 2026, "title": f"Song {number}", "track_number": number, "disc_number": 1,
                }
                for number, path in enumerate(sorted(paths), 1) if path in stored
            }

    return Repository


def _ask(tmp_path, monkeypatch, *, revisions, stored=PATHS):
    """The route's answer, the connections it leased and the refusals it logged."""
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import stray_fold_decision

    app = create_test_asgi_app(tmp_path / "fold-decision", monkeypatch)
    monkeypatch.setattr(routes, "_is_selected_postgres_library_browse_request", lambda _request: True)
    counts, leases, logged = OperationCounts(), [], []
    library = _Library(20, counts, revisions)

    def lease(url):
        leases.append(url)
        return nullcontext(library)

    class Logger:
        def warning(self, message, *args):
            logged.append(message % args)

    monkeypatch.setattr(stray_fold_decision, "leased_connection", lease)
    monkeypatch.setattr(stray_fold_decision, "PostgresLibraryBrowseRepository", _repository(counts, stored))
    monkeypatch.setattr(routes, "_asgi_logger", lambda _request: Logger())
    status, _headers, body = run_asgi_request(
        app, "POST", "/utilities/tag-editor/fold-decision",
        json_body={"updates": {path: {"album": "Twin Réléase"} for path in PATHS}},
    )
    return status, decode_json(body), len(leases), logged


def test_a_save_committing_during_the_decision_is_asked_once_more_and_answered(tmp_path, monkeypatch):
    """FTC-TAGS-031P (owner, 2026-12-11): the previous save moves the revision while the fold is decided."""
    # Read when the decision starts, inside it and once it is made; the re-ask reads the moved revision.
    status, decision, leases, logged = _ask(tmp_path, monkeypatch, revisions=[7, 7, 8, 8, 8, 8])

    assert status == 200, decision
    assert decision["ok"] is True and decision["reasked"] is True
    assert decision["inventory_mutation_revision"] == 8
    assert decision["albums"][0]["folds_into_key"] == "artist::twin release"
    assert leases == 2
    assert logged == []


def test_a_second_commit_during_the_re_ask_is_refused_and_logged(tmp_path, monkeypatch):
    status, decision, leases, logged = _ask(tmp_path, monkeypatch, revisions=[7, 7, 8, 8, 8, 9])

    assert status == 409
    assert decision["code"] == "outdated" and decision["reasked"] is True
    assert leases == 2, "exactly one re-ask"
    assert logged == ["The stray fold decision was refused: outdated after one re-ask."]


def test_a_missing_file_is_refused_without_a_re_ask(tmp_path, monkeypatch):
    status, decision, leases, logged = _ask(tmp_path, monkeypatch, revisions=[7], stored=PATHS[:1])

    assert status == 409
    assert decision == {"ok": False, "code": "outdated"}
    assert leases == 1
    assert logged == ["The stray fold decision was refused: outdated."]


def test_fold_decision_route_contract_reads_only_the_edited_albums_at_production_album_count(tmp_path, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import stray_fold_decision

    app = create_test_asgi_app(tmp_path / "fold-decision", monkeypatch)
    monkeypatch.setattr(routes, "_is_selected_postgres_library_browse_request", lambda _request: True)

    def run(albums: int) -> OperationCounts:
        counts = OperationCounts()
        library = _Library(albums, counts)

        monkeypatch.setattr(stray_fold_decision, "leased_connection", lambda _url: nullcontext(library))
        monkeypatch.setattr(stray_fold_decision, "PostgresLibraryBrowseRepository", _repository(counts))
        status, _headers, body = run_asgi_request(
            app, "POST", "/utilities/tag-editor/fold-decision",
            json_body={"updates": {path: {"album": "Twin Réléase"} for path in PATHS}},
        )
        decision = decode_json(body)
        assert status == 200, decision
        assert decision["albums"][0]["folds_into_key"] == "artist::twin release"
        assert decision["albums"][0]["card"] is None
        return counts

    measure_scale_pair(
        interaction_id="py:routes/api_wave_a_asgi_routes.py#tag_editor_fold_decision",
        small=20,
        large=160_000,
        run=run,
        budgets={"sql_statements": 10, "returned_rows": 12, "candidate_rows": 2},
        growth=("returned_rows", 0),
        registry=in_process_proof("py:routes/api_wave_a_asgi_routes.py#tag_editor_fold_decision")["registry"],
    )
