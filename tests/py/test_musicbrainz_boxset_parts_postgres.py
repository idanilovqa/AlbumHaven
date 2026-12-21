"""Local albums holding disjoint discs of one box set, marked as its parts on real isolated PostgreSQL.

Each album is decided to the box on its own disc numbers (``box_set_discs``), in jobs of different local
artists; once two or more hold disjoint discs, each is marked "boxset_part_of_local_albums" with the box
position of its first local disc (needs migration 0442). A lone album decided to a box stays a plain
release decision. Recorded outcomes only: nothing calls MusicBrainz.
"""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_flags_postgres import _run
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, RELEASE, _outcome, _seed


def _box(discs_by_title):
    def outcome(context):
        result = _outcome(context)
        for album in context["albums"]:
            discs = discs_by_title.get(album["title"])
            if not discs:
                continue
            result["albums"] = [row for row in result["albums"] if row["local_album_id"] != album["id"]] + [{
                "local_album_id": album["id"], "local_title": album["title"], "state": "release",
                "release_group_mbid": GROUP, "release_mbid": RELEASE, "disc_position": None, "diagnostic": None,
                "signals": ["box_set_discs", "durations", "incomplete", "track_list"],
                "edition": {"match_quality": "order_exact", "track_order_differs": False,
                            "track_pairing": [{"disc_number": disc, "track_number": 1, "release_disc": disc,
                                               "release_position": 1} for disc in discs],
                            "unpaired_release_positions": []}}]
        return result
    return outcome


def _parts(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["album_key"]: (row["diagnostic"], row["disc_position"]) for row in connection.execute(
            "select album_key, diagnostic, disc_position from library.local_album_musicbrainz_releases"
            " where release_mbid = %s", (RELEASE,)).fetchall()}


def test_albums_of_other_artists_holding_disjoint_discs_of_one_box_are_its_parts(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _box({"Amber Cedar": [3, 4], "Elsewhere": [1, 2]}))
    assert _parts(setup_url) == {"rel-cedar": ("boxset_part_of_local_albums", 3),
                                 "rel-else": ("boxset_part_of_local_albums", 1)}


def test_a_lone_album_or_albums_sharing_a_disc_stay_plain_release_decisions(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _box({"Amber Cedar": [1, 2], "Elsewhere": [2, 3]}))
    assert set(_parts(setup_url).values()) == {(None, None)}
    _run(monkeypatch, repository, ids, _box({"Amber Cedar": [1, 2]}))
    assert _parts(setup_url) == {"rel-cedar": (None, None)}
