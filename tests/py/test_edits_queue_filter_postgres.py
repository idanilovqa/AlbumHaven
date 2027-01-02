"""The Edits Queue by state on real isolated PostgreSQL (0961): the stored states follow every change of a row, the
filter lists exactly what it counts, and Approve all and Undo all decide exactly what it lists."""
from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path

import pytest

from music_app.services import edits_queue_flat_order as flat_order
from music_app.services import edits_queue_states as states
from music_app.services.edits_queue_flat_pages import EditsQueueFlatPages
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository, recount_albums
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_runs_testing import decision_runs
from tests.py.test_edits_queue_search_postgres import _searched
from tests.py.test_musicbrainz_corrections_postgres import library_writes_tags
from tests.py.test_musicbrainz_corrections_scale_postgres import (
    PRODUCTION, READ_BUDGET, SMALL, _add_albums, _corrections_of, _rows_read,
)
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

GROUPS = "library.local_album_musicbrainz_correction_groups"
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
FAILURES = "library.local_album_musicbrainz_correction_failures"
RUNS = "library.musicbrainz_correction_refresh_runs"
_KEY = ("field", "disc_number", "track_number", "current_value", "proposed_value")


def _choice(service, *keys, kinds=()):
    """The filter of the menu's choices, as the page sends it."""
    known = {choice["key"]: choice for choice in service.edits_queue_sections()["choices"]}
    return states.queue_filter([state for key in keys for state in known[key]["states"]],
                               [state for key in keys for state in known[key]["left"]], kinds)


def _grouped(service, wanted, query=""):
    """The listed rows by album and change, each with its state; the counts must be the rows listed."""
    queue = service.edits_queue_sections(wanted=wanted, **({"query": query} if query else {}))
    listed = {}
    for section, part in queue["sections"].items():
        for kind in part["kinds"]:
            albums = service.edits_queue_page(section=section, kind=kind["kind"], after=None, limit=50,
                                              wanted=wanted)["albums"] if not query else \
                part["pages"][kind["kind"]]["albums"]
            assert sum(len(album["rows"]) for album in albums) == kind["rows"], (section, kind)
            listed |= {(album["album_key"], *(row[field] for field in _KEY)): row["state"]
                       for album in albums for row in album["rows"]}
    return listed


def _flat(service, wanted):
    page = service.edits_queue_flat_page(after=None, limit=50, wanted=wanted)
    assert page["next"] is None
    return {(album["album_key"], *(row[field] for field in _KEY)): row["state"]
            for album in page["albums"] for row in album["rows"]}


def _states(service):
    """How many changes stand in each stored state."""
    counted = {}
    for row in service.queue_filter_counts()["counts"]:
        counted[row["state"]] = counted.get(row["state"], 0) + row["rows"]
    return {state: rows for state, rows in counted.items() if rows}


def _queue(monkeypatch):
    setup_url, service = _searched(monkeypatch)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}
    flat = EditsQueueFlatPages(config, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, MusicBrainzCorrectionService(service._repository, flat_pages=flat, now=lambda: NOW)


def _named(key):
    return {"album_key": key[0], **dict(zip(_KEY, key[1:], strict=True))}


def _decide(service, decision, key, *, from_states):
    assert service._repository.decide(decision=decision, from_states=from_states, rows=[_named(key)],
                                      actor_account_id=None, observed_at=NOW) == 1


def test_every_change_stands_in_exactly_one_state_and_follows_each_decision_at_once(monkeypatch):
    _url, service = _queue(monkeypatch)
    waiting = _grouped(service, _choice(service, "pending"))
    applied = _grouped(service, _choice(service, "applied"))
    whole = len(waiting) + len(applied)
    assert waiting and applied and set(waiting.values()) == {"pending"}
    before = _states(service)
    assert before == {"state_pending": len(waiting), "state_applied": len(applied)} and sum(before.values()) == whole

    first, *others = sorted(waiting)
    _decide(service, "approved", first, from_states=("pending",))
    assert _states(service) == {state: rows for state, rows in
                                {**before, "state_pending": len(others), "state_approved": 1}.items() if rows}
    assert _grouped(service, _choice(service, "to_write")) == {first: "approved"}
    assert first not in _grouped(service, _choice(service, "pending"))

    service._repository.decide(decision=None, from_states=("approved",), rows=[_named(first)], actor_account_id=None,
                               observed_at=NOW)
    assert _states(service) == before

    undone = min(applied)
    _decide(service, "undone", undone, from_states=("applied",))
    assert _grouped(service, _choice(service, "undone")) == {undone: "undone"}
    assert sum(_states(service).values()) == whole, "a change is never counted twice or lost"


def test_grouped_flat_and_the_search_list_the_same_changes_under_every_choice(monkeypatch):
    _url, service = _queue(monkeypatch)
    whole = _grouped(service, None)
    _decide(service, "approved", min(key for key, state in whole.items() if state == "pending"), from_states=("pending",))
    _decide(service, "undone", min(key for key, state in whole.items() if state == "applied"), from_states=("applied",))

    seen = {}
    for choice in states.CHOICES:
        wanted = _choice(service, choice)
        seen[choice] = _grouped(service, wanted)
        assert _flat(service, wanted) == seen[choice], choice
        assert _grouped(service, wanted, "amberline") == seen[choice], f"{choice}: every album is that artist's"
    assert seen["pending"] and len(seen["to_write"]) == len(seen["undone"]) == 1

    both = _choice(service, "pending", "undone")
    assert _grouped(service, both) == {**seen["pending"], **seen["undone"]} == _flat(service, both)
    only_case = _choice(service, kinds=["case"])
    case = _grouped(service, only_case)
    assert case and set(case) < set(whole) and _flat(service, only_case) == case
    assert _grouped(service, _choice(service, "pending", kinds=["case"])) == {
        key: state for key, state in case.items() if state == "pending"}


def test_a_change_undone_while_it_waited_stays_listed_where_it_was_and_is_redone_from_there(monkeypatch):
    _url, service = _queue(monkeypatch)
    before = _grouped(service, None)
    waited = min(key for key, state in before.items() if state == "pending")
    applied = min(key for key, state in before.items() if state == "applied")

    def decide(action, section, key):
        assert service.decide_rows(action=action, section=section, rows=[_named(key)], actor_account_id=None) == 1

    decide("undo", "review", waited)
    decide("undo", "applied", applied)
    undone = _choice(service, "undone")
    both = {waited: "undone", applied: "undone"}
    assert _grouped(service, undone) == _flat(service, undone) == _grouped(service, undone, "amberline") == both
    counts = {row["state"]: row["rows"] for row in service.queue_filter_counts()["counts"] if "undone" in row["state"]}
    assert counts == {"state_undone": 1, "state_undone_waited": 1}, "each counted under Undone"
    # The queue itself, and a filter of its kinds alone, list both as undone: each in the section it was undone in.
    kinds = sorted({kind["kind"] for part in service.edits_queue_sections(wanted=undone)["sections"].values()
                    for kind in part["kinds"]})
    for listed in (_grouped(service, None), _flat(service, None)):
        assert (listed[waited], listed[applied]) == ("undone", "undone")
        assert {key: state for key, state in listed.items() if key not in both} == \
            {key: state for key, state in before.items() if key not in both}, "no other change moved"
    of_kinds = _grouped(service, _choice(service, kinds=kinds))
    assert (of_kinds[waited], of_kinds[applied]) == ("undone", "undone")
    sections = {(album["album_key"], *(row[field] for field in _KEY)): section
                for section, part in service.edits_queue_sections()["sections"].items() for kind in part["kinds"]
                for album in service.edits_queue_page(section=section, kind=kind["kind"], after=None, limit=50)["albums"]
                for row in album["rows"]}
    assert (sections[waited], sections[applied]) == ("review", "applied")

    decide("redo", "review", waited)
    assert _grouped(service, undone) == {applied: "undone"}
    assert _grouped(service, _choice(service, "to_write")) == {waited: "approved"}

    # Cleared, or its days over, it leaves the queue; Problematic Files keeps it.
    decide("undo", "review", waited)
    assert service.clear_applied(actor_account_id=None) > 0
    assert _grouped(service, undone) == _flat(service, undone) == {}


def test_the_album_after_a_redone_changes_own_is_the_one_listed_after_it_whatever_the_letters(monkeypatch, capsys):
    setup_url, service = _queue(monkeypatch)
    titles = ["Zulu", "\u00c9t\u00e9", "Eta", "etude", "\u0416\u0430\u0440", "\u041b\u0435\u0442\u043e", "\u6d77\u8fba", "'Quoted", "(Brackets)", "\u00d8rken", "Orken", "10 Lamps"]
    _add_albums(setup_url, 1, len(titles), waiting=len(titles))
    with isolatedPostgres._connect(setup_url) as connection:
        for number, title in enumerate(titles, 1):
            connection.execute("update library.local_albums set title = %s where album_key = %s", (title, f"scale::{number}"))
            connection.execute("update integration.musicbrainz_releases set title = %s where mbid = md5(%s)::uuid",
                               (f"{title} (Deluxe)", f"scale{number}"))
            connection.execute("update integration.musicbrainz_release_groups set title = %s where mbid = md5(%s)::uuid",
                               (title, f"scale group{number}"))
        rules = connection.execute("select datcollate, datlocprovider from pg_database where datname = current_database()").fetchone()
    MusicBrainzCorrectionsPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                                             connect=lambda _url: isolatedPostgres._connect(setup_url)).refresh(observed_at=NOW)
    wanted = _choice(service, "pending", "to_write", "undone")
    chosen = {}
    for key, state in _grouped(service, wanted).items():
        if key[0].startswith("scale::") and state == "pending":
            chosen.setdefault(key[0], key)
    kinds = {album["album_key"]: kind["kind"]
             for kind in service.edits_queue_sections(wanted=wanted)["sections"]["review"]["kinds"]
             for album in service.edits_queue_page(section="review", kind=kind["kind"], after=None, limit=50, wanted=wanted)["albums"]
             for row in album["rows"]
             if chosen.get(album["album_key"], ())[1:] == tuple(row[field] for field in _KEY)}
    assert len(chosen) == len(titles) and set(chosen) <= set(kinds)

    def listed(section, kind, **page):
        return service.edits_queue_page(section=section, kind=kind, wanted=wanted, **{"after": None, "limit": 50, **page})["albums"]

    by_code = 0
    for album_key, key in chosen.items():
        kind = kinds[album_key]
        assert service.decide_rows(action="undo", section="review", rows=[_named(key)], actor_account_id=None) == 1
        # Undone, it stands where it waited.
        own = next(album for album in listed("review", kind) if album["album_key"] == album_key)
        following = listed("review", kind, after=(own["sort_title"], album_key), limit=1)
        assert service.decide_rows(action="redo", section="review", rows=[_named(key)], actor_account_id=None) == 1
        order = [album["album_key"] for album in listed("review", kind)]
        assert [album["album_key"] for album in following] == order[order.index(album_key) + 1:][:1], own["sort_title"]
        names = [album["sort_title"] for album in listed("review", kind)]
        by_code += names != sorted(names)
    with capsys.disabled():
        print(f"\n[edits-queue-order] {dict(rules)}: {'other than' if by_code else 'the same as'} the order of the letters' codes")


def test_clear_applied_also_takes_an_album_whose_only_undone_change_had_waited(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    waited = min(_grouped(service, _choice(service, "pending")))
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_rows"
                           " where album_key = %s and mode = 'auto'", (waited[0],))
        recount_albums(connection, [waited[0]])
    _decide(service, "undone", waited, from_states=("pending",))
    undone = _choice(service, "undone")
    assert _grouped(service, undone) == {waited: "undone"}
    assert service.clear_applied(actor_account_id=None) > 0
    assert _grouped(service, undone) == {}


def test_to_be_written_is_the_buttons_count_also_after_the_changes_left_the_queue(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    library_writes_tags(setup_url, True)
    wanted = _choice(service, "to_write")
    listed = _grouped(service, wanted)
    assert len(listed) == service.edits_queue_sections()["write_count"] > 0

    assert service.clear_applied(actor_account_id=None) > 0
    assert _grouped(service, _choice(service, "applied")) == {}, "they left the queue"
    assert set(_grouped(service, wanted)) == set(_flat(service, wanted)) == set(listed)
    assert service.edits_queue_sections()["write_count"] == len(listed)

    # Display only again: the automatic ones are shown, not written.
    library_writes_tags(setup_url, False)
    assert _grouped(service, _choice(service, "to_write")) == {}
    assert service.edits_queue_sections()["write_count"] == 0


def test_a_change_that_could_not_be_written_says_why_until_a_write_saves_it_or_the_album_loses_it(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    library_writes_tags(setup_url, True)
    repository = service._repository
    before = _states(service)
    key = min(_grouped(service, _choice(service, "to_write")))
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = %s",
                                        (key[0],)).fetchone()["library_id"]

    def write(reason):
        repository.record_write_outcome(library_id=library_id, album_key=key[0], rows=[_named(key)], reason=reason,
                                        observed_at=NOW)

    write("The file is in use.")
    failed = _choice(service, "failed")
    assert set(_grouped(service, failed)) == set(_flat(service, failed)) == {key}
    expected = {**before, "state_applied": before["state_applied"] - 1, "state_failed_applied": 1}
    assert _states(service) == {state: rows for state, rows in expected.items() if rows}
    [row] = [row for part in service.edits_queue_sections(wanted=failed)["sections"].values()
             for page in part["pages"].values() for album in page["albums"] for row in album["rows"]]
    assert row["reason"] == "The file is in use."
    assert key in _grouped(service, _choice(service, "to_write")), "the next run tries it again"
    assert service.edits_queue_sections()["write_count"] == len(_grouped(service, _choice(service, "to_write")))

    write(None)
    assert _states(service) == before

    # A waiting change was not to be written, so it cannot fail; one the album no longer has forgets that it did.
    waiting = min(_grouped(service, _choice(service, "pending")))
    repository.record_write_outcome(library_id=library_id, album_key=waiting[0], rows=[_named(waiting)],
                                    reason="No.", observed_at=NOW)
    assert _grouped(service, failed) == {}
    write("The file is in use.")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'recompute'"
                           " where album_key = %s", (key[0],))
        connection.execute("update library.local_tracks set title = 'Something Else' where track_number = %s and album_id ="
                           " (select id from library.local_albums where album_key = %s)", (key[3], key[0]))
        ids = [row["id"] for row in connection.execute("select id from library.local_albums where album_key = %s",
                                                       (key[0],)).fetchall()]
    repository.refresh(album_ids=ids, observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        assert not connection.execute(f"select 1 from {FAILURES}").fetchall()
    assert "state_failed_applied" not in _states(service)


@pytest.mark.parametrize("action,choice,sections", [
    ("undo", ("pending",), ["review", "applied"]), ("undo", ("applied",), ["review", "applied"]),
    ("approve", ("pending",), ["review"]),
])
def test_approve_all_and_undo_all_decide_exactly_what_the_filter_lists(monkeypatch, action, choice, sections):
    _url, service = _queue(monkeypatch)
    service._repository = runs = decision_runs(service._repository)
    before = _grouped(service, None)
    wanted = _choice(service, *choice)
    listed = _grouped(service, wanted)
    assert listed and set(listed) < set(before)

    started = runs.start(action=action, sections=sections, actor_account_id=None, observed_at=NOW, queue_filter=wanted)
    assert started["total_changes"] == len(listed)
    while runs.decide_next(observed_at=NOW)[0]:
        pass

    after = _grouped(service, None)
    changed = {key for key in before if after.get(key) != before[key]}
    assert changed == set(listed), "nothing the filter hides"
    assert runs.latest()["checked_changes"] == len(listed)


def test_undo_all_of_a_filtered_list_leaves_the_albums_other_fields_and_never_parts_a_title_from_its_edition(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    service._repository = runs = decision_runs(service._repository)
    with isolatedPostgres._connect(setup_url) as connection:
        # One album whose title, edition and year change by themselves, the first two as the comparison joins them.
        connection.execute("delete from library.local_album_musicbrainz_correction_rows where album_key = 'rel-harbor'")
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, mode, joined_kind, search_text)"
            " select library_id, album_key, own.field, 0, 0, own.old, own.new, own.kind, 'auto', own.joined, 'harbor'"
            " from library.local_albums cross join (values"
            " ('album', 'Harbor Fild (Deluxe)', 'Harbor Field', 'album_title', 'album_title'),"
            " ('edition', '', 'Deluxe', 'edition_suffix', 'album_title'), ('year', '1994', '1987', 'original_year', null))"
            " own(field, old, new, kind, joined) where album_key = 'rel-harbor'")
        recount_albums(connection, ["rel-harbor"])

    def undone(kinds):
        wanted = _choice(service, "applied", kinds=kinds)
        listed = _grouped(service, wanted)
        assert runs.start(action="undo", sections=["review", "applied"], actor_account_id=None, observed_at=NOW,
                          queue_filter=wanted)["total_changes"] == len(listed)
        while runs.decide_next(observed_at=NOW)[0]:
            pass
        states_now = {key[1]: state for key, state in _grouped(service, None).items() if key[0] == "rel-harbor"}
        return {key[1] for key in listed}, states_now

    assert undone(["original_year"]) == ({"year"}, {"year": "undone", "album": "applied", "edition": "applied"})
    assert _grouped(service, _choice(service, kinds=["edition_suffix"])) == {}, "the edition stands with its title"
    assert undone(["album_title"]) == ({"album", "edition"}, dict.fromkeys(("album", "edition", "year"), "undone"))


def test_a_run_of_one_kind_leaves_the_others(monkeypatch):
    _url, service = _queue(monkeypatch)
    service._repository = runs = decision_runs(service._repository)
    before = _grouped(service, None)
    wanted = _choice(service, kinds=["case"])
    listed = _grouped(service, wanted)
    assert listed and set(listed) < set(before)

    assert runs.start(action="undo", sections=["review", "applied"], actor_account_id=None, observed_at=NOW,
                      queue_filter=wanted)["total_changes"] == len(listed)
    while runs.decide_next(observed_at=NOW)[0]:
        pass

    after = _grouped(service, None)
    assert {key for key in before if after.get(key) != before[key]} == set(listed)


def _before_the_fill(setup_url):
    """The library as 0961 found it: no album stored by state, and no fill."""
    with isolatedPostgres._connect(setup_url) as connection:
        wanted = _stored(connection)
        connection.execute(f"delete from {GROUPS} where left(section, 6) = 'state_'")
        connection.execute(f"delete from {RUNS} where reason = '{states.FILL_REASON}'")
        connection.execute("update library.musicbrainz_edits_queue_fills set states_ready = false")
    return wanted


def _stored(connection):
    return [row["row"] for row in connection.execute(
        f"select to_jsonb(stored) as row from {GROUPS} stored where left(section, 6) = 'state_'"
        " order by album_key, section, grouping, leaves_at::text").fetchall()]


def _sections_of(setup_url, album_key):
    with isolatedPostgres._connect(setup_url) as connection:
        return [row["section"] for row in connection.execute(
            f"select distinct section from {GROUPS} where album_key = %s order by section", (album_key,)).fetchall()]


def test_the_filter_gives_no_number_until_every_album_is_stored_by_state(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    _add_albums(setup_url, 1, SMALL)
    monkeypatch.setattr(states, "_BATCH_SQL", states._BATCH_SQL.replace(f"limit {states.FILL_ALBUMS}", "limit 4"))
    listed = _grouped(service, None)
    wanted = _before_the_fill(setup_url)
    pending = _choice(service, "pending")

    def told():
        found = service.queue_filter_counts()
        opened = service.edits_queue_sections()
        assert found["ready"] is opened["states_ready"] and opened["sections"]["review"]["kinds"], "the list opens as before"
        if not found["ready"]:
            assert found["counts"] == [] and service.edits_queue_sections(wanted=pending) is None
        return found["ready"]

    assert told() is False
    from music_app.services.musicbrainz_corrections_postgres import _LOCK_SQL, _active_library_cte

    ready, active = [], _active_library_cte()
    with isolatedPostgres._connect(setup_url) as connection:
        while True:
            with connection.transaction():
                unopened = states.unopened_fill(connection, active_library=active)
                connection.execute(_LOCK_SQL)
                batch = states.next_fill_batch(connection, unopened=unopened, active_library=active)
                if batch is None:
                    break
                if batch[1]:
                    recount_albums(connection, batch[1])
                states.move_fill_on(connection, *batch)
            ready.append(told())
        assert len(ready) > 2 and ready == [False] * (len(ready) - 1) + [True]
        assert _stored(connection) == wanted, "the fill stores what a comparison stores"
    assert _grouped(service, None) == listed


def test_whether_the_states_are_filled_is_read_by_the_librarys_key_and_not_from_the_runs(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    _before_the_fill(setup_url)
    assert service.queue_filter_counts()["ready"] is False
    service._repository.refresh(observed_at=NOW)
    assert service.queue_filter_counts()["ready"] is True
    # The runs grow with every refresh of all albums: the answer does not look through them.
    assert "refresh_runs" not in states.READY_SQL and "refresh_runs" not in flat_order.FLAT_READY_SQL
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(f"delete from {RUNS}")
        assert [tuple(row.values()) for row in connection.execute(
            "select states_ready from library.musicbrainz_edits_queue_fills").fetchall()] == [(True,)]
    assert service.queue_filter_counts()["ready"] is True


def test_the_fill_steps_aside_and_a_second_refresh_fills_nothing(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    wanted = _before_the_fill(setup_url)
    service._repository.refresh(observed_at=NOW)
    assert service.queue_filter_counts()["ready"] is True
    with isolatedPostgres._connect(setup_url) as connection:
        assert _stored(connection) == wanted
        [run] = connection.execute(f"select checked_albums, total_albums from {RUNS} where reason = %s",
                                   (states.FILL_REASON,)).fetchall()
    assert run["checked_albums"] == run["total_albums"] > 0
    service._repository.refresh(observed_at=NOW + timedelta(hours=1))
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute(f"select count(*) as n from {RUNS} where reason = %s",
                                  (states.FILL_REASON,)).fetchone()["n"] == 1


def test_a_filtered_queue_reads_one_page_and_its_counts_at_production_album_count(monkeypatch, capsys):
    """Every read of the filter is bounded at 15,000 albums. What the fill and one decision take is printed."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)

    def reads():
        def of(read):
            def interaction(connection, repository):
                from contextlib import nullcontext

                flat = EditsQueueFlatPages({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                                           connect=lambda _url: nullcontext(connection))
                read(MusicBrainzCorrectionService(repository, flat_pages=flat, now=lambda: NOW))
            return _rows_read(setup_url, interaction)

        applied, pending = (states.queue_filter(states.CHOICES[key], (), ()) for key in ("applied", "pending"))
        return {
            "counts": of(lambda service: service.queue_filter_counts()),
            "opening": of(lambda service: service.edits_queue_sections(wanted=pending)),
            "grouped": of(lambda service: service.edits_queue_page(section="applied", kind="case", after=None, limit=50,
                                                                   wanted=applied)),
            "flat": of(lambda service: service.edits_queue_flat_page(after=None, limit=50, wanted=applied)),
        }

    _add_albums(setup_url, 1, SMALL)
    small = reads()
    _add_albums(setup_url, SMALL + 1, PRODUCTION)
    large = reads()
    _before_the_fill(setup_url)
    laps = []
    moved = states.move_fill_on
    monkeypatch.setattr(states, "move_fill_on", lambda *args: (laps.append(time.perf_counter()), moved(*args))[1])
    started = time.perf_counter()
    _corrections_of(setup_url).refresh(observed_at=NOW)
    ended = time.perf_counter()
    batches = [after - before for before, after in zip([started, *laps], laps, strict=False)]
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url),
        on_change=lambda _keys: None)
    decided = time.perf_counter()
    repository.decide(decision="approved", from_states=("pending",), rows=[
        {"album_key": "scale::1", "field": "edition", "disc_number": 0, "track_number": 0, "current_value": "",
         "proposed_value": "Deluxe"}], actor_account_id=None, observed_at=NOW)
    with capsys.disabled():
        print(f"\n[queue-states] rows read, small {small}, large {large}; fill {ended - started:.2f} s in {len(laps)}"
              f" batches, longest {max(batches) * 1000:.1f} ms; one approval"
              f" {(time.perf_counter() - decided) * 1000:.1f} ms", flush=True)
    assert {read: (small[read], rows) for read, rows in large.items() if rows > READ_BUDGET} == {}


def test_the_fill_stores_an_album_whose_only_change_was_undone_while_it_waited(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    _add_albums(setup_url, 1, 1)
    waited = next(key for key, state in _grouped(service, None).items() if key[0] == "scale::1" and state == "pending")
    assert service.decide_rows(action="undo", section="review", rows=[_named(waited)], actor_account_id=None) == 1
    undone = _choice(service, "undone")
    assert _grouped(service, undone)[waited] == "undone"
    # As before the states: nothing of it is stored by state; the queue lists it where it waited.
    _before_the_fill(setup_url)
    assert _sections_of(setup_url, "scale::1") == ["needed", "review"]

    service._repository.refresh(observed_at=NOW)

    assert service.queue_filter_counts()["ready"] is True
    assert _grouped(service, undone)[waited] == "undone"


def test_the_fill_stores_an_album_that_had_rows_and_no_stored_group_at_all(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    _add_albums(setup_url, 1, 1)
    waited = next(key for key, state in _grouped(service, None).items() if key[0] == "scale::1" and state == "pending")
    assert service.decide_rows(action="undo", section="review", rows=[_named(waited)], actor_account_id=None) == 1
    _before_the_fill(setup_url)
    # A release found by sound needs no correction in Problematic Files: undone, nothing listed its album.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_correction_rows set kind = 'sound_release'"
                           " where album_key = 'scale::1'")
        connection.execute("update library.local_album_musicbrainz_corrections set review_count = 0, correction_count = 0"
                           " where album_key = 'scale::1'")
        connection.execute(f"delete from {GROUPS} where album_key = 'scale::1'")

    service._repository.refresh(observed_at=NOW)

    assert service.queue_filter_counts()["ready"] is True
    assert _sections_of(setup_url, "scale::1") == ["review", states.UNDONE_WAITED]


def test_0987_lists_the_changes_undone_before_it_again_and_stores_no_other_album_anew(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    before = _grouped(service, None)
    waited = sorted(key for key, state in before.items() if state == "pending")[:2]
    for key in waited:
        assert service.decide_rows(action="undo", section="review", rows=[_named(key)], actor_account_id=None) == 1
    columns = "album_key, section, grouping, sort_title, flat_artist, flat_title, row_count, leaves_at::text, album_count"
    totals = ("select section, grouping, leaves_at::text, sum(album_count) as albums, sum(row_count) as rows from"
              " library.musicbrainz_correction_group_counts group by 1, 2, 3 having sum(row_count) <> 0 order by 1, 2, 3")

    def stored(connection):
        return (connection.execute(f"select {columns}, xmin::text as written from {GROUPS} order by 1, 2, 3, 8").fetchall(),
                connection.execute(totals).fetchall())

    with isolatedPostgres._connect(setup_url) as connection:
        wanted = stored(connection)
        # As stored before: an undone change that had waited has its state's group alone.
        assert connection.execute(f"delete from {GROUPS} where section = 'review' and leaves_at < 'infinity'").rowcount == \
            len({key[0] for key in waited})
    assert not set(waited) & set(_grouped(service, None)), "as before: only the filter lists them"

    migration = next(MIGRATIONS.glob("0987_*.sql")).read_text(encoding="utf-8")
    assert migration.count("undone.leaves_at > now()") == 1
    with isolatedPostgres._connect(setup_url) as connection:
        # The changes of this test were undone at its own hour.
        # Sent without parameters: a migration is several statements.
        connection.execute(migration.replace("undone.leaves_at > now()",
                                             f"undone.leaves_at > '{NOW.isoformat()}'::timestamptz"))
        after = stored(connection)
    strip = lambda rows: [{name: value for name, value in row.items() if name != "written"} for row in rows]
    assert (strip(after[0]), after[1]) == (strip(wanted[0]), wanted[1]), "the groups and totals the app itself stores"
    untouched = lambda rows: [row for row in rows if not (row["section"] == "review" and str(row["leaves_at"]) != "infinity")]
    assert untouched(after[0]) == untouched(wanted[0]), "no other group was written"
    listed = _grouped(service, None)
    assert [listed[key] for key in waited] == ["undone", "undone"]


def test_a_search_under_a_filter_counts_each_album_once_and_says_a_part_only_when_it_read_one(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    # Fifteen albums, each with one change that waits and fourteen applied ones the same word finds: more matches
    # than a search lists, of which fifteen are the filter's.
    _add_albums(setup_url, 1, 15, waiting=15)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, mode, search_text)"
            " select albums.library_id, albums.album_key, 'title', 1, song.n, 'song ' || song.n, 'Song ' || song.n,"
            "        'case', 'auto', 'amberline' || chr(10) || 'song' || song.n"
            " from library.local_albums albums cross join generate_series(1, 14) as song(n)"
            " where albums.album_key like 'scale::%%'")
        keys = [f"scale::{number}" for number in range(1, 16)]
        recount_albums(connection, keys)
    pending = _choice(service, "pending")

    found = _grouped(service, pending, "amberline")

    assert {key[0] for key in found} >= set(keys) and set(found.values()) == {"pending"}
    assert sum(key[0] in keys for key in found) == 15, "one waiting change an album"
    assert service.edits_queue_sections(wanted=pending, query="amberline")["partial"] is False


def test_a_search_under_a_filter_finds_its_few_changes_among_many_others_or_says_it_read_a_part(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    # The three that wait are stored last, behind a thousand applied ones the same words find.
    _add_albums(setup_url, 4, 1000)
    _add_albums(setup_url, 1, 3)
    pending = _choice(service, "pending")
    rare = {"scale::1", "scale::2", "scale::3"}

    found = _grouped(service, pending, "amberline")
    assert rare <= {key[0] for key in found} and set(found.values()) == {"pending"}
    assert service.edits_queue_sections(wanted=pending, query="amberline")["partial"] is False

    # More matches than a filtered search looks at: it lists them, or says that this is only a part.
    _add_albums(setup_url, 1001, 5000)
    queue = service.edits_queue_sections(wanted=pending, query="amberline")
    listed = {album["album_key"] for part in queue["sections"].values() for page in part["pages"].values()
              for album in page["albums"]}
    assert rare <= listed or queue["partial"] is True
    assert queue["partial"] is True, "more matched than it looked at"


def test_the_fill_joins_a_title_and_its_edition_stored_before_they_were_one_change(monkeypatch):
    setup_url, service = _queue(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_rows where album_key = 'rel-harbor'")
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, mode, search_text)"
            " select library_id, album_key, own.field, 0, 0, own.old, own.new, own.kind, 'auto', own.text"
            " from library.local_albums cross join (values"
            " ('album', 'Ember Rd (Live)', 'Ember Road', 'album_title', 'emberroad'),"
            " ('edition', '', 'Live', 'edition_suffix', 'live')) own(field, old, new, kind, text)"
            " where album_key = 'rel-harbor'")
        recount_albums(connection, ["rel-harbor"])
    _before_the_fill(setup_url)

    service._repository.refresh(observed_at=NOW)

    listed = service.edits_queue_page(section="applied", kind="album_title", after=None, limit=50)["albums"]
    assert [[row["field"] for row in album["rows"]] for album in listed if album["album_key"] == "rel-harbor"] == [
        ["album", "edition"]]
    assert {key[1] for key in _grouped(service, None, "live") if key[0] == "rel-harbor"} == {"album", "edition"}
