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


def test_a_joined_family_matched_whole_stays_joined_when_the_release_pairs_each_folders_track():
    """No join, match, split loop: matched whole after a join, both folders' tracks at each place are paired,
    each to its own release track, so the family stays one album."""
    whole = _decision([(1, n, 1, n) for n in range(1, 10)] + [(1, n, 2, n) for n in range(1, 11)])
    assert _split(_rows([whole])) == (0, 0)


def test_one_pair_for_two_folders_tracks_at_a_place_pairs_neither():
    one_each = _decision([(1, n, 1, n) for n in range(1, 11)], release_tracks=40)
    assert _split(_rows([one_each])) == (2, 10)


def test_a_family_matching_is_still_working_on_is_left_as_it_is():
    waiting = [{**row, "waiting": True} for row in _rows()]
    assert decide_album_separation(waiting)[2]["album_keys"] == [] and decide_album_separation(waiting)[3] == []
    split = [{**row, "waiting": True, "stored": True} for row in _base_and_part()]
    _tracks, stored, decided, moves = decide_album_separation(split)
    assert (stored, decided["album_keys"], moves) == ([], [], []), "its stored parts are not rewritten either"


def test_a_release_covering_the_family_joins_it_even_while_another_answer_is_awaited():
    rows = [{**row, "waiting": True, "stored": True} for row in _base_and_part(_base_pairs(), _part_pairs())]
    assert _split(rows) == (0, 10)


def test_once_split_a_base_decision_covering_only_its_own_folder_leaves_the_family_split_every_time():
    """Match, split, part matched to another release: each publication decides the same parts and moves nothing."""
    rows = [{**row, "stored": True} for row in _base_and_part(_base_pairs(), _part_pairs(release="r2"))]
    first = decide_album_separation(rows)
    assert len(set(first[2]["indexes"])) == 2 and first[3] == []
    assert decide_album_separation(rows)[2:] == first[2:]


def test_the_folder_rules_other_readers_carry_the_tracks_lengths():
    """Combine's edition read and the corrections write read decide album folders by the same rule, so they
    read the lengths that tell one song under two titles from two songs."""
    from music_app.services.album_folder_combine import _EDITION_TRACKS_SQL
    from music_app.services.musicbrainz_corrections_postgres import _ALBUM_WRITE_FILES_SQL

    assert "tracks.duration_seconds" in _EDITION_TRACKS_SQL
    assert "tracks.duration_seconds" in _ALBUM_WRITE_FILES_SQL


def test_a_switched_off_source_is_not_waited_for():
    from music_app.services.album_separation_postgres import matching_parameters

    on = {"MUSICBRAINZ_ENRICHMENT_ENABLED": True, "DISCOGS_CONSUMER_KEY": "k", "DISCOGS_CONSUMER_SECRET": "s"}
    assert matching_parameters(on) == {"waiting_job_kinds": ["musicbrainz_album_releases", "album_discogs_lookup"],
                                       "musicbrainz_answers": True}
    assert matching_parameters({**on, "DISCOGS_CONSUMER_SECRET": ""})["waiting_job_kinds"] == [
        "musicbrainz_album_releases"]
    assert matching_parameters({**on, "MUSICBRAINZ_ENRICHMENT_ENABLED": False}) == {
        "waiting_job_kinds": [], "musicbrainz_answers": False}
