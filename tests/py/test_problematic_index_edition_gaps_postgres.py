"""An album matched to an exact MusicBrainz edition lists the edition's tracks and discs its files lack in the
persisted Problematic Files index (real Postgres).

The decision's stored pairing names the release tracks no file holds; a disc with some files lists its lacking tracks,
an audio disc with none is a missing CD, and a video disc with none (a bonus DVD) is no problem at all. The
decision and a changed release each mark the album through the database journal in the writer's own transaction.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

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

MISSING_TRACKS = "MBID: Missing tracks"
MISSING_CD = "MBID: Missing CD"
# A video disc no file holds is a bonus disc: no label names it.
NO_LONGER_A_LABEL = "MBID: Video disc not in your files"
GROUP = "00000000-0000-4000-8000-000000000441"
RELEASE = "00000000-0000-4000-8000-000000000442"


def _medium(position, titles, medium_format="CD", title=None):
    return {"position": position, "title": title, "format": medium_format, "track_count": len(titles),
            "tracks": [{"position": index, "title": name, "length": 200000} for index, name in enumerate(titles, 1)]}


def _release(fixture, media):
    _sql(fixture, "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                  " values (%(group)s, 'Harbor Lights', now()) on conflict (mbid) do nothing", {"group": GROUP})
    _sql(fixture, "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media, refreshed_at)"
                  " values (%(release)s, %(group)s, 'Harbor Lights', %(media)s, now())"
                  " on conflict (mbid) do update set media = excluded.media",
         {"release": RELEASE, "group": GROUP, "media": Jsonb(media)})


def _decide(fixture, album, *, pairing, unpaired, disc_position=None, no_matching_edition=False):
    _sql(fixture, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                  " release_group_mbid, release_mbid, disc_position, track_pairing, unpaired_release_positions,"
                  " no_matching_edition, decision_source, matcher_version, observed_at)"
                  " values (%(library_id)s, %(album_key)s, 'release', %(group)s, %(release)s, %(disc)s, %(pairing)s,"
                  " %(unpaired)s, %(no_edition)s, 'automatic', 1, now())",
         {**album, "group": GROUP, "release": RELEASE, "disc": disc_position, "pairing": Jsonb(pairing),
          "unpaired": Jsonb(unpaired), "no_edition": no_matching_edition})


def _pair(release_disc, release_position, *, disc=1, track=1):
    return {"disc_number": disc, "track_number": track, "release_disc": release_disc,
            "release_position": release_position, "length_delta_s": 0, "joined": None}


def _gap(release_disc, release_position):
    return {"release_disc": release_disc, "release_position": release_position}


def _labels(item):
    return [reason for reason in item["problem_reasons"] if reason in (MISSING_TRACKS, MISSING_CD, NO_LONGER_A_LABEL)]


def test_live_an_exact_edition_lists_the_tracks_its_files_lack_and_a_changed_decision_marks_it(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, ["Quiet Album", "Second Light", "Third Tide"])])
    _clear_marks(fixture)

    _decide(fixture, quiet, pairing=[_pair(1, 1)], unpaired=[_gap(1, 2), _gap(1, 3)])

    assert _marked(fixture, quiet), "the decision marks its album in the writer's transaction"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert _labels(item) == [MISSING_TRACKS]
    assert item["musicbrainz_edition_gaps"] == {
        "album_key": quiet["album_key"], "release_mbid": RELEASE,
        "musicbrainz_url": f"https://musicbrainz.org/release/{RELEASE}",
        "missing_tracks": [{"disc": 1, "position": 2, "title": "Second Light", "disc_track_count": 3},
                           {"disc": 1, "position": 3, "title": "Third Tide", "disc_track_count": 3}],
        "missing_discs": []}
    assert [row["name"] for row in _page(fixture, reasons=(MISSING_TRACKS,), query="quiet")["items"]] == [
        "Quiet Album"]
    hidden = _by_name(_page(fixture, owner=False))["Quiet Album"]
    assert "musicbrainz_edition_gaps" not in hidden and not _labels(hidden), "only the library owner sees it"

    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_musicbrainz_releases set observed_at = now()"
                  " where album_key = %(album_key)s", dict(quiet))
    assert not _marked(fixture, quiet), "a rewrite of the same decision marks nothing"
    _sql(fixture, "update library.local_album_musicbrainz_releases set unpaired_release_positions = '[]'"
                  " where album_key = %(album_key)s", dict(quiet))
    assert _marked(fixture, quiet), "a filled gap marks the album"
    item = _by_name(_page(fixture))["Quiet Album"]
    assert not _labels(item) and "musicbrainz_edition_gaps" not in item


def test_live_an_audio_disc_no_file_holds_is_a_missing_cd_and_a_video_disc_is_no_problem(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, ["Opening", "Morning"]), _medium(2, ["Quiet Album"]),
                       _medium(3, ["Concert"] * 15, "DVD-Video", "Live in Harbor")])
    _decide(fixture, quiet, pairing=[_pair(2, 1)], unpaired=[_gap(1, 1), _gap(1, 2)])

    item = _by_name(_page(fixture))["Quiet Album"]
    assert _labels(item) == [MISSING_CD], "a whole lacking disc is no list of missing tracks; the DVD is no problem"
    gaps = item["musicbrainz_edition_gaps"]
    assert (gaps["missing_tracks"], gaps["missing_discs"]) == (
        [], [{"position": 1, "format": "CD", "title": None, "track_count": 2, "disc_count": 2}]), (
        "the bonus DVD is no disc of the count")
    assert set(gaps) == {"album_key", "release_mbid", "musicbrainz_url", "missing_tracks", "missing_discs"}

    _sql(fixture, "update library.local_album_musicbrainz_releases set track_pairing = %(pairing)s,"
                  " unpaired_release_positions = '[]' where album_key = %(album_key)s",
         {**quiet, "pairing": Jsonb([_pair(1, 1), _pair(1, 2, track=2), _pair(2, 1, track=3)])})
    item = _by_name(_page(fixture))["Quiet Album"]
    assert not _labels(item) and "musicbrainz_edition_gaps" not in item, "only the video disc lacks: no problem"

    _clear_marks(fixture)
    _release(fixture, [_medium(1, ["Quiet Album"])])
    assert _marked(fixture, quiet), "a changed release marks the albums decided on it"
    _sql(fixture, "update library.local_album_musicbrainz_releases set track_pairing = %(pairing)s,"
                  " unpaired_release_positions = '[]' where album_key = %(album_key)s",
         {**quiet, "pairing": Jsonb([_pair(1, 1)])})
    assert not _labels(_by_name(_page(fixture))["Quiet Album"])


def test_live_a_video_disc_before_the_cds_leaves_the_cds_numbered_among_themselves(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, ["Concert"] * 15, "DVD-Video"), _medium(2, ["Opening", "Morning"]),
                       _medium(3, ["Quiet Album", "Evening"])])
    _decide(fixture, quiet, pairing=[_pair(3, 1)], unpaired=[_gap(2, 1), _gap(2, 2), _gap(3, 2)])

    gaps = _by_name(_page(fixture))["Quiet Album"]["musicbrainz_edition_gaps"]
    assert gaps["missing_discs"] == [
        {"position": 1, "format": "CD", "title": None, "track_count": 2, "disc_count": 2}], "CD 1 of 2, never 2 of 2"
    assert gaps["missing_tracks"] == [{"disc": 2, "position": 2, "title": "Evening", "disc_track_count": 2}]


def test_live_one_disc_matched_alone_lacks_the_releases_other_cd(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, ["Opening", "Morning"]), _medium(2, ["Quiet Album"])])

    _decide(fixture, quiet, pairing=[_pair(2, 1)], unpaired=[], disc_position=2)

    item = _by_name(_page(fixture))["Quiet Album"]
    assert _labels(item) == [MISSING_CD]
    assert item["musicbrainz_edition_gaps"]["missing_discs"] == [
        {"position": 1, "format": "CD", "title": None, "track_count": 2, "disc_count": 2}]


def test_live_a_disc_with_its_own_title_or_an_album_naming_its_disc_lacks_no_cd(labelled_library):
    fixture = labelled_library
    quiet, plain = _album(fixture, "Quiet Album"), _album(fixture, "Plain Album")
    _release(fixture, [_medium(1, ["Opening", "Morning"]), _medium(2, ["Quiet Album"], title="Harbor Suite")])
    _decide(fixture, quiet, pairing=[_pair(2, 1)], unpaired=[], disc_position=2)
    assert not _labels(_by_name(_page(fixture))["Quiet Album"]), "a disc that is a work of its own"

    _sql(fixture, "update integration.musicbrainz_releases set media = %(media)s where mbid = %(release)s",
         {"release": RELEASE, "media": Jsonb([_medium(1, ["Opening", "Morning"]), _medium(2, ["Plain Album"])])})
    _sql(fixture, "delete from library.local_album_musicbrainz_releases where album_key = %(album_key)s", dict(quiet))
    _sql(fixture, "update library.local_albums set title = 'Plain Album (Disc 2)' where id = %(id)s", dict(plain))
    _clear_marks(fixture)
    _decide(fixture, plain, pairing=[_pair(2, 1)], unpaired=[], disc_position=2)
    assert _marked(fixture, plain)
    assert not _labels(_by_name(_page(fixture))["Plain Album (Disc 2)"]), "an album title naming its disc"


def test_live_a_disc_another_album_holds_is_not_missing_and_its_change_marks_the_album(labelled_library):
    fixture = labelled_library
    quiet, plain = _album(fixture, "Quiet Album"), _album(fixture, "Plain Album")
    _release(fixture, [_medium(1, ["Plain Album"]), _medium(2, ["Quiet Album"])])
    _decide(fixture, plain, pairing=[_pair(1, 1)], unpaired=[], disc_position=1)
    _decide(fixture, quiet, pairing=[_pair(2, 1)], unpaired=[], disc_position=2)

    page = _by_name(_page(fixture))
    assert not _labels(page["Quiet Album"]) and not _labels(page["Plain Album"]), "each album holds the other's disc"

    _clear_marks(fixture)
    _sql(fixture, "delete from library.local_album_musicbrainz_releases where album_key = %(album_key)s", dict(plain))
    assert _marked(fixture, quiet), "another album's decision on the release marks it"
    assert _labels(_by_name(_page(fixture))["Quiet Album"]) == [MISSING_CD]


def test_live_a_box_split_over_albums_lacks_the_cds_none_holds_on_its_lowest_disc_alone(labelled_library):
    fixture = labelled_library
    quiet, plain = _album(fixture, "Quiet Album"), _album(fixture, "Plain Album")
    _release(fixture, [_medium(1, ["Opening"], title="Part One"), _medium(2, ["Quiet Album"], title="Part Two"),
                       _medium(3, ["Plain Album"], title="Part Three"), _medium(4, ["Closing"], title="Part Four"),
                       _medium(5, ["Film"], medium_format="DVD-Video")])
    _decide(fixture, plain, pairing=[_pair(3, 1)], unpaired=[], disc_position=3)
    _decide(fixture, quiet, pairing=[_pair(2, 1)], unpaired=[], disc_position=2)

    page = _by_name(_page(fixture))
    assert _labels(page["Quiet Album"]) == [MISSING_CD], "a titled disc of a split box still lacks the others"
    assert page["Quiet Album"]["musicbrainz_edition_gaps"]["missing_discs"] == [
        {"position": 1, "format": "CD", "title": "Part One", "track_count": 1, "disc_count": 4},
        {"position": 4, "format": "CD", "title": "Part Four", "track_count": 1, "disc_count": 4}]
    assert not _labels(page["Plain Album"]), "only the album holding the lowest matched disc says so"

    _clear_marks(fixture)
    _sql(fixture, "delete from library.local_album_musicbrainz_releases where album_key = %(album_key)s", dict(quiet))
    assert _marked(fixture, plain)
    assert not _labels(_by_name(_page(fixture))["Plain Album"]), "one titled disc held alone is a work of its own"


def test_live_a_best_fit_edition_lists_no_gap(labelled_library):
    fixture = labelled_library
    plain = _album(fixture, "Plain Album")
    _release(fixture, [_medium(1, ["Plain Album", "Morning"])])
    _decide(fixture, plain, pairing=[_pair(1, 1)], unpaired=[_gap(1, 2)], no_matching_edition=True)

    assert not _labels(_by_name(_page(fixture))["Plain Album"]), "a best-fit edition already says no edition matches"


def _decide_incomplete(fixture, album, *, pairing, unpaired):
    # As the matcher decides a lone file or a partial album to its release: state 'release', signal 'incomplete'.
    _decide(fixture, album, pairing=pairing, unpaired=unpaired)
    _sql(fixture, "update library.local_album_musicbrainz_releases set signals = array['incomplete', 'track_list',"
                  " 'durations'] where album_key = %(album_key)s", dict(album))


def test_live_a_partial_album_decided_incomplete_lists_the_tracks_its_files_lack(labelled_library):
    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    _release(fixture, [_medium(1, ["Quiet Album", "Second Light", "Third Tide", "Fourth Bell"])])
    _clear_marks(fixture)
    _decide_incomplete(fixture, quiet, pairing=[_pair(1, 1)], unpaired=[_gap(1, 2), _gap(1, 3), _gap(1, 4)])
    assert _marked(fixture, quiet)
    item = _by_name(_page(fixture))["Quiet Album"]
    assert _labels(item) == [MISSING_TRACKS]
    assert [gap["position"] for gap in item["musicbrainz_edition_gaps"]["missing_tracks"]] == [2, 3, 4]


def test_live_a_lone_file_decided_incomplete_lists_the_tracks_the_matchers_pairing_leaves(labelled_library):
    # The matcher decides a lone file only in its own place with its own length; the decision stores what its pairing
    # leaves: the release's other places, and no "no matching edition".
    from music_app.services.musicbrainz_release_identity import no_matching_edition
    from music_app.services.musicbrainz_track_order import pair_tracks

    fixture = labelled_library
    quiet = _album(fixture, "Quiet Album")
    media = [_medium(1, ["Quiet Album", "Second Light", "Third Tide"])]
    _release(fixture, media)
    files = [{"id": 1, "title": "Quiet Album", "duration_seconds": 200.0, "track_number": 1, "disc_number": None}]
    paired = pair_tracks(files, {"media": media})
    assert not no_matching_edition(paired, files, {"media": media})
    _decide_incomplete(fixture, quiet, pairing=paired["pairing"], unpaired=paired["missing"])
    item = _by_name(_page(fixture))["Quiet Album"]
    assert _labels(item) == [MISSING_TRACKS]
    assert [gap["position"] for gap in item["musicbrainz_edition_gaps"]["missing_tracks"]] == [2, 3]
