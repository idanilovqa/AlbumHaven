"""Data-correction refresh, reads and decisions on real PostgreSQL at 10 and 15,000 albums (D2 S4).

The rows PostgreSQL itself reads are counted per interaction, so a plan that scans the library
fails here even when its SQL names only the changed albums.
"""
from __future__ import annotations

import contextlib
import time

from music_app.routes.musicbrainz_corrections_asgi import _problematic_correction_item
from music_app.services.library_browse_postgres import _problematic_summary_search_text
from music_app.services.musicbrainz_corrections_postgres import REFRESH_BATCH_MARKS, MusicBrainzCorrectionsPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_runs_testing import decision_runs
from tests.py.test_musicbrainz_corrections_postgres import _kind_page, _touched_albums, library_writes_tags
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

SMALL, PRODUCTION = 10, 15000
# A few albums' rows, their indexes' neighbours and a page; never a table of the library.
READ_BUDGET = 1500
_READS_SQL = """
    select coalesce(sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)), 0)::bigint as rows
    from pg_stat_xact_user_tables
    where relname in ('local_albums', 'local_tracks', 'local_album_musicbrainz_releases',
      'local_album_musicbrainz_corrections', 'local_album_musicbrainz_correction_rows',
      'local_album_musicbrainz_correction_decisions', 'local_album_musicbrainz_correction_groups',
      'musicbrainz_correction_refresh_marks', 'musicbrainz_correction_group_counts',
      'musicbrainz_correction_state_counts', 'musicbrainz_releases');
"""


def _corrections_of(setup_url):
    return MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))


def _add_albums(setup_url, first, last, *, waiting=3):
    """Albums ``first``..``last``, each with a track and its own release in a group of its own, as a library's albums
    are (albums of one group are editions of each other): albums 1-3 (or 1-``waiting``) differ by an edition suffix
    (waiting), every other by case (applied automatically)."""
    with isolatedPostgres._connect(setup_url) as connection:
        params = {"first": first, "last": last, "now": NOW, "waiting": waiting}
        connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
            " select artists.library_id, artists.id, 'scale::' || n, 'album ' || n, 1990, '{}'::jsonb"
            " from generate_series(%(first)s::int, %(last)s::int) n"
            " cross join (select id, library_id from library.local_artists where artist_key = 'rel-amber') artists",
            params)
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, metadata)"
            " select albums.library_id, albums.id, albums.artist_id, albums.album_key, 'Song', 1, 1, '{}'::jsonb"
            " from generate_series(%(first)s::int, %(last)s::int) n"
            " join library.local_albums albums on albums.album_key = 'scale::' || n", params)
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
            " select md5('scale group' || n)::uuid, 'Album ' || n, %(now)s"
            " from generate_series(%(first)s::int, %(last)s::int) n", params)
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, refreshed_at)"
            " select md5('scale' || n)::uuid, md5('scale group' || n)::uuid,"
            "        case when n <= %(waiting)s then 'album ' || n || ' (Deluxe)' else 'Album ' || n end,"
            "        '[{\"name\": \"Amberline\", \"join_phrase\": \"\"}]'::jsonb, %(now)s"
            " from generate_series(%(first)s::int, %(last)s::int) n", params)
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, matcher_version, observed_at, match_quality, certainty_tier, uncertain_evidence)"
            " select albums.library_id, albums.album_key, 'release', md5('scale group' || n)::uuid, md5('scale' || n)::uuid,"
            " 4, %(now)s,"
            # The matcher holds back on the waiting albums' releases: their album title waits for approval.
            "        'order_exact', case when n <= %(waiting)s then 'cautious' end,"
            "        case when n <= %(waiting)s then array['bonus_extras'] end"
            " from generate_series(%(first)s::int, %(last)s::int) n"
            " join library.local_albums albums on albums.album_key = 'scale::' || n", params)
    _corrections_of(setup_url).refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("analyze")


def _rows_read(setup_url, interaction) -> int:
    """The rows the interaction reads, in one transaction that is then rolled back."""
    with isolatedPostgres._connect(setup_url) as connection:
        read = []
        with contextlib.suppress(_Rollback):
            with connection.transaction():
                before = connection.execute(_READS_SQL).fetchone()["rows"]
                repository = MusicBrainzCorrectionsPostgresRepository(
                    {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                    connect=lambda _url: contextlib.nullcontext(connection), on_change=lambda _keys: None)
                interaction(connection, repository)
                read.append(int(connection.execute(_READS_SQL).fetchone()["rows"] - before))
                raise _Rollback
    return read[0]


class _Rollback(Exception):
    pass


def _refresh_after_one_edit(connection, repository):
    connection.execute("update library.local_tracks set title = 'Sung'"
                       " where album_id = (select id from library.local_albums where album_key = 'scale::7'"
                       " and library_id = (select library_id from library.local_artists where artist_key = 'rel-amber'))")
    assert repository.refresh(observed_at=NOW) == 1


def _totals(_connection, repository):
    kinds, write_count = repository.kinds(section="applied")
    assert {row["kind"] for row in kinds} == {"case"} and write_count == 0, "Display only: nothing is approved yet"


def _first_page(_connection, repository):
    assert _kind_page(repository, section="applied", kind="case", after=None, limit=5)


def _first_pages_of_every_kind(_connection, repository):
    # The Edits Queue opens with every kind's first page in one read.
    pages = repository.kind_pages(section="applied", kinds=["case", "spacing"], after=None, limit=50, rows=50)
    assert pages["case"]["albums"]


def _deep_page(_connection, repository):
    assert _kind_page(repository, section="applied", kind="case", after=("album 8", "scale::8"), limit=5)


def _problem_labels(_connection, repository):
    # Albums 1-3 wait for approval at every size; album 7's case change applied automatically.
    found = repository.list_summaries(album_keys=["scale::1", "scale::2", "scale::7"])
    assert sorted(row["album_key"] for row in found["items"]) == ["scale::1", "scale::2"] and found["total"] == 3


def _problem_first_page(_connection, repository):
    assert repository.list_summaries(limit=5)["items"]


def _problem_search_of_one_album(_connection, repository):
    found = repository.list_summaries(limit=5, holding="ALBUM 2")
    assert [row["album_key"] for row in found["items"]] == ["scale::2"] and found["more"] is False


def _problem_search_of_a_common_word(_connection, repository):
    # Every album holds it: the page index's own albums are compared, not the library's.
    found = repository.list_summaries(limit=2, holding="album")
    assert [row["album_key"] for row in found["items"]] == ["scale::1", "scale::2"] and found["more"] is True
    assert found["last"] == ("album 2", "scale::2")


def _problem_search_of_a_common_words_next_page(_connection, repository):
    # A page further is a request of its own.
    rest = repository.list_summaries(limit=2, holding="album", after=("album 2", "scale::2"))
    assert [row["album_key"] for row in rest["items"]] == ["scale::3"] and rest["more"] is False


def _problem_search_of_two_letters(_connection, repository):
    assert [row["album_key"] for row in repository.list_summaries(limit=5, holding="m 3")["items"]] == ["scale::3"]
    assert repository.list_summaries(limit=5, holding="zq")["items"] == []


def _problem_searches_where_many_need_a_correction(connection, repository):
    # The names' indexes are asked, not the library's albums one by one.
    connection.execute("update library.musicbrainz_correction_group_counts set album_count = album_count + 5000"
                       " where section = 'needed'")
    _problem_search_of_one_album(connection, repository)


# Album 1's waiting edition suffix, as its Edits Queue row names it.
_SCALE_ONE = {"album_key": "scale::1", "field": "edition", "disc_number": 0, "track_number": 0,
              "current_value": "", "proposed_value": "Deluxe"}


def _approve_rows(_connection, repository):
    assert repository.decide(decision="approved", from_states=("pending",), rows=[_SCALE_ONE],
                             actor_account_id=None, observed_at=NOW) == 1


def _approve_all(_connection, repository):
    # Approve all stores again only the albums it approves (1-3), at every library size.
    runs = decision_runs(repository)
    touched = _touched_albums(runs)
    assert runs.start(action="approve", sections=["review"], actor_account_id=None, observed_at=NOW)["total_changes"] == 3
    assert runs.decide_next(observed_at=NOW) == (True, 3, None)
    assert runs.decide_next(observed_at=NOW) == (False, 0, None), "then the loose tracks, of which there are none"
    assert touched == [("scale::1", "scale::2", "scale::3")]


INTERACTIONS = (_refresh_after_one_edit, _totals, _first_page, _first_pages_of_every_kind, _deep_page, _problem_labels, _problem_first_page,
                _problem_search_of_one_album, _problem_search_of_a_common_word,
                _problem_search_of_a_common_words_next_page, _problem_search_of_two_letters,
                _problem_searches_where_many_need_a_correction, _approve_rows, _approve_all)


def test_corrections_read_only_changed_albums_and_one_page_at_production_album_count(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)

    _add_albums(setup_url, 1, SMALL)
    small = {step.__name__: _rows_read(setup_url, step) for step in INTERACTIONS}
    _add_albums(setup_url, SMALL + 1, PRODUCTION)
    production = {step.__name__: _rows_read(setup_url, step) for step in INTERACTIONS}

    assert {step: (small[step], count) for step, count in production.items() if count > READ_BUDGET} == {}


def test_the_albums_needing_a_correction_are_searched_by_title_and_artist(monkeypatch):
    setup_url, _identity, _ids, _albums = _seed(monkeypatch)
    _add_albums(setup_url, 1, SMALL)
    repository = _corrections_of(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_artists (library_id, artist_key, name, metadata)"
            " select library_id, 'searched', 'Quiet_Harbour 100%', '{}'::jsonb"
            " from library.local_artists where artist_key = 'rel-amber'")
        connection.execute("update library.local_albums set artist_id = (select id from library.local_artists"
                           " where artist_key = 'searched') where album_key = 'scale::3'")

    def found(text):
        return [row["album_key"] for row in repository.list_summaries(limit=50, holding=text)["items"]
                if row["album_key"].startswith("scale::")]

    assert found("album 2") == ["scale::2"]
    assert found("quiet_harb") == found("100%") == ["scale::3"], "by the artist, each character as it stands"
    assert found("quietXharb") == [] and found("album 7") == [], "album 7 has no change waiting"


def test_an_album_needing_a_correction_is_found_as_problematic_files_finds_its_own(monkeypatch):
    """By the names its row and the app show, and its year, in any case of any script; accents as typed."""
    setup_url, _identity, _ids, _albums = _seed(monkeypatch)
    _add_albums(setup_url, 1, SMALL)
    repository = _corrections_of(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        for number, title, corrected, artist, year in ((1, "Émeraude Vive", None, None, 1974),
                                                       (2, "tide mrk", "Tide Märk", "Fjord Übung", 1981),
                                                       (3, "Тихий Берег", None, None, 1990)):
            connection.execute(
                "update library.local_albums set title = %s, corrected_title = %s, corrected_album_artist = %s,"
                " release_year = %s where album_key = %s", (title, corrected, artist, year, f"scale::{number}"))

    def found(text):
        items = repository.list_summaries(limit=50, holding=text)["items"]
        # Problematic Files' own filter of its rows, which the page applies to these too.
        for item in items:
            names = _problematic_correction_item(item)
            assert text.lower() in _problematic_summary_search_text(names), (text, names)
        return [row["album_key"] for row in items if row["album_key"].startswith("scale::")]

    assert found("émeraude") == found("ÉMERAUDE") == found("Émeraude v") == ["scale::1"]
    assert found("emeraude") == [], "Problematic Files' own search tells an accent from none"
    assert found("tide mrk") == found("tide märk") == found("MÄRK") == ["scale::2"], "the tag's and the shown title"
    assert found("fjord übung") == found("FJORD") == ["scale::2"], "the shown album artist"
    assert found("тихий") == found("БЕРЕГ") == ["scale::3"]
    assert found("1974") == ["scale::1"] and found("198") == ["scale::2"]


def test_a_search_of_thousands_of_albums_needing_a_correction_reads_no_page_it_does_not_show(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    waiting = 3748
    _add_albums(setup_url, 1, PRODUCTION, waiting=waiting)

    def search(text, expected, *, more=False):
        def interaction(_connection, repository):
            started = time.perf_counter()
            found = repository.list_summaries(limit=100, holding=text)
            print(f"[needed-search] {text!r}: {(time.perf_counter() - started) * 1000:.1f} ms", flush=True)
            assert (len(found["items"]), found["more"], found["total"]) == (expected, more, waiting)
        return _rows_read(setup_url, interaction)

    # One album far down the list, and one with nothing waiting: by the index of the titles.
    assert search("album 3748", 1) <= 100
    assert search("album 14999", 0) <= 100
    # What most of the library holds: until the page is full.
    assert search("album", 100, more=True) <= READ_BUDGET + 1000
    # Two letters no album holds: every album needing a correction by its key, never the library's others.
    assert search("zq", 0) < 4 * waiting


def test_totals_follow_every_decision_tag_change_and_album_deletion(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    _add_albums(setup_url, 1, SMALL)
    repository = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))

    def totals():
        return {(section, row["kind"]): (row["albums"], row["rows"])
                for section in ("applied", "review") for row in repository.kinds(section=section)[0]}

    assert totals() == {("applied", "case"): (7, 7), ("review", "edition_suffix"): (3, 3)}
    def write_counts():
        counts = []
        for on in (True, False):
            library_writes_tags(setup_url, on)
            counts.append(repository.kinds(section="review")[1])
        return counts

    assert write_counts() == [7, 0], "with Write in tags Write to files counts the automatic rows; Display only none"

    repository.decide(decision="approved", from_states=("pending",), rows=[_SCALE_ONE],
                      actor_account_id=None, observed_at=NOW)
    repository.decide(decision="undone", from_states=("pending",), rows=[{**_SCALE_ONE, "album_key": "scale::2"}],
                      actor_account_id=None, observed_at=NOW)
    assert totals() == {("applied", "case"): (7, 7), ("review", "edition_suffix"): (2, 2)}, \
        "an approved row waits until it is written; an undone one leaves the queue"
    assert write_counts() == [8, 1], "and Write to files counts it, in either setting"

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = 'Album 5' where album_key = 'scale::5'")
        connection.execute("delete from library.local_tracks where album_id ="
                           " (select id from library.local_albums where album_key = 'scale::6')")
        connection.execute("delete from library.local_albums where album_key = 'scale::6'")
    assert totals()[("applied", "case")] == (6, 6), "a deleted album leaves the totals at once"
    repository.refresh(observed_at=NOW)
    assert totals()[("applied", "case")] == (5, 5), "a corrected tag leaves them on the next refresh"

    listed, after = [], None
    while page := _kind_page(repository, section="applied", kind="case", after=after, limit=2):
        listed += [row["album_key"] for row in page]
        after = (page[-1]["sort_title"], page[-1]["album_key"])
    assert listed == ["scale::10", "scale::4", "scale::7", "scale::8", "scale::9"], "title order, each album once"

    capped = repository.kind_pages(section="applied", kinds=["case", "spacing"], after=None, limit=50, rows=2)
    assert [album["album_key"] for album in capped["case"]["albums"]] == ["scale::10", "scale::4"], \
        "a page ends at its row cap"
    assert capped["case"]["more"] is True and capped["spacing"] == {"albums": [], "more": False, "reached": True}
    single = repository.kind_pages(section="applied", kinds=["case"], after=("album 7", "scale::7"), limit=50, rows=1)
    assert [album["album_key"] for album in single["case"]["albums"]] == ["scale::8"], "the first album always fits"
    last = repository.kind_pages(section="applied", kinds=["case"], after=("album 8", "scale::8"), limit=50, rows=50)
    assert ([album["album_key"] for album in last["case"]["albums"]], last["case"]["more"]) == (["scale::9"], False)


def test_new_compare_rules_reach_a_large_librarys_waiting_albums_once_in_small_batches(monkeypatch, capsys):
    """The one-time comparison under new rules, on 15,000 albums of which 1,000 wait: what it takes and its batches."""
    from time import perf_counter

    from music_app.services import musicbrainz_rules_refresh as rules

    setup_url, _identity, _ids, _albums = _seed(monkeypatch)
    _add_albums(setup_url, 1, 15000, waiting=1000)
    repository = _corrections_of(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = %s", (rules.REASON,))
        # As stored under older rules.
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'older rules'")
    marking, batches = [], []
    mark, refresh_marked = rules.mark_albums, repository._refresh_marked

    def timed_mark(connection):
        began = perf_counter()
        marked = mark(connection)
        marking.append((perf_counter() - began, marked))
        return marked

    def timed_batch(connection, marks, now):
        began = perf_counter()
        done = refresh_marked(connection, marks, now)
        batches.append((perf_counter() - began, len(marks)))
        return done

    monkeypatch.setattr(rules, "mark_albums", timed_mark)
    monkeypatch.setattr(repository, "_refresh_marked", timed_batch)
    assert repository.refresh(observed_at=NOW) == 1000, "the waiting albums alone are compared again"
    assert repository.refresh(observed_at=NOW) == 0
    [(seconds, marked)] = marking
    with capsys.disabled():  # A passing test's numbers are read in the run's log.
        print(f"[rules-refresh] marking {seconds * 1000:.1f} ms; {len(batches)} batches of {REFRESH_BATCH_MARKS},"
              f" longest {max(batches)[0] * 1000:.1f} ms, all {sum(batch[0] for batch in batches):.2f} s")
    assert marked == 1000 and max(batch[1] for batch in batches) <= REFRESH_BATCH_MARKS
    with isolatedPostgres._connect(setup_url) as connection:
        run = connection.execute("select total_albums, checked_albums, completed_at"
                                 " from library.musicbrainz_correction_refresh_runs where reason = %s", (rules.REASON,)).fetchone()
    assert run["total_albums"] == run["checked_albums"] == 1000 and run["completed_at"] is not None
