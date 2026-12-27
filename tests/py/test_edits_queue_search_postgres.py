"""The Edits Queue's search on real isolated PostgreSQL (0774): what a comparison stores for a change, and what a typed
query lists and counts."""
from __future__ import annotations

import json
import uuid

from music_app.services import replaced_files_postgres
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_postgres import _corrections
from tests.py.test_musicbrainz_release_identity_postgres import NOW


def _queue(service, query=""):
    """The queue as its page shows it: every listed row by where it stands, and each kind's counts."""
    queue = service.edits_queue_sections(**({"query": query} if query else {}))
    rows, counts = set(), {}
    for section, part in queue["sections"].items():
        for kind in part["kinds"]:
            counts[(section, kind["kind"])] = (kind["albums"], kind["rows"])
            albums = part["pages"][kind["kind"]]["albums"]
            assert (len(albums), sum(len(album["rows"]) for album in albums)) == (kind["albums"], kind["rows"]), \
                "a kind counts exactly the rows its page lists"
            rows |= {(section, kind["kind"], album["album_key"], row["field"], row["disc_number"], row["track_number"])
                     for album in albums for row in album["rows"]}
    return rows, counts, queue


def _searched(monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    repository.refresh(observed_at=NOW)
    return setup_url, MusicBrainzCorrectionService(repository, now=lambda: NOW)


def test_a_comparison_stores_what_each_change_is_found_by(monkeypatch):
    setup_url, _service = _searched(monkeypatch)

    with isolatedPostgres._connect(setup_url) as connection:
        stored = {(row["album_key"], row["field"], row["track_number"]): row["search_text"] for row in connection.execute(
            "select album_key, field, track_number, search_text"
            " from library.local_album_musicbrainz_correction_rows").fetchall()}

    assert stored and all(stored.values()), "every stored change has its search text"
    # The album's artist and title, the song as its tag names it, and the new value; each once.
    assert stored[("rel-cedar", "title", 1)] == "amberline\nambercedar\ndontwander"
    assert stored[("rel-harbor", "album", 0)] == "amberline\nharborfield\nharbourfield"


def test_a_search_lists_and_counts_only_the_changes_it_finds(monkeypatch):
    _setup_url, service = _searched(monkeypatch)
    whole, counts, queue = _queue(service)
    cedar = {row for row in whole if row[2] == "rel-cedar"}
    assert cedar and cedar < whole and "partial" not in queue

    # By the artist: both albums are that artist's, so every change.
    assert _queue(service, "amberline")[:2] == (whole, counts)
    # By the album: only that album's changes, in both sections.
    found, found_counts, queue = _queue(service, "Amber  CEDAR")
    assert found == cedar and queue["partial"] is False
    assert sum(rows for _albums, rows in found_counts.values()) == len(cedar)
    # By a song, as its tag names it and without its apostrophe: only that song's changes.
    song = {row for row in cedar if row[5] == 1}
    assert song and _queue(service, "dont wander")[0] == song
    # By a value, before or after the change.
    title = {row for row in whole if row[2] == "rel-harbor" and row[3] == "album"}
    assert title and _queue(service, "harbour")[0] == title
    assert _queue(service, "harbor field")[0] == {row for row in whole if row[2] == "rel-harbor"}
    # Every word must be found in the change; a word found nowhere lists nothing.
    assert _queue(service, "cedar harbour")[0] == set()
    nothing, no_counts, queue = _queue(service, "lighthouse")
    assert (nothing, no_counts) == (set(), {}) and queue["sections"]["review"]["pages"] == {}
    # Write to files writes the whole queue: its count is the same, searched or not.
    assert queue["write_count"] == service.edits_queue_sections()["write_count"]


def test_a_search_brings_everything_it_found_whatever_is_closed_and_says_when_it_read_only_a_part(monkeypatch):
    _setup_url, service = _searched(monkeypatch)
    whole, counts, _queue_read = _queue(service)
    closed = frozenset(kind for _section, kind in counts)

    found = service.edits_queue_sections(query="amberline", collapsed=closed)

    listed = {(section, kind) for section, part in found["sections"].items() for kind in part["pages"]}
    assert listed == set(counts), "a closed kind's found rows come with the search: it has no further page"
    assert all(page["more"] is False for part in found["sections"].values() for page in part["pages"].values())
    assert found["partial"] is False
    # One section alone lists that section's part of the same search.
    one = service.edits_queue(section="review", query="amberline")
    assert one["kinds"] == found["sections"]["review"]["kinds"]

    # With more changes than a search reads, it lists the albums of those it read and says it is a part.
    monkeypatch.setattr("music_app.services.musicbrainz_corrections.SEARCH_ROW_LIMIT", 1)
    part = service.edits_queue_sections(query="amberline")
    shown = {album["album_key"] for section in part["sections"].values() for page in section["pages"].values()
             for album in page["albums"]}
    assert part["partial"] is True and shown and shown <= {row[2] for row in whole}


def test_a_finished_file_change_keeps_the_search_text_of_its_queue_row(monkeypatch):
    setup_url, _service = _searched(monkeypatch)

    with isolatedPostgres._connect(setup_url) as connection:
        row = dict(connection.execute(
            "select library_id, album_key, field, disc_number, track_number, current_value, proposed_value, search_text"
            " from library.local_album_musicbrainz_correction_rows where album_key = 'rel-cedar' and track_number = 1"
            " and field = 'title'").fetchone())
        connection.execute(replaced_files_postgres._START_CHANGE_SQL, {
            **{name: row[name] for name in ("library_id", "album_key", "field", "disc_number", "track_number",
                                            "current_value", "proposed_value")},
            "kind": "one_file_split", "made": None, "run_id": str(uuid.uuid4()),
            "old_file": json.dumps({"1": {"name": "One.ape", "state": "in_bin", "reason": None}})})
        kept = connection.execute(
            "select search_text from library.replaced_file_changes where album_key = 'rel-cedar'").fetchone()

    assert kept["search_text"] == row["search_text"] == "amberline\nambercedar\ndontwander"


def test_changes_stored_before_the_search_take_their_text_from_stored_values_in_batches_with_progress(monkeypatch):
    """The one-time fill: no comparison, a batch of albums per transaction, a run row that says how far it is."""
    from music_app.services import musicbrainz_corrections_search as search

    setup_url, service = _searched(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        row = dict(connection.execute(
            "select library_id, album_key, field, disc_number, track_number, current_value, proposed_value"
            " from library.local_album_musicbrainz_correction_rows where album_key = 'rel-cedar' and track_number = 1"
            " and field = 'title'").fetchone())
        connection.execute(replaced_files_postgres._START_CHANGE_SQL, {
            **row, "kind": "one_file_split", "made": None, "run_id": str(uuid.uuid4()),
            "old_file": json.dumps({"1": {"name": "One.ape", "state": "in_bin", "reason": None}})})
        before = {stored["id"]: stored["search_text"] for stored in connection.execute(
            "select id, search_text from library.local_album_musicbrainz_correction_rows").fetchall()}
        # As a database stood before the search: no change has a text, and nothing has changed in the albums.
        connection.execute("update library.local_album_musicbrainz_correction_rows set search_text = null")
        connection.execute("update library.replaced_file_changes set search_text = null")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = 'search-text'")
        signatures = connection.execute(
            "select album_key, signature, computed_at from library.local_album_musicbrainz_corrections"
            " order by album_key").fetchall()
    assert _queue(service, "harbor")[0] == set(), "not found before the fill"

    monkeypatch.setattr(search, "FILL_ALBUMS", 1)
    monkeypatch.setattr(search, "FILL_FILE_CHANGES", 1)
    progress = []
    with isolatedPostgres._connect(setup_url) as connection:
        while True:
            more = search.fill_search_texts(connection)
            runs = connection.execute(
                "select total_albums, checked_albums, completed_at is not null as completed"
                " from library.musicbrainz_correction_refresh_runs where reason = 'search-text'").fetchall()
            progress.append([(run["checked_albums"], run["total_albums"], run["completed"]) for run in runs])
            if not more:
                break
        after = {stored["id"]: stored["search_text"] for stored in connection.execute(
            "select id, search_text from library.local_album_musicbrainz_correction_rows").fetchall()}
        kept = connection.execute("select search_text from library.replaced_file_changes").fetchall()
        unchanged = connection.execute(
            "select album_key, signature, computed_at from library.local_album_musicbrainz_corrections"
            " order by album_key").fetchall()
        assert search.fill_search_texts(connection) is False, "a finished fill finds no open run and stops"
        assert connection.execute("select count(*) as n from library.musicbrainz_correction_refresh_runs"
                                  " where reason = 'search-text'").fetchone()["n"] == 1

    albums = len({key for key in (stored["album_key"] for stored in unchanged)})
    assert after == before, "each change has the text its comparison would store"
    assert [change["search_text"] for change in kept] == ["amberline\nambercedar\ndontwander"]
    assert list(map(dict, unchanged)) == list(map(dict, signatures)), "no album is compared again"
    # The file change's batch first, then an album a batch, then the pass that finds none left and completes.
    assert progress[0] == [(0, albums, False)] and progress[-1] == [(albums, albums, True)]
    assert [step[0][0] for step in progress[1:albums + 1]] == list(range(1, albums + 1))
    assert all(step[0][2] is False for step in progress[:albums + 1]), "completed only once nothing is left"
    assert _queue(service, "harbor")[0], "found once filled"


def test_the_fill_steps_aside_for_a_request_before_every_batch_and_a_new_library_has_nothing_to_walk(monkeypatch):
    from music_app.services import foreground_requests, musicbrainz_corrections_search as search
    from music_app.services.musicbrainz_corrections_postgres import _LOCK_SQL

    setup_url, service = _searched(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        # The refresh above opened and completed the run at once: every change had its text, no album was walked.
        assert [dict(run) for run in connection.execute(
            "select total_albums, checked_albums, cursor_album_key, completed_at is not null as completed"
            " from library.musicbrainz_correction_refresh_runs where reason = 'search-text'").fetchall()] == [
                {"total_albums": 0, "checked_albums": 0, "cursor_album_key": None, "completed": True}]
        connection.execute("update library.local_album_musicbrainz_correction_rows set search_text = null")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = 'search-text'")
        albums = connection.execute("select count(distinct album_key) as n"
                                    " from library.local_album_musicbrainz_correction_rows").fetchone()["n"]
    monkeypatch.setattr(search, "FILL_ALBUMS", 1)
    steps = []

    def step_aside():
        # A request that came during the last batch has the corrections lock at once: it waited for that batch alone.
        with isolatedPostgres._connect(setup_url) as request, request.transaction():
            request.execute("set local lock_timeout = '1ms'")
            request.execute(_LOCK_SQL)
        steps.append("aside")

    monkeypatch.setattr(foreground_requests, "step_aside", step_aside)
    batches = search.fill_search_texts
    monkeypatch.setattr("music_app.services.musicbrainz_corrections_postgres.fill_search_texts",
                        lambda connection, **options: steps.append("batch") or batches(connection, **options))

    with isolatedPostgres._connect(setup_url) as connection:
        service._repository._fill_search_texts(connection)

    # An album a batch, the completing pass and the pass that finds no run; a request goes first before each.
    assert steps == ["aside", "batch"] * (albums + 2)
    assert _queue(service, "harbor")[0]


def test_a_search_finds_waiting_look_ups_in_the_whole_queue_also_those_queued_before_the_search(monkeypatch):
    from music_app.services import musicbrainz_corrections_search as search, musicbrainz_lookup_queue_postgres as queue

    setup_url, service = _searched(monkeypatch)
    lookups = queue.MusicBrainzLookupQueuePostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    ask = {"target_kind": "album", "mode": "queue", "actor_account_id": None, "observed_at": NOW}
    lookups.request(album_key="rel-cedar", **ask)
    with isolatedPostgres._connect(setup_url) as connection:
        queue.queue_album_lookup(connection, album_key="rel-harbor", actor_account_id=None, observed_at=NOW)

    def found(query):
        return [row["album_key"] for row in service.edits_queue_sections(query=query)["lookups"]]

    assert found("cedar") == ["rel-cedar"] and found("harbor") == ["rel-harbor"], "either way of queueing names it"
    assert found("amberline") == ["rel-cedar", "rel-harbor"], "by the artist, oldest first"
    assert found("amberline cedar") == ["rel-cedar"], "every word"
    assert "lookups" not in service.edits_queue_sections(), "the whole queue's look ups are read by their own page"
    monkeypatch.setattr("music_app.services.musicbrainz_corrections_postgres.SEARCH_LOOKUPS", 1)
    monkeypatch.setattr(queue, "QUEUED_PAGE", 1)
    part = service.edits_queue_sections(query="amberline")
    assert part["partial"] is True and len(part["lookups"]) == 1
    first = lookups.list_lookups()
    assert (len(first["queued"]), first["queued_count"]) == (1, 2), "the first page counts the whole queue"
    monkeypatch.setattr("music_app.services.musicbrainz_corrections_postgres.SEARCH_LOOKUPS", 100)

    with isolatedPostgres._connect(setup_url) as connection:
        # As look ups queued before the search stood.
        connection.execute("update ops.musicbrainz_lookup_requests set search_text = null")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = 'search-text'")
    assert found("amberline") == []
    with isolatedPostgres._connect(setup_url) as connection:
        while search.fill_search_texts(connection):
            pass
    assert found("amberline") == ["rel-cedar", "rel-harbor"]
