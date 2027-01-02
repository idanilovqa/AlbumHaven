"""An album knowingly named apart from its matched release is listed in the persisted Problematic Files index as
"MBID: Album name differs", with both names (real Postgres).

The Edit Tags answer "Save, keep match" stores a confirmed exception for the album field; the statement that
stores it marks the album for the index in the same transaction. The label stands while the album's name still
differs from the release title the exception holds, and only a confirmed album-field exception gives it.
"""
from __future__ import annotations

from datetime import datetime, timezone

from tests.e2e.support import isolatedPostgres
from tests.py.test_problematic_index_bonus_disc_postgres import SINGLE, _decide, _except, _releases
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _album,
    _by_name,
    _clear_marks,
    _marked,
    _page,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)

NAME_DIFFERS = "MBID: Album name differs"


def _keep_match(fixture, album, *, field="album", user_value="Quiet Album", musicbrainz_value="Plain Album"):
    """The save's own statement for "Save, keep match"."""
    from music_app.services.musicbrainz_tag_edit_choice import _CONFIRM_SQL

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_CONFIRM_SQL, {
            "library_id": album["library_id"], "album_key": album["album_key"], "field": field,
            "user_value": user_value, "musicbrainz_value": musicbrainz_value, "account_id": None,
            "now": datetime.now(timezone.utc)})


def _matched(fixture):
    quiet = _album(fixture, "Quiet Album")
    _releases(fixture)
    _decide(fixture, quiet, release=SINGLE)
    _clear_marks(fixture)
    return quiet


def _listed(fixture):
    return _by_name(_page(fixture)).get("Quiet Album") or {}


def test_live_keeping_the_match_of_a_renamed_album_marks_it_and_lists_it_with_both_names(labelled_library):
    fixture = labelled_library
    quiet = _matched(fixture)
    assert NAME_DIFFERS not in _listed(fixture).get("problem_reasons", [])

    _keep_match(fixture, quiet)
    assert _marked(fixture, quiet), "storing the kept name marks the album in the same transaction"
    listed = _listed(fixture)
    assert NAME_DIFFERS in listed["problem_reasons"]
    assert listed["musicbrainz_album_name"] == {"local": "Quiet Album", "release": "Plain Album"}
    from music_app.services.musicbrainz_problem_labels import LABELS
    assert NAME_DIFFERS in LABELS, "the label is one the filter offers"

    owner_only = _by_name(_page(fixture, owner=False)).get("Quiet Album") or {}
    assert NAME_DIFFERS not in owner_only.get("problem_reasons", [])
    assert "musicbrainz_album_name" not in owner_only


def test_live_a_kept_album_artist_marks_nothing_and_gives_no_album_name_label(labelled_library):
    fixture = labelled_library
    quiet = _matched(fixture)
    _keep_match(fixture, quiet, field="album_artist", user_value="Owner", musicbrainz_value="Another")
    assert not _marked(fixture, quiet), "only the album's name is a label input"
    assert NAME_DIFFERS not in _listed(fixture).get("problem_reasons", [])


def test_live_no_label_once_the_name_is_the_releases_again_or_for_another_kind_of_exception(labelled_library):
    fixture = labelled_library
    quiet = _matched(fixture)
    # The name the album holds now is the release's: the stored answer is about an older name.
    _keep_match(fixture, quiet, user_value="Quieter Album", musicbrainz_value="quiet album ")
    assert NAME_DIFFERS not in _listed(fixture).get("problem_reasons", [])

    # A suggestion removed in the Edits Queue is not a kept match of a rename.
    _sql(fixture, "delete from library.local_album_tag_exceptions where album_key = %(album_key)s", dict(quiet))
    _except(fixture, quiet, field="album", user_value="Quiet Album", musicbrainz_value="Plain Album",
            origin="removed_correction")
    _sql(fixture, "select library.mark_problematic_album_dirty(%(library_id)s, %(id)s)", dict(quiet))
    assert NAME_DIFFERS not in _listed(fixture).get("problem_reasons", [])
