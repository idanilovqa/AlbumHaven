"""The full gallery build's library-wide membership read on a freshly written library, before any statistics.

A first build or a full rebuild reads every artist's albums with their eligible track counts
(``_root_gallery_membership_sql``) right when the new rows have no planner statistics yet. Its work must grow
with the library whatever the planner believes (tests/py/unanalyzed_plans.py).
"""
from __future__ import annotations

from tests.py.test_ignored_repair_intents_bounded_postgres import _entry
from tests.py.unanalyzed_plans import assert_linear, measured_read, statistics_rows, unanalyzed_library  # noqa: F401

_SIZES = (200, 800)


def _library(music_dir, albums):
    """``albums`` albums of ten tracks, each by its own artist, one track of each with a guest."""
    entries = []
    for album in range(albums):
        artist = f"Artist {album:05d}"
        for number in range(1, 11):
            entry = _entry(music_dir, f"{artist}/Gallery {album:05d}/{number:02d}.flac", f"Gallery {album:05d}",
                           number=number, year=2000 + album % 20, write=False)
            entry.update(artist=f"{artist} feat. Guest {album:05d}" if number == 1 else artist, album_artist=artist)
            entries.append(entry)
    return {entry["path"]: entry for entry in entries}


def _membership_read(runtime_url):
    from music_app.services import library_browse_postgres as browse
    from music_app.services.gallery_projection_postgres import common_gallery_scope_params

    state = browse._root_sidebar_view_state(common_gallery_scope_params()[0])
    return measured_read(runtime_url, browse._root_gallery_membership_sql(), browse._root_sidebar_params(state))


def test_live_full_gallery_membership_read_grows_with_the_library_without_statistics(unanalyzed_library):
    seed, setup_url, runtime_url = unanalyzed_library
    measured = {}
    for albums in _SIZES:
        seed(lambda music_dir, albums=albums: _library(music_dir, albums))
        assert statistics_rows(setup_url) == 0, "the seeded tables must have no planner statistics"
        measured[albums], rows = _membership_read(runtime_url)
        assert statistics_rows(setup_url) == 0, "nothing analyzed the tables while the plan ran"
        # Every album is listed under its owner and its guest.
        assert len({row["album_id"] for row in rows}) == albums, len(rows)
        assert len(rows) >= 2 * albums, len(rows)

    assert_linear(measured)
