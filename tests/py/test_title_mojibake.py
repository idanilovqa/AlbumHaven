"""Titles whose Latin-1 letters were read in a Baltic or Central European code page ("Prelśdio" for "Prelúdio")."""
from __future__ import annotations

from music_app.services.musicbrainz_correction_kinds import compare_album
from music_app.services.musicbrainz_evidence import album_signals, mojibake_repair


def test_a_title_read_in_another_code_page_is_repaired_where_the_release_spells_it():
    assert mojibake_repair("Prelśdio", "Prelúdio") == "Prelúdio"
    assert mojibake_repair("Canēćo do Vidro", "Canção do Vidro") == "Canção do Vidro"
    # Only words the reference spells so are evidence: a Polish or Czech title stays as it is.
    assert mojibake_repair("Wiśniewski Waltz", "Wiśniewski Waltz") is None
    assert mojibake_repair("Prelśdio", "Overture") is None
    assert mojibake_repair("Plain Title", "Plain Title") is None


def _album(tracks, remote):
    return {"title": "Album", "artist_name": "Band", "release_title": "Album", "release_credit": "Band",
            "media": [{"position": 1, "tracks": [{"position": index, "title": title, "artist_credit": [{"name": "Band"}]}
                                                 for index, title in enumerate(remote, start=1)]}],
            "tracks": [{"disc_number": 1, "track_number": index, "title": title, "artist": "Band"}
                       for index, title in enumerate(tracks, start=1)],
            "pairing": {"match_quality": "order_exact", "pairing": {}}}


def test_the_correction_repairs_the_letters_and_keeps_a_richer_local_title():
    rows = compare_album(_album(["Prelśdio - Vidro", "Canēćo do Vidro"], ["Prelúdio", "Canção do Vidro"]))["rows"]
    assert [(row["current_value"], row["proposed_value"]) for row in rows if row["field"] == "title"] == [
        ("Prelśdio - Vidro", "Prelúdio - Vidro"), ("Canēćo do Vidro", "Canção do Vidro")]


def test_a_misread_title_agrees_with_the_release_it_spells():
    local = [{"title": title, "track_number": n, "duration_seconds": 200}
             for n, title in enumerate(["Prelśdio", "Canēćo do Vidro", "Overture"], 1)]
    remote = [{"title": title, "length": 200000} for title in ("Prelúdio", "Canção do Vidro", "Overture")]
    assert "track_list" in album_signals({"tracks": local}, {"tracks": remote})
