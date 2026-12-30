"""The library owner's manual MusicBrainz lookups in the enrichment worker (Delivery 2, S5)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain
from music_app.services.musicbrainz_lookup_queue_postgres import MANUAL_LOOKUP_PRIORITY, start_album_lookup
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor

NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)


class Lookups:
    def __init__(self, calls):
        self.calls = calls

    def advance(self, *, observed_at):
        self.calls.append(("advance", observed_at))


class Artists:
    def __init__(self, calls, processed=True):
        self.calls, self.processed = calls, processed

    def process_next(self, *, worker_id):
        self.calls.append("artist")
        return {"processed": self.processed, "state": "succeeded" if self.processed else "idle"}


class Albums:
    def __init__(self, calls, manual=()):
        self.calls, self.manual = calls, list(manual)

    def queue_artist(self, local_artist_id):
        self.calls.append(("queue", local_artist_id))

    def process_next(self, *, worker_id, min_priority=None):
        self.calls.append(("album", min_priority))
        if min_priority is not None:
            return self.manual.pop(0) if self.manual else {"processed": False, "state": "idle"}
        return {"processed": True, "state": "succeeded"}


def test_each_step_advances_the_lookups_and_runs_a_manual_album_lookup_before_the_artist_backlog():
    calls = []
    chain = MusicBrainzEnrichmentChain(Artists(calls), Albums(calls, [{"processed": True, "state": "succeeded"}]),
                                       lookups=Lookups(calls), now=lambda: NOW)

    chain.process_next(worker_id="w")
    chain.process_next(worker_id="w")

    assert calls == [("advance", NOW), ("album", MANUAL_LOOKUP_PRIORITY),
                     ("advance", NOW), ("album", MANUAL_LOOKUP_PRIORITY), "artist"]


def test_the_songs_of_a_looked_up_loose_album_run_right_after_the_manual_albums():
    calls = []

    class Loose:
        def process_next(self, *, worker_id, min_priority=None):
            calls.append(("loose", min_priority))
            return {"processed": True, "state": "certain"}

    chain = MusicBrainzEnrichmentChain(Artists(calls), Albums(calls), lookups=Lookups(calls), now=lambda: NOW,
                                       loose_tracks_processor=Loose())
    assert chain.process_next(worker_id="w")["processed"]
    assert calls == [("advance", NOW), ("album", MANUAL_LOOKUP_PRIORITY), ("loose", MANUAL_LOOKUP_PRIORITY)]


def test_without_a_lookup_queue_the_chain_keeps_its_order():
    calls = []
    chain = MusicBrainzEnrichmentChain(Artists(calls, processed=False), Albums(calls))

    chain.process_next(worker_id="w")

    assert calls == ["artist", ("album", None)]


def test_an_edit_the_user_submitted_has_its_artist_and_albums_asked_about_again():
    calls = []

    class Contributions:
        def fill_next(self):
            return False

        def take_due_lookups(self, *, now):
            calls.append(("due", now))
            return {"artists": [7], "discogs_releases": [4501],
                    "series": [{"library_id": 1, "mbid": "s", "release_groups": ["in", "not yet", "in too", "no answer", "never asked"]}]}

        def store_series_albums(self, **albums):
            calls.append(("series", albums))

        def store_discogs_link(self, **link):
            calls.append(("link", link))

    chain = MusicBrainzEnrichmentChain(Artists(calls), Albums(calls), now=lambda: NOW, contributions=Contributions(),
                                       ask_artist=lambda local_artist_id: calls.append(("ask", local_artist_id)),
                                       ask_discogs_link=lambda _id: {"classification": "complete", "release_mbids": ["m"]},
                                       ask_release_group=lambda mbid: calls.append(("ask group", mbid)) or (
                                           {} if mbid == "no answer" else
                                           {"release_group": {"series": [{"mbid": "s"}] if mbid.startswith("in") else []}}))

    chain.process_next(worker_id="w")

    assert calls == [("due", NOW), ("link", {"discogs_release_id": 4501, "release_mbids": ["m"]}),
                     *(("ask group", mbid) for mbid in ("in", "not yet", "in too", "no answer")),
                     ("series", {"library_id": 1, "series_mbid": "s", "release_group_mbids": ["in", "in too"]}),
                     ("ask", 7), ("queue", 7), "artist"]


class Repository:
    def __init__(self):
        self.claims, self.enqueued = [], 0

    def claim_due_job(self, **kwargs):
        self.claims.append(kwargs.get("min_priority"))
        return None

    def enqueue(self, **kwargs):
        self.enqueued += 1
        return 0

    def claim_transliteration(self, **_kwargs):
        return None

    def track_recordings_batch(self, **_kwargs):
        return {"albums": [], "waiting": 0}

    def claim_work_originals(self, **_kwargs):
        return []

    def refresh_latin_titles(self, **_kwargs):
        return 0


def test_a_manual_only_album_claim_never_sweeps_the_library():
    repository = Repository()
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=None, now=lambda: NOW)

    assert processor.process_next(worker_id="w", min_priority=MANUAL_LOOKUP_PRIORITY) == {
        "processed": False, "state": "idle"}
    assert (repository.claims, repository.enqueued) == ([MANUAL_LOOKUP_PRIORITY], 0)

    processor.process_next(worker_id="w")
    assert (repository.claims[-1], repository.enqueued) == (None, 1)


class Rows:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class Connection:
    """Answers the request with a new row, as the database does, and keeps every statement."""

    def __init__(self, state):
        self.state, self.statements = state, []

    def execute(self, sql, params):
        assert sql % {name: "null" for name in params}, "each statement binds what it names"
        self.statements.append(sql)
        return Rows({"id": 7, "state": self.state, "batch_id": 3})


@pytest.mark.parametrize("ended", [False, True])
def test_a_worker_step_asks_and_settles_only_where_a_running_lookups_job_ended(ended):
    from contextlib import nullcontext

    from music_app.services import musicbrainz_lookup_queue_postgres as module

    statements = []

    class Step:
        def execute(self, sql, _params=None):
            statements.append(sql)
            return Rows({"ended": ended})

        def transaction(self):
            return nullcontext()

    module.MusicBrainzLookupQueuePostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=lambda _url: nullcontext(Step())
    ).advance(observed_at=NOW)

    assert ((module._ASK_SONGS_SQL in statements), (module._SETTLE_SQL in statements)) == (ended, ended)
    assert len(statements) == (6 if ended else 4)


def test_a_lookup_reads_the_active_library_once():
    """The statements after the first name the request by its id: they read neither the owner nor the library again."""
    for state in ("queued", "running"):
        connection = Connection(state)

        start_album_lookup(connection, album_key="album", actor_account_id=None, observed_at=NOW)

        assert len(connection.statements) == 3
        assert ["app.bootstrap_owners" in sql for sql in connection.statements] == [True, False, False]
        assert all("requests.id = %(request_id)s" in sql or "where id = %(request_id)s" in sql
                   for sql in connection.statements[1:])
