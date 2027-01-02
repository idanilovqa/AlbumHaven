"""A release is suggested for an album only when its songs support it: the rule on counts and on two track lists."""
from __future__ import annotations

import os

import pytest

from music_app.services.release_suggestion_rule import (
    LENGTHS_AND_PLACES, TITLES_AND_LENGTHS, TITLES_AND_PLACES, agreeing_songs, songs_support, songs_support_sql)

SONGS = [("Opening", 200), ("Low Fern", 250), ("Paper Heron", 300), ("Copper Tide", 180), ("Night Ferry", 220)]


def _files(songs=SONGS):
    return [{"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
            for number, (title, seconds) in enumerate(songs, start=1)]


def _release(songs=SONGS, *, lengths=True):
    return [{"title": title, "length": seconds * 1000 if lengths else None} for title, seconds in songs]


@pytest.mark.parametrize("agreeing, files, supported", [
    (0, 0, False), (0, 5, False), (1, 1, True), (1, 2, False), (2, 2, True), (2, 3, True), (2, 4, False),
    (3, 5, True), (5, 10, False), (6, 10, True), (None, 10, False), (7, 10, True)])
def test_sixty_in_a_hundred_of_the_files_and_two_of_them_support_a_release(agreeing, files, supported):
    assert songs_support(agreeing, files) is supported


def test_titles_with_their_lengths_agree_and_a_title_with_another_length_does_not():
    whole = agreeing_songs(_files(), _release())
    assert whole == {"agreeing": 5, "files": 5, "form": TITLES_AND_LENGTHS}

    another_take = [*SONGS[:2], *((title, seconds + 40) for title, seconds in SONGS[2:])]
    found = agreeing_songs(_files(), _release(another_take))
    assert found["agreeing"] == 2 and not songs_support(found["agreeing"], found["files"])


def test_a_release_sharing_only_its_title_or_nothing_supports_nothing():
    other = [("Else", 100), ("Other", 400), ("Third", 90), ("Fourth", 120), ("Fifth", 500)]
    assert agreeing_songs(_files(), _release(other))["agreeing"] == 0
    assert agreeing_songs(_files(), [])["agreeing"] == 0
    assert agreeing_songs([], _release())["agreeing"] == 0


def test_songs_in_another_order_agree_and_each_song_of_the_release_counts_once():
    assert agreeing_songs(_files(), list(reversed(_release())))["agreeing"] == 5
    twice = [("Opening", 200)] * 5
    assert agreeing_songs(_files(twice), _release())["agreeing"] == 1


def test_a_file_without_a_usable_title_agrees_by_its_length_at_its_own_place():
    untitled = [("Track 01", 200), *SONGS[1:]]
    assert agreeing_songs(_files(untitled), _release())["agreeing"] == 5
    elsewhere = [*SONGS[1:], ("Track 05", 200)]
    assert agreeing_songs(_files(elsewhere), _release([*SONGS[1:], ("Closing", 90)]))["agreeing"] == 4


def test_without_any_length_a_title_counts_only_at_its_place_on_a_release_of_as_many_songs():
    assert agreeing_songs(_files(), _release(lengths=False)) == {"agreeing": 5, "files": 5, "form": TITLES_AND_PLACES}
    moved = _release([SONGS[1], SONGS[0], *SONGS[2:]], lengths=False)
    assert agreeing_songs(_files(), moved)["agreeing"] == 3
    longer = _release([*SONGS, ("Closing", 90)], lengths=False)
    assert agreeing_songs(_files(), longer) == {"agreeing": 0, "files": 5, "form": TITLES_AND_PLACES}


def test_titles_in_another_language_are_supported_by_every_length_in_place_from_four_songs():
    translated = [(f"Pesnya {number}", seconds) for number, (_title, seconds) in enumerate(SONGS, start=1)]
    assert agreeing_songs(_files(), _release(translated)) == {"agreeing": 5, "files": 5, "form": LENGTHS_AND_PLACES}

    off = [*translated[:4], ("Pesnya 5", 260)]
    assert agreeing_songs(_files(), _release(off))["agreeing"] == 0
    assert agreeing_songs(_files(), _release([*translated, ("Pesnya 6", 90)]))["agreeing"] == 0
    assert agreeing_songs(_files(SONGS[:3]), _release(translated[:3]))["agreeing"] == 0, "three songs are too few"


def test_the_sql_condition_says_what_the_function_says():
    from tests.e2e.support import isolatedPostgres

    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, _runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    with isolatedPostgres._connect(setup_url) as connection:
        rows = connection.execute(
            f"select agreeing, files, coalesce({songs_support_sql('agreeing', 'files')}, false) as supported"
            " from (select nullif(a, -1) as agreeing, f as files"
            "       from generate_series(-1, 14) a cross join generate_series(0, 14) f) counts").fetchall()
    assert len(rows) == 16 * 15
    assert [(row["agreeing"], row["files"]) for row in rows
            if row["supported"] is not songs_support(row["agreeing"], row["files"])] == []


def test_the_migration_that_marks_unsupported_suggestions_states_the_same_condition():
    """0988 cannot call the function: its condition is the rule's, letter for letter."""
    import re
    from pathlib import Path

    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0988_*.sql")
    plain = lambda text: re.sub(r"[\s()]+", "", text)
    assert plain(songs_support_sql("suggestions.tracks_agree", "suggestions.track_count")) in plain(
        migration.read_text(encoding="utf-8"))
