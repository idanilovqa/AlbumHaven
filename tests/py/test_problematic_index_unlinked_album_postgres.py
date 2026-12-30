"""An album unlinked from MusicBrainz stays under "Data Correction Needed" in the persisted Problematic Files index,
with its suggested releases, until a match is picked (real Postgres).

The unlink, a suggestion found by a later look up, a suggested release group's new title and the picked match each
mark the album through the database journal in the writer's own transaction; a page reads the label and the
suggestions from the album's stored item.
"""
from __future__ import annotations

from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    CORRECTION,
    _album,
    _by_name,
    _clear_marks,
    _marked,
    _page,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)

GROUP = "00000000-0000-4000-8000-000000000431"


def _unlink(fixture, album):
    _sql(fixture, "insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at)"
                  " values (%(library_id)s, %(album_key)s, now())", dict(album))


def _suggest(fixture, album):
    _sql(fixture, "insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
                  " values (%(group)s, 'Lanterns Over Water', '2004', now()) on conflict (mbid) do nothing",
         {"group": GROUP})
    _sql(fixture, "insert into library.local_album_musicbrainz_release_suggestions (library_id, album_key, rank,"
                  " release_group_mbid, title_agrees, tracks_agree, track_count, matcher_version, observed_at)"
                  " values (%(library_id)s, %(album_key)s, 1, %(group)s, false, 7, 9, 1, now())",
         {**album, "group": GROUP})


def _leave_undecided(fixture, album):
    _sql(fixture, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
                  " decision_source, matcher_version, observed_at) values (%(library_id)s, %(album_key)s, 'unresolved',"
                  " 'title_only', 'automatic', 19, now()) on conflict (library_id, album_key) do update"
                  " set state = 'unresolved', diagnostic = 'title_only', release_group_mbid = null, release_mbid = null",
         dict(album))


def test_live_an_unlinked_album_is_listed_for_a_correction_with_its_suggestions_until_a_match_is_picked(
        labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    assert CORRECTION not in _by_name(_page(fixture))["Quiet Album"]["problem_reasons"]
    _clear_marks(fixture)

    _unlink(fixture, quiet)

    assert _marked(fixture, quiet), "the unlink marks its album in the writer's transaction"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert item["problem_reasons"][-1] == CORRECTION
    assert item["musicbrainz_unlinked"] == {"album_key": quiet["album_key"], "suggestions": []}
    assert CORRECTION in _page(fixture)["problem_reason_types"]
    assert [row["name"] for row in _page(fixture, reasons=(CORRECTION,), query="quiet")["items"]] == ["Quiet Album"]
    hidden = _by_name(_page(fixture, owner=False))["Quiet Album"]
    assert "musicbrainz_unlinked" not in hidden and CORRECTION not in hidden["problem_reasons"], \
        "only the library owner sees it"

    _clear_marks(fixture)
    _suggest(fixture, quiet)
    assert _marked(fixture, quiet), "a suggestion found later marks the album"
    [suggestion] = _by_name(_page(fixture))["Quiet Album"]["musicbrainz_unlinked"]["suggestions"]
    assert suggestion == {"release_group_mbid": GROUP, "title": "Lanterns Over Water", "year": 2004,
                          "title_agrees": False, "tracks_agree": 7, "track_count": 9,
                          "musicbrainz_url": f"https://musicbrainz.org/release-group/{GROUP}"}

    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_musicbrainz_release_suggestions set observed_at = now()"
                  " where album_key = %(album_key)s", dict(quiet))
    assert not _marked(fixture, quiet), "a rewrite of the same suggestion marks nothing"
    _sql(fixture, "update library.local_album_musicbrainz_release_suggestions set tracks_agree = 9"
                  " where album_key = %(album_key)s", dict(quiet))
    assert _marked(fixture, quiet), "a changed suggestion marks the album"

    _clear_marks(fixture)
    _sql(fixture, "update integration.musicbrainz_release_groups set refreshed_at = now() where mbid = %(group)s",
         {"group": GROUP})
    assert not _marked(fixture, quiet), "a refresh that changes nothing shown marks nothing"
    _sql(fixture, "update integration.musicbrainz_release_groups set title = 'Lanterns On Water'"
                  " where mbid = %(group)s", {"group": GROUP})
    assert _marked(fixture, quiet), "a suggested release's new title marks the album"
    [suggestion] = _by_name(_page(fixture))["Quiet Album"]["musicbrainz_unlinked"]["suggestions"]
    assert suggestion["title"] == "Lanterns On Water"

    # Picking a match ends suggestions-only (end_suggestions_only): the label and suggestions go.
    _clear_marks(fixture)
    _sql(fixture, "delete from library.local_album_release_unlinks where album_key = %(album_key)s", dict(quiet))
    assert _marked(fixture, quiet)
    item = _by_name(_page(fixture))["Quiet Album"]
    assert CORRECTION not in item["problem_reasons"] and "musicbrainz_unlinked" not in item


def test_live_the_index_backfill_lists_albums_unlinked_before_it(labelled_library):
    from music_app.services import musicbrainz_problem_labels

    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _unlink(fixture, quiet)
    ids = [row["album_id"] for row in _sql(fixture, musicbrainz_problem_labels.LABELLED_ALBUM_IDS_SQL,
                                           {"library_id": quiet["library_id"]})]
    assert quiet["id"] in ids


def test_live_an_album_left_undecided_with_candidates_is_listed_until_it_is_decided(labelled_library):
    """The item holds how many releases are proposed, never the releases: they are read when its details open."""
    from music_app.services import musicbrainz_problem_labels

    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _leave_undecided(fixture, quiet)
    assert "musicbrainz_release_candidates" not in _by_name(_page(fixture))["Quiet Album"]
    _clear_marks(fixture)

    _suggest(fixture, quiet)

    assert _marked(fixture, quiet), "the matcher's write marks the album"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert item["musicbrainz_release_candidates"] == {"album_key": quiet["album_key"], "count": 1}
    assert item["problem_reasons"][-1] == CORRECTION and "musicbrainz_unlinked" not in item
    assert "musicbrainz_release_candidates" not in _by_name(_page(fixture, owner=False))["Quiet Album"]
    listed = _sql(fixture, musicbrainz_problem_labels.LABELLED_ALBUM_IDS_SQL, dict(quiet))
    assert quiet["id"] in {row["album_id"] for row in listed}

    # Suggestions alone list an album only when one of them has half or more of its songs.
    for agree, songs, listed in ((5, 10, True), (4, 9, False), (5, 9, True), (1, 1, True), (0, 1, False), (0, 0, False),
                                 (None, 9, False), (None, 1, False)):
        _sql(fixture, "update library.local_album_musicbrainz_release_suggestions set tracks_agree = %(agree)s,"
                      " track_count = %(songs)s where album_key = %(album_key)s", {**quiet, "agree": agree, "songs": songs})
        item = _by_name(_page(fixture))["Quiet Album"]
        assert (CORRECTION in item["problem_reasons"]) is listed, (agree, songs)
        assert item["musicbrainz_release_candidates"]["count"] == 1, "listed anyway, it shows its suggestions"
        ids = {row["album_id"] for row in _sql(fixture, musicbrainz_problem_labels.LABELLED_ALBUM_IDS_SQL, dict(quiet))}
        assert (quiet["id"] in ids) is listed, (agree, songs)
    _sql(fixture, "update library.local_album_musicbrainz_release_suggestions set tracks_agree = 7, track_count = 9"
                  " where album_key = %(album_key)s", dict(quiet))

    # An album with a MusicBrainz label of its own is listed by that label.
    _sql(fixture, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
                  " values (%(library_id)s, 'album', %(album_key)s, 'automatic', 'musicbrainz_no_matching_edition')",
         dict(quiet))
    item = _by_name(_page(fixture))["Quiet Album"]
    assert CORRECTION not in item["problem_reasons"] and item["musicbrainz_release_candidates"]["count"] == 1

    _sql(fixture, "delete from library.local_album_musicbrainz_release_suggestions where album_key = %(album_key)s",
         dict(quiet))
    assert "musicbrainz_release_candidates" not in _by_name(_page(fixture))["Quiet Album"]


def test_live_an_album_listed_for_another_problem_shows_suggestions_too_weak_to_list_it_alone(labelled_library):
    """From the stored item to the opened details: its own problem stays the only reason, and the list is there."""
    from music_app.services.musicbrainz_album_info_postgres import MusicBrainzAlbumInfoPostgresRepository

    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    reasons = _by_name(_page(fixture))["Quiet Album"]["problem_reasons"]
    assert reasons and not [reason for reason in reasons if reason == CORRECTION or reason.startswith("MBID")], \
        "a problem of its files lists it"

    _leave_undecided(fixture, quiet)
    _suggest(fixture, quiet)
    _sql(fixture, "update library.local_album_musicbrainz_release_suggestions set tracks_agree = 2, track_count = 9"
                  " where album_key = %(album_key)s", dict(quiet))

    item = _by_name(_page(fixture))["Quiet Album"]
    assert item["problem_reasons"] == reasons
    assert item["musicbrainz_release_candidates"] == {"album_key": quiet["album_key"], "count": 1}
    detail = fixture.repository._indexed_initial_detail(item)
    assert CORRECTION not in detail["problem_reasons"]
    assert detail["musicbrainz_release_candidates"] == item["musicbrainz_release_candidates"]
    [owner] = _sql(fixture, "select account_id from app.bootstrap_owners where owner_key = 'local-bootstrap-owner'")
    read = MusicBrainzAlbumInfoPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url}).read(
        album_key=detail["musicbrainz_release_candidates"]["album_key"], actor_account_id=owner["account_id"])
    assert [(row["release_group_mbid"], row["title"], row["tracks_agree"], row["track_count"])
            for row in read["suggestions"]] == [(GROUP, "Lanterns Over Water", 2, 9)]
