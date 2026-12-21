"""Two albums holding different discs (or parts) of one edition that no album holds whole are labelled "MBID: Other
disc in another album" in the persisted Problematic Files index (real Postgres), and ``edition_parts`` names the
edition and each album's disc for any of them, the input Combine reads. Nothing is combined here.

The matcher's 'release_part_elsewhere' signal on each album's decision says it holds part of the edition; the
partner is the other album decided on the same release. A changed decision marks the albums decided on that release.
"""
from __future__ import annotations

from psycopg.types.json import Jsonb

from music_app.services import musicbrainz_problem_labels as labels
from tests.e2e.support import isolatedPostgres
from tests.py.test_problematic_index_edition_gaps_postgres import RELEASE, _medium, _release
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

PART = "MBID: Other disc in another album"
SIGNAL = "release_part_elsewhere"


def _decide_disc(fixture, album, disc, *, signals=(SIGNAL,)):
    _sql(fixture, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                  " release_group_mbid, release_mbid, disc_position, track_pairing, unpaired_release_positions,"
                  " signals, decision_source, matcher_version, observed_at)"
                  " select %(library_id)s, %(album_key)s, 'release', releases.release_group_mbid, releases.mbid,"
                  " %(disc)s, %(pairing)s, '[]', %(signals)s, 'automatic', 1, now()"
                  " from integration.musicbrainz_releases releases where releases.mbid = %(release)s"
                  " on conflict (library_id, album_key) do update set disc_position = excluded.disc_position,"
                  " signals = excluded.signals",
         {**album, "release": RELEASE, "disc": disc, "signals": list(signals),
          "pairing": Jsonb([{"disc_number": 1, "track_number": 1, "release_disc": disc, "release_position": 1,
                             "length_delta_s": 0, "joined": None}])})


def _parts(fixture, album):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return labels.edition_parts(connection, album["library_id"], album["album_key"])


def _two_disc_edition(fixture):
    _release(fixture, [_medium(1, ["Opening"]), _medium(2, ["Closing"]), _medium(3, ["Film"], medium_format="DVD")])
    return _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")


def test_live_two_albums_holding_the_two_discs_of_one_edition_point_at_each_other(labelled_library):
    fixture = labelled_library
    plain, quiet = _two_disc_edition(fixture)
    _decide_disc(fixture, plain, 1)
    _clear_marks(fixture)
    _decide_disc(fixture, quiet, 2)
    assert _marked(fixture, plain) and _marked(fixture, quiet), "a new decision marks the albums on its release"

    page = _by_name(_page(fixture))
    for name, disc, other in (("Plain Album", 1, quiet), ("Quiet Album", 2, plain)):
        assert PART in page[name]["problem_reasons"], name
        assert page[name]["musicbrainz_edition_parts"]["disc_number"] == disc
        assert page[name]["musicbrainz_edition_parts"]["others"] == [{"album_key": other["album_key"],
                                                                     "disc_number": 3 - disc}]
    assert "musicbrainz_edition_parts" not in _by_name(_page(fixture, owner=False))["Quiet Album"]

    # Combine's input, the same for either member: the edition's title, its audio discs (a DVD is none), each album's
    # disc.
    expected = {"edition_ref": {"release_mbid": RELEASE}, "title": "Harbor Lights", "total_discs": 2,
                "discs": [{"album_key": plain["album_key"], "disc_number": 1},
                          {"album_key": quiet["album_key"], "disc_number": 2}]}
    assert _parts(fixture, plain) == expected
    assert _parts(fixture, quiet) == expected


def test_live_an_album_without_the_signal_or_without_a_partner_is_no_part(labelled_library):
    fixture = labelled_library
    plain, quiet = _two_disc_edition(fixture)
    _decide_disc(fixture, plain, 1)
    assert PART not in _by_name(_page(fixture))["Plain Album"]["problem_reasons"], "no partner album yet"
    assert _parts(fixture, plain) is None

    _decide_disc(fixture, quiet, 2, signals=())
    assert PART not in _by_name(_page(fixture))["Plain Album"]["problem_reasons"], "the partner holds no part"
    assert _parts(fixture, quiet) is None

    # Two halves of one disc (no disc position): a later change of one marks the other.
    _decide_disc(fixture, plain, None)
    _decide_disc(fixture, quiet, None)
    assert _parts(fixture, plain)["discs"] == [{"album_key": plain["album_key"], "disc_number": 1},
                                               {"album_key": quiet["album_key"], "disc_number": 1}]
    _clear_marks(fixture)
    _sql(fixture, "update library.local_album_musicbrainz_releases set signals = '{}' where album_key = %(album_key)s",
         quiet)
    assert _marked(fixture, plain), "a partner's dropped signal marks the album"
    assert PART not in _by_name(_page(fixture))["Plain Album"]["problem_reasons"]
    assert _parts(fixture, plain) is None
