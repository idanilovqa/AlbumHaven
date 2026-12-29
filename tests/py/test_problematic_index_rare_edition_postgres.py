"""An album matched to a rare edition is labelled "MBID: Rare edition" in the persisted Problematic Files index (real
Postgres): its decided MusicBrainz release is a bootleg or a pseudo-release, or its Discogs release is an unofficial
one. The decision, the release's status, the album's Discogs release and that release's formats each mark the album
through the database journal in the writer's own transaction; a write that changes none of them marks nothing.
"""
from __future__ import annotations

from pathlib import Path

from psycopg.types.json import Jsonb

from tests.py.test_problematic_index_edition_gaps_postgres import RELEASE, _decide, _medium, _release
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _album,
    _by_name,
    _clear_marks,
    _marked,
    _page,
    _split_artist,
    _sql,
    _suggest,
    labelled_library,
    watcher_repair_inventory,
)

RARE_EDITION = "MBID: Rare edition"
DISCOGS_RELEASE = 4500001


def _status(fixture, status):
    _sql(fixture, "update integration.musicbrainz_releases set status = %(status)s where mbid = %(release)s",
         {"status": status, "release": RELEASE})


def _discogs_release(fixture, descriptions):
    _sql(fixture, "insert into integration.discogs_releases (id, title, formats, refreshed_at)"
                  " values (%(id)s, 'Harbor Lights', %(formats)s, now())"
                  " on conflict (id) do update set formats = excluded.formats",
         {"id": DISCOGS_RELEASE, "formats": Jsonb([{"name": "CD", "qty": "1", "descriptions": descriptions}])})


def _discogs_lookup(fixture, album):
    _sql(fixture, "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
                  " searched_signature, observed_at) values (%(library_id)s, %(album_key)s, 'found', %(release)s,"
                  " 'sig', now())", {**album, "release": DISCOGS_RELEASE})


def _rare(fixture, name="Quiet Album"):
    return RARE_EDITION in _by_name(_page(fixture))[name]["problem_reasons"]


def test_live_an_album_decided_on_a_bootleg_or_pseudo_release_is_a_rare_edition(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, ["Quiet Album"])])
    _status(fixture, "Official")
    _decide(fixture, quiet, pairing=[{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1,
                                      "length_delta_s": 0, "joined": None}], unpaired=[])
    assert not _rare(fixture), "an official edition is no rare edition"

    _clear_marks(fixture)
    _status(fixture, "Bootleg")
    assert _marked(fixture, quiet), "a release's new status marks the albums decided on it"
    assert _rare(fixture)
    assert [row["name"] for row in _page(fixture, reasons=(RARE_EDITION,), query="quiet")["items"]] == ["Quiet Album"]
    assert RARE_EDITION not in _by_name(_page(fixture, owner=False))["Quiet Album"]["problem_reasons"]

    _clear_marks(fixture)
    _sql(fixture, "update integration.musicbrainz_releases set refreshed_at = now() where mbid = %(release)s",
         {"release": RELEASE})
    assert not _marked(fixture, quiet), "a refresh that changes nothing read marks nothing"
    _status(fixture, "Pseudo-Release")
    assert _rare(fixture)
    _status(fixture, "Official")
    assert not _rare(fixture)


def test_live_an_album_whose_discogs_release_is_unofficial_is_a_rare_edition(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _discogs_release(fixture, ["Album"])
    _clear_marks(fixture)
    _discogs_lookup(fixture, quiet)
    assert _marked(fixture, quiet), "the album's Discogs release marks it"
    assert not _rare(fixture), "an official Discogs release is no rare edition"

    _clear_marks(fixture)
    _discogs_release(fixture, ["Album", "Unofficial Release"])
    assert _marked(fixture, quiet), "a Discogs release's new formats mark the albums that found it"
    assert _rare(fixture)

    _clear_marks(fixture)
    _sql(fixture, "update integration.discogs_releases set refreshed_at = now() where id = %(id)s",
         {"id": DISCOGS_RELEASE})
    assert not _marked(fixture, quiet), "a refresh that changes nothing read marks nothing"
    _sql(fixture, "delete from library.local_album_discogs_lookups where album_key = %(album_key)s", quiet)
    assert not _rare(fixture), "an album that no longer holds the release is no rare edition"


OFFICIAL_GROUP = "8b0f2c3a-0000-4000-8000-00000000e001"


def test_live_a_rare_edition_lists_the_releases_the_matcher_suggests_in_its_place(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, ["Quiet Album"])])
    _status(fixture, "Bootleg")
    _decide(fixture, quiet, pairing=[{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1,
                                      "length_delta_s": 0, "joined": None}], unpaired=[])
    item = _by_name(_page(fixture))["Quiet Album"]
    assert RARE_EDITION in item["problem_reasons"]
    assert "musicbrainz_rare_suggestions" not in item, "a rare edition with no suggestion carries its text alone"

    _sql(fixture, "insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
                  " values (%(group)s, 'Quiet Album (Remastered)', '2004-05-01', now())", {"group": OFFICIAL_GROUP})
    _clear_marks(fixture)
    _sql(fixture, "insert into library.local_album_musicbrainz_release_suggestions (library_id, album_key, rank,"
                  " release_group_mbid, title_agrees, tracks_agree, track_count, matcher_version, observed_at)"
                  " values (%(library_id)s, %(album_key)s, 1, %(group)s, true, 1, 1, 1, now())",
         {**quiet, "group": OFFICIAL_GROUP})
    assert _marked(fixture, quiet), "a stored suggestion marks its album"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert item["musicbrainz_rare_suggestions"] == [{
        "release_group_mbid": OFFICIAL_GROUP, "title": "Quiet Album (Remastered)", "year": 2004,
        "title_agrees": True, "tracks_agree": 1, "track_count": 1,
        "musicbrainz_url": f"https://musicbrainz.org/release-group/{OFFICIAL_GROUP}"}]
    assert "musicbrainz_rare_suggestions" not in _by_name(_page(fixture, owner=False))["Quiet Album"]

    _status(fixture, "Official")
    item = _by_name(_page(fixture))["Quiet Album"]
    assert RARE_EDITION not in item["problem_reasons"] and "musicbrainz_rare_suggestions" not in item, \
        "an album no longer rare lists no replacement"


ONE_FILE = "File split suggested"


def test_live_an_album_of_one_file_holding_a_whole_release_suggests_splitting_it(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, ["Opening", "Morning", "Evening"])])
    pairing = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1, "length_delta_s": 0,
                "joined": None}]
    _decide(fixture, quiet, pairing=pairing, unpaired=[])
    assert ONE_FILE not in _by_name(_page(fixture))["Quiet Album"]["problem_reasons"]

    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_musicbrainz_releases set signals = array['whole_release_in_one_file']"
                  " where album_key = %(album_key)s", quiet)
    assert _marked(fixture, quiet), "the decision's new signal marks the album"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert ONE_FILE in item["problem_reasons"]
    # The release's three tracks of 200 s each: the length the file holds, and the tracks it splits into.
    assert item["musicbrainz_one_file"] == {
        "album_key": quiet["album_key"], "release_mbid": RELEASE, "track_count": 3, "total_seconds": 600,
        "musicbrainz_url": f"https://musicbrainz.org/release/{RELEASE}"}
    assert "musicbrainz_one_file" not in _by_name(_page(fixture, owner=False))["Quiet Album"]

    _sql(fixture, "update library.local_album_musicbrainz_releases set signals = '{}' where album_key = %(album_key)s",
         quiet)
    assert ONE_FILE not in _by_name(_page(fixture))["Quiet Album"]["problem_reasons"]


EDITION_MISSING = "MBID: Edition missing on MusicBrainz"
NOT_FOUND = "MBID: Album not found"
UNDECIDED = "MBID: Artist undecided"
GROUP = "00000000-0000-4000-8000-000000000958"


def _known_group(fixture, album):
    """MusicBrainz has the album, with no edition decided: its release group alone."""
    _sql(fixture, "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                  " values (%(mbid)s, 'Quiet Album', now()) on conflict (mbid) do nothing", {"mbid": GROUP})
    _sql(fixture, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                  " release_group_mbid, decision_source, matcher_version, observed_at)"
                  " values (%(library_id)s, %(album_key)s, 'release_group', %(mbid)s, 'automatic', 1, now())",
         {**album, "mbid": GROUP})


def _lacks(fixture, album, source="discogs_edition"):
    _sql(fixture, "update library.local_album_discogs_lookups set mb_needs_update = %(source)s"
                  " where album_key = %(album_key)s", {**album, "source": source})


def _musicbrainz_tags(fixture, name="Quiet Album", **page):
    reasons = _by_name(_page(fixture, **page))[name]["problem_reasons"]
    return [reason for reason in reasons if reason.startswith(("MBID", "MusicBrainz"))]


def test_live_an_album_musicbrainz_has_no_release_of_has_the_one_tag(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _discogs_release(fixture, ["Album"])
    _discogs_lookup(fixture, quiet)
    _lacks(fixture, quiet)
    assert _musicbrainz_tags(fixture) == [NOT_FOUND], "the lookup alone says it"

    _sql(fixture, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source,"
                  " reason) values (%(library_id)s, 'album', %(album_key)s, 'automatic', 'missing_from_musicbrainz')",
         dict(quiet))
    assert _musicbrainz_tags(fixture) == [NOT_FOUND], "and the matcher's flag beside it adds none"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert item["musicbrainz_edition_missing"]["source"] == "discogs_edition", "its line says Discogs has it"
    assert [row["name"] for row in _page(fixture, reasons=(NOT_FOUND,), query="quiet")["items"]] == ["Quiet Album"]
    assert not _page(fixture, reasons=(EDITION_MISSING,), query="quiet")["items"]
    assert _musicbrainz_tags(fixture, owner=False) == []


def test_live_a_release_group_found_later_marks_the_album_and_changes_its_tag(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _discogs_release(fixture, ["Album"])
    _discogs_lookup(fixture, quiet)
    _lacks(fixture, quiet)
    assert _musicbrainz_tags(fixture) == [NOT_FOUND]
    _clear_marks(fixture)

    _known_group(fixture, quiet)

    assert _marked(fixture, quiet)
    assert _musicbrainz_tags(fixture) == [EDITION_MISSING]


def test_live_0958_marks_only_the_albums_stored_under_a_renamed_or_the_edition_tag(labelled_library):
    fixture = labelled_library
    quiet, plain = _album(fixture, "Quiet Album"), _album(fixture, "Plain Album")
    migration = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                 / "0958_mark_albums_whose_musicbrainz_label_was_renamed.sql").read_text(encoding="utf-8")
    for stored in ("MusicBrainz has no info", "MusicBrainz: artist undecided", EDITION_MISSING, "Album not found"):
        _sql(fixture, "update library.problematic_index_items set item = jsonb_set(item, '{problem_reasons}',"
                      " jsonb_build_array(%(stored)s::text)) where album_id = %(id)s", {**quiet, "stored": stored})
        _clear_marks(fixture)
        _sql(fixture, migration)
        assert _marked(fixture, quiet), stored
        assert not _marked(fixture, plain)


def test_live_an_open_artist_or_an_unlinked_album_is_not_called_absent_from_musicbrainz(labelled_library):
    fixture = labelled_library
    quiet, plain = _album(fixture, "Quiet Album"), _album(fixture, "Plain Album")
    _discogs_release(fixture, ["Album"])
    for album in (quiet, plain):
        _discogs_lookup(fixture, album)
        _lacks(fixture, album)
    _split_artist(fixture, quiet)
    _suggest(fixture, quiet)
    assert _musicbrainz_tags(fixture) == [UNDECIDED]

    _sql(fixture, "delete from library.local_album_artist_suggestions")
    _sql(fixture, "insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at)"
                  " values (%(library_id)s, %(album_key)s, now())", dict(plain))
    assert _musicbrainz_tags(fixture, "Plain Album") == []
    assert _musicbrainz_tags(fixture) == [NOT_FOUND]


def test_live_an_item_stored_under_the_old_names_is_listed_and_filtered_under_the_new_one(labelled_library):
    """Nothing is filled again at the start: until its album is evaluated, a stored item keeps the old names."""
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _discogs_release(fixture, ["Album"])
    _discogs_lookup(fixture, quiet)
    _lacks(fixture, quiet)
    _page(fixture)
    _sql(fixture, "update library.problematic_index_items set item = jsonb_set(item, '{problem_reasons}',"
                  " (item -> 'problem_reasons') - %(new)s::text"
                  " || '[\"MusicBrainz has no info\", \"MBID: Edition missing on MusicBrainz\"]'::jsonb)"
                  " where album_id = %(id)s", {**quiet, "new": NOT_FOUND})
    _clear_marks(fixture)

    page = _page(fixture)
    assert _musicbrainz_tags(fixture) == [NOT_FOUND]
    assert NOT_FOUND in page["problem_reason_types"] and "MusicBrainz has no info" not in page["problem_reason_types"]
    for asked in (NOT_FOUND, "MusicBrainz has no info"):
        assert [row["name"] for row in _page(fixture, reasons=(asked,), query="quiet")["items"]] == ["Quiet Album"], asked
        assert not _page(fixture, owner=False, reasons=(asked,), query="quiet")["items"]
    assert _musicbrainz_tags(fixture, owner=False) == []


def test_live_an_edition_musicbrainz_lacks_is_labelled_with_where_it_is_known(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _discogs_release(fixture, ["Album"])
    _discogs_lookup(fixture, quiet)
    _known_group(fixture, quiet)
    assert EDITION_MISSING not in _by_name(_page(fixture))["Quiet Album"]["problem_reasons"]

    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_discogs_lookups set mb_needs_update = 'discogs_edition'"
                  " where album_key = %(album_key)s", quiet)
    assert _marked(fixture, quiet), "the lookup's answer marks the album"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert EDITION_MISSING in item["problem_reasons"]
    assert item["musicbrainz_edition_missing"] == {
        "source": "discogs_edition", "discogs_url": f"https://www.discogs.com/release/{DISCOGS_RELEASE}"}
    assert "musicbrainz_edition_missing" not in _by_name(_page(fixture, owner=False))["Quiet Album"]

    # No Discogs release: only the files hold the edition. A lookup that found nothing still marks the album.
    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_discogs_lookups set state = 'not_found', discogs_release_id = null,"
                  " mb_needs_update = 'files_edition' where album_key = %(album_key)s", quiet)
    assert _marked(fixture, quiet)
    item = _by_name(_page(fixture))["Quiet Album"]
    assert item["musicbrainz_edition_missing"] == {"source": "files_edition", "discogs_url": None}

    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_discogs_lookups set mb_needs_update = null"
                  " where album_key = %(album_key)s", quiet)
    assert _marked(fixture, quiet)
    assert EDITION_MISSING not in _by_name(_page(fixture))["Quiet Album"]["problem_reasons"]


def test_live_an_album_with_both_edition_reasons_lists_the_one_label_once_and_counts_once(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _discogs_release(fixture, ["Album"])
    _discogs_lookup(fixture, quiet)
    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_discogs_lookups set mb_needs_update = 'discogs_edition'"
                  " where album_key = %(album_key)s", quiet)
    _sql(fixture, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source,"
                  " reason) values (%(library_id)s, 'album', %(album_key)s, 'automatic',"
                  " 'musicbrainz_no_matching_edition')", quiet)
    assert _marked(fixture, quiet)

    item = _by_name(_page(fixture))["Quiet Album"]
    assert item["problem_reasons"].count(EDITION_MISSING) == 1, item["problem_reasons"]
    assert "MBID: No matching edition" not in item["problem_reasons"]
    assert item["musicbrainz_edition_missing"]["source"] == "discogs_edition"
    counts = _sql(fixture, "select filter_reason, sum(item_count)::integer as items"
                           " from library.problematic_index_reason_counts"
                           " where filter_reason in (%(old)s, %(new)s) group by filter_reason",
                  {"old": "MBID: No matching edition", "new": EDITION_MISSING})
    assert counts == [{"filter_reason": EDITION_MISSING, "items": 1}], counts
