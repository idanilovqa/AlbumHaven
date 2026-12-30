"""An album title's edition moves to its edition tag, on real isolated PostgreSQL: the two rows are stored, shown,
approved and undone together, a write never joins two editions, and 0760 marks only the albums it can change."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_cue_scan_publication_live import _image_with_sheet, _publish_scan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_musicbrainz_corrections_postgres import (
    BOX, _corrections, _credit, _decide, _medium, _rows, _store_release)
from tests.py.test_musicbrainz_release_identity_postgres import NOW

TITLE = "Harbor Field (Deluxe Edition)"
PLAIN = "00000000-0000-4000-8000-0000000000e1"
MIGRATION = next((Path(__file__).resolve().parents[2] / "migrations" / "postgres").glob("0760_*.sql"))


def _titled(monkeypatch, *, tier=None, title=TITLE):
    """rel-harbor, titled ``title`` and matched to the release "Harbor Field"."""
    setup_url, repository, _ids = _corrections(monkeypatch, harbor_tier=tier)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = %s where album_key = 'rel-harbor'", (title,))
        connection.execute("update integration.musicbrainz_releases set title = 'Harbor Field' where mbid = %s", (BOX,))
    repository.refresh(observed_at=NOW)
    return setup_url, repository, MusicBrainzCorrectionService(repository, now=lambda: NOW)


def _own(repository):
    return {row[0]: (row[1], row[2], row[5]) for row in _rows(repository, "rel-harbor") if row[0] in ("album", "edition")}


def _shown(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute("select corrected_title, corrected_edition from library.local_albums"
                                 " where album_key = 'rel-harbor'").fetchone()
    return row["corrected_title"], row["corrected_edition"]


def _change(field):
    current, proposed = {"album": (TITLE, "Harbor Field"), "edition": ("", "Deluxe Edition")}[field]
    return [{"album_key": "rel-harbor", "field": field, "disc_number": 0, "track_number": 0,
             "current_value": current, "proposed_value": proposed}]


def _both(state):
    return {"album": (TITLE, "Harbor Field", state), "edition": ("", "Deluxe Edition", state)}


@pytest.mark.parametrize("picked", ["album", "edition"])
def test_a_title_and_its_edition_apply_together_and_undo_of_either_takes_both(monkeypatch, picked):
    setup_url, repository, service = _titled(monkeypatch)
    assert _own(repository) == _both("applied") and _shown(setup_url) == ("Harbor Field", "Deluxe Edition")
    write = repository.album_write(album_key="rel-harbor", picked=True)
    assert (write["edition"], write["year"]) == (None, 1993)

    assert service.decide_rows(action="undo", section="applied", rows=_change(picked), actor_account_id=None) == 2
    assert _own(repository) == _both("undone") and _shown(setup_url) == (None, None)
    repository.refresh(observed_at=NOW)
    assert _own(repository) == _both("undone")


@pytest.mark.parametrize("picked", ["album", "edition"])
def test_a_title_and_its_edition_wait_together_and_approving_either_approves_both(monkeypatch, picked):
    _setup_url, repository, service = _titled(monkeypatch, tier="cautious")
    assert _own(repository) == _both("pending")

    assert service.decide_rows(action="approve", section="review", rows=_change(picked), actor_account_id=None) == 2
    assert _own(repository) == _both("applied")


# A slip, so still the release's title on a disc without a name of its own.
RESPELLED = "Harbour Field (Deluxe Edition)"


def _listed(service, repository):
    """rel-harbor's title and edition by the kind they are listed under, with their states; and each kind's count."""
    kinds = {kind["kind"]: kind["rows"] for kind in repository.kinds(sections=("applied",))[0]["applied"]}
    listed = {}
    for kind in kinds:
        page = service.edits_queue_page(section="applied", kind=kind, after=None, limit=50)
        rows = [(row["field"], row["state"]) for album in page["albums"] if album["album_key"] == "rel-harbor"
                for row in album["rows"] if row["field"] in ("album", "edition")]
        if rows:
            assert kinds[kind] >= len(rows)
            listed[kind] = sorted(rows)
    return listed


def test_a_title_changed_beyond_its_edition_is_listed_with_its_edition_and_apart_while_only_one_is_undone(monkeypatch):
    from music_app.services.musicbrainz_corrections_postgres import recount_albums

    setup_url, repository, service = _titled(monkeypatch, title=RESPELLED)
    together = {"album_title": [("album", "applied"), ("edition", "applied")]}
    undone = {"album_title": [("album", "undone"), ("edition", "undone")]}
    assert _listed(service, repository) == together
    title = {**_change("album")[0], "current_value": RESPELLED}

    assert service.decide_rows(action="undo", section="applied", rows=[title], actor_account_id=None) == 2
    assert _listed(service, repository) == undone and _shown(setup_url) == (None, None), "both values are back"

    # Only the title undone, as before the two were decided together.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_correction_decisions"
                           " where album_key = 'rel-harbor' and field = 'edition'")
        recount_albums(connection, ["rel-harbor"])
    assert _listed(service, repository) == {"album_title": [("album", "undone")], "edition_suffix": [("edition", "applied")]}

    assert service.decide_rows(action="undo", section="applied", rows=_change("edition"), actor_account_id=None) == 1
    assert _listed(service, repository) == undone
    assert service.decide_rows(action="redo", section="applied", rows=[title], actor_account_id=None) == 2
    assert _listed(service, repository) == together and _shown(setup_url) == ("Harbor Field", "Deluxe Edition")


def test_a_title_and_its_edition_stored_before_they_were_joined_join_as_the_one_time_fill_reaches_them(monkeypatch):
    setup_url, repository, service = _titled(monkeypatch, title=RESPELLED)
    together = _listed(service, repository)
    with isolatedPostgres._connect(setup_url) as connection:
        from music_app.services.musicbrainz_corrections_postgres import recount_albums

        connection.execute("update library.local_album_musicbrainz_correction_rows set search_text = null, joined_kind = null")
        connection.execute("delete from library.musicbrainz_correction_refresh_runs where reason = 'search-text'")
        recount_albums(connection, ["rel-harbor"])
    assert set(_listed(service, repository)) == {"album_title", "edition_suffix"}

    repository.refresh(observed_at=NOW)  # Drains the fill.
    assert _listed(service, repository) == together
    # A search for either's values finds the whole change.
    for typed in ("harbour", "deluxe"):
        found = service.edits_queue_sections(query=typed)["sections"]["applied"]["pages"]["album_title"]["albums"]
        assert [row["field"] for album in found for row in album["rows"]] == ["album", "edition"]


def test_an_edition_tag_is_read_and_added_to(monkeypatch):
    setup_url, repository, _service = _titled(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set metadata = %s where album_key = 'rel-harbor'",
                           (json.dumps({"edition": "2011 Remaster"}),))
    repository.refresh(observed_at=NOW)
    assert _own(repository)["edition"] == ("2011 Remaster", "2011 Remaster, Deluxe Edition", "applied")


def test_a_write_is_refused_only_where_another_releases_album_holds_the_same_title_edition_and_year(monkeypatch):
    setup_url, repository, _service = _titled(monkeypatch)
    wanted = {"album_key": "rel-harbor", "title": "Harbor Field", "edition": "Deluxe Edition", "year": 1993}

    def held(edition, release):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_albums set title = 'harbor field', metadata = %s"
                               " where album_key = 'rel-cedar'", (json.dumps({"edition": edition}),))
            connection.execute("update library.local_album_musicbrainz_releases set release_mbid = %s"
                               " where album_key = 'rel-cedar'", (release,))
        return repository.other_edition_holds(**wanted)

    with isolatedPostgres._connect(setup_url) as connection:
        _store_release(connection, PLAIN, "Harbor Field", _credit("Amberline"), [_medium(1, ("Song 1", "Amberline"))])
    assert held("deluxe edition", PLAIN) is True
    assert held("deluxe edition", BOX) is False, "copies of one release join as before"
    assert held("", PLAIN) is False, "the plain album is another album"
    assert held("deluxe edition", PLAIN) and not repository.other_edition_holds(**{**wanted, "year": 1994})


def test_0760_marks_only_the_albums_that_may_name_an_edition(monkeypatch):
    setup_url, _repository, _service = _titled(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.musicbrainz_correction_refresh_marks")
        # On a schema that has all of it (another branch allows the field too), it changes the marks alone.
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        marked = {row["album_key"] for row in connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id").fetchall()}
    assert marked == {"rel-harbor"}


@pytest.mark.parametrize(("title", "tag", "changed", "queued"), [
    ("Amber Cedar", "Deluxe Edition", "", 1),
    ("Happy Anniversary", "2011 Remaster", "", 1),  # The word is the title's own: it names no edition.
    ("Amber Cedar (Deluxe Edition)", "Deluxe Edition", "", 0),
    ("Amber Cedar - 2011 Remaster", "2011 Remaster", "", 0),
    ("Amber Cedar", "Mono", "", 0),
    ("Amber Cedar", None, "", 0),
    ("Amber Cedar", "Deluxe Edition", "decision_source = 'manual'", 0),
    ("Amber Cedar", "Deluxe Edition", "state = 'release_group', release_mbid = null, match_quality = null", 0),
])
def test_0760_queues_the_certain_decisions_the_editions_tag_can_change(monkeypatch, title, tag, changed, queued):
    from tests.py.test_musicbrainz_release_group_title_marks_postgres import _decided

    with isolatedPostgres._connect(_decided(monkeypatch)) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")
        [album] = connection.execute(
            "update library.local_albums set title = %s, metadata = metadata || %s::jsonb where album_key = 'rel-cedar'"
            " returning artist_id", (title, json.dumps({"edition": tag} if tag else {}))).fetchall()
        if changed:
            connection.execute(f"update library.local_album_musicbrainz_releases set {changed} where album_key = 'rel-cedar'")
        connection.commit()  # A migration runs in a transaction of its own: nothing deferred is left from the edit.
        for _again in range(2):  # Never beside a job that waits.
            connection.execute(MIGRATION.read_text(encoding="utf-8"))
        jobs = connection.execute("select local_artist_id, job_kind from ops.metadata_enrichment_jobs"
                                  " where reason = 'edition_tag_rules'").fetchall()
    assert [tuple(job.values()) for job in jobs] == [(album["artist_id"], "musicbrainz_album_releases")] * queued


def test_a_plain_title_that_once_took_an_edition_gives_it_to_the_tag_at_its_next_comparison(monkeypatch):
    setup_url, repository, _service = _titled(monkeypatch, title="Harbor Field")
    assert _own(repository) == {}
    with isolatedPostgres._connect(setup_url) as connection:
        # As the rules before 14 left it: the release's edition in the title, applied and shown.
        connection.execute("update integration.musicbrainz_releases set title = %s, refreshed_at = refreshed_at"
                           " + interval '1 day' where mbid = %s", (TITLE, BOX))
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, mode)"
            " select library_id, album_key, 'album', 0, 0, title, %s, 'edition_suffix', 'auto' from library.local_albums"
            " where album_key = 'rel-harbor'", (TITLE,))
        connection.execute("update library.local_albums set corrected_title = %s where album_key = 'rel-harbor'", (TITLE,))
    repository.refresh(observed_at=NOW)
    assert _own(repository) == {"edition": ("", "Deluxe Edition", "applied")}
    assert _shown(setup_url) == (None, "Deluxe Edition")


def _matched(fixture, releases):
    """The fixture's albums, by title, each matched to a release of its own; the corrections compared and stored."""
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        keys = {row["title"]: row["album_key"] for row in connection.execute(
            "select title, album_key from library.local_albums").fetchall()}
        for title, (mbid, *songs) in releases.items():
            _store_release(connection, mbid, "Quiet Harbour", _credit("Owner"), [_medium(1, *((song, "Owner") for song in songs))])
            _decide(connection, keys[title], release=mbid)
    repository = MusicBrainzCorrectionsPostgresRepository(
        fixture.config, connect=lambda _url: isolatedPostgres._connect(fixture.setup_url))
    repository.refresh(observed_at=NOW)
    return repository, keys


@pytest.mark.parametrize("with_tag", [True, False], ids=["title and edition", "title alone"])
def test_two_editions_saved_one_after_the_other_stay_two_albums(watcher_repair_inventory, with_tag):
    from music_app.services.musicbrainz_corrections_write import AlbumNotWritable, album_updates, written_identity

    fixture = watcher_repair_inventory
    titles = {"Quiet Harbour (Deluxe Edition)": "deluxe", "Quiet Harbour [2011 Remaster]": "remaster"}
    entries = {title: fixture.entry(f"Owner/{folder}/one.flac", album=title) for title, folder in titles.items()}
    fixture.seed(*entries.values())
    repository, keys = _matched(fixture, {title: (mbid, "one") for title, mbid in zip(titles, (BOX, PLAIN))})

    for title, entry in entries.items():
        album = repository.album_write(album_key=keys[title], picked=True)
        if not with_tag:  # What the guard refuses: without the tag, equal titles are one album.
            album = {**album, "rows": [row for row in album["rows"] if row["field"] != "edition"]}
            with pytest.raises(AlbumNotWritable, match="lose its edition"):
                written_identity(album)
        else:
            assert not repository.other_edition_holds(album_key=keys[title], **written_identity(album))
        [(path, changes)] = album_updates(album)[0].items()
        fixture.adapter.persist_structural_tag_edit(
            changed_paths={path}, previous_file_entries={path: entry}, updated_file_entries={path: {**entry, **changes}},
            changed_field_names=set(changes), commit_guard=lambda commit: commit())

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        albums = sorted((row["title"], row["edition"] or "") for row in connection.execute(
            "select distinct albums.title, albums.metadata ->> 'edition' as edition, albums.id from library.local_albums albums"
            " join library.local_tracks tracks on tracks.album_id = albums.id").fetchall())
    assert albums == ([("Quiet Harbour", "2011 Remaster"), ("Quiet Harbour", "Deluxe Edition")] if with_tag
                      else [("Quiet Harbour", "")])


def test_a_cue_sheets_album_is_shown_without_its_edition_through_a_rescan_and_never_written(
        watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    title = "Quiet Harbour (Deluxe Edition)"
    image = _image_with_sheet(fixture, title, album=title)
    fixture.seed(image)
    _publish_scan(fixture, [image], monkeypatch)
    repository, keys = _matched(fixture, {title: (BOX, "First", "Second")})

    def shown():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return [tuple(row.values()) for row in connection.execute(
                "select title, corrected_title, corrected_edition from library.local_albums where album_key = %s",
                (keys[title],)).fetchall()]

    assert shown() == [(title, "Quiet Harbour", "Deluxe Edition")]
    sheet = Path(image["path"]).with_name("image.cue")
    kept = sheet.read_bytes()
    assert repository.album_write(album_key=keys[title], picked=True)["rows"] == [], "nothing to write into the sheet"
    assert repository.write_albums(after=None, limit=10) == []

    sheet.touch()
    _publish_scan(fixture, [{**image, "mtime": image["mtime"] + 5}], monkeypatch)
    assert shown() == [(title, "Quiet Harbour", "Deluxe Edition")], "a rescan brings no word back"
    repository.refresh(observed_at=NOW)
    assert shown() == [(title, "Quiet Harbour", "Deluxe Edition")] and sheet.read_bytes() == kept
