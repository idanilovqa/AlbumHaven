"""Album Details names the labels Problematic Files lists its album under, from the album's stored index items
(real Postgres): the same labels in the same order, none for an album without one or while no index is ready."""
from __future__ import annotations

from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    NO_INFO,
    _album,
    _by_name,
    _flag,
    _page,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)


def _named(fixture, album):
    detail = fixture.repository.build_album_detail_payload(album["album_key"])
    assert detail["name"]
    return detail.get("problem_labels")


def test_live_album_details_names_the_labels_the_list_shows_and_none_without_them(labelled_library):  # noqa: F811
    fixture = labelled_library
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    # Covers for both: "Missing cover art" is the one problem the seeded albums have.
    _sql(fixture, "update library.local_albums set cover_path = 'C:/covers/' || id || '.jpg'")
    _flag(fixture, plain)
    _sql(fixture, "update library.local_albums set cover_path = null where id = %(id)s", dict(plain))

    listed = _by_name(_page(fixture))
    assert listed["Plain Album"]["problem_reasons"] == ["Missing cover art", NO_INFO]
    assert _named(fixture, plain) == ["Missing cover art", NO_INFO]
    assert "Quiet Album" not in listed and _named(fixture, quiet) is None

    _sql(fixture, "update library.problematic_index_state set status = 'building'")
    assert _named(fixture, plain) is None, "an index still being built names nothing"
