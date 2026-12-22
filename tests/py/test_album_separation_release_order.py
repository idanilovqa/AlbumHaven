"""Album separation's order: a stored MusicBrainz release first, then a Discogs release, and the folder rule only
when neither says anything. A release keeps a family one album only on evidence per folder: its stored pairs
hold most of every folder's tracks and no two folders' tracks take one release track."""
from __future__ import annotations

from music_app.services.album_separation_postgres import decide_album_separation, part_album_key

BASE = "harbor field::tidal atlas"
REMASTER, LIVE = "7/X:/Music/Tidal Atlas (Remaster)", "7/X:/Music/Tidal Atlas (Live)"


def _rows(releases=(), *, live_disc=1, part_key=None):
    """separation_tracks_sql's rows: two folders the folder rule separates (different songs at every position,
    9 and 10 tracks), then the family's release row when it holds decisions."""
    rows = []
    for folder, prefix, count, first, disc in ((REMASTER, "Remaster", 9, 100, 1), (LIVE, "Live", 10, 200, live_disc)):
        key = part_key if part_key and folder == LIVE else BASE
        for number in range(1, count + 1):
            rows.append({"album_key": BASE, "current_key": key, "album_id": 6 if key != BASE else 5,
                         "track_id": first + number, "title": f"{prefix} {number}", "disc_number": disc,
                         "track_number": number, "duration_seconds": first + number * 7.0, "releases": None,
                         "folder": folder, "stored": False, "kept": False})
    if releases:
        rows.append({"album_key": BASE, "current_key": None, "album_id": None, "track_id": None, "title": None,
                     "disc_number": None, "track_number": None, "duration_seconds": None, "releases": list(releases),
                     "folder": None, "stored": False, "kept": False})
    return rows


def _decision(pairs, *, source="musicbrainz", release="r1", album_key=BASE, quality="reordered", release_tracks=20):
    return {"source": source, "album_key": album_key, "release": release, "quality": quality,
            "pairs": [{"disc_number": disc, "track_number": number, "release_disc": rdisc, "release_position": rpos}
                      for disc, number, rdisc, rpos in pairs],
            "release_tracks": release_tracks}


PART = part_album_key(BASE, LIVE)


def _base_and_part(*more):
    """The family as the folder rule split it: the base keeps the Remaster folder, the part holds the Live one.
    Each album was matched on its own, so each decision pairs only its own tracks."""
    return _rows(more, part_key=PART)


def _base_pairs(**options):
    return _decision([(1, n, 1, n) for n in range(1, 10)], **options)


def _part_pairs(**options):
    return _decision([(1, n, 2, n) for n in range(1, 11)], album_key=PART, **options)


def _split(rows):
    _tracks, _stored, decided, moves = decide_album_separation(rows)
    return len(set(decided["indexes"])), len(moves)


def test_with_no_release_the_folder_rule_separates():
    assert _split(_rows()) == (2, 10)
    assert _split(_base_and_part()) == (2, 0), "already split: it stays so"


def test_the_parts_decisions_on_one_release_together_join_the_family_again():
    assert _split(_base_and_part(_base_pairs(), _part_pairs())) == (0, 10), "the part's tracks go back to the base"


def test_a_compilation_holding_more_tracks_than_the_family_does_not_glue_two_albums_numbered_alike():
    """A 19-song tag album of two albums, each numbered from 1, on a 20-song compilation: the stored pairs name
    local places both folders hold, so two folders' tracks take one release track and the folder rule decides."""
    compilation = _decision([(1, n, 1, n) for n in range(1, 11)], quality="order_exact", release_tracks=20)
    assert _split(_rows([compilation])) == (2, 10)
    assert _split(_rows([_decision([], quality="order_exact", release_tracks=20)])) == (2, 10)


def test_the_same_songs_twice_are_never_joined_by_one_release():
    both = _decision([(1, n, 1, n) for n in range(1, 10)], album_key=BASE)
    again = _decision([(1, n, 1, n) for n in range(1, 10)], album_key=PART)
    assert _split(_base_and_part(both, again))[0] == 2, "two folders' tracks take release track 1-1"


def test_two_different_releases_leave_it_to_the_folder_rule():
    assert _split(_base_and_part(_base_pairs(), _part_pairs(release="r2")))[0] == 2


def test_a_release_pairing_only_one_folder_leaves_it_to_the_folder_rule():
    assert _split(_base_and_part(_base_pairs()))[0] == 2


def test_an_ambiguous_match_says_nothing_of_its_folders():
    assert _split(_base_and_part(_base_pairs(), _part_pairs(quality="ambiguous")))[0] == 2


def test_an_in_order_match_with_no_stored_pairs_counts_only_when_its_tracklist_covers_the_tracks():
    covered = [_decision([], quality="order_exact", release_tracks=9),
               _decision([], album_key=PART, quality="order_exact", release_tracks=10)]
    assert _split(_base_and_part(*covered)) == (0, 10)
    short = [covered[0], _decision([], album_key=PART, quality="order_exact", release_tracks=8)]
    assert _split(_base_and_part(*short))[0] == 2
    reordered = [covered[0], _decision([], album_key=PART, quality="reordered", release_tracks=40)]
    assert _split(_base_and_part(*reordered))[0] == 2


def test_musicbrainz_comes_first_and_discogs_answers_only_when_musicbrainz_names_no_release():
    discogs = [_base_pairs(source="discogs", release="d1"), _part_pairs(source="discogs", release="d1")]
    assert _split(_base_and_part(_base_pairs(), *discogs))[0] == 2, "MusicBrainz said which release it is"
    assert _split(_base_and_part(*discogs)) == (0, 10)


def test_a_joined_familys_whole_match_cannot_hold_it_together_by_its_pairs():
    """The open loop (join, match, split, match): matched whole after a join, the base's pairs name the places
    both folders hold, so they cannot tell the folders apart and the folder rule splits the family again. This
    stays so until rejoining keeps the parts' evidence (an open design choice)."""
    whole = _decision([(1, n, 1, n) for n in range(1, 10)] + [(1, n, 2, n) for n in range(1, 11)])
    assert _split(_rows([whole])) == (2, 10), (
        "unsplit, the Live tracks share the Remaster tracks' places, so their pairs cannot tell the folders apart")


def test_the_folder_rules_other_readers_carry_the_tracks_lengths():
    """Combine's edition read and the corrections write read decide album folders by the same rule, so they
    read the lengths that tell one song under two titles from two songs."""
    from music_app.services.album_folder_combine import _EDITION_TRACKS_SQL
    from music_app.services.musicbrainz_corrections_postgres import _ALBUM_WRITE_FILES_SQL

    assert "tracks.duration_seconds" in _EDITION_TRACKS_SQL
    assert "tracks.duration_seconds" in _ALBUM_WRITE_FILES_SQL
