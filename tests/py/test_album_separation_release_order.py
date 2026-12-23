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


def _decision(pairs, *, source="musicbrainz", release="r1", album_key=BASE, quality="reordered", release_tracks=20,
              delta=None):
    """A stored decision; each pair's length difference is `delta` (None: a length unknown)."""
    return {"source": source, "album_key": album_key, "release": release, "quality": quality,
            "pairs": [{"disc_number": disc, "track_number": number, "release_disc": rdisc, "release_position": rpos,
                       "length_delta_s": delta} for disc, number, rdisc, rpos in pairs],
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
    compilation = _decision([(1, n, 1, n) for n in range(1, 11)], quality="order_exact", release_tracks=20, delta=0.5)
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


def _whole(delta, *, release="r1"):
    """The unsplit album matched whole: both folders' tracks at each place, each paired to its own disc's track."""
    return _decision([(1, n, 1, n) for n in range(1, 10)] + [(1, n, 2, n) for n in range(1, 11)], delta=delta,
                     release=release)


def test_two_folders_numbered_from_1_that_are_discs_1_and_2_of_one_release_stay_one_album():
    assert _split(_rows([_whole(0.4)])) == (0, 0)


def test_pairs_by_position_alone_never_hold_two_albums_numbered_alike_together():
    assert _split(_rows([_whole(None)])) == (2, 10), "no lengths: which folder's track each pair names is unknown"
    assert _split(_rows([_whole(25.0)])) == (2, 10), "lengths that disagree are no evidence"


def test_a_single_tracks_pair_whose_lengths_disagree_does_not_count():
    assert _split(_base_and_part(_base_pairs(delta=40.0), _part_pairs(delta=40.0)))[0] == 2
    assert _split(_base_and_part(_base_pairs(delta=1.0), _part_pairs())) == (0, 10), "an unknown length still counts"


def _published(rows, outcome):
    """What one publication leaves: the rows of the next read (the join record written, parts as decided)."""
    joined = outcome.get("joins", {}).get(BASE)
    record = {"source": joined[0], "release": joined[1], "files_signature": joined[2]} if joined else None
    return [{**row, "joined": record if joined else row.get("joined")} for row in rows]


def test_the_loop_ends_split_parts_matched_joined_matched_whole_then_nothing_changes():
    """The parts' decisions on one release join them; the join is remembered; the album matched whole then pairs
    only one folder, and two more publications decide one album and move nothing."""
    outcome = {}
    rows = [{**row, "stored": True} for row in _base_and_part(_base_pairs(delta=0.5), _part_pairs(delta=0.5))]
    assert len(decide_album_separation(rows, outcome)[3]) == 10 and BASE in outcome["joins"]
    record = _published(rows, outcome)[0]["joined"]
    rejoined = [{**row, "current_key": BASE, "album_id": 5, "joined": record}
                for row in _rows([_base_pairs(delta=0.5)])]  # the rematch pairs only the Remaster folder
    for _ in range(2):
        outcome = {}
        _tracks, stored, decided, moves = decide_album_separation(rejoined, outcome)
        assert (decided["album_keys"], moves, outcome["joins"], outcome["unjoins"]) == ([], [], {}, [])


def test_a_join_record_lapses_when_the_files_change():
    record = {"source": "musicbrainz", "release": "r1",
              "files_signature": "0" * 40}  # the files it was joined with are not these
    rows = [{**row, "joined": record} for row in _rows([_base_pairs(delta=0.5)])]
    outcome = {}
    assert len(set(decide_album_separation(rows, outcome)[2]["indexes"])) == 2 and outcome["unjoins"] == [BASE]


def test_parts_whose_user_choices_differ_stay_separate_albums():
    rows = [{**row, "stored": True, "choices_differ": True}
            for row in _base_and_part(_base_pairs(delta=0.5), _part_pairs(delta=0.5))]
    outcome = {}
    _tracks, stored, decided, moves = decide_album_separation(rows, outcome)
    assert (stored, decided["album_keys"], moves, outcome["held"]) == ([], [], [], {BASE: "choices"})


def test_one_pair_for_two_folders_tracks_at_a_place_pairs_neither():
    one_each = _decision([(1, n, 1, n) for n in range(1, 11)], release_tracks=40, delta=0.5)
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


def _manual(release, album_key=PART):
    return [{"album_key": album_key, "state": "release", "release": release, "release_group": "g1"}]


def test_a_release_decision_by_hand_for_the_joining_release_is_no_conflict_and_another_keeps_them_apart():
    rows = [{**row, "stored": True} for row in _base_and_part(_base_pairs(delta=0.5), _part_pairs(delta=0.5))]
    same = [{**row, "manual_decisions": _manual("r1")} for row in rows]
    outcome = {}
    assert len(decide_album_separation(same, outcome)[3]) == 10 and outcome["held"] == {}, "the join carries it"
    other = [{**row, "manual_decisions": _manual("r9")} for row in rows]
    outcome = {}
    assert decide_album_separation(other, outcome)[3] == [] and outcome["held"] == {BASE: "choices"}
    two = [{**row, "manual_decisions": _manual("r1") + _manual("r9", BASE)} for row in rows]
    outcome = {}
    assert decide_album_separation(two, outcome)[3] == [] and outcome["held"] == {BASE: "choices"}


def test_differing_choices_hold_only_a_join_never_a_family_that_stays_split():
    rows = [{**row, "stored": True, "choices_differ": True} for row in _rows([_base_pairs(delta=0.5)])]
    outcome = {}
    _tracks, _stored, decided, _moves = decide_album_separation(rows, outcome)
    assert outcome["held"] == {} and len(set(decided["indexes"])) == 2, "nothing is joined, so nothing is held"


def test_the_files_signature_is_the_same_whether_lengths_are_read_as_numeric_or_through_json():
    from decimal import Decimal

    from music_app.services.album_separation_postgres import files_signature

    tracks = [{"track_id": 7, "folder": "1/A", "disc_number": 1, "track_number": 2, "title": "Song",
               "duration_seconds": Decimal("180.500")}]
    assert files_signature(tracks) == files_signature([{**tracks[0], "duration_seconds": 180.5}])
    assert files_signature(tracks) != files_signature([{**tracks[0], "duration_seconds": 181.5}])


def _joined_whole(rematch):
    """The family joined by release r1 (its record stored), now one album whose whole-album rematch is ``rematch``
    (None: no release at all)."""
    from music_app.services.album_separation_postgres import files_signature

    rows = [{**row, "current_key": BASE, "album_id": 5} for row in _rows([rematch] if rematch else [])]
    record = {"source": "musicbrainz", "release": "r1",
              "files_signature": files_signature([row for row in rows if row["folder"] is not None])}
    return [{**row, "joined": record} for row in rows]


def test_a_rematch_naming_another_release_or_none_never_undoes_the_join_over_two_cycles():
    for rematch in (_base_pairs(delta=0.5, release="q"), None):
        rows = _joined_whole(rematch)
        for _ in range(2):
            outcome = {}
            _tracks, _stored, decided, moves = decide_album_separation(rows, outcome)
            assert (decided["album_keys"], moves, outcome["unjoins"]) == ([], [], []), rematch


def test_a_join_ends_on_a_release_chosen_by_hand_or_changed_files():
    rows = _joined_whole(_base_pairs(delta=0.5, release="q"))
    chosen = [{**row, "manual_decisions": [{"album_key": BASE, "state": "release", "release": "q",
                                            "release_group": "g"}]} for row in rows]
    outcome = {}
    assert len(set(decide_album_separation(chosen, outcome)[2]["indexes"])) == 2 and outcome["unjoins"] == [BASE]
    retitled = [{**row, "title": "Remaster 1 (edit)"} if row["track_id"] == 101 else row for row in rows]
    outcome = {}
    assert len(set(decide_album_separation(retitled, outcome)[2]["indexes"])) == 2 and outcome["unjoins"] == [BASE]


def test_a_parts_release_chosen_by_hand_keeps_a_join_without_a_joining_release_apart():
    from music_app.services.album_part_carry_over import choices_conflict

    on_part = [{"album_key": PART, "state": "release", "release": "r1", "release_group": "g1"}]
    on_base = [{"album_key": BASE, "state": "release", "release": "r1", "release_group": "g1"}]
    assert choices_conflict({"manual_decisions": on_part}, None), "the part's choice is not the joined album's"
    assert not choices_conflict({"manual_decisions": on_base}, None), "the key's album keeps its own choice"
    assert not choices_conflict({"manual_decisions": on_part}, ("musicbrainz", "r1")), "the joining release"


def test_a_release_decision_carried_unchanged_to_a_part_never_keeps_the_parts_apart():
    from music_app.services.album_part_carry_over import choices_conflict

    carried = [{"album_key": BASE, "state": "release", "release": "r1", "release_group": "g1"},
               {"album_key": PART, "state": "release", "release": "r1", "release_group": "g1"}]
    assert not choices_conflict({"manual_decisions": carried}, None), "the copy goes with its row"
    changed = [carried[0], {**carried[1], "release": "r2"}]
    assert choices_conflict({"manual_decisions": changed}, None), "a decision changed on one part differs"
