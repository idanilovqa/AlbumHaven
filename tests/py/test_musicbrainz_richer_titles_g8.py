"""G8: a local track title that holds the source's whole and says more ("Interlude - Glass" for the release's
"Interlude") is the richer one: it stays, with only the source's spelling of the part both hold. Each fixture
copies one library album's shape (named by its album id); every name is invented. Hand-built tracklists; nothing
calls MusicBrainz."""
from __future__ import annotations

from music_app.services.musicbrainz_correction_kinds import compare_album

ORDER_EXACT = {"match_quality": "order_exact", "pairing": {}}
CREDIT = [{"name": "Hollow Pines", "artist_name": "Hollow Pines", "join_phrase": ""}]


def _titles(pairs, credit=CREDIT):
    album = {"title": "Window", "artist_name": "Hollow Pines", "release_title": "Window",
             "release_credit": "Hollow Pines", "release_credit_parts": CREDIT, "pairing": ORDER_EXACT,
             "media": [{"position": 1, "tracks": [{"position": number, "title": remote, "artist_credit": credit}
                                                  for number, (_local, remote) in enumerate(pairs, start=1)]}],
             "tracks": [{"disc_number": 1, "track_number": number, "title": local, "artist": "Hollow Pines"}
                        for number, (local, _remote) in enumerate(pairs, start=1)]}
    return {row["track_number"]: row["proposed_value"] for row in compare_album(album)["rows"]
            if row["field"] == "title"}


def test_414392_419576_a_richer_local_title_stays_and_takes_only_the_sources_spelling():
    assert _titles([("Interlude - Glass", "Interlude"), ("Interlude - Timber", "Interlude"),
                    ("Homecoming (with the Murmel choir)", "Homecoming")]) == {}
    # The part both hold is respelled as the source writes it; what only the files say stays.
    assert _titles([("Shadow Of The Moon - Reprise", "Shadow of the Moon")]) == {1: "Shadow of the Moon - Reprise"}


def test_a_title_holding_the_source_elsewhere_or_a_shorter_one_is_still_proposed():
    # A track number in front is no richer title, nor is a title the source says more of.
    assert _titles([("01 Ironvale", "Ironvale"), ("Steel", "Steel Gate")]) == {1: "Ironvale", 2: "Steel Gate"}
    # A featured artist the files add follows its own rule: dropped where the track's credit names them.
    featured = [{"name": "Murmel", "artist_name": "Murmel", "join_phrase": ""}]
    album_rows = _titles([("Hedgehog (feat. Murmel)", "Hedgehog")], credit=featured)
    assert album_rows == {1: "Hedgehog"}


def _with_discogs(pairs, discogs):
    album = {"title": "Window", "artist_name": "Hollow Pines", "release_title": "Window",
             "release_credit": "Hollow Pines", "release_credit_parts": CREDIT, "pairing": ORDER_EXACT,
             "media": [{"position": 1, "tracks": [{"position": number, "title": remote, "artist_credit": CREDIT,
                                                   "length": 200000 + number * 1000}
                                                  for number, (_local, remote) in enumerate(pairs, start=1)]}],
             "tracks": [{"disc_number": 1, "track_number": number, "title": local, "artist": "Hollow Pines",
                         "duration_seconds": 200 + number}
                        for number, (local, _remote) in enumerate(pairs, start=1)],
             "discogs_titles": {(1, number): title for number, title in discogs.items()}}
    return {row["track_number"]: (row["proposed_value"], row.get("source")) for row in compare_album(album)["rows"]
            if row["field"] == "title"}


def test_414392_a_richer_discogs_title_is_proposed_where_the_files_hold_only_musicbrainzs():
    rows = _with_discogs([("Interlude", "Interlude"), ("Interlud", "Interlude")],
                         {1: "Interlude - Glass", 2: "Interlude - Timber"})
    assert {number: value for number, (value, _source) in rows.items()} == {
        1: "Interlude - Glass", 2: "Interlude - Timber"}


def test_the_files_richer_title_wins_over_discogs_and_a_discogs_title_saying_nothing_more_is_not_used():
    rows = _with_discogs([("Interlude - Concrete", "Interlude"), ("Ironvale", "Iron Vale")],
                         {1: "Interlude - Glass", 2: "Ironvale (single edit)"})
    # The files say more than MusicBrainz: kept. Discogs does not hold MusicBrainz's whole: MusicBrainz's.
    assert {number: value for number, (value, _source) in rows.items()} == {2: "Iron Vale"}


def test_419576_a_stored_album_reads_its_discogs_matchs_titles_by_that_matchs_pairing():
    import json

    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    def pair(number, disc, position):
        return {"disc_number": 1, "track_number": number, "release_disc": disc, "release_position": position}

    row = {"state": "release", "release_mbid": "00000000-0000-4000-8000-000000000009", "title": "Window",
           "artist_name": "Hollow Pines", "release_title": "Window", "artist_credit": json.dumps(CREDIT),
           "media": json.dumps([{"position": 1, "tracks": [
               {"position": 1, "title": "Homecoming", "length": 201000, "artist_credit": CREDIT},
               {"position": 2, "title": "Ironvale", "length": 202000, "artist_credit": CREDIT}]}]),
           "match_quality": "order_exact", "track_pairing": json.dumps([pair(1, 1, 1), pair(2, 1, 2)]),
           "tracks": json.dumps([
               {"disc_number": 1, "track_number": 1, "title": "Homecoming", "artist": "Hollow Pines",
                "duration_seconds": 201},
               {"disc_number": 1, "track_number": 2, "title": "Ironvale", "artist": "Hollow Pines",
                "duration_seconds": 202}]),
           # Discogs lists the album's songs in another order; its pairing places each.
           "richer_discogs_tracks": json.dumps([
               {"disc": 1, "position": "A1", "title": "Ironvale", "length": 202000},
               {"disc": 1, "position": "A2", "title": "Homecoming (with the Murmel choir)", "length": 201000}]),
           "richer_discogs_pairing": json.dumps([pair(1, 1, 2), pair(2, 1, 1)])}
    rows = compare_stored_album(row)["rows"]
    assert [(entry["track_number"], entry["proposed_value"]) for entry in rows if entry["field"] == "title"] == [
        (1, "Homecoming (with the Murmel choir)")]
    # Without a Discogs match, nothing changes.
    plain = {key: value for key, value in row.items() if not key.startswith("richer_")}
    assert [entry for entry in compare_stored_album(plain)["rows"] if entry["field"] == "title"] == []


def test_a_source_title_that_ends_inside_the_files_bracket_changes_nothing():
    # The files say more inside the bracket: the source's closing bracket never lands mid-phrase.
    assert _titles([("Lantern Hour (instrumental version)", "Lantern Hour (instrumental)"),
                    ("Never Ashore (Live Acoustic)", "Never Ashore (live)"),
                    ("Tide Song [Demo Take]", "Tide Song [demo]"),
                    ("Harbour", "Harbour")]) == {}


def test_a_richer_title_bracketed_like_its_source_still_takes_the_sources_spelling():
    assert _titles([("lantern hour (Live) - Reprise", "Lantern Hour (live)"), ("Harbour", "Harbour")]) == {
        1: "Lantern Hour (live) - Reprise"}
