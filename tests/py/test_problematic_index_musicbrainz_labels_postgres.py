"""The persisted Problematic Files index holds the library owner's MusicBrainz album labels (migration 0393, real Postgres).

"MBID: Album not found", "MBID: Extra local tracks" and "Data Correction Needed" used to be laid over every page
by three more statements, one of them reading every flagged album in the library. The index now stores them in
each album's item: a change to a flag, a leftover set or an album's correction marks the album through the
database journal (0393's triggers, in the writer's own transaction), and a page reads them with its items. A
flagged album with no other problem is an item of its own. Only the library owner sees them.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_albums import _ready_problematic_index

NO_INFO = "MBID: Album not found"
EXTRA = "MBID: Extra local tracks"
CORRECTION = "Data Correction Needed"
RELEASE = "00000000-0000-4000-8000-000000000393"


@pytest.fixture
def labelled_library(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    return _labelled(fixture, monkeypatch, fixture.entry("Owner/Plain Album/01.flac", album="Plain Album"),
                     fixture.entry("Owner/Quiet Album/01.flac", album="Quiet Album"))


def _labelled(fixture, monkeypatch, *entries):
    """The scanned library of these files, with the Problematic Files index ready and read inline."""
    from music_app.services import library_browse_postgres as browse, problematic_index

    fixture.seed(*entries)
    fixture.database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    _ready_problematic_index(fixture.database_url)
    problematic_index.wait_for_background_work()
    # Marks stay where a test reads them: only a page read drains them, inline.
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    fixture.repository = browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url, problematic_index.ENABLED_KEY: "1",
    })
    return fixture


def _sql(fixture, sql, params=None):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cursor = connection.execute(sql, params or {})
        return cursor.fetchall() if cursor.description is not None else []


def _album(fixture, title):
    [row] = _sql(fixture, "select id, library_id, album_key from library.local_albums where title = %(title)s",
                 {"title": title})
    return row


def _marked(fixture, album):
    return bool(_sql(fixture, "select 1 from library.problematic_index_dirty_albums"
                              " where library_id = %(library_id)s and album_id = %(id)s", dict(album)))


def _clear_marks(fixture):
    _sql(fixture, "delete from library.problematic_index_dirty_albums")


def _page(fixture, *, owner=True, **search):
    page = (fixture.repository.build_problematic_files_search(limit=50, musicbrainz_owner=owner, **search) if search
            else fixture.repository.build_problematic_files_page(limit=50, musicbrainz_owner=owner))
    assert page["projection_cache_status"] == "indexed"
    return page


def _by_name(page):
    return {item["name"]: item for item in page["items"]}


def _flag(fixture, album):
    _sql(fixture, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
                  " values (%(library_id)s, 'album', %(album_key)s, 'automatic', 'missing_from_musicbrainz')",
         dict(album))


def _leftover(fixture, album, outcome):
    _sql(fixture, "insert into library.local_album_musicbrainz_leftovers (library_id, album_key, folder, outcome,"
                  " track_ids, observed_at) values (%(library_id)s, %(album_key)s, 'Owner/Extra', %(outcome)s,"
                  " array[1]::bigint[], now())"
                  " on conflict (library_id, album_key, folder, set_number) do update set outcome = excluded.outcome",
         {**album, "outcome": outcome})


def _needs_correction(fixture, album):
    _sql(fixture, "insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature,"
                  " release_mbid, correction_count, computed_at, auto_count, review_count, review_whole)"
                  " values (%(library_id)s, %(album_key)s, 's', %(release)s, 2, now(), 1, 1, false)",
         {**album, "release": RELEASE})
    _sql(fixture, "insert into library.local_album_musicbrainz_correction_groups (library_id, album_key, section,"
                  " grouping, sort_title, row_count) values (%(library_id)s, %(album_key)s, 'needed', 'album', 'p', 1)",
         dict(album))


def test_live_a_flag_on_a_listed_album_marks_it_and_the_page_reads_the_label_from_its_item(labelled_library):
    fixture = labelled_library
    plain = _album(fixture, "Plain Album")
    assert NO_INFO not in _by_name(_page(fixture))["Plain Album"]["problem_reasons"]
    _clear_marks(fixture)

    _flag(fixture, plain)

    assert _marked(fixture, plain), "the flag marks its album in the writer's transaction"
    item = _by_name(_page(fixture))["Plain Album"]
    assert NO_INFO in item["problem_reasons"] and item["musicbrainz_album_key"] == plain["album_key"]
    [stored] = _sql(fixture, "select item from library.problematic_index_items where album_id = %(id)s", dict(plain))
    assert NO_INFO in stored["item"]["problem_reasons"], "the label is stored in the item, not laid over the page"
    assert NO_INFO in _page(fixture)["problem_reason_types"], "and it is a filter of the list"
    assert [row["name"] for row in _page(fixture, reasons=(NO_INFO,), query="plain")["items"]] == ["Plain Album"]

    _clear_marks(fixture)
    _sql(fixture, "delete from library.musicbrainz_contribution_flags where album_key = %(album_key)s", dict(plain))
    assert _marked(fixture, plain), "clearing the flag marks the album again"
    assert NO_INFO not in _by_name(_page(fixture))["Plain Album"]["problem_reasons"]


def _decide(fixture, album, source):
    _sql(fixture, "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                  " values (%(mbid)s, 'Plain Album', now()) on conflict (mbid) do nothing", {"mbid": RELEASE})
    _sql(fixture, "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                  " values (%(mbid)s, %(mbid)s, 'Plain Album', now()) on conflict (mbid) do nothing", {"mbid": RELEASE})
    _sql(fixture, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                  " release_group_mbid, release_mbid, decision_source, matcher_version, observed_at)"
                  " values (%(library_id)s, %(album_key)s, 'release', %(mbid)s, %(mbid)s, %(source)s, 1, now())",
         {**album, "mbid": RELEASE, "source": source})


def _flags(fixture, album):
    return {(row["source"], row["reason"]) for row in _sql(
        fixture, "select source, reason from library.musicbrainz_contribution_flags where album_key = %(album_key)s",
        dict(album))}


def test_live_0946_clears_the_matchers_flags_of_a_release_chosen_by_hand_and_the_list_follows(labelled_library):
    fixture = labelled_library
    chosen, matched = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    matcher = {("automatic", reason) for reason in (
        "missing_from_musicbrainz", "musicbrainz_no_matching_edition", "musicbrainz_incomplete")}
    others = {("automatic", "musicbrainz_track_length_missing"), ("manual", "missing_from_musicbrainz")}
    _decide(fixture, chosen, "manual")
    _decide(fixture, matched, "automatic")
    for album in (chosen, matched):
        for source, reason in matcher | others:
            _sql(fixture, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key,"
                          " source, reason) values (%(library_id)s, 'album', %(album_key)s, %(source)s, %(reason)s)",
                 {**album, "source": source, "reason": reason})
    before = _page(fixture, reasons=(NO_INFO,), query="album")
    assert {item["name"] for item in before["items"]} == {"Plain Album", "Quiet Album"}
    _clear_marks(fixture)

    migration = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                 / "0946_clear_matcher_flags_of_releases_chosen_by_hand.sql").read_text(encoding="utf-8")
    _sql(fixture, migration)

    assert _flags(fixture, chosen) == others, "the user's own flag and a note on the release stay"
    assert _flags(fixture, matched) == matcher | others, "the matcher's own decision keeps its flags"
    assert _marked(fixture, chosen) and not _marked(fixture, matched), "only the cleared album is evaluated again"
    after = _page(fixture, reasons=(NO_INFO,), query="album")
    assert [item["name"] for item in after["items"]] == ["Quiet Album"], "the filtered list no longer holds it"
    assert NO_INFO not in _by_name(_page(fixture))["Plain Album"]["problem_reasons"]
    _clear_marks(fixture)
    _sql(fixture, migration)
    assert not _marked(fixture, matched) and not _marked(fixture, chosen), "a second run finds nothing"


def test_live_a_leftover_set_labels_its_album_and_an_unchanged_rewrite_marks_nothing(labelled_library):
    fixture = labelled_library
    plain = _album(fixture, "Plain Album")
    _page(fixture)
    _clear_marks(fixture)

    _leftover(fixture, plain, "waiting")
    assert _marked(fixture, plain)
    assert EXTRA not in _by_name(_page(fixture))["Plain Album"]["problem_reasons"], "only outcome none is labelled"
    _clear_marks(fixture)
    _leftover(fixture, plain, "none")
    assert EXTRA in _by_name(_page(fixture))["Plain Album"]["problem_reasons"]
    _clear_marks(fixture)
    _leftover(fixture, plain, "none")
    assert not _marked(fixture, plain), "a rewrite that changes no label input marks nothing"


def test_live_a_flagged_albums_items_leave_the_index_with_the_album(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _flag(fixture, quiet)
    assert any(item.get("musicbrainz_album_key") == quiet["album_key"] for item in _page(fixture)["items"])

    _clear_marks(fixture)
    _sql(fixture, "delete from library.local_tracks where album_id = %(id)s", dict(quiet))
    _sql(fixture, "delete from library.local_albums where id = %(id)s", dict(quiet))

    assert _marked(fixture, quiet), "the album's own delete marks it; the cascaded flag delete cannot"
    assert all(item.get("musicbrainz_album_key") != quiet["album_key"] for item in _page(fixture)["items"])
    assert not _sql(fixture, "select 1 from library.problematic_index_items where album_id = %(id)s", dict(quiet)), \
        "a deleted album's items leave the index"


def test_live_a_needed_correction_labels_a_listed_album_and_the_first_page_counts_them(labelled_library):
    fixture = labelled_library
    plain = _album(fixture, "Plain Album")
    _page(fixture)
    _clear_marks(fixture)

    _needs_correction(fixture, plain)

    assert _marked(fixture, plain), "an album that comes to need a correction is marked"
    first = _page(fixture)
    item = _by_name(first)["Plain Album"]
    assert CORRECTION in item["problem_reasons"]
    assert item["musicbrainz_correction"]["review_count"] == 1
    assert first["musicbrainz_correction_album_count"] == 1, "read in the first page's own statement"
    if first.get("initial_detail") and first["initial_detail"].get("key") == item["key"]:
        assert CORRECTION in first["initial_detail"]["problem_reasons"], "the opened detail keeps its row's labels"


def test_live_only_the_owner_sees_the_musicbrainz_labels(labelled_library):
    fixture = labelled_library
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    _flag(fixture, plain)
    _needs_correction(fixture, plain)
    _flag(fixture, quiet)

    page = _page(fixture, owner=False)

    labels = {NO_INFO, EXTRA, CORRECTION}
    assert all(not labels & set(item.get("problem_reasons") or ()) for item in page["items"])
    assert all(item.get("entity_kind") != "musicbrainz_album" for item in page["items"])
    assert all("musicbrainz_correction" not in item and "musicbrainz_album_key" not in item for item in page["items"])
    assert not labels & set(page["problem_reason_types"])
    assert "musicbrainz_correction_album_count" not in page
    assert _page(fixture, owner=False, query="album", reasons=(NO_INFO,))["items"] == []


UNDECIDED = "MBID: Artist undecided"
BAND = "00000000-0000-4000-8000-0000000a0001"
PRODUCER = "00000000-0000-4000-8000-0000000a0002"


def _split_artist(fixture, album):
    """The album's artist is a split name (per_album) with two MusicBrainz artists, the band from DE."""
    _sql(fixture, "insert into integration.musicbrainz_artists (mbid, canonical_name, disambiguation, artist_kind,"
                  " refreshed_at) values (%(band)s, 'Signal Split', 'German band', 'Group', now()),"
                  " (%(producer)s, 'Signal Split', 'trance producer', 'Person', now()) on conflict (mbid) do nothing",
         {"band": BAND, "producer": PRODUCER})
    _sql(fixture, "insert into integration.musicbrainz_artist_countries (artist_mbid, country_code, country_name,"
                  " provenance, observed_at) values (%(band)s, 'DE', 'Germany', 'musicbrainz', now())"
                  " on conflict do nothing", {"band": BAND})
    _sql(fixture, "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state,"
                  " decision_source, evidence_summary)"
                  " select library_id, artist_id, 'per_album', 'automatic', 'Your albums belong to 2 artists.'"
                  " from library.local_albums where id = %(id)s"
                  " on conflict (library_id, local_artist_id) do update set state = 'per_album', artist_mbid = null",
         dict(album))


def _suggest(fixture, album, *, favoured=BAND):
    _sql(fixture, "delete from library.local_album_artist_suggestions where album_key = %(album_key)s", dict(album))
    _sql(fixture, "insert into library.local_album_artist_suggestions (library_id, album_key, artist_mbid,"
                  " found_count, sampled_count, folder_album, favoured, matcher_version, observed_at)"
                  " values (%(library_id)s, %(album_key)s, %(band)s, 1, 3, null, %(band)s::uuid = %(favoured)s::uuid, 1, now()),"
                  " (%(library_id)s, %(album_key)s, %(producer)s, 0, 3, 'Dancefloor Mix', false, 1, now())",
         {**album, "band": BAND, "producer": PRODUCER, "favoured": favoured})


def test_live_an_undecided_album_is_listed_from_the_index_with_its_candidates(labelled_library):
    """Row 12 on a library the index serves (7-mb-info's FTC-MBID-004 finding, 2026-12-17): the album's suggestions
    mark it, and its item carries the label and the candidates, the favoured artist first."""
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _split_artist(fixture, quiet)
    _page(fixture)
    _clear_marks(fixture)

    _suggest(fixture, quiet)

    assert _marked(fixture, quiet), "a suggestion marks its album in the writer's transaction"
    page = _page(fixture)
    [item] = [item for item in page["items"] if item.get("musicbrainz_album_key") == quiet["album_key"]]
    assert item["problem_reasons"][-1] == UNDECIDED, "after the album's own problems"
    undecided = item["musicbrainz_artist_undecided"]
    assert undecided["album_key"] == quiet["album_key"] and undecided["track_count"] == 1
    assert [(c["artist_mbid"], c["favoured"], c["disambiguation"], c["country"]) for c in undecided["candidates"]] == [
        (BAND, True, "German band", "DE"), (PRODUCER, False, "trance producer", None)]
    assert undecided["candidates"][1]["folder_album"] == "Dancefloor Mix"
    assert UNDECIDED in page["problem_reason_types"], "and it is a filter of the list"
    assert [row["musicbrainz_album_key"] for row in _page(fixture, reasons=(UNDECIDED,), query="quiet")["items"]] == [
        quiet["album_key"]]
    assert all(UNDECIDED not in row.get("problem_reasons", ()) for row in _page(fixture, owner=False)["items"])


def test_live_a_listed_album_gains_the_label_and_a_changed_suggested_artist_marks_it(labelled_library):
    fixture = labelled_library
    plain = _album(fixture, "Plain Album")
    _split_artist(fixture, plain)
    _suggest(fixture, plain)
    item = _by_name(_page(fixture))["Plain Album"]
    assert UNDECIDED in item["problem_reasons"]
    assert item["musicbrainz_artist_undecided"]["candidates"][0]["artist_mbid"] == BAND
    _clear_marks(fixture)

    _sql(fixture, "update integration.musicbrainz_artists set disambiguation = 'Hamburg band' where mbid = %(band)s",
         {"band": BAND})
    assert _marked(fixture, plain), "a suggested artist's changed description marks the albums it is suggested for"
    candidates = _by_name(_page(fixture))["Plain Album"]["musicbrainz_artist_undecided"]["candidates"]
    assert candidates[0]["disambiguation"] == "Hamburg band"
    _clear_marks(fixture)
    _sql(fixture, "update integration.musicbrainz_artists set refreshed_at = now() where mbid = %(band)s",
         {"band": BAND})
    assert not _marked(fixture, plain), "a refresh that changes nothing shown marks nothing"


def test_live_a_chosen_artist_or_no_suggestions_take_the_album_off_the_list(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _split_artist(fixture, quiet)
    _suggest(fixture, quiet)
    assert any(item.get("musicbrainz_album_key") == quiet["album_key"] for item in _page(fixture)["items"])

    _clear_marks(fixture)
    _sql(fixture, "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid,"
                  " decision_source, matcher_version) values (%(library_id)s, %(album_key)s, %(band)s, 'manual', 1)",
         {**quiet, "band": BAND})
    assert _marked(fixture, quiet)
    assert all(item.get("musicbrainz_album_key") != quiet["album_key"] for item in _page(fixture)["items"]), \
        "negative 4: an album with an artist chosen has no entry"

    _sql(fixture, "delete from library.local_album_artist_identities where album_key = %(album_key)s", dict(quiet))
    assert any(item.get("musicbrainz_album_key") == quiet["album_key"] for item in _page(fixture)["items"])
    _clear_marks(fixture)
    _sql(fixture, "delete from library.local_album_artist_suggestions where album_key = %(album_key)s", dict(quiet))
    assert _marked(fixture, quiet), "a re-check that leaves no suggestions marks the album"
    assert all(item.get("musicbrainz_album_key") != quiet["album_key"] for item in _page(fixture)["items"])
